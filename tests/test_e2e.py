"""End-to-end tests: the real process, spoken to over stdin and stdout.

These run the server the way a client would, with no SDK client in between, and
they stay offline: they exercise the handshake, the published schema, the
translations, and every rejection path that must never touch a venue.
"""

from __future__ import annotations

import json
import os

import pytest

from .mcp_stdio import StdioServer

pytestmark = pytest.mark.e2e

TOOLS = {"get_spread", "scan_spreads", "estimate_trade", "list_venues"}


@pytest.fixture()
def server():
    with StdioServer() as running:
        running.initialize()
        yield running


def test_handshake_announces_a_name_and_version():
    with StdioServer() as running:
        response = running.initialize()
    info = response["result"]["serverInfo"]
    assert info["name"] == "multi-exchange-spread"
    assert info["version"]


def test_the_four_tools_are_published(server):
    listing = server.list_tools()
    assert {tool["name"] for tool in listing} == TOOLS
    for tool in listing:
        assert tool.get("title"), f"{tool['name']} has no title"
        assert tool.get("description"), f"{tool['name']} has no description"
        assert tool.get("inputSchema", {}).get("type") == "object"
        annotations = tool.get("annotations") or {}
        assert annotations.get("readOnlyHint") is True
        assert annotations.get("openWorldHint") is True


def test_scan_spreads_publishes_eight_parameters(server):
    listing = {tool["name"]: tool for tool in server.list_tools()}
    properties = listing["scan_spreads"]["inputSchema"]["properties"]
    assert set(properties) == {
        "venues",
        "symbols",
        "fee_bps",
        "min_net_bps",
        "min_turnover_24h",
        "limit",
        "shortlist",
        "sort",
    }


def test_every_parameter_carries_a_description(server):
    for tool in server.list_tools():
        for name, definition in tool["inputSchema"]["properties"].items():
            assert definition.get("description"), f"{tool['name']}.{name} is undocumented"


def test_get_spread_rejects_an_empty_symbol(server):
    payload = server.payload("get_spread", {"symbol": "  "})
    assert payload["error"] == "empty_symbol"
    assert payload["message"]


def test_get_spread_rejects_junk(server):
    payload = server.payload("get_spread", {"symbol": "$"})
    assert payload["error"] == "invalid_symbol"


def test_get_spread_rejects_an_unknown_venue(server):
    payload = server.payload("get_spread", {"symbol": "BTC/USDT", "venues": "kraken"})
    assert payload["error"] == "unknown_venue"
    assert "kraken" in payload["message"] + json.dumps(payload)


def test_scan_spreads_rejects_a_bad_sort(server):
    payload = server.payload("scan_spreads", {"sort": "profit"})
    assert payload["error"] == "invalid_sort"


def test_scan_spreads_rejects_a_bad_limit(server):
    payload = server.payload("scan_spreads", {"limit": 500})
    assert payload["error"] == "invalid_limit"


def test_scan_spreads_rejects_junk_symbols(server):
    payload = server.payload("scan_spreads", {"symbols": " , , "})
    assert payload["error"] == "empty_symbol"


def test_estimate_trade_rejects_a_tiny_notional(server):
    payload = server.payload("estimate_trade", {"symbol": "BTC/USDT", "notional_usd": 1})
    assert payload["error"] == "invalid_limit"


def test_estimate_trade_lists_every_venue_without_the_network(server):
    payload = server.payload("list_venues", {"probe": False})
    assert payload["count"] >= 5
    names = {row["name"] for row in payload["venues"]}
    assert {"bybit", "binance", "okx"} <= names
    for row in payload["venues"]:
        assert row["label"]
        assert row["docs"].startswith("https://")
        assert isinstance(row["whole_market_scan"], bool)


@pytest.mark.parametrize("code", ["en", "es", "ru"])
def test_the_locale_reaches_the_process(code):
    with StdioServer(env={"MCP_LOCALE": code}) as localised:
        localised.initialize()
        listing = localised.list_tools()
    titles = " ".join(tool["title"] for tool in listing)
    expected = {"en": "spread", "es": "diferencial", "ru": "спред"}[code]
    assert expected in titles.lower()


def test_an_unknown_locale_falls_back_to_english():
    with StdioServer(env={"MCP_LOCALE": "de"}) as localised:
        localised.initialize()
        payload = localised.payload("get_spread", {"symbol": "  "})
    assert payload["error"] == "empty_symbol"
    assert "BTC/USDT" in payload["message"]


def test_errors_are_answers_not_crashes(server):
    """A rejected call must come back as a payload, and the server must live."""
    for arguments in ({"symbol": ""}, {"symbol": "%%"}, {"symbol": "BTC/USDT", "fee_bps": "x"}):
        payload = server.payload("get_spread", arguments)
        assert "error" in payload
    assert len(server.list_tools()) == 4
