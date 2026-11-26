"""Spread domain model: prices, ladders, trade estimates.

Everything here is pure. No network, no clock reads, no locale. The venue layer
hands over dictionaries of numbers and this module does the arithmetic, which is
why the arithmetic can be tested against hand-computed answers.

Money conventions
-----------------
* Prices are quote currency per one unit of the base asset (USDT per BTC).
* Sizes are **base units** exactly as the venue reports them; dollars are derived
  by multiplying by the price, never stored.
* A fee is **basis points per side**. A round trip touches two sides, so it costs
  ``2 * fee_bps``. The default of 10 bps is a spot taker fee; it is a parameter
  everywhere because nobody's fee schedule is this app's business.
* "Net" always means after both fees. There is no gross-only field pretending to
  be profit - ``gross_bps`` exists, and it is named accordingly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence

__all__ = [
    "Fill",
    "Ladder",
    "Opportunity",
    "QUOTE_ASSETS",
    "ScanRow",
    "TopOfBook",
    "TradeEstimate",
    "best_pair",
    "estimate_trade",
    "max_profitable_notional",
    "normalize_symbol",
    "quote_symbol",
    "split_symbol",
    "walk_ladder",
]

# Quote assets a spot pair can settle in, longest first so that "BTCUSDT" never
# matches "USDC" before "USDT".
QUOTE_ASSETS: tuple[str, ...] = ("USDT", "USDC", "USD", "BUSD", "BTC", "ETH")

MAX_SYMBOL_LENGTH = 24
BPS = 10_000.0

#: A gross spread wider than this on two venues that both list the pair is almost
#: never arbitrage. Measured: venue tickers lag their own order books by 10-60 bps
#: on volatile pairs, symbol names collide across venues (two different tokens
#: called INIT), and a halted market keeps publishing its last price. Such a row
#: is reported, flagged, and left to ``estimate_trade`` to confirm or kill.
SUSPECT_GROSS_BPS = 200.0


def split_symbol(canonical: str) -> tuple[str, str]:
    """Split ``"BTC/USDT"`` into ``("BTC", "USDT")``."""
    base, _, quote = canonical.partition("/")
    return base, quote


def quote_symbol(base: str, quote: str) -> str:
    return f"{base}/{quote}"


def normalize_symbol(raw: Any) -> str | None:
    """Turn any venue spelling into the canonical ``BASE/QUOTE`` form.

    Accepts ``BTCUSDT``, ``BTC-USDT``, ``BTC_USDT``, ``btc/usdt``, ``BTC-USDT-SWAP``
    and ``XBTUSD`` (Kraken's spelling of BTC/USD). Returns ``None`` when the
    string cannot be a pair.
    """
    if raw is None:
        return None
    text = str(raw).strip().upper()
    if not text or len(text) > MAX_SYMBOL_LENGTH * 2:
        return None
    for separator in ("-", "_", "/", ":"):
        text = text.replace(separator, "")
    for suffix in ("SWAP", "PERP", "PERPETUAL"):
        if text.endswith(suffix) and len(text) > len(suffix) + 5:
            text = text[: -len(suffix)]
    if not text.isalnum():
        return None
    for quote in QUOTE_ASSETS:
        if text.endswith(quote) and len(text) > len(quote) + 1:
            base = text[: -len(quote)]
            if base == "XBT":
                base = "BTC"
            return quote_symbol(base, quote)
    return None


# --------------------------------------------------------------------------- #
# Top of book
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class TopOfBook:
    """The best bid and ask on one venue, with whatever size it published."""

    venue: str
    symbol: str
    venue_symbol: str
    bid: float | None
    ask: float | None
    bid_size: float | None = None
    ask_size: float | None = None
    turnover_24h: float | None = None
    fetched_at_ms: int = 0

    @property
    def mid(self) -> float | None:
        if self.bid and self.ask:
            return (self.bid + self.ask) / 2.0
        return None

    @property
    def spread_bps(self) -> float | None:
        """The venue's own bid/ask spread: its cost of crossing, in bps."""
        mid = self.mid
        if mid is None or not self.bid or not self.ask:
            return None
        return (self.ask - self.bid) / mid * BPS

    @property
    def capacity_usd(self) -> float | None:
        """Dollars resting at the touch on the thinner side.

        This is the size a cross-venue trade can absorb without moving either
        price, which is exactly what a top-of-book comparison is allowed to
        promise. ``None`` when the venue published no sizes.
        """
        sizes = []
        if self.bid and self.bid_size:
            sizes.append(self.bid * self.bid_size)
        if self.ask and self.ask_size:
            sizes.append(self.ask * self.ask_size)
        return min(sizes) if sizes else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "venue": self.venue,
            "venue_symbol": self.venue_symbol,
            "bid": self.bid,
            "ask": self.ask,
            "bid_size": self.bid_size,
            "ask_size": self.ask_size,
            "mid": _round(self.mid),
            "venue_spread_bps": _round(self.spread_bps, 3),
            "capacity_usd": _round(self.capacity_usd, 2),
            "turnover_24h": _round(self.turnover_24h, 2),
        }


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    return round(value, digits)


