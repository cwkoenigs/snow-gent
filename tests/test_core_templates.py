"""The template engine: one pass, loud on anything it cannot render faithfully."""

import pytest

from snow_core.templates import RenderError, Values, render_text, sql_literal, unrendered_tokens
from snow_core.testing import unescape_sql_literal


def test_fills_tokens_with_and_without_spaces():
    assert render_text("<% a.b %>-<%a.b%>", {"a.b": "X"}) == "X-X"


def test_one_pass_a_value_cannot_pull_in_another():
    # A loop of str.replace would expand the token inside the first value.
    out = render_text("<% a %>", {"a": "<% secret %>", "secret": "LEAKED"})
    assert out == "<% secret %>"


def test_unknown_token_is_an_error():
    with pytest.raises(RenderError, match="typo"):
        render_text("<% typo %>", {"real": 1})


@pytest.mark.parametrize("value", [["A", "B"], {"k": "v"}])
def test_lists_and_mappings_refuse_to_render(value):
    with pytest.raises(RenderError, match="list or mapping"):
        render_text("IN (<% roles %>)", {"roles": value})


def test_extra_values_win_and_are_local():
    assert render_text("<% w %>", {"w": 30}, extra={"w": 6}) == "6"


@pytest.mark.parametrize("text", [
    "plain", "it's", "a \\ backslash", "both ' and \\'", "ends with \\", "''", "{DB} and {ROLE}",
])
def test_sql_literal_round_trips(text):
    assert unescape_sql_literal(sql_literal(text)) == text


def test_values_tracks_reads_but_not_membership():
    v = Values({"a": 1, "b": 2, "c": 3})
    _ = v["a"]
    v.get("b")
    assert "c" in v
    assert v.used == {"a", "b"}


def test_unrendered_tokens_finds_half_tokens_too():
    assert unrendered_tokens("ok") == []
    assert unrendered_tokens("<% x %>") == ["x"]
    assert unrendered_tokens("<% broken") == ["<%"]
