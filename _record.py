"""Record live venue exchanges into ``tests/fixtures/venues.json``.

Run once, from the app directory, with the network available::

    .\\.venv\\Scripts\\python.exe _record.py

The recording is trimmed to the pairs the tests use, so the fixture stays small
enough to live in the repository while keeping the real payload shapes.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx

from mcp_spread_scanner.venues import LADDER_LEVELS, VENUES, build_venues

PAIRS = ("BTC/USDT", "ETH/USDT", "SOL/USDT")
OUT = Path("tests/fixtures/venues.json")
KEEP = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BTC-USDT", "ETH-USDT", "SOL-USDT",
        "BTC_USDT", "ETH_USDT", "SOL_USDT")


def _is_target(item: object) -> bool:
    if not isinstance(item, dict):
        return True
    for key in ("symbol", "instId", "currency_pair", "s"):
        value = item.get(key)
        if isinstance(value, str):
            return value.upper() in KEEP
    return True


def _trim(node: object) -> object:
    """Drop rows the tests never look at, keep the surrounding shape intact."""
    if isinstance(node, list):
        if node and all(isinstance(item, dict) for item in node):
            kept = [item for item in node if _is_target(item)]
            return [_trim(item) for item in kept[:60]]
        return [_trim(item) for item in node[:60]]
    if isinstance(node, dict):
        return {key: _trim(value) for key, value in node.items()}
    return node


class Recorder(httpx.AsyncBaseTransport):
    """Passes everything through to the network and keeps a copy."""

    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.calls: dict[str, dict[str, object]] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        await response.aread()
        key = f"{request.url.path}?{request.url.query.decode()}"
        try:
            body = json.loads(response.content)
        except ValueError:
            body = None
        self.calls[key] = {
            "status": response.status_code,
            "url": str(request.url),
            "body": _trim(body) if body is not None else None,
        }
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


async def main() -> int:
    recorder = Recorder()
    venues = build_venues(transport=recorder)
    report: dict[str, str] = {}
    for name, venue in venues.items():
        try:
            books = await venue.tickers(list(PAIRS))
            report[name] = f"tickers ok ({len(books)})"
        except Exception as exc:  # noqa: BLE001 - the point is to report
            report[name] = f"tickers FAILED: {type(exc).__name__}: {exc}"
            continue
        try:
            ladder = await venue.ladder("BTC/USDT", LADDER_LEVELS)
            report[name] = report[name] + f", ladder ok ({len(ladder.bids)}/{len(ladder.asks)})"
        except Exception as exc:  # noqa: BLE001
            report[name] = report[name] + f", ladder FAILED: {type(exc).__name__}: {exc}"
    await recorder.aclose()

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(recorder.calls, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8",
    )
    print(f"recorded {len(recorder.calls)} exchanges -> {OUT}")
    print(f"size {OUT.stat().st_size / 1024:.0f} KiB")
    for name, line in report.items():
        print(f"  {name:8s} {line}")
    failed = [name for name, line in report.items() if "FAILED" in line]
    if failed:
        print("venues with a failed step:", ", ".join(failed))
    return 0 if len(failed) < len(VENUES) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