# --------------------------------------------------------------------------- #
# The cross-venue opportunity
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Opportunity:
    """Buy on ``buy_venue``, sell on ``sell_venue``, same asset, same moment."""

    symbol: str
    buy_venue: str
    buy_price: float
    buy_size: float | None
    sell_venue: str
    sell_price: float
    sell_size: float | None
    fee_bps: float

    @property
    def gross_bps(self) -> float:
        return (self.sell_price - self.buy_price) / self.buy_price * BPS

    @property
    def fee_bps_round_trip(self) -> float:
        return 2.0 * self.fee_bps

    @property
    def net_bps(self) -> float:
        return self.gross_bps - self.fee_bps_round_trip

    @property
    def net_pct(self) -> float:
        return self.net_bps / 100.0

    @property
    def capacity_usd(self) -> float | None:
        """Dollars the two touches can absorb without moving either price."""
        sides = []
        if self.buy_size:
            sides.append(self.buy_price * self.buy_size)
        if self.sell_size:
            sides.append(self.sell_price * self.sell_size)
        return min(sides) if sides else None

    def profit_usd(self, notional: float | None = None) -> float:
        """Net dollars for ``notional`` (default: the touch capacity)."""
        amount = notional if notional is not None else (self.capacity_usd or 0.0)
        return amount * self.net_bps / BPS

    @property
    def suspect(self) -> bool:
        return self.gross_bps > SUSPECT_GROSS_BPS

    def as_dict(self) -> dict[str, Any]:
        return {
            "buy_venue": self.buy_venue,
            "buy_price": self.buy_price,
            "buy_size": self.buy_size,
            "sell_venue": self.sell_venue,
            "sell_price": self.sell_price,
            "sell_size": self.sell_size,
            "gross_bps": _round(self.gross_bps, 3),
            "fee_bps_round_trip": _round(self.fee_bps_round_trip, 3),
            "net_bps": _round(self.net_bps, 3),
            "net_pct": _round(self.net_pct, 4),
            "capacity_usd": _round(self.capacity_usd, 2),
            "profit_usd_at_capacity": _round(self.profit_usd(), 2),
            "suspect": self.suspect,
        }


def best_pair(quotes: Iterable[TopOfBook], fee_bps: float) -> Opportunity | None:
    """The cheapest ask against the richest bid, on two different venues.

    Returns ``None`` unless at least two venues quoted the same symbol with a
    usable price on each side.
    """
    usable = [q for q in quotes if q.bid and q.ask]
    if len(usable) < 2:
        return None
    cheapest = min(usable, key=lambda q: (q.ask or 0.0, q.venue))
    richest = max(usable, key=lambda q: (q.bid or 0.0, q.venue))
    if cheapest.venue == richest.venue:
        # One venue: the only trade on offer is crossing its own spread.
        return None
    if cheapest.ask is None or richest.bid is None:
        return None
    return Opportunity(
        symbol=cheapest.symbol,
        buy_venue=cheapest.venue,
        buy_price=cheapest.ask,
        buy_size=cheapest.ask_size,
        sell_venue=richest.venue,
        sell_price=richest.bid,
        sell_size=richest.bid_size,
        fee_bps=fee_bps,
    )


