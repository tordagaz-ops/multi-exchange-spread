"""Seven spot venues, one interface.

Each venue speaks its own dialect: Bybit wraps everything in ``result``, Binance
returns a bare object instead of a one-element list, OKX nests arrays of mixed
types, Gate only answers one currency pair at a time, and KuCoin's ticker
``buy``/``sell`` are noticeably less reliable than its order book. Those quirks
live here and nowhere else.

Two capabilities per venue:

``tickers(symbols=None)``
    Best bid and ask for one symbol or the whole market, with sizes when the
    venue publishes them. This is what a scan runs on.

``ladder(symbol, levels)``
    The real order book. This is what the truth looks like, and it is why the app
    can tell the difference between an arbitrage and a thin touch.

A failure on one venue is data, not an exception: callers get a
``{venue: error_code}`` map next to whatever succeeded.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Iterable, Sequence

from .core import HttpClient, TTLCache, UpstreamError
from .spread import (
    Ladder,
    TopOfBook,
    normalize_symbol,
    quote_symbol,
    split_symbol,
)

__all__ = [
    "BinanceSpot",
    "BitgetSpot",
    "GateSpot",
    "KucoinSpot",
    "MarketData",
    "MexcSpot",
    "OkxSpot",
    "VENUES",
    "VENUE_NAMES",
    "BybitSpot",
    "build_venues",
]

VENUE_TIMEOUT = 3.5
QUOTE_TTL = 5.0
LADDER_TTL = 2.0
MEXC_TURNOVER_TTL = 60.0
GATE_CONCURRENCY = 6
GATE_SYMBOL_CAP = 12
MAX_SYMBOL_LOOKUPS = 6
GATHER_TIMEOUT = 6.0
LADDER_LEVELS = 50


def _number(value: Any) -> float | None:
    """Venues send numbers as strings, sometimes as "" or None."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):  # NaN / inf
        return None
    return number


def _now_ms() -> int:
    return int(time.time() * 1000)


def _rows(payload: Any, key: str | None = None) -> list[dict[str, Any]]:
    """Normalise "one object or a list of them" into a list."""
    if key is not None and isinstance(payload, dict):
        payload = payload.get(key)
    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    return []


def _levels(raw: Any) -> tuple[tuple[float, float], ...]:
    """Turn ``[["60000", "0.5"], ...]`` (or OKX's longer arrays) into pairs."""
    levels: list[tuple[float, float]] = []
    for entry in raw or []:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        price = _number(entry[0])
        size = _number(entry[1])
        if price and size and price > 0 and size > 0:
            levels.append((price, size))
    return tuple(levels)


class Venue:
    """Common shape: a named, cached HTTP client plus symbol mapping."""

    name = "venue"
    label = "Venue"
    base_url = ""
    docs_url = ""
    symbol_sep = ""
    market_scan = True
    fee_bps = 10.0

    def __init__(self, transport: Any = None) -> None:
        self.http = HttpClient(
            base_url=self.base_url,
            timeout=VENUE_TIMEOUT,
            attempts=2,
            transport=transport,
        )
        self.cache = TTLCache(max_entries=64)

    # -- symbols ---------------------------------------------------------- #
    def _symbol(self, canonical: str) -> str:
        base, quote = split_symbol(canonical)
        return f"{base}{self.symbol_sep}{quote}"

    def _canonical(self, venue_symbol: str) -> str | None:
        return normalize_symbol(venue_symbol)

    def _missing_symbol(self, symbol: str) -> UpstreamError:
        return UpstreamError(
            "unknown_symbol",
            f"{self.name} does not list {symbol}",
            status=404,
        )

    # -- capabilities ----------------------------------------------------- #
    async def tickers(
        self, symbols: Sequence[str] | None = None
    ) -> dict[str, TopOfBook]:
        raise NotImplementedError

    async def ladder(self, symbol: str, levels: int = LADDER_LEVELS) -> Ladder:
        raise NotImplementedError

    async def aclose(self) -> None:
        await self.http.aclose()


