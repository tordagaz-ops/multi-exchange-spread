"""Offline unit tests: the arithmetic, the adapters, the words, the inputs.

Nothing here touches the network. Venue payloads come from a recording of the
real exchanges (``tests/fixtures/venues.json``); everything above the adapters
runs against a hand-built market whose right answer is known in advance.
"""

from __future__ import annotations

import math

import pytest

from mcp_spread_scanner import i18n
from mcp_spread_scanner.core import TTLCache, UpstreamError, err, ms_to_iso, round_or_none
from mcp_spread_scanner.i18n import Locale, detect_locale
from mcp_spread_scanner.server import (
    _count_arg,
    _flag_arg,
    _number_arg,
    _sort_arg,
    _symbol_arg,
    _symbols_arg,
    _venue_name_arg,
    _venues_arg,
)
from mcp_spread_scanner.spread import (
    Ladder,
    Opportunity,
    TopOfBook,
    TradeEstimate,
    best_pair,
    estimate_trade,
    max_profitable_notional,
    normalize_symbol,
    quote_symbol,
    split_symbol,
    walk_ladder,
)
from mcp_spread_scanner.venues import (
    LADDER_LEVELS,
    VENUE_NAMES,
    MarketData,
    build_venues,
)

from .helpers import (
    BOOKS,
    SCENARIO_BOOKS,
    SCENARIO_QUOTES,
    FakeVenue,
    call,
    json_round,
    make_market,
    recorded,
    replay,
    replay_market,
    scenario,
    session,
    single_pair,
    ticker_venue,
    tool_specs,
)

# --------------------------------------------------------------------------- #
# Symbols
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "raw",
    ["btc/usdt", "BTCUSDT", "btc-usdt", " btc_usdt ", "Btc/Usdt", "BTC-USDT"],
)
def test_symbol_spellings_converge(raw):
    assert normalize_symbol(raw) == "BTC/USDT"


@pytest.mark.parametrize("raw", ["", "   ", "BTC", "$", "///", None])
def test_symbol_junk_is_rejected(raw):
    assert normalize_symbol(raw) is None


def test_symbol_split_and_quote():
    assert split_symbol("BTC/USDT") == ("BTC", "USDT")
    assert quote_symbol("BTC", "USDT") == "BTC/USDT"
    assert split_symbol("1000PEPE/USDT") == ("1000PEPE", "USDT")


# --------------------------------------------------------------------------- #
# Top of book
# --------------------------------------------------------------------------- #


def make_quote(venue="bybit", bid=59990.0, ask=60000.0, size=2.0, turnover=9e7):
    return TopOfBook(
        venue=venue,
        symbol="BTC/USDT",
        venue_symbol="BTCUSDT",
        bid=bid,
        ask=ask,
        bid_size=size,
        ask_size=size,
        turnover_24h=turnover,
    )


def test_mid_is_the_middle_of_the_touch():
    quote = make_quote(bid=100.0, ask=102.0)
    assert quote.mid == pytest.approx(101.0)


def test_spread_bps_is_relative_to_the_mid():
    quote = make_quote(bid=100.0, ask=102.0)
    assert quote.spread_bps == pytest.approx(2 / 101 * 10000)


def test_capacity_is_the_thinner_side():
    quote = make_quote(bid=100.0, ask=200.0, size=3.0)
    assert quote.capacity_usd == pytest.approx(300.0)


def test_quote_payload_is_json_clean():
    payload = make_quote().as_dict()
    assert json_round(payload) == payload
    assert payload["venue"] == "bybit"
    assert payload["venue_symbol"] == "BTCUSDT"


# --------------------------------------------------------------------------- #
# One opportunity
# --------------------------------------------------------------------------- #


def two_quotes(buy_ask=60000.0, sell_bid=60200.0, fee=10.0):
    buy = make_quote("bybit", bid=buy_ask - 10, ask=buy_ask)
    sell = make_quote("okx", bid=sell_bid, ask=sell_bid + 10)
    return best_pair([buy, sell], fee)


