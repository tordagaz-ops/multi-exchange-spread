"""MCP server: cross-exchange spot spreads.

Rules for this module
---------------------
* It must **not** use ``from __future__ import annotations``. FastMCP reads the
  tool signatures through ``typing.get_type_hints`` when it registers them, and
  the annotations below reference objects that only exist while
  :func:`build_server` is running (``described`` closes over the locale).
  Postponed annotations would turn them into strings that cannot be resolved.
* Every tool answers with a dict. A failure is ``{"error": <code>, "message":
  <localized text>}``; no exception ever reaches the client.
* Partial results beat no results: a venue that timed out is listed under
  ``unavailable`` while the other six still answer.
* Numbers the caller typed are validated here and not by pydantic, so the
  payload explains what was wrong instead of the transport raising. That is why
  several parameters are annotated ``float | str`` or ``list[str] | str``.
"""

import asyncio
import os
import re
import time
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from .core import UpstreamError, err, ms_to_iso, round_or_none
from .i18n import Locale
from .spread import (
    Opportunity,
    ScanRow,
    TopOfBook,
    best_pair,
    estimate_trade as estimate_trade_math,
    max_profitable_notional,
    normalize_symbol,
)
from .venues import (
    GATHER_TIMEOUT,
    LADDER_LEVELS,
    VENUE_NAMES,
    MarketData,
    build_venues,
)

__all__ = ["build_server", "main"]

SERVER_NAME = "multi-exchange-spread"

DEFAULT_FEE_BPS = 10.0
MAX_FEE_BPS = 1_000.0

DEFAULT_LIMIT = 10
MIN_LIMIT = 1
MAX_LIMIT = 50

DEFAULT_SHORTLIST = 60
MIN_SHORTLIST = 2
MAX_SHORTLIST = 200

DEFAULT_MIN_NET_BPS = 0.0
MIN_NET_BPS = -10_000.0
MAX_NET_BPS = 10_000.0

DEFAULT_MIN_TURNOVER = 1_000_000.0
MAX_TURNOVER = 1e12

DEFAULT_NOTIONAL_USD = 10_000.0
MIN_NOTIONAL_USD = 10.0
MAX_NOTIONAL_USD = 5_000_000.0

MAX_SYMBOLS = 6
SORTS = ("net_bps", "gross_bps", "turnover")
PROBE_SYMBOL = "BTC/USDT"

#: Error codes a *venue* can produce. Kept explicit so a test can prove that the
#: catalogue holds no error key nothing can ever raise.
FAILURE_CODES = frozenset(
    {
        "bad_payload",
        "network_error",
        "no_data",
        "timeout",
        "upstream_rejected",
        "upstream_unavailable",
    }
)

#: Error codes the *caller* can trigger.
INPUT_CODES = frozenset(
    {
        "empty_symbol",
        "invalid_limit",
        "invalid_number",
        "invalid_sort",
        "invalid_symbol",
        "no_book",
        "no_pair",
        "too_few_venues",
        "unknown_symbol",
        "unknown_venue",
    }
)

_SPLIT = re.compile(r"[,;\s|]+")


# --------------------------------------------------------------------------- #
# Caller mistakes
# --------------------------------------------------------------------------- #