# --------------------------------------------------------------------------- #
# Ladders
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Ladder:
    venue: str
    symbol: str
    bids: tuple[tuple[float, float], ...]
    asks: tuple[tuple[float, float], ...]
    fetched_at_ms: int = 0

    @property
    def best_bid(self) -> float | None:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return self.asks[0][0] if self.asks else None

    @property
    def mid(self) -> float | None:
        if self.best_bid and self.best_ask:
            return (self.best_bid + self.best_ask) / 2.0
        return None

    def notional_within_bps(self, bps: float, side: str) -> float:
        """Dollars resting within ``bps`` of the mid on one side."""
        mid = self.mid
        if mid is None:
            return 0.0
        limit = mid * bps / BPS
        levels = self.bids if side == "bid" else self.asks
        return sum(price * size for price, size in levels if abs(price - mid) <= limit)

    def as_dict(self, levels: int = 5) -> dict[str, Any]:
        return {
            "venue": self.venue,
            "levels": {"bids": len(self.bids), "asks": len(self.asks)},
            "best_bid": self.best_bid,
            "best_ask": self.best_ask,
            "top_bids": [[p, s] for p, s in self.bids[:levels]],
            "top_asks": [[p, s] for p, s in self.asks[:levels]],
        }


@dataclass(frozen=True, slots=True)
class Fill:
    """What happens when you spend a given number of dollars on one side."""

    requested_usd: float
    spent_usd: float
    quantity: float
    vwap: float | None
    levels_used: int
    complete: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "requested_usd": _round(self.requested_usd, 2),
            "spent_usd": _round(self.spent_usd, 2),
            "quantity": _round(self.quantity, 8),
            "vwap": _round(self.vwap, 8),
            "levels_used": self.levels_used,
            "complete": self.complete,
        }


def walk_ladder(levels: Sequence[tuple[float, float]], notional_usd: float) -> Fill:
    """Spend ``notional_usd`` against ``levels`` (price, size), in order.

    Size is in base units, so each level costs ``price * size`` dollars. When the
    ladder runs out the fill is reported as incomplete rather than silently
    priced at the last level - a partial fill is what a real order would get.
    """
    remaining = max(notional_usd, 0.0)
    spent = 0.0
    quantity = 0.0
    used = 0
    for price, size in levels:
        if remaining <= 0 or price <= 0 or size <= 0:
            break
        cost = price * size
        if cost <= remaining:
            spent += cost
            quantity += size
            remaining -= cost
        else:
            take = remaining / price
            spent += remaining
            quantity += take
            remaining = 0.0
        used += 1
    if not quantity:
        return Fill(notional_usd, 0.0, 0.0, None, 0, False)
    return Fill(
        requested_usd=notional_usd,
        spent_usd=spent,
        quantity=quantity,
        vwap=spent / quantity,
        levels_used=used,
        complete=remaining <= 1e-9,
    )