def test_best_pair_buys_where_it_is_cheapest():
    opportunity = two_quotes()
    assert isinstance(opportunity, Opportunity)
    assert opportunity.buy_venue == "bybit"
    assert opportunity.buy_price == 60000.0
    assert opportunity.sell_venue == "okx"
    assert opportunity.sell_price == 60200.0


def test_net_is_gross_minus_both_fees():
    opportunity = two_quotes()
    assert opportunity.gross_bps == pytest.approx(33.3333, abs=1e-3)
    assert opportunity.fee_bps_round_trip == pytest.approx(20.0)
    assert opportunity.net_bps == pytest.approx(13.3333, abs=1e-3)


def test_profit_scales_with_the_notional():
    opportunity = two_quotes()
    assert opportunity.profit_usd(10_000) == pytest.approx(13.33, abs=0.02)


def test_a_fat_spread_is_flagged_suspect():
    opportunity = two_quotes(sell_bid=62000.0)
    assert opportunity.gross_bps > 200
    assert opportunity.suspect is True


def test_an_ordinary_spread_is_not_suspect():
    assert two_quotes().suspect is False


def test_negative_after_fees_is_still_an_opportunity():
    opportunity = two_quotes(sell_bid=60030.0, fee=10.0)
    assert opportunity.net_bps < 0
    assert opportunity.profit_usd(10_000) < 0


def test_one_venue_cannot_be_paired():
    assert best_pair([make_quote("bybit")], 10.0) is None
    assert best_pair([], 10.0) is None


def test_best_pair_ignores_broken_quotes():
    broken = make_quote("okx", bid=0.0, ask=0.0)
    assert best_pair([make_quote("bybit"), broken], 10.0) is None


def test_opportunity_payload_is_json_clean():
    payload = two_quotes().as_dict()
    assert json_round(payload) == payload
    assert payload["buy_venue"] == "bybit"
    assert payload["net_bps"] == pytest.approx(13.3333, abs=1e-3)


# --------------------------------------------------------------------------- #
# Books and fills
# --------------------------------------------------------------------------- #


def ladder(venue="bybit", bids=None, asks=None, symbol="BTC/USDT"):
    return Ladder(
        venue=venue,
        symbol=symbol,
        bids=tuple(bids if bids is not None else [(59990.0, 3.0), (59980.0, 5.0)]),
        asks=tuple(asks if asks is not None else [(60000.0, 1.0), (60010.0, 2.0)]),
    )


def test_ladder_touch():
    book = ladder()
    assert book.best_bid == 59990.0
    assert book.best_ask == 60000.0
    assert book.mid == pytest.approx(59995.0)


def test_ladder_payload_counts_the_levels():
    payload = ladder().as_dict()
    assert payload["levels"] == {"bids": 2, "asks": 2}
    assert payload["best_bid"] == 59990.0
    assert json_round(payload) == payload


def test_walk_fills_inside_one_level():
    fill = walk_ladder([(60000.0, 1.0)], 6_000.0)
    assert fill.complete is True
    assert fill.vwap == pytest.approx(60000.0)
    assert fill.quantity == pytest.approx(0.1)


def test_walk_crosses_levels_and_pays_more():
    fill = walk_ladder([(60000.0, 1.0), (60010.0, 2.0)], 120_010.0)
    assert fill.complete is True
    assert fill.quantity == pytest.approx(2.0)
    assert fill.vwap == pytest.approx(60005.0)


def test_walk_reports_a_short_book():
    fill = walk_ladder([(60000.0, 1.0)], 120_000.0)
    assert fill.complete is False
    assert fill.spent_usd == pytest.approx(60000.0)


def test_walk_of_an_empty_book_is_empty_not_an_error():
    fill = walk_ladder([], 1000.0)
    assert fill.quantity == 0.0
    assert fill.complete is False


# --------------------------------------------------------------------------- #
# Round trip
# --------------------------------------------------------------------------- #


def books_for_round_trip():
    buy = ladder("bybit")
    sell = ladder(
        "okx",
        bids=[(60200.0, 0.8), (60190.0, 2.0)],
        asks=[(60210.0, 1.0), (60220.0, 2.0)],
    )
    return buy, sell


