"""The routes behind the Review, Lessons and Advisor pages.

Most of this file is about the one thing the console can write. Everything else
it does is a SELECT; a verdict is the single act that changes what the agent
learns, so what it accepts, what it refuses, and what it can never do are all
pinned here.
"""

from __future__ import annotations

import inspect
import os
import re

import pytest
from fastapi.testclient import TestClient
from snow_gent.config import Config

from snow_gent_console import conn
from snow_gent_console.app import CALLER_HEADER, create_app
from snow_gent_console.conn import ReadOnlyDb, VerdictWriter


class FakeDb(ReadOnlyDb):
    """Answers queries from canned rows and records every statement."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, dict]] = []
        self.episodes = {"E-1"}
        self.reviewed: set[str] = set()
        self.fail_on: str | None = None
        self.rows: dict[str, list[dict]] = {}

    def _run(self, sql, params, *, fetch):
        self.statements.append((sql, params or {}))
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("Object 'ADVISOR_PASSES' does not exist or not authorized.")
        if not fetch:
            eid = params["eid"]
            if eid in self.episodes and eid not in self.reviewed:
                self.reviewed.add(eid)
                return 1
            return 0
        if "AS EPISODES" in sql:
            eid = params["id"]
            return [{"EPISODES": int(eid in self.episodes), "VERDICTS": int(eid in self.reviewed)}]
        for marker, rows in self.rows.items():
            if marker in sql:
                return rows
        return []


@pytest.fixture
def cfg(monkeypatch):
    for key in list(os.environ):
        if key.startswith("SNOW_GENT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SNOW_GENT_EVENT_TABLE", "D.T.EVENTS")
    monkeypatch.setenv("SNOW_GENT_DRY_RUN", "true")
    return Config.from_env()


@pytest.fixture
def db():
    return FakeDb()


@pytest.fixture
def client(cfg, db):
    return TestClient(create_app(cfg, db))


# -- giving a verdict ---------------------------------------------------------


def test_a_verdict_is_recorded_with_who_gave_it(client, db):
    response = client.post(
        "/api/episodes/E-1/verdict",
        json={"verdict": "noise", "note": "nightly reload"},
        headers={CALLER_HEADER: "ALICE"},
    )
    assert response.status_code == 201
    assert response.json()["verdict"] == "NOISE"

    sql, params = db.statements[-1]
    assert "INSERT INTO" in sql and ".FEEDBACK" in sql
    assert params["eid"] == "E-1" and params["verdict"] == "NOISE"
    assert params["note"] == "nightly reload"
    assert params["by"] == "ALICE", "the verdict must be attributed to the reviewer"


def test_without_the_ingress_header_the_connection_user_is_recorded(client, db):
    """Local runs have no ingress. An empty caller falls through to
    CURRENT_USER() in the statement itself."""
    client.post("/api/episodes/E-1/verdict", json={"verdict": "USEFUL"})
    assert db.statements[-1][1]["by"] == ""
    assert "CURRENT_USER()" in db.statements[-1][0]


@pytest.mark.parametrize("verdict", ["DELETE", "", "useful; drop table", "ALERT"])
def test_an_unknown_verdict_is_refused_before_anything_is_written(client, db, verdict):
    response = client.post("/api/episodes/E-1/verdict", json={"verdict": verdict})
    assert response.status_code == 422
    assert not db.statements


def test_a_verdict_on_a_missing_episode_is_a_404(client):
    response = client.post("/api/episodes/E-nope/verdict", json={"verdict": "USEFUL"})
    assert response.status_code == 404


def test_a_second_verdict_on_the_same_episode_is_refused(client):
    """Credit assignment scores every FEEDBACK row. A double-click, or a retry
    after a slow response, must not count twice."""
    first = client.post("/api/episodes/E-1/verdict", json={"verdict": "USEFUL"})
    second = client.post("/api/episodes/E-1/verdict", json={"verdict": "NOISE"})
    assert first.status_code == 201
    assert second.status_code == 409


def test_the_note_is_bounded(client):
    response = client.post(
        "/api/episodes/E-1/verdict", json={"verdict": "USEFUL", "note": "x" * 5000}
    )
    assert response.status_code == 422


# -- the write surface is exactly one statement -------------------------------


def test_the_statement_guards_itself(cfg):
    """The three properties live in the SQL, not in the caller: FEEDBACK only,
    the episode must exist, and it must not already be reviewed."""
    sql = VerdictWriter(FakeDb(), cfg)._sql
    assert sql.count("INSERT INTO") == 1
    assert re.search(r"INSERT INTO \S+\.FEEDBACK\b", sql)
    assert re.search(r"WHERE EXISTS \(SELECT 1 FROM \S+\.EPISODES WHERE EPISODE_ID", sql)
    assert re.search(r"NOT EXISTS \(SELECT 1 FROM \S+\.FEEDBACK WHERE EPISODE_ID", sql)
    assert not re.search(r"\b(UPDATE|DELETE|MERGE|ALTER|DROP|CALL|GRANT)\b", sql)


def test_the_connection_module_exposes_no_general_write():
    """`query` reads; `VerdictWriter.record` writes one fixed thing. If a
    method named execute, run, or write appears here, the console has become a
    second path around the guardrails in runner.py — that is an argued change,
    not a convenience."""
    public = {name for name, _ in inspect.getmembers(ReadOnlyDb) if not name.startswith("_")}
    assert public == {"query", "close"}
    writer = {name for name, _ in inspect.getmembers(VerdictWriter) if not name.startswith("_")}
    assert writer == {"record"}

    source = inspect.getsource(conn)
    callers = re.findall(r"^\s*fetch=False,?\s*$", source, re.M)
    assert len(callers) == 1, "more than one caller writes"
    assert len(re.findall(r"\bINSERT INTO\b", source)) == 1
    # The only statement the module defines is the verdict insert; its own
    # contents are checked in test_the_statement_guards_itself.
    assert len(re.findall(r"^_[A-Z_]+ = \"\"\"", source, re.M)) == 1


def test_no_route_can_touch_suppressions_or_alerts(client):
    """Only GETs and the one verdict POST exist."""
    writes = [
        (route.path, sorted(route.methods - {"HEAD", "OPTIONS"}))
        for route in client.app.routes
        if getattr(route, "methods", None) and route.methods - {"GET", "HEAD", "OPTIONS"}
    ]
    assert writes == [("/api/episodes/{episode_id}/verdict", ["POST"])]


# -- reading ------------------------------------------------------------------


def test_the_episode_filter_never_reaches_the_sql(client, db):
    """The filter name selects a fixed fragment. Whatever the browser sends, the
    statement only ever contains text from EPISODE_FILTERS."""
    client.get("/api/episodes", params={"show": "all' OR 1=1 --"})
    sql, _ = db.statements[-1]
    assert "OR 1=1" not in sql
    assert "f.VERDICT IS NULL AND e.ACTION = 'ALERTED'" in sql


def test_suppressed_cycle_noise_is_left_out_of_review(client, db):
    client.get("/api/episodes", params={"show": "all"})
    assert "EVIDENCE:suppression IS NULL" in db.statements[-1][0]


def test_lessons_come_back_with_the_retrieval_floor(client, db, cfg):
    db.rows["LESSONS_SCORED"] = [
        {"LESSON_ID": "L-1", "KIND": "SUPPRESS", "EFFECTIVE_CONFIDENCE": 0.61, "ACTIVE": True}
    ]
    body = client.get("/api/lessons").json()
    assert body["lessons"][0]["lesson_id"] == "L-1"
    assert body["min_lesson_confidence"] == cfg.min_lesson_confidence


def test_advisor_estimates_arrive_as_a_list_not_a_string(client, db):
    """ESTIMATES is a VARIANT; the connector returns it as JSON text."""
    db.rows["ADVISOR_LATEST_RECOMMENDATIONS"] = [
        {"PROJECT": "churn", "JOB": "train", "KIND": "CHANGE",
         "ESTIMATES": '[{"size": "Small", "seconds": 40.0}]'}
    ]
    body = client.get("/api/advisor").json()
    assert body["available"] is True
    assert body["recommendations"][0]["estimates"] == [{"size": "Small", "seconds": 40.0}]


def test_advisor_not_set_up_is_reported_not_raised(client, db):
    """The advisor is optional. Before `make advisor-sql` its tables do not exist, and
    that is a state to show, not an error page."""
    db.fail_on = "ADVISOR_PASSES"
    response = client.get("/api/advisor")
    assert response.status_code == 200
    assert response.json()["available"] is False


def test_footprint_requires_a_project(client):
    assert client.get("/api/advisor/footprint").status_code == 422


def test_a_failed_read_is_a_502_with_the_reason(client, db):
    db.fail_on = "LESSONS_SCORED"
    response = client.get("/api/lessons")
    assert response.status_code == 502
    assert "Snowflake query failed" in response.json()["detail"]


# -- demo mode ----------------------------------------------------------------


def test_demo_mode_serves_every_page_and_takes_a_verdict(cfg):
    """`make console-demo` is how the UI gets looked at without an account, so
    it has to keep answering every route the pages call."""
    from snow_gent_console.demo import DemoDb

    demo = TestClient(create_app(cfg, DemoDb()))

    assert demo.get("/api/dashboard", params={"hours": 24}).json()["runs"]
    waiting = demo.get("/api/episodes", params={"hours": 168}).json()["episodes"]
    assert waiting and all(e["verdict"] is None for e in waiting)
    assert demo.get("/api/lessons").json()["lessons"]

    advisor = demo.get("/api/advisor").json()
    assert advisor["available"] and advisor["recommendations"] and advisor["projects"]
    # Produced by the real model: every row carries per-size estimates.
    assert all(isinstance(r["estimates"], list) and r["estimates"]
               for r in advisor["recommendations"])
    project = advisor["projects"][0]["project"]
    assert demo.get("/api/advisor/footprint", params={"project": project}).json()["objects"]

    target = waiting[0]["episode_id"]
    posted = demo.post(f"/api/episodes/{target}/verdict", json={"verdict": "USEFUL"})
    assert posted.status_code == 201
    still_waiting = demo.get("/api/episodes", params={"hours": 168}).json()["episodes"]
    assert target not in {e["episode_id"] for e in still_waiting}


# -- the console knows the advisor by its tables alone ------------------------


def test_advisor_tables_are_read_from_the_advisors_schema(cfg, db, monkeypatch):
    """The advisor has its own schema. The console is told where it is and
    nothing else; it must not look for those tables beside the agent's."""
    monkeypatch.setenv("SNOW_GENT_CONSOLE_ADVISOR_FQN", "COST_DB.SIZING")
    TestClient(create_app(cfg, db)).get("/api/advisor")

    advisor_sql = [sql for sql, _ in db.statements if "ADVISOR_" in sql]
    assert advisor_sql
    for sql in advisor_sql:
        assert "COST_DB.SIZING.ADVISOR_" in sql
        assert f"{cfg.database}.{cfg.schema}.ADVISOR_" not in sql