class _BadInput(Exception):
    """A caller mistake that becomes an ``{"error": ...}`` payload."""

    def __init__(
        self,
        code: str,
        params: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.params = params or {}
        self.context = context or {}

    def payload(self, loc: Locale) -> dict[str, Any]:
        return err(
            self.code,
            loc.t(f"err.{self.code}", **self.params),
            **self.context,
        )


def _symbol_arg(raw: Any) -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise _BadInput("empty_symbol")
    symbol = normalize_symbol(raw)
    if not symbol:
        raise _BadInput("invalid_symbol", {"value": str(raw)})
    return symbol


def _symbols_arg(raw: Any) -> list[str] | None:
    """A comma/space separated string or a list; duplicates collapse.

    ``None`` and a blank string mean "no filter". Anything else has to name at
    least one pair: silently scanning the whole market because every item was
    junk would hide the caller's mistake.
    """
    if raw is None:
        return None
    if isinstance(raw, (str, bytes)):
        text = raw.decode() if isinstance(raw, bytes) else raw
        if not text.strip():
            return None
        items = [part for part in _SPLIT.split(text) if part]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        items = [str(part) for part in raw if part not in (None, "")]
    else:
        raise _BadInput("invalid_symbol", {"value": str(raw)})
    symbols: list[str] = []
    for item in items:
        symbol = normalize_symbol(item)
        if not symbol:
            raise _BadInput("invalid_symbol", {"value": str(item)})
        if symbol not in symbols:
            symbols.append(symbol)
    if not symbols:
        raise _BadInput("empty_symbol")
    return symbols[:MAX_SYMBOLS]


def _venues_arg(raw: Any) -> list[str] | None:
    """``None`` means every venue; unknown names are refused, not ignored."""
    if raw is None:
        return None
    if isinstance(raw, (str, bytes)):
        text = raw.decode() if isinstance(raw, bytes) else raw
        items = [part for part in _SPLIT.split(text) if part]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        items = [str(part) for part in raw if part not in (None, "")]
    else:
        raise _BadInput("unknown_venue", {"value": str(raw)})
    names: list[str] = []
    for item in items:
        name = str(item).strip().lower()
        if not name:
            continue
        if name not in VENUE_NAMES:
            raise _BadInput("unknown_venue", {"value": str(item)})
        if name not in names:
            names.append(name)
    return names or None


def _venue_name_arg(raw: Any) -> str | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    name = str(raw).strip().lower()
    if name not in VENUE_NAMES:
        raise _BadInput("unknown_venue", {"value": str(raw)})
    return name


def _number_arg(raw: Any, name: str, low: float, high: float) -> float:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise _BadInput("invalid_number", {"name": name, "value": str(raw)})
    if isinstance(raw, bool):
        raise _BadInput("invalid_number", {"name": name, "value": str(raw)})
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise _BadInput("invalid_number", {"name": name, "value": str(raw)}) from None
    if value != value or value in (float("inf"), float("-inf")):
        raise _BadInput("invalid_number", {"name": name, "value": str(raw)})
    if value < low or value > high:
        raise _BadInput(
            "invalid_limit", {"name": name, "minimum": low, "maximum": high}
        )
    return value


def _count_arg(raw: Any, name: str, low: int, high: int) -> int:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise _BadInput("invalid_number", {"name": name, "value": str(raw)})
    if isinstance(raw, bool):
        raise _BadInput("invalid_number", {"name": name, "value": str(raw)})
    try:
        number = float(raw)
    except (TypeError, ValueError):
        raise _BadInput("invalid_number", {"name": name, "value": str(raw)}) from None
    if number != number or number != int(number):
        raise _BadInput("invalid_number", {"name": name, "value": str(raw)})
    value = int(number)
    if value < low or value > high:
        raise _BadInput(
            "invalid_limit", {"name": name, "minimum": low, "maximum": high}
        )
    return value


def _sort_arg(raw: Any) -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return SORTS[0]
    value = str(raw).strip().lower().replace("-", "_")
    if value not in SORTS:
        raise _BadInput("invalid_sort")
    return value


def _flag_arg(raw: Any, default: bool = True) -> bool:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if isinstance(raw, bool):
        return raw
    value = str(raw).strip().lower()
    if value in ("1", "true", "yes", "y", "on"):
        return True
    if value in ("0", "false", "no", "n", "off"):
        return False
    raise _BadInput("invalid_number", {"name": "probe", "value": str(raw)})


# --------------------------------------------------------------------------- #
# Payloads
# --------------------------------------------------------------------------- #


def _num(value: float) -> str:
    """A number a human can read inside a sentence, e.g. ``10`` not ``10.0``."""
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text or "0"


def _quote_payload(quote: TopOfBook) -> dict[str, Any]:
    payload = quote.as_dict()
    payload["symbol"] = quote.symbol
    payload["fetched_at"] = ms_to_iso(quote.fetched_at_ms)
    return payload


def _scan_row_payload(row: ScanRow) -> dict[str, Any]:
    payload: dict[str, Any] = {"symbol": row.symbol}
    payload.update(row.opportunity.as_dict())
    payload["venues"] = list(row.venues)
    payload["venue_count"] = len(row.venues)
    payload["turnover_24h"] = round_or_none(row.turnover_24h, 2)
    return payload


def _failure_map(loc: Locale, failures: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Venue name -> what went wrong, with the code kept for machine use."""
    report: dict[str, dict[str, Any]] = {}
    for name, code in sorted(failures.items()):
        key = code if code in FAILURE_CODES else "no_data"
        report[name] = {"error": code, "message": loc.t(f"err.{key}")}
    return report


def _partial_note(loc: Locale, failures: dict[str, str]) -> str:
    return loc.t(
        "msg.partial_venues",
        count=len(failures),
        venues=", ".join(sorted(failures)),
    )


def _warnings(loc: Locale, opportunity: Opportunity) -> list[str]:
    return [loc.t("msg.suspect")] if opportunity.suspect else []


# --------------------------------------------------------------------------- #
# Server factory
# --------------------------------------------------------------------------- #


def build_server(
    locale: Locale | None = None,
    data: MarketData | None = None,
) -> FastMCP:
    """Build the four tools around one locale and one market-data façade.

    ``data`` is injectable so tests can serve recorded venue payloads through
    ``httpx.MockTransport`` instead of touching the network.
    """
    loc = locale or Locale()
    market = data if data is not None else MarketData(build_venues())

    def described(key: str) -> Any:
        return Field(description=loc.t(key))

    server = FastMCP(SERVER_NAME, instructions=loc.t("server.instructions"))

    @server.tool(
        name="get_spread",
        title=loc.t("tool.get_spread.title"),
        description=loc.t("tool.get_spread.description"),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    )
    async def get_spread(
        symbol: Annotated[str, described("param.symbol")],
        venues: Annotated[list[str] | str | None, described("param.venues")] = None,
        fee_bps: Annotated[float | str, described("param.fee_bps")] = DEFAULT_FEE_BPS,
    ) -> dict[str, Any]:
        """Best bid/ask per venue plus the cheapest-buy and dearest-sell pair."""
        try:
            wanted = _symbol_arg(symbol)
            names = _venues_arg(venues)
            fee = _number_arg(fee_bps, "fee_bps", 0.0, MAX_FEE_BPS)
        except _BadInput as bad:
            return bad.payload(loc)

        try:
            quotes_by_venue, failures = await market.snapshot(wanted, names)
        except UpstreamError as exc:
            return _upstream(loc, exc, symbol=wanted)

        quotes = sorted(quotes_by_venue.values(), key=lambda q: q.venue)
        if not quotes:
            return err(
                "unknown_symbol",
                loc.t("err.unknown_symbol", symbol=wanted),
                symbol=wanted,
                unavailable=_failure_map(loc, failures),
            )

        opportunity = best_pair(quotes, fee)
        if opportunity is None:
            if len(quotes) < 2:
                return err(
                    "too_few_venues",
                    loc.t("err.too_few_venues", count=len(quotes)),
                    symbol=wanted,
                    count=len(quotes),
                    venues=[_quote_payload(quote) for quote in quotes],
                    unavailable=_failure_map(loc, failures),
                )
            return err(
                "no_pair",
                loc.t("err.no_pair", symbol=wanted),
                symbol=wanted,
                venues=[_quote_payload(quote) for quote in quotes],
                unavailable=_failure_map(loc, failures),
            )

        payload: dict[str, Any] = {
            "symbol": wanted,
            "fee_bps": fee,
            "fee_bps_round_trip": round(2 * fee, 3),
            "quoted": len(quotes),
            "venues": [_quote_payload(quote) for quote in quotes],
            "best": opportunity.as_dict(),
            "warnings": _warnings(loc, opportunity),
            "fee_note": loc.t(
                "msg.fee_hint", fee_bps=_num(fee), round_trip_bps=_num(2 * fee)
            ),
        }
        if failures:
            payload["unavailable"] = _failure_map(loc, failures)
            payload["partial_note"] = _partial_note(loc, failures)
        return payload

    @server.tool(
        name="scan_spreads",
        title=loc.t("tool.scan_spreads.title"),
        description=loc.t("tool.scan_spreads.description"),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    )
    async def scan_spreads(
        venues: Annotated[list[str] | str | None, described("param.venues")] = None,
        symbols: Annotated[list[str] | str | None, described("param.symbols")] = None,
        fee_bps: Annotated[float | str, described("param.fee_bps")] = DEFAULT_FEE_BPS,
        min_net_bps: Annotated[
            float | str, described("param.min_net_bps")
        ] = DEFAULT_MIN_NET_BPS,
        min_turnover_24h: Annotated[
            float | str, described("param.min_turnover_24h")
        ] = DEFAULT_MIN_TURNOVER,
        limit: Annotated[int | str, described("param.limit")] = DEFAULT_LIMIT,
        shortlist: Annotated[int | str, described("param.shortlist")] = DEFAULT_SHORTLIST,
        sort: Annotated[str, described("param.sort")] = SORTS[0],
    ) -> dict[str, Any]:
        """Rank the market by the cross-venue spread left after both fees."""
        try:
            names = _venues_arg(venues)
            wanted = _symbols_arg(symbols)
            fee = _number_arg(fee_bps, "fee_bps", 0.0, MAX_FEE_BPS)
            floor = _number_arg(min_net_bps, "min_net_bps", MIN_NET_BPS, MAX_NET_BPS)
            turnover_floor = _number_arg(
                min_turnover_24h, "min_turnover_24h", 0.0, MAX_TURNOVER
            )
            count = _count_arg(limit, "limit", MIN_LIMIT, MAX_LIMIT)
            pool = _count_arg(shortlist, "shortlist", MIN_SHORTLIST, MAX_SHORTLIST)
            order = _sort_arg(sort)
        except _BadInput as bad:
            return bad.payload(loc)

        try:
            grouped, failures = await market.market(names, wanted, pool)
        except UpstreamError as exc:
            return _upstream(loc, exc)

        if not grouped:
            return err(
                "no_data",
                loc.t("err.no_data"),
                unavailable=_failure_map(loc, failures),
            )

        rows: list[ScanRow] = []
        for symbol, quotes in grouped.items():
            opportunity = best_pair(quotes, fee)
            if opportunity is None:
                continue
            rows.append(ScanRow(symbol=symbol, opportunity=opportunity, quotes=tuple(quotes)))

        matched = len(rows)
        rows = [row for row in rows if row.opportunity.net_bps >= floor]
        if turnover_floor > 0:
            rows = [row for row in rows if (row.turnover_24h or 0.0) >= turnover_floor]
        rows = _sort_rows(rows, order)[:count]

        payload = {
            "sort": order,
            "count": len(rows),
            "matched": matched,
            "scanned": len(grouped),
            "fee_bps": fee,
            "fee_bps_round_trip": round(2 * fee, 3),
            "min_net_bps": floor,
            "min_turnover_24h": turnover_floor,
            "rows": [_scan_row_payload(row) for row in rows],
            "warnings": [loc.t("msg.suspect")] if any(
                row.opportunity.suspect for row in rows
            ) else [],
            "note": loc.t("msg.ticker_lag"),
        }
        if wanted:
            payload["symbols_requested"] = wanted
        if not rows:
            payload["message"] = loc.t("msg.no_opportunities")
        if failures:
            payload["unavailable"] = _failure_map(loc, failures)
            payload["partial_note"] = _partial_note(loc, failures)
        return payload

    @server.tool(
        name="estimate_trade",
        title=loc.t("tool.estimate_trade.title"),
        description=loc.t("tool.estimate_trade.description"),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    )
    async def estimate_trade(
        symbol: Annotated[str, described("param.symbol")],
        notional_usd: Annotated[
            float | str, described("param.notional_usd")
        ] = DEFAULT_NOTIONAL_USD,
        buy_venue: Annotated[str | None, described("param.buy_venue")] = None,
        sell_venue: Annotated[str | None, described("param.sell_venue")] = None,
        venues: Annotated[list[str] | str | None, described("param.venues")] = None,
        fee_bps: Annotated[float | str, described("param.fee_bps")] = DEFAULT_FEE_BPS,
    ) -> dict[str, Any]:
        """Walk both real order books and report the profit after both fees."""
        try:
            wanted = _symbol_arg(symbol)
            names = _venues_arg(venues)
            fee = _number_arg(fee_bps, "fee_bps", 0.0, MAX_FEE_BPS)
            notional = _number_arg(
                notional_usd, "notional_usd", MIN_NOTIONAL_USD, MAX_NOTIONAL_USD
            )
            buy_name = _venue_name_arg(buy_venue)
            sell_name = _venue_name_arg(sell_venue)
        except _BadInput as bad:
            return bad.payload(loc)

        try:
            ladders, failures = await market.ladders(wanted, names, LADDER_LEVELS)
        except UpstreamError as exc:
            return _upstream(loc, exc, symbol=wanted)

        if not ladders:
            return err(
                "no_book",
                loc.t("err.no_book", symbol=wanted),
                symbol=wanted,
                unavailable=_failure_map(loc, failures),
            )
        if len(ladders) < 2:
            return err(
                "too_few_venues",
                loc.t("err.too_few_venues", count=len(ladders)),
                symbol=wanted,
                count=len(ladders),
                venues=sorted(ladders),
                unavailable=_failure_map(loc, failures),
            )

        missing = [
            name for name in (buy_name, sell_name) if name and name not in ladders
        ]
        if missing:
            return err(
                "no_book",
                loc.t("err.no_book", symbol=wanted),
                symbol=wanted,
                missing=sorted(set(missing)),
                books=sorted(ladders),
                unavailable=_failure_map(loc, failures),
            )

        candidates: list[tuple[float, str, str]] = []
        for buy in ladders.values():
            for sell in ladders.values():
                if buy.venue == sell.venue or not buy.asks or not sell.bids:
                    continue
                if buy_name and buy.venue != buy_name:
                    continue
                if sell_name and sell.venue != sell_name:
                    continue
                trial = estimate_trade_math(buy, sell, notional, fee)
                candidates.append((trial.net_pnl_usd, buy.venue, sell.venue))

        if not candidates:
            return err(
                "no_pair",
                loc.t("err.no_pair", symbol=wanted),
                symbol=wanted,
                books=sorted(ladders),
                unavailable=_failure_map(loc, failures),
            )

        candidates.sort(key=lambda item: item[0], reverse=True)
        _, buy_venue_name, sell_venue_name = candidates[0]
        best = estimate_trade_math(
            ladders[buy_venue_name], ladders[sell_venue_name], notional, fee
        )
        ceiling = max_profitable_notional(
            ladders[buy_venue_name], ladders[sell_venue_name], fee
        )

        payload = best.as_dict()
        payload["fee_bps"] = fee
        payload["chosen_by"] = "requested" if (buy_name or sell_name) else "best_net"
        payload["books_compared"] = len(candidates)
        payload["max_profitable_notional_usd"] = round(ceiling, 2)
        payload["buy_book"] = ladders[buy_venue_name].as_dict(levels=5)
        payload["sell_book"] = ladders[sell_venue_name].as_dict(levels=5)
        payload["fee_note"] = loc.t(
            "msg.fee_hint", fee_bps=_num(fee), round_trip_bps=_num(2 * fee)
        )
        warnings: list[str] = []
        if not best.buy.complete or not best.sell.complete:
            warnings.append(loc.t("msg.book_short"))
        if not best.profitable:
            warnings.append(
                loc.t(
                    "msg.not_profitable",
                    net_usd=_num(abs(best.net_pnl_usd)),
                    notional_usd=_num(notional),
                )
            )
        payload["warnings"] = warnings
        if failures:
            payload["unavailable"] = _failure_map(loc, failures)
            payload["partial_note"] = _partial_note(loc, failures)
        return payload

    @server.tool(
        name="list_venues",
        title=loc.t("tool.list_venues.title"),
        description=loc.t("tool.list_venues.description"),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    )
    async def list_venues(
        probe: Annotated[bool | str, described("param.probe")] = True,
    ) -> dict[str, Any]:
        """The seven venues, and optionally whether each one answers right now."""
        try:
            live = _flag_arg(probe)
        except _BadInput as bad:
            return bad.payload(loc)

        rows = [_venue_row(name, venue) for name, venue in market.venues.items()]
        if live:
            await asyncio.gather(
                *(_probe(venue, row) for venue, row in zip(list(market.venues.values()), rows))
            )
        return {
            "count": len(rows),
            "probe_symbol": PROBE_SYMBOL if live else None,
            "venues": rows,
        }

    return server


def _sort_rows(rows: list[ScanRow], order: str) -> list[ScanRow]:
    if order == "turnover":
        return sorted(
            rows,
            key=lambda row: (row.turnover_24h or 0.0, row.opportunity.net_bps),
            reverse=True,
        )
    if order == "gross_bps":
        return sorted(
            rows,
            key=lambda row: (row.opportunity.gross_bps, row.opportunity.net_bps),
            reverse=True,
        )
    return sorted(
        rows,
        key=lambda row: (row.opportunity.net_bps, row.opportunity.gross_bps),
        reverse=True,
    )


def _upstream(loc: Locale, exc: UpstreamError, **extra: Any) -> dict[str, Any]:
    """Map an exception that escaped the venue layer onto the catalogue."""
    code = exc.code if exc.code in FAILURE_CODES else "upstream_unavailable"
    payload = err(code, loc.t(f"err.{code}"), **extra)
    if exc.detail:
        payload["detail"] = exc.detail
    return payload


def _venue_row(name: str, venue: Any) -> dict[str, Any]:
    return {
        "name": name,
        "label": venue.label,
        "docs": venue.docs_url,
        "whole_market_scan": bool(venue.market_scan),
        "assumed_fee_bps": venue.fee_bps,
    }


async def _probe(venue: Any, row: dict[str, Any]) -> None:
    """Ask one venue for a reference pair; never raise, only record."""
    started = time.perf_counter()
    try:
        if venue.market_scan:
            books = await asyncio.wait_for(
                venue.tickers(None), timeout=GATHER_TIMEOUT
            )
            pairs: int | None = len(books)
            reference = books.get(PROBE_SYMBOL) or next(iter(books.values()), None)
        else:
            books = await asyncio.wait_for(
                venue.tickers([PROBE_SYMBOL]), timeout=GATHER_TIMEOUT
            )
            pairs = None
            reference = books.get(PROBE_SYMBOL)
        row["probe"] = {
            "ok": True,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "pairs": pairs,
            "reference": _quote_payload(reference) if reference else None,
        }
    except asyncio.TimeoutError:
        row["probe"] = {
            "ok": False,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": "timeout",
        }
    except UpstreamError as exc:
        code = exc.code if exc.code in FAILURE_CODES else "upstream_unavailable"
        row["probe"] = {
            "ok": False,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": code,
        }
    except Exception as exc:  # pragma: no cover - a probe must never kill the call
        row["probe"] = {
            "ok": False,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": "internal",
            "detail": str(exc)[:200],
        }


def main() -> None:
    transport = os.environ.get("MCP_TRANSPORT", "stdio").strip().lower() or "stdio"
    if transport in ("http", "streamable_http"):
        transport = "streamable-http"
    if transport not in ("stdio", "sse", "streamable-http"):
        transport = "stdio"
    build_server().run(transport=transport)


if __name__ == "__main__":  # pragma: no cover
    main()