def test_estimate_pays_the_book_not_the_touch():
    buy, sell = books_for_round_trip()
    estimate = estimate_trade(buy, sell, 10_000.0, 10.0)
    assert isinstance(estimate, TradeEstimate)
    assert estimate.buy_vwap >= 60000.0
    assert estimate.sell_vwap <= 60200.0
    assert estimate.buy.complete and estimate.sell.complete


def test_estimate_charges_a_fee_on_each_leg():
    buy, sell = books_for_round_trip()
    estimate = estimate_trade(buy, sell, 10_000.0, 10.0)
    assert estimate.fees_usd == pytest.approx(20.0, abs=0.05)
    assert estimate.net_pnl_usd == pytest.approx(
        estimate.gross_pnl_usd - estimate.fees_usd, abs=1e-6
    )


def test_estimate_is_profitable_on_a_wide_pair():
    buy, sell = books_for_round_trip()
    estimate = estimate_trade(buy, sell, 10_000.0, 10.0)
    assert estimate.profitable is True
    assert estimate.net_bps > 0


def test_estimate_loses_when_the_fee_eats_the_spread():
    buy, sell = books_for_round_trip()
    estimate = estimate_trade(buy, sell, 10_000.0, 40.0)
    assert estimate.profitable is False
    assert estimate.net_pnl_usd < 0


def test_estimate_marks_a_short_side():
    buy = ladder("bybit", asks=[(60000.0, 0.01)])
    sell, _ = books_for_round_trip()[1], None
    estimate = estimate_trade(buy, sell, 10_000.0, 10.0)
    assert estimate.buy.complete is False


def test_estimate_payload_is_json_clean():
    buy, sell = books_for_round_trip()
    payload = estimate_trade(buy, sell, 10_000.0, 10.0).as_dict()
    assert json_round(payload) == payload
    assert payload["buy_venue"] == "bybit"
    assert payload["sell_venue"] == "okx"


def test_max_notional_never_exceeds_the_liquidity_there_is():
    buy, sell = books_for_round_trip()
    ceiling = max_profitable_notional(buy, sell, 10.0)
    sell_side = sum(price * size for price, size in sell.bids)
    assert 0 < ceiling <= sell_side + 1.0


def test_max_notional_is_zero_when_the_fee_wins():
    buy, sell = books_for_round_trip()
    assert max_profitable_notional(buy, sell, 40.0) == 0.0


def test_max_notional_of_an_empty_book_is_zero():
    assert max_profitable_notional(ladder("bybit", asks=[]), ladder("okx"), 1.0) == 0.0


# --------------------------------------------------------------------------- #
# The market facade, from the recording
# --------------------------------------------------------------------------- #


def test_the_recording_is_present():
    assert recorded(), "tests/fixtures/venues.json is missing; run _record.py"


@pytest.mark.parametrize("name", sorted(VENUE_NAMES))
async def test_every_venue_quotes_from_the_recording(name):
    venues = build_venues(transport=replay())
    quotes = await venues[name].tickers(["BTC/USDT", "ETH/USDT"])
    assert "BTC/USDT" in quotes, f"{name} lost BTC/USDT"
    quote = quotes["BTC/USDT"]
    assert quote.bid > 0 and quote.ask > 0
    assert quote.bid <= quote.ask, f"{name} quoted a crossed book"
    assert quote.symbol == "BTC/USDT"
    assert quote.venue == name


@pytest.mark.parametrize("name", sorted(VENUE_NAMES))
async def test_every_venue_serves_a_sane_book(name):
    venues = build_venues(transport=replay())
    book = await venues[name].ladder("BTC/USDT", LADDER_LEVELS)
    assert book.bids and book.asks, f"{name} returned an empty book"
    assert book.best_bid <= book.best_ask
    assert all(book.bids[i][0] >= book.bids[i + 1][0] for i in range(len(book.bids) - 1))
    assert all(book.asks[i][0] <= book.asks[i + 1][0] for i in range(len(book.asks) - 1))
    assert book.best_bid > book.best_ask * 0.5, f"{name} book looks wrong"


