"""Live tests: the real venues, over the real network.

Run with ``pytest -m live``. Everything here costs a network round trip, which
is why the other suites never do it; these exist to catch a venue changing its
payload or going dark, something no recording can tell us.
"""

from __future__ import annotations

import pytest

from mcp_spread_scanner.venues import LADDER_LEVELS, VENUE_NAMES, build_venues

from .helpers import call, live_market, session

pytestmark = pytest.mark.live

PAIR = "BTC/USDT"


@pytest.mark.parametrize("name", sorted(VENUE_NAMES))
async def test_a_venue_answers_live(name):
    """A fresh client per test: an httpx pool belongs to its event loop."""
    venues = build_venues(names=[name])
    venue = venues[name]
    try:
        quotes = await venue.tickers([PAIR])
    finally:
        await venue.aclose()
    assert PAIR in quotes, f"{name} did not quote {PAIR}"
    quote = quotes[PAIR]
    assert 100.0 < quote.bid <= quote.ask < 10_000_000.0
    assert quote.bid_size is None or quote.bid_size >= 0
    assert quote.ask_size is None or quote.ask_size >= 0


@pytest.mark.parametrize("name", sorted(VENUE_NAMES))
async def test_a_venue_serves_a_live_book(name):
    venues = build_venues(names=[name])
    venue = venues[name]
    try:
        book = await venue.ladder(PAIR, LADDER_LEVELS)
    finally:
        await venue.aclose()
    assert book.bids and book.asks
    assert book.best_bid <= book.best_ask
    assert book.best_bid > book.best_ask * 0.5, f"{name} book looks implausible"
    assert len(book.bids) > 3 and len(book.asks) > 3


async def test_the_live_market_is_internally_consistent():
    async with live_market() as market:
        quotes, failures = await market.snapshot(PAIR, None)
    assert len(quotes) >= 5, f"only {len(quotes)} venues answered: {failures}"
    prices = [quote.mid for quote in quotes.values()]
    assert max(prices) / min(prices) < 1.05, "venues disagree by more than 5%"
    assert not failures


async def test_live_get_spread_is_coherent():
    async with live_market() as market, session(market=market) as client:
        payload = await call(client, "get_spread", symbol=PAIR, fee_bps=10)
    assert payload["symbol"] == PAIR
    assert payload["quoted"] >= 5
    best = payload["best"]
    assert best["buy_price"] < best["sell_price"]
    assert best["gross_bps"] > 0
    assert best["net_bps"] == pytest.approx(best["gross_bps"] - 20.0, abs=0.01)


async def test_live_scan_returns_usable_rows():
    async with live_market() as market, session(market=market) as client:
        payload = await call(client, "scan_spreads", limit=10, min_turnover_24h=1_000_000)
    assert payload.get("error") is None, payload
    assert payload["scanned"] > 20
    assert payload["rows"], "the whole market has no cross-venue spread above zero"
    for row in payload["rows"]:
        assert row["gross_bps"] > 0
        assert len(row["venues"]) >= 2
        assert row["buy_venue"] != row["sell_venue"]
    row = payload["rows"][0]
    assert row["net_bps"] == pytest.approx(row["gross_bps"] - 20.0, abs=0.01)


async def test_live_scan_sorted_by_turnover():
    async with live_market() as market, session(market=market) as client:
        payload = await call(client, "scan_spreads", limit=5, sort="turnover")
    turnovers = [row["turnover_24h"] for row in payload["rows"]]
    assert turnovers == sorted(turnovers, reverse=True)


async def test_live_estimate_trade_walks_real_books():
    async with live_market() as market, session(market=market) as client:
        payload = await call(client, "estimate_trade", symbol=PAIR, notional_usd=5_000)
    assert payload.get("error") is None, payload
    assert payload["buy_venue"] != payload["sell_venue"]
    assert payload["buy"]["vwap"] >= payload["buy_book"]["best_ask"] - 1e-9
    assert payload["sell"]["vwap"] <= payload["sell_book"]["best_bid"] + 1e-9
    assert payload["fees_usd"] > 0
    assert payload["max_profitable_notional_usd"] >= 0


async def test_live_top_of_book_matches_the_books():
    """The tickers and the depth endpoint must describe the same market."""
    async with live_market() as market:
        snapshot, _ = await market.snapshot(PAIR, None)
        books, failures = await market.ladders(PAIR, list(snapshot), 5)
    assert not failures
    checked = 0
    for name, quote in snapshot.items():
        book = books.get(name)
        if book is None or not book.best_ask or not book.best_bid:
            continue
        assert abs(book.best_ask / quote.ask - 1) < 0.01, f"{name} ticker vs book diverge"
        assert abs(book.best_bid / quote.bid - 1) < 0.01, f"{name} ticker vs book diverge"
        checked += 1
    assert checked >= 4


async def test_live_list_venues_probe():
    async with live_market() as market, session(market=market) as client:
        payload = await call(client, "list_venues", probe=True)
    ok = [row for row in payload["venues"] if row["probe"]["ok"]]
    broken = [row["name"] for row in payload["venues"] if not row["probe"]["ok"]]
    assert len(ok) >= len(payload["venues"]) - 1, f"broken venues: {broken}"
    for row in ok:
        if row["whole_market_scan"]:
            assert (row["probe"]["pairs"] or 0) >= 1, f"{row['name']} listed no pairs"
        assert row["probe"]["reference"], f"{row['name']} probed without a quote"
        assert row["probe"]["latency_ms"] >= 0
