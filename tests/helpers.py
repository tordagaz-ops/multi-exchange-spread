"""Fixtures for the offline suite: recorded payloads and in-memory venues.

Two different jobs live here.

``replay()`` builds an ``httpx`` transport that answers from a recording of the
seven real exchanges (``tests/fixtures/venues.json``, captured by ``_record.py``).
That keeps the adapter tests honest: the JSON shapes are the ones the venues
actually send, not ones we imagined.

``FakeVenue`` skips HTTP entirely and hands the server canned quotes and books.
The tools are then tested against a scenario chosen by hand, where the right
answer is known before the call.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterable, Sequence

import httpx

from mcp_spread_scanner.core import TTLCache
from mcp_spread_scanner.spread import Ladder, TopOfBook
from mcp_spread_scanner.venues import MarketData, build_venues

FIXTURE = Path(__file__).with_name("fixtures") / "venues.json"


# --------------------------------------------------------------------------- #
# Recorded exchanges
# --------------------------------------------------------------------------- #


def recorded() -> dict[str, dict[str, Any]]:
    """The saved exchanges, keyed by ``path?query``.

    Returns an empty mapping when the fixture is missing so that a fresh clone
    without the recording skips rather than fails.
    """
    if not FIXTURE.exists():
        return {}
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def replay(
    status: dict[str, int] | None = None,
    missing: Iterable[str] | None = None,
) -> httpx.MockTransport:
    """A transport that answers from the recording instead of the network.

    ``status`` overrides the HTTP status per key, ``missing`` makes keys 404 so
    a test can simulate one venue going down.
    """
    table = recorded()
    forced = dict(status or {})
    gone = set(missing or ())

    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.url.path}?{request.url.query.decode()}"
        if key in gone or key not in table:
            return httpx.Response(
                404, json={"message": "not recorded", "key": key}, request=request
            )
        entry = table[key]
        code = forced.get(key, int(entry.get("status") or 200))
        return httpx.Response(code, json=entry.get("body"), request=request)

    return httpx.MockTransport(handler)


def replay_market(names: Sequence[str] | None = None) -> MarketData:
    """A ``MarketData`` whose venues all answer from the recording."""
    return MarketData(build_venues(transport=replay(), names=names))


# --------------------------------------------------------------------------- #
# In-memory venues
# --------------------------------------------------------------------------- #


class FakeVenue:
    """A venue with no network: canned top-of-book rows and order books."""

    market_scan = True
    fee_bps = 10.0

    def __init__(
        self,
        name: str,
        quotes: dict[str, tuple[float, float, float, float, float]],
        books: dict[str, tuple[Sequence[tuple[float, float]], Sequence[tuple[float, float]]]] | None = None,
        *,
        market_scan: bool = True,
        fail: str | None = None,
    ) -> None:
        self.name = name
        self.label = name.title()
        self.docs_url = f"https://example.invalid/{name}"
        self.market_scan = market_scan
        self.quotes = dict(quotes)
        self.books = dict(books or {})
        self.cache = TTLCache(max_entries=8)
        self.fail = fail
        self.ticker_calls: list[Sequence[str] | None] = []
        self.ladder_calls: list[str] = []

    def _quote(self, symbol: str) -> TopOfBook:
        bid, ask, bid_size, ask_size, turnover = self.quotes[symbol]
        return TopOfBook(
            venue=self.name,
            symbol=symbol,
            venue_symbol=symbol.replace("/", ""),
            bid=bid,
            ask=ask,
            bid_size=bid_size,
            ask_size=ask_size,
            turnover_24h=turnover,
        )

    async def tickers(
        self, symbols: Sequence[str] | None = None
    ) -> dict[str, TopOfBook]:
        from mcp_spread_scanner.core import UpstreamError

        self.ticker_calls.append(symbols)
        if self.fail:
            raise UpstreamError(self.fail, f"{self.name} is down", status=503)
        wanted = list(symbols) if symbols is not None else list(self.quotes)
        return {symbol: self._quote(symbol) for symbol in wanted if symbol in self.quotes}

    async def ladder(self, symbol: str, levels: int = 50) -> Ladder:
        from mcp_spread_scanner.core import UpstreamError

        self.ladder_calls.append(symbol)
        if self.fail:
            raise UpstreamError(self.fail, f"{self.name} is down", status=503)
        if symbol not in self.books:
            raise UpstreamError("no_book", f"{self.name} has no book for {symbol}")
        bids, asks = self.books[symbol]
        return Ladder(
            venue=self.name,
            symbol=symbol,
            bids=tuple(bids)[:levels],
            asks=tuple(asks)[:levels],
        )

    async def aclose(self) -> None:
        return None


def ticker_venue(
    name: str, bid: float, ask: float, size: float = 5.0, turnover: float = 5e7
) -> FakeVenue:
    """A one-pair venue quoting BTC/USDT, for the arithmetic tests."""
    return FakeVenue(name, {"BTC/USDT": (bid, ask, size, size, turnover)})


def make_market(venues: Iterable[FakeVenue]) -> MarketData:
    return MarketData({venue.name: venue for venue in venues})


# A hand-built market with a known answer.
#
# BTC/USDT: buy on bybit at 60000, sell on okx at 60200 -> 33.33 bps gross,
# 13.33 bps after two 10 bps fees. The widest honest spread of the set.
# ETH/USDT: 16.67 bps gross, negative after fees, so it must not be reported.
# SOL/USDT: 500 bps gross, far past the sanity line, so it is flagged suspect.
# DOGE/USDT: one venue only, so there is nothing to pair it with.
SCENARIO_QUOTES: dict[str, dict[str, tuple[float, float, float, float, float]]] = {
    "bybit": {
        "BTC/USDT": (59990.0, 60000.0, 2.0, 2.0, 9e7),
        "ETH/USDT": (3000.0, 3001.0, 20.0, 20.0, 4e7),
        "SOL/USDT": (99.0, 100.0, 500.0, 500.0, 2e7),
        "DOGE/USDT": (0.1, 0.1001, 100000.0, 100000.0, 1e7),
    },
    "binance": {
        "BTC/USDT": (60120.0, 60130.0, 3.0, 3.0, 1.2e8),
        "ETH/USDT": (3005.0, 3006.0, 30.0, 30.0, 5e7),
        "SOL/USDT": (99.5, 99.6, 400.0, 400.0, 2e7),
    },
    "okx": {
        "BTC/USDT": (60200.0, 60210.0, 1.5, 1.5, 6e7),
        "ETH/USDT": (3002.0, 3003.0, 10.0, 10.0, 3e7),
        "SOL/USDT": (104.9, 105.0, 300.0, 300.0, 1e7),
    },
    "kucoin": {
        "BTC/USDT": (60050.0, 60060.0, 1.0, 1.0, 4e7),
        "ETH/USDT": (3001.0, 3002.0, 12.0, 12.0, 2e7),
    },
}

SCENARIO_BOOKS: dict[str, tuple[Sequence[tuple[float, float]], Sequence[tuple[float, float]]]] = {
    "bybit": (
        ((59990.0, 3.0), (59980.0, 5.0)),
        ((60000.0, 1.0), (60010.0, 2.0)),
    ),
    "okx": (
        ((60200.0, 0.8), (60190.0, 2.0)),
        ((60210.0, 1.0), (60220.0, 2.0)),
    ),
    "binance": (
        ((60120.0, 2.0), (60110.0, 4.0)),
        ((60130.0, 2.0), (60140.0, 4.0)),
    ),
    "kucoin": (
        ((60050.0, 1.0), (60040.0, 2.0)),
        ((60060.0, 1.0), (60070.0, 2.0)),
    ),
}

BOOKS: dict[str, dict[str, tuple[Sequence[tuple[float, float]], Sequence[tuple[float, float]]]]] = {
    name: {symbol: pair for symbol in SCENARIO_QUOTES[name]} for name, pair in SCENARIO_BOOKS.items()
}


def scenario(fail: dict[str, str] | None = None) -> MarketData:
    """The hand-built four-venue market, optionally with venues down."""
    broken = dict(fail or {})
    venues = [
        FakeVenue(
            name,
            quotes,
            BOOKS.get(name, {}),
            fail=broken.get(name),
        )
        for name, quotes in SCENARIO_QUOTES.items()
    ]
    return make_market(venues)


@asynccontextmanager
async def live_market(names: Sequence[str] | None = None):
    """A ``MarketData`` on the real venues, closed on the way out."""
    market = MarketData(build_venues(names=names))
    try:
        yield market
    finally:
        await market.aclose()


def single_pair(name: str, bid: float, ask: float, size: float = 5.0) -> MarketData:
    """One venue with one pair: nothing to compare, every tool must say so."""
    return make_market([ticker_venue(name, bid, ask, size)])


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #


def json_round(value: Any) -> Any:
    """Serialise and re-parse, to prove a payload is JSON-clean."""
    return json.loads(json.dumps(value))


def payload_of(result: Any) -> dict[str, Any]:
    """Extract the dict a tool returned, whatever shape FastMCP chose."""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        if set(structured) == {"result"}:
            return structured["result"]
        return structured
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text:
            return json.loads(text)
    raise AssertionError(f"tool returned no readable payload: {result!r}")


@asynccontextmanager
async def session(locale: str = "en", market: MarketData | None = None):
    """Run the server in-process and yield a connected client session."""
    from mcp.shared.memory import create_connected_server_and_client_session

    from mcp_spread_scanner.i18n import Locale
    from mcp_spread_scanner.server import build_server

    server = build_server(locale=Locale(locale), data=market or scenario())
    async with create_connected_server_and_client_session(server) as client:
        yield client


async def call(client: Any, name: str, **arguments: Any) -> dict[str, Any]:
    result = await client.call_tool(name, arguments)
    return payload_of(result)


async def call_result(client: Any, name: str, **arguments: Any) -> Any:
    """Call a tool and return the raw result, error or not."""
    return await client.call_tool(name, arguments)


async def tool_specs(client: Any) -> dict[str, dict[str, Any]]:
    listing = await client.list_tools()
    return {
        tool.name: {
            "title": tool.title,
            "description": tool.description,
            "schema": tool.inputSchema,
            "annotations": tool.annotations,
        }
        for tool in listing.tools
    }