@pytest.mark.parametrize("name", sorted(VENUE_NAMES))
async def test_an_unlisted_pair_is_an_error_not_an_empty_answer(name):
    venues = build_venues(transport=replay())
    with pytest.raises(UpstreamError) as caught:
        await venues[name].tickers(["NOPE/USDT"])
    assert caught.value.code in {
        "unknown_symbol",
        "bad_payload",
        "no_data",
        "upstream_rejected",
    }


@pytest.mark.parametrize("name", sorted(VENUE_NAMES))
async def test_a_dead_endpoint_becomes_a_failure(name):
    venues = build_venues(transport=replay(missing=set(recorded())))
    with pytest.raises(UpstreamError):
        await venues[name].tickers(["BTC/USDT"])


async def test_snapshot_collects_one_quote_per_venue():
    market = replay_market()
    quotes, failures = await market.snapshot("BTC/USDT", None)
    assert len(quotes) >= 5
    assert not failures
    assert all(quote.symbol == "BTC/USDT" for quote in quotes.values())


async def test_snapshot_reports_a_missing_pair_once():
    market = replay_market(["bybit", "binance"])
    quotes, failures = await market.snapshot("NOPE/USDT", None)
    assert quotes == {}
    assert set(failures) == {"bybit", "binance"}


async def test_ladders_return_both_books():
    market = replay_market(["bybit", "okx"])
    books, failures = await market.ladders("BTC/USDT", None, LADDER_LEVELS)
    assert set(books) == {"bybit", "okx"}
    assert not failures
    assert all(len(book.bids) <= LADDER_LEVELS for book in books.values())


async def test_market_scan_groups_by_symbol():
    market = replay_market()
    grouped, failures = await market.market(None, None, 40)
    assert "BTC/USDT" in grouped
    assert len(grouped["BTC/USDT"]) >= 4
    assert all(quote.symbol == symbol for symbol, rows in grouped.items() for quote in rows)
    assert not failures


async def test_market_scan_accepts_a_wanted_list():
    market = replay_market()
    grouped, _ = await market.market(None, ["BTC/USDT"], 40)
    assert list(grouped) == ["BTC/USDT"]


async def test_market_scan_of_one_venue_finds_no_candidates():
    market = replay_market(["bybit"])
    grouped, failures = await market.market(["bybit"], None, 40)
    assert grouped == {}
    assert failures, "an empty scan must say why it is empty"
    assert best_pair([], 10.0) is None


async def test_venues_can_be_closed():
    market = replay_market(["bybit"])
    await market.aclose()


# --------------------------------------------------------------------------- #
# Translations
# --------------------------------------------------------------------------- #


def test_the_three_locales_have_the_same_keys():
    english = set(i18n.MESSAGES["en"])
    for code in i18n.SUPPORTED_LOCALES:
        assert set(i18n.MESSAGES[code]) == english, f"{code} drifted"
    assert set(i18n.SUPPORTED_LOCALES) == {"en", "es", "ru"}


@pytest.mark.parametrize("code", ["en", "es", "ru"])
def test_no_translation_is_empty(code):
    for key, text in i18n.MESSAGES[code].items():
        assert text.strip(), f"{code}.{key} is empty"


def test_known_locales_are_detected():
    assert detect_locale("ru") == "ru"
    assert detect_locale("es_ES.UTF-8") == "es"
    assert detect_locale("en_GB") == "en"


def test_unknown_locales_fall_back_to_english():
    assert detect_locale("de") == "en"
    assert detect_locale(None) == "en"
    assert detect_locale(()) == "en"


def test_a_single_string_is_one_candidate():
    assert detect_locale("ru") == "ru"
    assert detect_locale(["de", "ru"]) == "ru"


@pytest.mark.parametrize("code", ["en", "es", "ru"])
def test_placeholders_are_filled(code):
    text = Locale(code).t("msg.fee_hint", fee_bps="10", round_trip_bps="20")
    assert "10" in text and "20" in text and "{" not in text


