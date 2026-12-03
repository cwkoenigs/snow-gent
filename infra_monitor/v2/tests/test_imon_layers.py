"""Offline layer classification mirrors V_OBJECT_INVENTORY's first-match-by-priority."""

import json

import pytest
from helpers import paths_for

from imon.config import load
from imon.layers import classify, read_names, report


@pytest.fixture(scope="module")
def rules(tmp_path_factory):
    return load(paths_for(tmp_path_factory.mktemp("layers")).config).rules


@pytest.mark.parametrize("name, layer", [
    ("SNOWFLAKE.ACCOUNT_USAGE", "0-SYSTEM"),
    ("INFRA_MONITOR.CORE", "6-OPS"),        # self rule beats CORE -> 3-CURATED
    ("ANALYTICS.RAW", "1-RAW"),             # priority 30 beats ANALYTICS at 60
    ("SALES.MART", "3-CURATED"),
    ("user$jdoe.public", "5-SANDBOX"),      # names are uppercased first
    ("FINANCE.LEDGER", "9-UNCLASSIFIED"),
])
def test_classify(rules, name, layer):
    assert classify(name, rules) == layer


def test_reads_plain_lines():
    assert read_names("A.B\n\n  C.D  \n") == ["A.B", "C.D"]


def test_reads_show_schemas_json():
    rows = [{"created_on": "x", "name": "RAW", "database_name": "SALES"}]
    assert read_names(json.dumps(rows)) == ["SALES.RAW"]
    assert read_names(json.dumps([rows])) == ["SALES.RAW"]  # one list per statement


def test_reads_information_schema_json():
    assert read_names(json.dumps([{"CATALOG_NAME": "S", "SCHEMA_NAME": "M"}])) == ["S.M"]


def test_report_lists_what_needs_a_rule(rules):
    text = report(["SALES.MART", "FINANCE.LEDGER"], rules)
    assert "2 schemas" in text
    assert "FINANCE.LEDGER" in text.split("need a rule:")[1]
