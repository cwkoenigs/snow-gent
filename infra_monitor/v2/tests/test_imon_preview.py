"""The local preview: one failed query stays in its tile, and account text is untrusted."""

import html
import json
import re

import pytest
from helpers import paths_for

from imon import build
from imon.dashboard import OBJECT_CATEGORIES
from imon.preview import coerce_numbers, fetch, render_html


@pytest.fixture
def dash(tmp_path):
    return build.render(paths_for(tmp_path), write=False).dash


def _fake(rows_for):
    def run(sql):
        for needle, rows in rows_for.items():
            if needle in sql:
                if isinstance(rows, Exception):
                    raise rows
                return [dict(r) for r in rows]
        return []
    return run


def test_every_tile_renders(dash):
    page = render_html(dash, fetch(dash, _fake({})), {"snapshot": "now"})
    for tab in dash["tabs"]:
        for tile in tab["tiles"]:
            assert f"<h3>{html.escape(tile['title'])}</h3>" in page, tile["tile_id"]


def test_a_failed_query_stays_in_its_own_tile(dash):
    results = fetch(dash, _fake({"V_ROLE_GRANTS": RuntimeError("Insufficient privileges")}))
    page = render_html(dash, results, {})
    assert page.count("Query failed:") == 1
    assert "Insufficient privileges" in page
    assert "1 query failed" in page
    assert page.count("<h3>") == sum(len(t["tiles"]) for t in dash["tabs"])


def test_account_text_is_escaped_in_tables(dash):
    evil = "<img src=x onerror=alert(1)>"
    results = fetch(dash, _fake({"V_ROLE_GRANTS": [{"ROLE_NAME": evil, "USERS": 1}]}))
    page = render_html(dash, results, {})
    assert evil not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_account_text_cannot_close_the_data_script(dash):
    # Chart rows are embedded as JSON inside <script>; a value containing
    # </script> must not end it early.
    evil = "</script><script>alert(1)</script>"
    results = fetch(dash, _fake({"FUNCTIONAL_LAYER AS LAYER,\n    OBJECT_CATEGORY":
                                 [{"LAYER": evil, "CATEGORY": "Storage", "OBJECTS": 1}]}))
    page = render_html(dash, results, {})
    blob = re.search(r'<script type="application/json" id="viz-data">(.*?)</script>', page, re.S)
    assert blob, "data script did not survive intact"
    assert evil in json.loads(blob.group(1).replace("<\\/", "</"))["charts"][0]["rows"][0]["LAYER"]


def test_decimal_strings_become_numbers_only_in_number_columns():
    ds = {"columns": [{"name": "CREDITS", "type": "NUMBER"}, {"name": "N", "type": "NUMBER"},
                      {"name": "WAREHOUSE", "type": "VARCHAR"}]}
    rows = coerce_numbers([{"CREDITS": "3.255", "N": "12", "WAREHOUSE": "42"}], ds)
    assert rows == [{"CREDITS": 3.255, "N": 12, "WAREHOUSE": "42"}]


def test_scorecard_shows_its_value(dash):
    nomfa = "FROM INFRA_MONITOR.CORE.V_USERS\nWHERE\n    ADMIN_ROLES IS NOT NULL"
    results = fetch(dash, _fake({nomfa: [{"CURRENT_VALUE": "3"}]}))
    assert '<p class="stat">3</p>' in render_html(dash, results, {})


def test_object_categories_match_the_inventory_sql(tmp_path):
    # The colour domain must list exactly what V_OBJECT_INVENTORY can produce, or a
    # category would render in no colour (or a colour would mean nothing).
    proc = next(t for p, t in build.render(paths_for(tmp_path), write=False).sql.items()
                if p.name == "10_setup_procedure.sql")
    case = proc.split("AS OBJECT_CATEGORY")[0].rsplit("CASE", 1)[1]
    assert set(re.findall(r"THEN '([^']+)'|ELSE '([^']+)'", case)) and {
        a or b for a, b in re.findall(r"THEN '([^']+)'|ELSE '([^']+)'", case)
    } == set(OBJECT_CATEGORIES)