def test_a_missing_key_returns_the_key():
    assert Locale("en").t("msg.does_not_exist") == "msg.does_not_exist"


def test_a_bad_placeholder_never_raises():
    assert Locale("en").t("msg.fee_hint", wrong="1")


@pytest.mark.parametrize("code", ["en", "es", "ru"])
def test_instructions_exist_in_every_locale(code):
    assert len(Locale(code).t("server.instructions")) > 60


# --------------------------------------------------------------------------- #
# Core helpers
# --------------------------------------------------------------------------- #


def test_err_builds_a_payload():
    payload = err("no_data", "nothing", symbol="BTC/USDT")
    assert payload["error"] == "no_data"
    assert payload["message"] == "nothing"
    assert payload["symbol"] == "BTC/USDT"


def test_round_or_none_keeps_none():
    assert round_or_none(None) is None
    assert round_or_none(1.23456, 2) == 1.23


def test_ms_to_iso_renders_a_timestamp():
    assert ms_to_iso(None) is None
    assert ms_to_iso(0) == "1970-01-01T00:00:00Z"
    assert ms_to_iso(1_700_000_000_000).startswith("2023-11-1")


async def test_ttl_cache_remembers_and_forgets():
    cache = TTLCache(max_entries=4)
    calls = []

    async def factory():
        calls.append(1)
        return len(calls)

    assert await cache.get_or_set("k", 60.0, factory) == 1
    assert await cache.get_or_set("k", 60.0, factory) == 1
    assert len(calls) == 1

    stale = TTLCache(max_entries=4)
    assert await stale.get_or_set("k", 0.0, factory) == 2
    assert await stale.get_or_set("k", 0.0, factory) == 3


async def test_ttl_cache_evicts():
    cache = TTLCache(max_entries=2)
    calls: list[int] = []

    def factory(value: int):
        async def inner() -> int:
            calls.append(value)
            return value

        return inner

    await cache.get_or_set("a", 60.0, factory(1))
    await cache.get_or_set("b", 60.0, factory(2))
    await cache.get_or_set("c", 60.0, factory(3))
    assert await cache.get_or_set("c", 60.0, factory(30)) == 3
    assert await cache.get_or_set("a", 60.0, factory(10)) == 10
    assert calls == [1, 2, 3, 10]


# --------------------------------------------------------------------------- #
# Input validation
# --------------------------------------------------------------------------- #


def test_symbol_arg_normalises():
    assert _symbol_arg("btc-usdt") == "BTC/USDT"


@pytest.mark.parametrize("raw", ["", "   ", "BTC"])
def test_symbol_arg_rejects(raw):
    with pytest.raises(Exception):
        _symbol_arg(raw)


def test_symbols_arg_takes_a_string_or_a_list():
    assert _symbols_arg("btc/usdt, eth/usdt") == ["BTC/USDT", "ETH/USDT"]
    assert _symbols_arg(["btc/usdt", "ETHUSDT"]) == ["BTC/USDT", "ETH/USDT"]
    assert _symbols_arg(None) is None


def test_symbols_arg_drops_duplicates_and_keeps_order():
    assert _symbols_arg("btc/usdt, BTCUSDT , eth/usdt") == ["BTC/USDT", "ETH/USDT"]


def test_symbols_arg_caps_the_list():
    many = ", ".join(f"COIN{i}/USDT" for i in range(20))
    assert len(_symbols_arg(many)) == 6


def test_symbols_arg_of_junk_is_an_error():
    with pytest.raises(Exception):
        _symbols_arg(" , , ")
    assert _symbols_arg("") is None


def test_venues_arg_keeps_the_caller_order():
    assert _venues_arg("okx, bybit") == ["okx", "bybit"]
    assert _venues_arg(["binance", "bybit"]) == ["binance", "bybit"]
    assert _venues_arg(None) is None


def test_venues_arg_rejects_an_unknown_name():
    with pytest.raises(Exception):
        _venues_arg("bybit, kraken")