@dataclass(frozen=True, slots=True)
class TradeEstimate:
    """The honest version of an opportunity: both books walked, both fees paid."""

    symbol: str
    notional_usd: float
    buy_venue: str
    sell_venue: str
    buy: Fill
    sell: Fill
    fee_bps: float

    @property
    def quantity(self) -> float:
        """What you can actually round-trip: the smaller of the two fills."""
        return min(self.buy.quantity, self.sell.quantity)

    @property
    def filled_usd(self) -> float:
        return min(self.buy.spent_usd, self.sell.spent_usd)

    @property
    def buy_vwap(self) -> float | None:
        return self.buy.vwap

    @property
    def sell_vwap(self) -> float | None:
        return self.sell.vwap

    @property
    def gross_bps(self) -> float | None:
        if not self.buy_vwap or not self.sell_vwap:
            return None
        return (self.sell_vwap - self.buy_vwap) / self.buy_vwap * BPS

    @property
    def gross_pnl_usd(self) -> float:
        quantity = self.quantity
        if not quantity or not self.buy_vwap or not self.sell_vwap:
            return 0.0
        return (self.sell_vwap - self.buy_vwap) * quantity

    @property
    def fees_usd(self) -> float:
        """Both legs' fees, charged on the dollars that actually changed hands."""
        quantity = self.quantity
        if not quantity or not self.buy_vwap or not self.sell_vwap:
            return 0.0
        buy_fee = quantity * self.buy_vwap * self.fee_bps / BPS
        sell_fee = quantity * self.sell_vwap * self.fee_bps / BPS
        return buy_fee + sell_fee

    @property
    def net_pnl_usd(self) -> float:
        return self.gross_pnl_usd - self.fees_usd

    @property
    def net_bps(self) -> float | None:
        if not self.buy_vwap:
            return None
        return (self.gross_bps or 0.0) - 2.0 * self.fee_bps

    @property
    def profitable(self) -> bool:
        return self.net_pnl_usd > 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "notional_usd": _round(self.notional_usd, 2),
            "buy_venue": self.buy_venue,
            "sell_venue": self.sell_venue,
            "buy": self.buy.as_dict(),
            "sell": self.sell.as_dict(),
            "round_trip_quantity": _round(self.quantity, 8),
            "filled_usd": _round(self.filled_usd, 2),
            "gross_bps": _round(self.gross_bps, 3),
            "fee_bps_round_trip": _round(2 * self.fee_bps, 3),
            "gross_pnl_usd": _round(self.gross_pnl_usd, 2),
            "fees_usd": _round(self.fees_usd, 2),
            "net_pnl_usd": _round(self.net_pnl_usd, 2),
            "net_bps": _round(self.net_bps, 3),
            "profitable": self.profitable,
        }


def estimate_trade(
    buy: Ladder,
    sell: Ladder,
    notional_usd: float,
    fee_bps: float,
) -> TradeEstimate:
    """Walk the ask side of ``buy`` and the bid side of ``sell``."""
    return TradeEstimate(
        symbol=buy.symbol,
        notional_usd=notional_usd,
        buy_venue=buy.venue,
        sell_venue=sell.venue,
        buy=walk_ladder(buy.asks, notional_usd),
        sell=walk_ladder(sell.bids, notional_usd),
        fee_bps=fee_bps,
    )


def max_profitable_notional(
    buy: Ladder,
    sell: Ladder,
    fee_bps: float,
    ceiling: float = 5_000_000.0,
    tolerance: float = 0.01,
) -> float:
    """The largest notional whose round trip still clears both fees.

    Net profit falls as size grows - you pay a worse price on each side - so a
    binary search is enough. A size the books cannot fill is not an answer: the
    search stops at the point where either side runs dry, because quoting a
    number the market cannot absorb would be fiction.

    Returns ``0.0`` when even the smallest trade loses.
    """
    if not buy.asks or not sell.bids:
        return 0.0

    def works(size: float) -> bool:
        estimate = estimate_trade(buy, sell, size, fee_bps)
        if not estimate.buy.complete or not estimate.sell.complete:
            return False
        return estimate.net_pnl_usd > 0

    smallest = 10.0
    if not works(smallest):
        return 0.0
    if works(ceiling):
        return ceiling
    low, high = smallest, ceiling
    while high - low > tolerance:
        middle = (low + high) / 2.0
        if works(middle):
            low = middle
        else:
            high = middle
    return low


# --------------------------------------------------------------------------- #
# Scan rows
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class ScanRow:
    symbol: str
    opportunity: Opportunity
    quotes: tuple[TopOfBook, ...]

    @property
    def venues(self) -> tuple[str, ...]:
        return tuple(quote.venue for quote in self.quotes)

    @property
    def turnover_24h(self) -> float | None:
        values = [q.turnover_24h for q in self.quotes if q.turnover_24h]
        return max(values) if values else None