def test_the_advisor_schema_defaults_beside_the_agents_database(cfg, db, monkeypatch):
    monkeypatch.delenv("SNOW_GENT_CONSOLE_ADVISOR_FQN", raising=False)
    TestClient(create_app(cfg, db)).get("/api/advisor")
    assert any(f"{cfg.database}.ADVISOR.ADVISOR_PASSES" in sql for sql, _ in db.statements)


@pytest.mark.parametrize("bad", ["JUST_A_SCHEMA", "A.B; DROP TABLE X", "A.B.C", "A.'B'"])
def test_a_malformed_advisor_schema_is_refused_at_startup(cfg, db, monkeypatch, bad):
    """It is substituted into SQL as an identifier, so it has to be one."""
    from snow_gent.config import ConfigError

    monkeypatch.setenv("SNOW_GENT_CONSOLE_ADVISOR_FQN", bad)
    with pytest.raises(ConfigError, match="ADVISOR_FQN"):
        create_app(cfg, db)


def test_sizing_settings_shown_come_from_the_pass_not_from_config(client, db):
    """The console holds none of the advisor's settings. What a pass ran with
    is recorded on the pass."""
    db.rows["ADVISOR_PASSES"] = [
        {"PASS_ID": "P-1", "STATUS": "OK", "TIME_VALUE_CREDITS_PER_HOUR": 4.0,
         "MAX_SIZE": "Large"}
    ]
    body = client.get("/api/advisor").json()
    assert body["time_value_credits_per_hour"] == 4.0
    assert body["max_size"] == "Large"