def test_venue_name_arg_is_optional():
    assert _venue_name_arg(None) is None
    assert _venue_name_arg(" OKX ") == "okx"


def test_venue_name_arg_rejects_an_unknown_name():
    with pytest.raises(Exception):
        _venue_name_arg("kraken")


@pytest.mark.parametrize("raw,expected", [("7", 7.0), (7, 7.0), ("7.5", 7.5)])
def test_number_arg_parses(raw, expected):
    assert _number_arg(raw, "fee_bps", 0.0, 100.0) == expected


def test_number_arg_rejects_a_blank_value():
    with pytest.raises(Exception):
        _number_arg(None, "fee_bps", 0.0, 100.0)


@pytest.mark.parametrize("raw", ["abc", "", "NaN", "inf"])
def test_number_arg_rejects_junk(raw):
    with pytest.raises(Exception):
        _number_arg(raw, "fee_bps", 0.0, 100.0)


def test_number_arg_rejects_out_of_range():
    with pytest.raises(Exception):
        _number_arg(1010, "fee_bps", 0.0, 1000.0)


@pytest.mark.parametrize("raw,expected", [("5", 5), (5, 5), (5.0, 5)])
def test_count_arg_parses(raw, expected):
    assert _count_arg(raw, "limit", 1, 50) == expected


def test_count_arg_rejects_a_fraction():
    with pytest.raises(Exception):
        _count_arg("2.5", "limit", 1, 50)


def test_count_arg_rejects_out_of_range():
    with pytest.raises(Exception):
        _count_arg(51, "limit", 1, 50)


@pytest.mark.parametrize("raw,expected", [("net_bps", "net_bps"), ("TURNOVER", "turnover"), (None, "net_bps")])
def test_sort_arg(raw, expected):
    assert _sort_arg(raw) == expected


def test_sort_arg_rejects_junk():
    with pytest.raises(Exception):
        _sort_arg("profit")


@pytest.mark.parametrize("raw,expected", [(True, True), ("true", True), ("false", False), (0, False), ("no", False)])
def test_flag_arg(raw, expected):
    assert _flag_arg(raw) is expected


def test_flag_arg_rejects_junk():
    with pytest.raises(Exception):
        _flag_arg("maybe")


# --------------------------------------------------------------------------- #
# Tools, in-process
# --------------------------------------------------------------------------- #


async def test_the_four_tools_are_declared():
    async with session() as client:
        specs = await tool_specs(client)
    assert set(specs) == {"get_spread", "scan_spreads", "estimate_trade", "list_venues"}
    for name, spec in specs.items():
        assert spec["title"], f"{name} has no title"
        assert spec["description"], f"{name} has no description"
        assert spec["annotations"].readOnlyHint is True
        assert spec["annotations"].openWorldHint is True


async def test_every_parameter_is_documented():
    async with session() as client:
        specs = await tool_specs(client)
    for name, spec in specs.items():
        for parameter, definition in spec["schema"]["properties"].items():
            assert definition.get("description"), f"{name}.{parameter} has no description"


async def test_get_spread_reports_the_best_pair():
    async with session() as client:
        payload = await call(client, "get_spread", symbol="btc-usdt")
    assert payload["symbol"] == "BTC/USDT"
    assert payload["quoted"] == 4
    assert payload["best"]["buy_venue"] == "bybit"
    assert payload["best"]["sell_venue"] == "okx"
    assert payload["best"]["net_bps"] == pytest.approx(13.3333, abs=1e-3)
    assert payload["fee_bps_round_trip"] == 20.0
    assert payload["warnings"] == []
    assert "unavailable" not in payload


async def test_get_spread_honours_the_venue_list():
    async with session() as client:
        payload = await call(client, "get_spread", symbol="BTC/USDT", venues="bybit,okx")
    assert payload["quoted"] == 2
    assert {row["venue"] for row in payload["venues"]} == {"bybit", "okx"}