class _MarketVenue(Venue):
    """A venue whose ticker endpoint answers for the whole market at once."""

    async def tickers(
        self, symbols: Sequence[str] | None = None
    ) -> dict[str, TopOfBook]:
        if symbols is None:
            cached = await self.cache.get_or_set(
                "market", QUOTE_TTL, lambda: self._collect(None)
            )
            return dict(cached)

        wanted = {normalize_symbol(symbol) or symbol for symbol in symbols}
        cached = self.cache.peek("market")
        if isinstance(cached, dict):
            found = {s: q for s, q in cached.items() if s in wanted}
            if found:
                return found
        key = "t:" + "|".join(sorted(wanted))
        stored = self.cache.peek(key)
        if isinstance(stored, dict):
            return dict(stored)
        result = await self._collect(list(wanted))
        self.cache.store(key, dict(result), QUOTE_TTL)
        return result

    async def _collect(self, symbols: Sequence[str] | None) -> dict[str, TopOfBook]:
        rows = await self._ticker_rows()
        wanted = {normalize_symbol(s) or s for s in symbols or ()}
        out: dict[str, TopOfBook] = {}
        for row in rows:
            quote = self._parse(row)
            if quote is None:
                continue
            if wanted and quote.symbol not in wanted:
                continue
            out[quote.symbol] = quote
        if symbols and not out:
            # Only an empty answer is a hard failure. Venues list different
            # pairs, so a market-wide pass must never die because one of sixty
            # candidates is missing on one venue.
            raise self._missing_symbol(next(iter(wanted)))
        return out

    async def _ticker_rows(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _parse(self, row: dict[str, Any]) -> TopOfBook | None:
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Bybit
# --------------------------------------------------------------------------- #


class BybitSpot(_MarketVenue):
    name = "bybit"
    label = "Bybit"
    base_url = "https://api.bybit.com"
    docs_url = "https://bybit-exchange.github.io/docs/v5/market/tickers"

    async def _ticker_rows(self) -> list[dict[str, Any]]:
        payload = await self.http.get_json(
            "/v5/market/tickers", {"category": "spot"}
        )
        _check_bybit(payload)
        return _rows(payload.get("result", {}).get("list"))

    def _parse(self, row: dict[str, Any]) -> TopOfBook | None:
        canonical = self._canonical(row.get("symbol", ""))
        if canonical is None:
            return None
        return TopOfBook(
            venue=self.name,
            symbol=canonical,
            venue_symbol=row.get("symbol", ""),
            bid=_number(row.get("bid1Price")),
            ask=_number(row.get("ask1Price")),
            bid_size=_number(row.get("bid1Size")),
            ask_size=_number(row.get("ask1Size")),
            turnover_24h=_number(row.get("turnover24h")),
            fetched_at_ms=_now_ms(),
        )

    async def ladder(self, symbol: str, levels: int = LADDER_LEVELS) -> Ladder:
        payload = await self.http.get_json(
            "/v5/market/orderbook",
            {"category": "spot", "symbol": self._symbol(symbol), "limit": levels},
        )
        _check_bybit(payload)
        result = payload.get("result") or {}
        return Ladder(
            venue=self.name,
            symbol=symbol,
            bids=_levels(result.get("b")),
            asks=_levels(result.get("a")),
            fetched_at_ms=_now_ms(),
        )


def _check_bybit(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise UpstreamError("bad_payload", "bybit returned no object")
    code = payload.get("retCode")
    if code in (0, "0", None):
        return
    message = payload.get("retMsg") or "bybit rejected the request"
    unknown = "symbol" in str(message).lower() and "not" in str(message).lower()
    raise UpstreamError(
        "unknown_symbol" if unknown else "upstream_rejected",
        f"retCode {code}: {message}",
    )


# --------------------------------------------------------------------------- #
# Binance
# --------------------------------------------------------------------------- #


class BinanceSpot(_MarketVenue):
    name = "binance"
    label = "Binance"
    base_url = "https://api.binance.com"
    docs_url = "https://developers.binance.com/docs/binance-spot-api-docs"

    async def _ticker_rows(self) -> list[dict[str, Any]]:
        payload = await self.http.get_json("/api/v3/ticker/24hr")
        # One symbol is returned as a bare object, the market as a list.
        return _rows(payload)

    def _parse(self, row: dict[str, Any]) -> TopOfBook | None:
        canonical = self._canonical(row.get("symbol", ""))
        if canonical is None or row.get("symbol", "").endswith(("UP", "DOWN", "BULL", "BEAR")):
            return None
        return TopOfBook(
            venue=self.name,
            symbol=canonical,
            venue_symbol=row.get("symbol", ""),
            bid=_number(row.get("bidPrice")),
            ask=_number(row.get("askPrice")),
            bid_size=_number(row.get("bidQty")),
            ask_size=_number(row.get("askQty")),
            turnover_24h=_number(row.get("quoteVolume")),
            fetched_at_ms=_now_ms(),
        )

    async def ladder(self, symbol: str, levels: int = LADDER_LEVELS) -> Ladder:
        payload = await self.http.get_json(
            "/api/v3/depth", {"symbol": self._symbol(symbol), "limit": levels}
        )
        if not isinstance(payload, dict):
            raise UpstreamError("bad_payload", "binance returned no object")
        if payload.get("code"):
            raise UpstreamError(
                "unknown_symbol" if payload.get("code") == -1121 else "upstream_rejected",
                f"code {payload.get('code')}: {payload.get('msg', '')}",
            )
        return Ladder(
            venue=self.name,
            symbol=symbol,
            bids=_levels(payload.get("bids")),
            asks=_levels(payload.get("asks")),
            fetched_at_ms=_now_ms(),
        )


# --------------------------------------------------------------------------- #
# OKX
# --------------------------------------------------------------------------- #


class OkxSpot(_MarketVenue):
    name = "okx"
    label = "OKX"
    base_url = "https://www.okx.com"
    docs_url = "https://www.okx.com/docs-v5/en/#order-book-trading-market-data"

    async def _ticker_rows(self) -> list[dict[str, Any]]:
        payload = await self.http.get_json(
            "/api/v5/market/tickers", {"instType": "SPOT"}
        )
        _check_okx(payload)
        return _rows(payload.get("data"))

    def _parse(self, row: dict[str, Any]) -> TopOfBook | None:
        inst_id = row.get("instId", "")
        canonical = self._canonical(inst_id)
        # Only USDT pairs: an OKX "BTC-USDC" or "BTC-USD" book is not comparable.
        if canonical is None or not canonical.endswith("/USDT"):
            return None
        return TopOfBook(
            venue=self.name,
            symbol=canonical,
            venue_symbol=inst_id,
            bid=_number(row.get("bidPx")),
            ask=_number(row.get("askPx")),
            bid_size=_number(row.get("bidSz")),
            ask_size=_number(row.get("askSz")),
            turnover_24h=_number(row.get("volCcy24h")),
            fetched_at_ms=_now_ms(),
        )

    async def ladder(self, symbol: str, levels: int = LADDER_LEVELS) -> Ladder:
        payload = await self.http.get_json(
            "/api/v5/market/books",
            {"instId": f"{split_symbol(symbol)[0]}-{split_symbol(symbol)[1]}", "sz": levels},
        )
        _check_okx(payload)
        data = payload.get("data") or []
        book = data[0] if data else {}
        return Ladder(
            venue=self.name,
            symbol=symbol,
            bids=_levels(book.get("bids")),
            asks=_levels(book.get("asks")),
            fetched_at_ms=_now_ms(),
        )


def _check_okx(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise UpstreamError("bad_payload", "okx returned no object")
    code = payload.get("code")
    if code in ("0", 0):
        return
    message = payload.get("msg") or "okx rejected the request"
    raise UpstreamError(
        "unknown_symbol" if "instId" in str(message) else "upstream_rejected",
        f"code {code}: {message}",
    )


# --------------------------------------------------------------------------- #
# Bitget
# --------------------------------------------------------------------------- #


class BitgetSpot(_MarketVenue):
    name = "bitget"
    label = "Bitget"
    base_url = "https://api.bitget.com"
    docs_url = "https://www.bitget.com/api-doc/spot/market/Get-Tickers"

    async def _ticker_rows(self) -> list[dict[str, Any]]:
        payload = await self.http.get_json("/api/v2/spot/market/tickers")
        _check_bitget(payload)
        return _rows(payload.get("data"))

    def _parse(self, row: dict[str, Any]) -> TopOfBook | None:
        canonical = self._canonical(row.get("symbol", ""))
        if canonical is None:
            return None
        return TopOfBook(
            venue=self.name,
            symbol=canonical,
            venue_symbol=row.get("symbol", ""),
            bid=_number(row.get("bidPr")),
            ask=_number(row.get("askPr")),
            bid_size=_number(row.get("bidSz")),
            ask_size=_number(row.get("askSz")),
            turnover_24h=_number(row.get("quoteVolume") or row.get("usdtVolume")),
            fetched_at_ms=_now_ms(),
        )

    async def ladder(self, symbol: str, levels: int = LADDER_LEVELS) -> Ladder:
        payload = await self.http.get_json(
            "/api/v2/spot/market/orderbook",
            {"symbol": self._symbol(symbol), "limit": levels, "type": "step0"},
        )
        _check_bitget(payload)
        book = payload.get("data") or {}
        return Ladder(
            venue=self.name,
            symbol=symbol,
            bids=_levels(book.get("bids")),
            asks=_levels(book.get("asks")),
            fetched_at_ms=_now_ms(),
        )


def _check_bitget(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise UpstreamError("bad_payload", "bitget returned no object")
    code = payload.get("code")
    if code in ("00000", "0", 0, None):
        return
    message = payload.get("msg") or "bitget rejected the request"
    raise UpstreamError(
        "unknown_symbol" if "symbol" in str(message).lower() else "upstream_rejected",
        f"code {code}: {message}",
    )


# --------------------------------------------------------------------------- #
# Gate.io - one currency pair at a time
# --------------------------------------------------------------------------- #


class GateSpot(Venue):
    name = "gate"
    label = "Gate.io"
    base_url = "https://api.gateio.ws"
    docs_url = "https://www.gate.io/docs/developers/apiv4/"
    symbol_sep = "_"
    # /spot/tickers with no currency_pair never answers (measured: 17 s+), so
    # Gate is never part of a market-wide pass.
    market_scan = False

    async def tickers(
        self, symbols: Sequence[str] | None = None
    ) -> dict[str, TopOfBook]:
        if not symbols:
            raise UpstreamError(
                "no_symbols",
                "gate can only be asked for named symbols",
                status=400,
            )
        wanted = [normalize_symbol(symbol) or symbol for symbol in symbols]
        wanted = wanted[:GATE_SYMBOL_CAP]
        key = "t:" + "|".join(sorted(wanted))
        stored = self.cache.peek(key)
        if isinstance(stored, dict):
            return dict(stored)

        gate = asyncio.Semaphore(GATE_CONCURRENCY)
        out: dict[str, TopOfBook] = {}
        errors: list[UpstreamError] = []

        async def one(canonical: str) -> None:
            async with gate:
                try:
                    rows = await self._ticker_rows(canonical)
                except UpstreamError as exc:
                    errors.append(exc)
                    return
                for row in rows:
                    quote = self._parse(row, canonical)
                    if quote is not None:
                        out[canonical] = quote

        await asyncio.gather(*(one(symbol) for symbol in wanted))
        if not out:
            if errors:
                raise errors[0]
            raise self._missing_symbol(wanted[0])
        self.cache.store(key, dict(out), QUOTE_TTL)
        return out

    async def _ticker_rows(self, canonical: str) -> list[dict[str, Any]]:
        payload = await self.http.get_json(
            "/api/v4/spot/tickers", {"currency_pair": self._symbol(canonical)}
        )
        # Gate answers an error as a dict, not as a list.
        if isinstance(payload, dict):
            label = payload.get("label") or payload.get("message") or "gate error"
            raise UpstreamError(
                "unknown_symbol" if "currency_pair" in str(label) else "upstream_rejected",
                str(label),
            )
        return _rows(payload)

    def _parse(self, row: dict[str, Any], canonical: str) -> TopOfBook | None:
        bid = _number(row.get("highest_bid"))
        ask = _number(row.get("lowest_ask"))
        if bid is None and ask is None:
            return None
        return TopOfBook(
            venue=self.name,
            symbol=canonical,
            venue_symbol=self._symbol(canonical),
            bid=bid,
            ask=ask,
            # The spot ticker publishes no size; the order book does.
            bid_size=None,
            ask_size=None,
            turnover_24h=_number(row.get("quote_volume")),
            fetched_at_ms=_now_ms(),
        )

    async def ladder(self, symbol: str, levels: int = LADDER_LEVELS) -> Ladder:
        payload = await self.http.get_json(
            "/api/v4/spot/order_book",
            {"currency_pair": self._symbol(symbol), "limit": levels},
        )
        if isinstance(payload, dict) and payload.get("label"):
            raise UpstreamError("upstream_rejected", str(payload.get("label")))
        book = payload if isinstance(payload, dict) else {}
        return Ladder(
            venue=self.name,
            symbol=symbol,
            bids=_levels(book.get("bids")),
            asks=_levels(book.get("asks")),
            fetched_at_ms=_now_ms(),
        )


# --------------------------------------------------------------------------- #
# KuCoin
# --------------------------------------------------------------------------- #


class KucoinSpot(_MarketVenue):
    name = "kucoin"
    label = "KuCoin"
    base_url = "https://api.kucoin.com"
    docs_url = "https://www.kucoin.com/docs/rest/spot-trading/market-data"
    symbol_sep = "-"

    async def _ticker_rows(self) -> list[dict[str, Any]]:
        payload = await self.http.get_json("/api/v1/market/allTickers")
        if not isinstance(payload, dict) or payload.get("code") not in ("200000", 200000):
            raise UpstreamError(
                "upstream_rejected",
                f"code {payload.get('code') if isinstance(payload, dict) else '?'}",
            )
        data = payload.get("data") or {}
        return _rows(data.get("ticker"))

    def _parse(self, row: dict[str, Any]) -> TopOfBook | None:
        canonical = self._canonical(row.get("symbol", ""))
        if canonical is None or not canonical.endswith("/USDT"):
            return None
        return TopOfBook(
            venue=self.name,
            symbol=canonical,
            venue_symbol=row.get("symbol", ""),
            bid=_number(row.get("buy")) or _number(row.get("bestBid")),
            ask=_number(row.get("sell")) or _number(row.get("bestAsk")),
            bid_size=_number(row.get("bestBidSize")),
            ask_size=_number(row.get("bestAskSize")),
            turnover_24h=_number(row.get("volValue")),
            fetched_at_ms=_now_ms(),
        )

    async def ladder(self, symbol: str, levels: int = LADDER_LEVELS) -> Ladder:
        # level2_100 is public and needs no token; level3 does.
        payload = await self.http.get_json(
            "/api/v1/market/orderbook/level2_100", {"symbol": self._symbol(symbol)}
        )
        if not isinstance(payload, dict) or payload.get("code") not in ("200000", 200000):
            raise UpstreamError(
                "upstream_rejected",
                f"code {payload.get('code') if isinstance(payload, dict) else '?'}",
            )
        book = payload.get("data") or {}
        return Ladder(
            venue=self.name,
            symbol=symbol,
            bids=_levels(book.get("bids")),
            asks=_levels(book.get("asks")),
            fetched_at_ms=_now_ms(),
        )


# --------------------------------------------------------------------------- #
# MEXC
# --------------------------------------------------------------------------- #


class MexcSpot(_MarketVenue):
    name = "mexc"
    label = "MEXC"
    base_url = "https://api.mexc.com"
    docs_url = "https://mexcdevelop.github.io/apidocs/spot_v3_en/"

    async def _ticker_rows(self) -> list[dict[str, Any]]:
        payload = await self.http.get_json("/api/v3/ticker/bookTicker")
        if isinstance(payload, dict) and payload.get("code"):
            raise UpstreamError("upstream_rejected", str(payload.get("msg")))
        return _rows(payload)

    async def _turnover(self) -> dict[str, float]:
        """MEXC's bookTicker has no volume, so the 24h ticker supplies it."""

        async def fetch() -> dict[str, float]:
            payload = await self.http.get_json("/api/v3/ticker/24hr")
            values: dict[str, float] = {}
            for row in _rows(payload):
                canonical = self._canonical(row.get("symbol", ""))
                volume = _number(row.get("quoteVolume"))
                if canonical and volume:
                    values[canonical] = volume
            return values

        return await self.cache.get_or_set("turnover", MEXC_TURNOVER_TTL, fetch)

    async def tickers(
        self, symbols: Sequence[str] | None = None
    ) -> dict[str, TopOfBook]:
        quotes = await super().tickers(symbols)
        visible = set(quotes)
        turnover = await self._turnover()
        return {
            symbol: (
                quote
                if quote.turnover_24h is not None or symbol not in turnover
                else TopOfBook(
                    venue=quote.venue,
                    symbol=quote.symbol,
                    venue_symbol=quote.venue_symbol,
                    bid=quote.bid,
                    ask=quote.ask,
                    bid_size=quote.bid_size,
                    ask_size=quote.ask_size,
                    turnover_24h=turnover[symbol],
                    fetched_at_ms=quote.fetched_at_ms,
                )
            )
            for symbol, quote in quotes.items()
            if symbol in visible
        }

    def _parse(self, row: dict[str, Any]) -> TopOfBook | None:
        canonical = self._canonical(row.get("symbol", ""))
        if canonical is None:
            return None
        return TopOfBook(
            venue=self.name,
            symbol=canonical,
            venue_symbol=row.get("symbol", ""),
            bid=_number(row.get("bidPrice")),
            ask=_number(row.get("askPrice")),
            bid_size=_number(row.get("bidQty")),
            ask_size=_number(row.get("askQty")),
            turnover_24h=None,
            fetched_at_ms=_now_ms(),
        )

    async def ladder(self, symbol: str, levels: int = LADDER_LEVELS) -> Ladder:
        payload = await self.http.get_json(
            "/api/v3/depth", {"symbol": self._symbol(symbol), "limit": levels}
        )
        if not isinstance(payload, dict) or "bids" not in payload:
            raise UpstreamError("upstream_rejected", "mexc returned no book")
        return Ladder(
            venue=self.name,
            symbol=symbol,
            bids=_levels(payload.get("bids")),
            asks=_levels(payload.get("asks")),
            fetched_at_ms=_now_ms(),
        )


# --------------------------------------------------------------------------- #
# The fleet
# --------------------------------------------------------------------------- #

VENUES: tuple[type[Venue], ...] = (
    BybitSpot,
    BinanceSpot,
    OkxSpot,
    BitgetSpot,
    KucoinSpot,
    MexcSpot,
    GateSpot,
)
VENUE_NAMES: tuple[str, ...] = tuple(venue.name for venue in VENUES)


def build_venues(
    transport: Any = None, names: Iterable[str] | None = None
) -> dict[str, Venue]:
    wanted = {name.lower() for name in names} if names else None
    built: dict[str, Venue] = {}
    for venue_class in VENUES:
        if wanted is not None and venue_class.name not in wanted:
            continue
        built[venue_class.name] = venue_class(transport=transport)
    return built


class MarketData:
    """Fan-out with a per-venue deadline, so one slow venue cannot stall a call."""

    def __init__(self, venues: dict[str, Venue] | None = None) -> None:
        self.venues = venues if venues is not None else build_venues()

    async def aclose(self) -> None:
        for venue in self.venues.values():
            await venue.aclose()

    def _select(self, names: Sequence[str] | None) -> dict[str, Venue]:
        if not names:
            return dict(self.venues)
        wanted = {name.strip().lower() for name in names if name}
        unknown = sorted(wanted - set(self.venues))
        if unknown:
            raise UpstreamError(
                "unknown_venue",
                f"not carried: {', '.join(unknown)}",
                status=400,
            )
        return {name: venue for name, venue in self.venues.items() if name in wanted}

    # -- one symbol ------------------------------------------------------- #
    async def snapshot(
        self, symbol: str, names: Sequence[str] | None = None
    ) -> tuple[dict[str, TopOfBook], dict[str, str]]:
        selected = self._select(names)
        gathered, failures = await self._gather(selected, [symbol], require_all=True)
        quotes = {venue: rows[symbol] for venue, rows in gathered.items() if symbol in rows}
        return quotes, failures

    # -- the market ------------------------------------------------------- #
    async def market(
        self,
        names: Sequence[str] | None = None,
        symbols: Sequence[str] | None = None,
        shortlist: int = 60,
    ) -> tuple[dict[str, list[TopOfBook]], dict[str, str]]:
        selected = self._select(names)
        wanted = [normalize_symbol(s) or s for s in symbols or ()]

        if wanted and len(wanted) <= MAX_SYMBOL_LOOKUPS:
            gathered, failures = await self._gather(selected, wanted, require_all=True)
            return self._group(gathered), failures

        scan_only = {n: v for n, v in selected.items() if v.market_scan}
        first, failures = await self._gather(scan_only, None, require_all=False)
        ranked = self._rank(first, shortlist)
        if wanted:
            ranked = [symbol for symbol in ranked if symbol in set(wanted)]
        if not ranked:
            return {}, failures or {"all": "no_data"}

        second, extra = await self._gather(selected, ranked, require_all=False)
        failures.update(extra)
        return self._group(second), failures

    # -- books ------------------------------------------------------------ #
    async def ladders(
        self, symbol: str, names: Sequence[str] | None = None, levels: int = LADDER_LEVELS
    ) -> tuple[dict[str, Ladder], dict[str, str]]:
        selected = self._select(names)
        results: dict[str, Ladder] = {}
        failures: dict[str, str] = {}

        async def one(name: str, venue: Venue) -> None:
            try:
                ladder = await asyncio.wait_for(
                    venue.ladder(symbol, levels), timeout=GATHER_TIMEOUT
                )
            except asyncio.TimeoutError:
                failures[name] = "timeout"
            except UpstreamError as exc:
                failures[name] = exc.code
            else:
                if ladder.bids or ladder.asks:
                    results[name] = ladder
                else:
                    failures[name] = "no_data"

        await asyncio.gather(*(one(name, venue) for name, venue in selected.items()))
        return results, failures

    # -- internals -------------------------------------------------------- #
    @staticmethod
    def _group(
        gathered: dict[str, dict[str, TopOfBook]]
    ) -> dict[str, list[TopOfBook]]:
        grouped: dict[str, list[TopOfBook]] = {}
        for rows in gathered.values():
            for symbol, quote in rows.items():
                grouped.setdefault(symbol, []).append(quote)
        for quotes in grouped.values():
            quotes.sort(key=lambda quote: quote.venue)
        return grouped

    @staticmethod
    def _rank(
        gathered: dict[str, dict[str, TopOfBook]], shortlist: int
    ) -> list[str]:
        """Pick the symbols worth a second look.

        Two rules, both learned the hard way. A symbol quoted by one venue can
        never produce a spread, so it is not a candidate - without this, Bitget's
        tokenised stocks (RSPY, RNVDA, RQQQ) filled the whole shortlist on
        turnover and every other venue answered "I do not list that". And only
        USDT pairs are ranked, because a BTC/USDC quote is not comparable with a
        BTC/USDT one and their dollar depths must not be added up.
        """
        venue_count: dict[str, int] = {}
        picked_turnover: dict[str, float] = {}
        for rows in gathered.values():
            for symbol, quote in rows.items():
                venue_count[symbol] = venue_count.get(symbol, 0) + 1
                turnover = quote.turnover_24h or 0.0
                if turnover > picked_turnover.get(symbol, 0.0):
                    picked_turnover[symbol] = turnover
        candidates = [
            (symbol, turnover)
            for symbol, turnover in picked_turnover.items()
            if venue_count.get(symbol, 0) >= 2 and symbol.endswith("/USDT")
        ]
        candidates.sort(key=lambda item: item[1], reverse=True)
        return [symbol for symbol, _ in candidates[: max(shortlist, 2)]]

    async def _gather(
        self,
        venues: dict[str, Venue],
        symbols: Sequence[str] | None,
        require_all: bool = True,
    ) -> tuple[dict[str, dict[str, TopOfBook]], dict[str, str]]:
        results: dict[str, dict[str, TopOfBook]] = {}
        failures: dict[str, str] = {}
        expected = {normalize_symbol(s) or s for s in symbols or ()}
        # Only a narrow request can be judged complete: venues list different
        # pairs, so a market-wide pass is never "partial".
        strict = require_all and bool(expected) and len(expected) <= MAX_SYMBOL_LOOKUPS

        async def one(name: str, venue: Venue) -> None:
            asked = list(expected) if expected else None
            try:
                rows = await asyncio.wait_for(
                    venue.tickers(asked), timeout=GATHER_TIMEOUT
                )
            except asyncio.TimeoutError:
                failures[name] = "timeout"
                return
            except UpstreamError as exc:
                # In a market-wide pass "this venue lists none of the sixty
                # candidates" is an answer, not a broken venue: phase one already
                # proved it works. Only a narrow request can call that a miss.
                failures[name] = (
                    "no_data"
                    if exc.code == "unknown_symbol" and not require_all
                    else exc.code
                )
                return
            except Exception as exc:  # noqa: BLE001 - one bad venue is not a crash
                failures[name] = f"internal:{type(exc).__name__}"
                return
            if not rows:
                failures[name] = "no_data"
                return
            results[name] = rows
            if strict and len(rows) < len(expected):
                failures[name] = "partial"

        await asyncio.gather(*(one(name, venue) for name, venue in venues.items()))
        return results, failures