async def test_get_spread_needs_two_venues():
    async with session(market=single_pair("bybit", 59990.0, 60000.0)) as client:
        payload = await call(client, "get_spread", symbol="BTC/USDT")
    assert payload["error"] == "too_few_venues"
    assert payload["count"] == 1


async def test_get_spread_unknown_pair():
    async with session() as client:
        payload = await call(client, "get_spread", symbol="NOPE/USDT")
    assert payload["error"] == "unknown_symbol"


async def test_get_spread_rejects_an_empty_symbol():
    async with session() as client:
        payload = await call(client, "get_spread", symbol="  ")
    assert payload["error"] == "empty_symbol"


async def test_get_spread_rejects_a_bad_fee():
    async with session() as client:
        payload = await call(client, "get_spread", symbol="BTC/USDT", fee_bps="free")
    assert payload["error"] == "invalid_number"


async def test_get_spread_survives_one_dead_venue():
    async with session(market=scenario(fail={"okx": "timeout"})) as client:
        payload = await call(client, "get_spread", symbol="BTC/USDT")
    assert payload.get("error") != "no_data"
    assert "okx" in payload["unavailable"]
    assert payload["partial_note"]
    assert payload["best"]["sell_venue"] == "binance"


async def test_scan_spreads_ranks_by_net():
    async with session() as client:
        payload = await call(client, "scan_spreads")
    assert payload["scanned"] == 3
    assert payload["matched"] == 3
    assert [row["symbol"] for row in payload["rows"]] == ["SOL/USDT", "BTC/USDT"]
    assert payload["sort"] == "net_bps"
    assert payload["note"]


async def test_scan_spreads_flags_the_suspect_row():
    async with session() as client:
        payload = await call(client, "scan_spreads")
    sol = next(row for row in payload["rows"] if row["symbol"] == "SOL/USDT")
    assert sol["suspect"] is True
    assert payload["warnings"]


async def test_scan_spreads_drops_the_negative_pair():
    async with session() as client:
        payload = await call(client, "scan_spreads")
    symbols = {row["symbol"] for row in payload["rows"]}
    assert "ETH/USDT" not in symbols


async def test_scan_spreads_floor_empties_the_answer():
    async with session() as client:
        payload = await call(client, "scan_spreads", min_net_bps=600)
    assert payload["count"] == 0
    assert payload["rows"] == []
    assert payload["message"]


async def test_scan_spreads_limit_and_sort():
    async with session() as client:
        payload = await call(client, "scan_spreads", limit=1, sort="gross_bps")
    assert payload["count"] == 1
    assert payload["rows"][0]["symbol"] == "SOL/USDT"


async def test_scan_spreads_accepts_a_symbol_list():
    async with session() as client:
        payload = await call(client, "scan_spreads", symbols="btc/usdt")
    assert payload["symbols_requested"] == ["BTC/USDT"]
    assert [row["symbol"] for row in payload["rows"]] == ["BTC/USDT"]


async def test_scan_spreads_rejects_junk_symbols():
    async with session() as client:
        payload = await call(client, "scan_spreads", symbols=" , , ")
    assert payload["error"] == "empty_symbol"


async def test_scan_spreads_rejects_a_bad_sort():
    async with session() as client:
        payload = await call(client, "scan_spreads", sort="profit")
    assert payload["error"] == "invalid_sort"


async def test_scan_spreads_reports_a_dead_venue():
    async with session(market=scenario(fail={"kucoin": "network_error"})) as client:
        payload = await call(client, "scan_spreads")
    assert "kucoin" in payload["unavailable"]
    assert payload["rows"]


async def test_scan_spreads_with_every_venue_down():
    market = make_market([FakeVenue("bybit", {}, fail="timeout")])
    async with session(market=market) as client:
        payload = await call(client, "scan_spreads")
    assert payload["error"] == "no_data"


async def test_estimate_trade_walks_the_books():
    async with session() as client:
        payload = await call(client, "estimate_trade", symbol="BTC/USDT", notional_usd=10_000)
    assert payload["buy_venue"] == "bybit"
    assert payload["sell_venue"] == "okx"
    assert payload["notional_usd"] == 10_000
    assert payload["profitable"] is True
    assert payload["net_pnl_usd"] > 0
    assert payload["chosen_by"] == "best_net"
    assert payload["books_compared"] >= 4
    assert payload["warnings"] == []
    assert payload["buy_book"]["levels"] == {"bids": 2, "asks": 2}


async def test_estimate_trade_reports_the_ceiling():
    async with session() as client:
        payload = await call(client, "estimate_trade", symbol="BTC/USDT", notional_usd=10_000)
    assert 100_000 < payload["max_profitable_notional_usd"] <= 168_541


async def test_estimate_trade_honours_requested_venues():
    async with session() as client:
        payload = await call(
            client, "estimate_trade", symbol="BTC/USDT", buy_venue="bybit", sell_venue="okx"
        )
    assert payload["chosen_by"] == "requested"
    assert payload["buy_venue"] == "bybit"
    assert payload["sell_venue"] == "okx"


async def test_estimate_trade_warns_when_the_fee_wins():
    async with session() as client:
        payload = await call(
            client, "estimate_trade", symbol="BTC/USDT", notional_usd=10_000, fee_bps=40
        )
    assert payload["profitable"] is False
    assert payload["max_profitable_notional_usd"] == 0.0
    assert payload["warnings"]


async def test_estimate_trade_warns_when_the_book_runs_out():
    async with session() as client:
        payload = await call(
            client, "estimate_trade", symbol="BTC/USDT", notional_usd=1_000_000
        )
    assert payload["warnings"]


async def test_estimate_trade_needs_two_books():
    one = make_market(
        [FakeVenue("bybit", {"BTC/USDT": (59990.0, 60000.0, 2.0, 2.0, 9e7)}, BOOKS["bybit"])]
    )
    async with session(market=one) as client:
        payload = await call(client, "estimate_trade", symbol="BTC/USDT")
    assert payload["error"] == "too_few_venues"
    assert payload["count"] == 1


async def test_estimate_trade_without_a_book():
    async with session() as client:
        payload = await call(client, "estimate_trade", symbol="DOGE/USDT")
    assert payload["error"] in {"no_book", "too_few_venues"}


async def test_estimate_trade_rejects_a_tiny_notional():
    async with session() as client:
        payload = await call(client, "estimate_trade", symbol="BTC/USDT", notional_usd=1)
    assert payload["error"] == "invalid_limit"


async def test_list_venues_without_probing():
    async with session() as client:
        payload = await call(client, "list_venues", probe=False)
    assert payload["count"] == 4
    assert payload["probe_symbol"] is None
    for row in payload["venues"]:
        assert row["name"] and row["label"] and row["docs"]
        assert "probe" not in row


async def test_list_venues_probes_each_one():
    async with session() as client:
        payload = await call(client, "list_venues")
    assert payload["probe_symbol"] == "BTC/USDT"
    assert all(row["probe"]["ok"] is True for row in payload["venues"])


async def test_list_venues_records_a_probe_failure():
    async with session(market=scenario(fail={"binance": "timeout"})) as client:
        payload = await call(client, "list_venues")
    binance = next(row for row in payload["venues"] if row["name"] == "binance")
    assert binance["probe"]["ok"] is False
    assert binance["probe"]["error"] == "timeout"


@pytest.mark.parametrize("code,marker", [("es", "comision"), ("ru", "комисс")])
async def test_locale_changes_the_words(code, marker):
    async with session(locale=code) as client:
        payload = await call(client, "get_spread", symbol="BTC/USDT")
    assert marker in payload["fee_note"].lower()


async def test_every_tool_payload_is_json_clean():
    async with session() as client:
        for name, arguments in (
            ("get_spread", {"symbol": "BTC/USDT"}),
            ("scan_spreads", {}),
            ("estimate_trade", {"symbol": "BTC/USDT"}),
            ("list_venues", {"probe": False}),
        ):
            payload = await call(client, name, **arguments)
            assert json_round(payload) == payload, f"{name} returned something unjournalable"
