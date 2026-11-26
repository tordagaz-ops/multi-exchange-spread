"""Message catalogue: English, Spanish, Russian.

Every user-visible string the server produces comes from here, including the
tool titles and parameter descriptions that a model reads before it decides how
to call anything. Adding a language means adding one dictionary; a key missing
from a translation falls back to English rather than to a bare key name.
"""

from __future__ import annotations

import os
import re
from typing import Any, Iterable

__all__ = [
    "DEFAULT_LOCALE",
    "MESSAGES",
    "SUPPORTED_LOCALES",
    "Locale",
    "detect_locale",
]

DEFAULT_LOCALE = "en"
SUPPORTED_LOCALES = ("en", "es", "ru")

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "server.instructions": (
            "Cross-exchange spot spreads. get_spread shows the best bid and ask "
            "from seven venues for one pair and names the cheapest place to buy "
            "and the dearest to sell. scan_spreads ranks the whole market by the "
            "spread left after your fees. estimate_trade walks both real order "
            "books for a given dollar size and reports the profit after both "
            "fees and the largest size that still works. Prices come from venue "
            "tickers, which can lag their own books by tens of basis points on "
            "volatile pairs: treat scan rows as candidates and confirm with "
            "estimate_trade before believing them. Default fee is 10 bps per "
            "side, so a round trip costs 20 bps; pass your real taker fee."
        ),
        "tool.get_spread.title": "Spot spread for one pair",
        "tool.get_spread.description": (
            "Best bid and ask for one pair on every venue that lists it, the "
            "cheapest venue to buy and the dearest to sell, the gross spread, "
            "the spread left after fees, and how many dollars rest at the touch. "
            "Example: symbol='BTC/USDT'."
        ),
        "tool.scan_spreads.title": "Scan the market for spreads",
        "tool.scan_spreads.description": (
            "Ranks pairs by the cross-venue spread left after fees. Gathers every "
            "venue's whole book, keeps the most liquid pairs that at least two "
            "venues quote, then compares them. Rows wider than 200 bps are marked "
            "suspect: on a pair two venues both list, that usually means a stale "
            "ticker, not free money. Example: min_net_bps=0, limit=20."
        ),
        "tool.estimate_trade.title": "Size a trade against real books",
        "tool.estimate_trade.description": (
            "Walks the ask side of one venue and the bid side of another to fill a "
            "given dollar amount, then reports both VWAPs, the gross profit, both "
            "fees, the net profit, and the largest size that still clears the "
            "fees. This is the tool that decides whether a scan row is real. "
            "Example: symbol='BTC/USDT', notional_usd=25000."
        ),
        "tool.list_venues.title": "Venues and health",
        "tool.list_venues.description": (
            "Lists the exchanges this server reads, and with probe=true asks each "
            "one for a reference pair and reports latency and how many pairs it "
            "publishes. Call it first when a scan looks empty. Example: probe=true."
        ),
        "param.symbol": "Pair in any spelling: 'BTC/USDT', 'BTCUSDT' or 'btc-usdt'.",
        "param.venues": (
            "Restrict the venues: bybit, binance, okx, bitget, kucoin, mexc, gate. "
            "Omit to use all seven."
        ),
        "param.fee_bps": (
            "Taker fee in basis points, per side. A round trip costs twice this. "
            "Default 10 (0.10%), the usual spot taker fee; use your own."
        ),
        "param.symbols": (
            "Optional list of pairs to look at instead of the whole market. Up to "
            "six pairs are fetched in a single pass."
        ),
        "param.min_net_bps": (
            "Keep only pairs whose spread after fees is at least this many basis "
            "points. Default 0: only what clears fees. Use -10 to see near misses."
        ),
        "param.min_turnover_24h": (
            "Keep only pairs where the best 24-hour turnover is at least this many "
            "USDT. Default 1000000."
        ),
        "param.limit": "How many rows to return. Default 10, maximum 50.",
        "param.shortlist": (
            "How many of the most liquid pairs to compare after ranking. "
            "Default 60, maximum 200."
        ),
        "param.sort": "Order: 'net_bps' (default), 'gross_bps' or 'turnover'.",
        "param.notional_usd": (
            "Dollar amount to trade on each leg. Default 10000."
        ),
        "param.buy_venue": (
            "Venue to buy on. Omit to let the server pick the cheapest ask from "
            "the real books."
        ),
        "param.sell_venue": (
            "Venue to sell on. Omit to let the server pick the richest bid."
        ),
        "param.probe": (
            "If true (default), every venue is asked once for a reference pair and "
            "the answer carries real latency and pair counts."
        ),
        "err.empty_symbol": "Name a pair, for example 'BTC/USDT'.",
        "err.invalid_symbol": (
            "'{value}' does not look like a trading pair. Use 'BTC/USDT' or "
            "'BTCUSDT'."
        ),
        "err.unknown_symbol": (
            "None of the selected venues lists {symbol}. Check the spelling or the "
            "venue filter."
        ),
        "err.unknown_venue": (
            "Unknown venue '{value}'. Supported: bybit, binance, okx, bitget, "
            "kucoin, mexc, gate."
        ),
        "err.too_few_venues": (
            "A spread needs two venues and only {count} answered. Add venues or "
            "retry."
        ),
        "err.invalid_limit": "{name} must be an integer between {minimum} and {maximum}.",
        "err.invalid_number": "{name} must be a number, got '{value}'.",
        "err.invalid_sort": "sort must be one of: net_bps, gross_bps, turnover.",
        "err.no_data": "The venue answered without usable prices for this pair.",
        "err.timeout": "The venue did not answer in time.",
        "err.network_error": "Could not reach the venue.",
        "err.upstream_unavailable": "The venue is temporarily unavailable.",
        "err.upstream_rejected": "The venue rejected the request.",
        "err.bad_payload": "The venue returned an unexpected response.",
        "err.no_book": (
            "No venue returned an order book for {symbol}; the pair may be halted "
            "or delisted."
        ),
        "err.no_pair": (
            "No tradable pair: fewer than two venues quoted {symbol} with both a "
            "bid and an ask."
        ),
        "msg.no_opportunities": (
            "No pair passed the filters. Lower min_net_bps or min_turnover_24h, or "
            "widen the scan."
        ),
        "msg.partial_venues": (
            "Did not answer ({count}): {venues}. The rest of the answer is complete."
        ),
        "msg.suspect": (
            "Gross spread above 200 bps on a pair two venues both list: usually a "
            "stale ticker, a halted market or two different tokens with one name. "
            "Confirm with estimate_trade."
        ),
        "msg.ticker_lag": (
            "Prices are venue tickers; measured, they can lag their own order "
            "books by 10-60 bps on volatile pairs. Use estimate_trade for the "
            "number you would actually get."
        ),
        "msg.fee_hint": (
            "Fees are per side and are charged twice per round trip: {fee_bps} bps "
            "each way means a spread must exceed {round_trip_bps} bps to be worth "
            "anything."
        ),
        "msg.book_short": (
            "The book ran out before the requested size: this fill is incomplete "
            "and covers only what rested there."
        ),
        "msg.not_profitable": (
            "After both fees this trade loses {net_usd} USD on {notional_usd} USD "
            "traded."
        ),
    },
    "es": {
        "server.instructions": (
            "Diferenciales spot entre exchanges. get_spread muestra el mejor bid y "
            "ask de siete plataformas para un par y dice dónde comprar más barato y "
            "dónde vender más caro. scan_spreads ordena todo el mercado por el "
            "diferencial que queda después de tus comisiones. estimate_trade "
            "recorre los dos libros reales para un importe dado e informa el "
            "beneficio tras ambas comisiones y el tamaño máximo que aún funciona. "
            "Los precios vienen de los tickers de cada plataforma, que en pares "
            "volátiles pueden retrasarse decenas de puntos básicos respecto a su "
            "propio libro: trata las filas del escaneo como candidatas y confírmalas "
            "con estimate_trade. La comisión por defecto es 10 pb por lado, así que "
            "una ida y vuelta cuesta 20 pb; pasa tu comisión real de taker."
        ),
        "tool.get_spread.title": "Diferencial spot de un par",
        "tool.get_spread.description": (
            "Mejor bid y ask de un par en cada plataforma que lo liste, la más "
            "barata para comprar y la más cara para vender, el diferencial bruto, "
            "el que queda tras comisiones y cuántos dólares hay en la punta. "
            "Ejemplo: symbol='BTC/USDT'."
        ),
        "tool.scan_spreads.title": "Escanear el mercado en busca de diferenciales",
        "tool.scan_spreads.description": (
            "Ordena los pares por el diferencial entre plataformas que queda tras "
            "comisiones. Recoge el libro completo de cada plataforma, conserva los "
            "pares más líquidos que al menos dos plataformas cotizan y los compara. "
            "Las filas de más de 200 pb se marcan como sospechosas: en un par que "
            "dos plataformas listan, eso suele ser un ticker obsoleto, no dinero "
            "gratis. Ejemplo: min_net_bps=0, limit=20."
        ),
        "tool.estimate_trade.title": "Dimensionar una operación con libros reales",
        "tool.estimate_trade.description": (
            "Recorre el lado de venta de una plataforma y el de compra de otra para "
            "cubrir un importe dado y devuelve ambos VWAP, el beneficio bruto, las "
            "dos comisiones, el beneficio neto y el tamaño máximo que aún cubre las "
            "comisiones. Es la herramienta que decide si una fila del escaneo es "
            "real. Ejemplo: symbol='BTC/USDT', notional_usd=25000."
        ),
        "tool.list_venues.title": "Plataformas y estado",
        "tool.list_venues.description": (
            "Lista los exchanges que lee este servidor y, con probe=true, pide a "
            "cada uno un par de referencia e informa latencia y cuántos pares "
            "publica. Llámalo primero si un escaneo sale vacío. Ejemplo: probe=true."
        ),
        "param.symbol": "Par en cualquier forma: 'BTC/USDT', 'BTCUSDT' o 'btc-usdt'.",
        "param.venues": (
            "Limitar las plataformas: bybit, binance, okx, bitget, kucoin, mexc, "
            "gate. Omítelo para usar las siete."
        ),
        "param.fee_bps": (
            "Comisión de taker en puntos básicos por lado. Una ida y vuelta cuesta "
            "el doble. Por defecto 10 (0,10 %), la comisión habitual de spot; usa "
            "la tuya."
        ),
        "param.symbols": (
            "Lista opcional de pares en lugar de todo el mercado. Hasta seis pares "
            "se consultan en una sola pasada."
        ),
        "param.min_net_bps": (
            "Conservar solo los pares cuyo diferencial tras comisiones sea al menos "
            "estos puntos básicos. Por defecto 0: solo lo que cubre comisiones. Usa "
            "-10 para ver los casi."
        ),
        "param.min_turnover_24h": (
            "Conservar solo los pares cuyo mejor volumen de 24 h sea al menos estos "
            "USDT. Por defecto 1000000."
        ),
        "param.limit": "Cuántas filas devolver. Por defecto 10, máximo 50.",
        "param.shortlist": (
            "Cuántos de los pares más líquidos comparar tras el ranking. Por "
            "defecto 60, máximo 200."
        ),
        "param.sort": "Orden: 'net_bps' (por defecto), 'gross_bps' o 'turnover'.",
        "param.notional_usd": "Importe en dólares a operar en cada pierna. Por defecto 10000.",
        "param.buy_venue": (
            "Plataforma donde comprar. Omítelo para que el servidor elija el ask "
            "más barato de los libros reales."
        ),
        "param.sell_venue": (
            "Plataforma donde vender. Omítelo para que el servidor elija el bid más "
            "alto."
        ),
        "param.probe": (
            "Si es true (por defecto), cada plataforma recibe una consulta de "
            "referencia y la respuesta lleva latencia y recuentos reales."
        ),
        "err.empty_symbol": "Indica un par, por ejemplo 'BTC/USDT'.",
        "err.invalid_symbol": (
            "'{value}' no parece un par negociable. Usa 'BTC/USDT' o 'BTCUSDT'."
        ),
        "err.unknown_symbol": (
            "Ninguna de las plataformas seleccionadas cotiza {symbol}. Revisa el "
            "símbolo o el filtro de plataformas."
        ),
        "err.unknown_venue": (
            "Plataforma desconocida '{value}'. Compatibles: bybit, binance, okx, "
            "bitget, kucoin, mexc, gate."
        ),
        "err.too_few_venues": (
            "Un diferencial necesita dos plataformas y solo respondió {count}. "
            "Añade plataformas o reintenta."
        ),
        "err.invalid_limit": "{name} debe ser un entero entre {minimum} y {maximum}.",
        "err.invalid_number": "{name} debe ser un número, se recibió '{value}'.",
        "err.invalid_sort": "sort debe ser uno de: net_bps, gross_bps, turnover.",
        "err.no_data": "La plataforma respondió sin precios utilizables para este par.",
        "err.timeout": "La plataforma no respondió a tiempo.",
        "err.network_error": "No se pudo contactar con la plataforma.",
        "err.upstream_unavailable": "La plataforma no está disponible temporalmente.",
        "err.upstream_rejected": "La plataforma rechazó la petición.",
        "err.bad_payload": "La plataforma devolvió una respuesta inesperada.",
        "err.no_book": (
            "Ninguna plataforma devolvió libro para {symbol}; el par puede estar "
            "suspendido o retirado."
        ),
        "err.no_pair": (
            "No hay par operable: menos de dos plataformas cotizaron {symbol} con "
            "bid y ask."
        ),
        "msg.no_opportunities": (
            "Ningún par pasó los filtros. Baja min_net_bps o min_turnover_24h, o "
            "amplía el escaneo."
        ),
        "msg.partial_venues": (
            "No respondieron ({count}): {venues}. El resto de la respuesta está "
            "completo."
        ),
        "msg.suspect": (
            "Diferencial bruto por encima de 200 pb en un par que dos plataformas "
            "listan: normalmente un ticker obsoleto, un mercado suspendido o dos "
            "tokens distintos con el mismo nombre. Confírmalo con estimate_trade."
        ),
        "msg.ticker_lag": (
            "Los precios son tickers de las plataformas; medido, pueden retrasarse "
            "10-60 pb respecto a su propio libro en pares volátiles. Usa "
            "estimate_trade para el número que obtendrías de verdad."
        ),
        "msg.fee_hint": (
            "Las comisiones son por lado y se cobran dos veces por ida y vuelta: "
            "{fee_bps} pb por lado significa que el diferencial debe superar "
            "{round_trip_bps} pb para valer algo."
        ),
        "msg.book_short": (
            "El libro se agotó antes del importe pedido: esta ejecución es "
            "incompleta y cubre solo lo que había en el libro."
        ),
        "msg.not_profitable": (
            "Tras ambas comisiones esta operación pierde {net_usd} USD sobre "
            "{notional_usd} USD negociados."
        ),
    },
    "ru": {
        "server.instructions": (
            "Спотовые спреды между биржами. get_spread показывает лучший бид и аск "
            "по семи площадкам для одной пары и указывает, где дешевле купить и "
            "где дороже продать. scan_spreads ранжирует весь рынок по спреду, "
            "остающемуся после комиссий. estimate_trade проходит оба реальных "
            "стакана под заданную сумму и сообщает прибыль после двух комиссий и "
            "максимальный размер, который ещё работает. Цены берутся из тикеров "
            "площадок, а они на волатильных парах отстают от собственного стакана "
            "на десятки базисных пунктов: считайте строки скана кандидатами и "
            "проверяйте их через estimate_trade. Комиссия по умолчанию — 10 б.п. "
            "на сторону, то есть 20 б.п. за круг; передавайте свою реальную "
            "тейкерскую комиссию."
        ),
        "tool.get_spread.title": "Спот-спред по одной паре",
        "tool.get_spread.description": (
            "Лучший бид и аск по каждой площадке, где есть пара; где покупать "
            "дешевле и где продавать дороже; спред до комиссий, спред после "
            "комиссий и сколько долларов стоит на самом верху стакана. "
            "Пример: symbol='BTC/USDT'."
        ),
        "tool.scan_spreads.title": "Сканировать рынок по спредам",
        "tool.scan_spreads.description": (
            "Ранжирует пары по спреду между площадками после комиссий. Забирает "
            "весь стакан каждой площадки, оставляет самые ликвидные пары, которые "
            "котируются хотя бы на двух, и сравнивает их. Строки шире 200 б.п. "
            "помечаются как подозрительные: на паре, которую обе площадки листят, "
            "это обычно устаревший тикер, а не бесплатные деньги. "
            "Пример: min_net_bps=0, limit=20."
        ),
        "tool.estimate_trade.title": "Посчитать сделку по реальным стаканам",
        "tool.estimate_trade.description": (
            "Проходит сторону асков одной площадки и сторону бидов другой под "
            "заданную сумму, затем сообщает оба VWAP, прибыль до комиссий, обе "
            "комиссии, чистую прибыль и максимальный размер, который ещё "
            "отбивает комиссии. Именно этот инструмент решает, настоящая ли строка "
            "скана. Пример: symbol='BTC/USDT', notional_usd=25000."
        ),
        "tool.list_venues.title": "Биржи и состояние",
        "tool.list_venues.description": (
            "Перечисляет биржи, которые читает сервер, а при probe=true опрашивает "
            "каждую по эталонной паре и сообщает задержку и число публикуемых пар. "
            "Вызывайте первым, если скан пустой. Пример: probe=true."
        ),
        "param.symbol": "Пара в любом написании: 'BTC/USDT', 'BTCUSDT' или 'btc-usdt'.",
        "param.venues": (
            "Ограничить площадки: bybit, binance, okx, bitget, kucoin, mexc, gate. "
            "Не указывать — использовать все семь."
        ),
        "param.fee_bps": (
            "Тейкерская комиссия в базисных пунктах за сторону. Круг стоит вдвое "
            "дороже. По умолчанию 10 (0,10 %) — обычная спотовая комиссия; "
            "передайте свою."
        ),
        "param.symbols": (
            "Необязательный список пар вместо всего рынка. До шести пар "
            "запрашиваются одним заходом."
        ),
        "param.min_net_bps": (
            "Оставить только пары, у которых спред после комиссий не меньше этих "
            "базисных пунктов. По умолчанию 0: только то, что отбивает комиссии. "
            "Поставьте -10, чтобы увидеть почти-возможности."
        ),
        "param.min_turnover_24h": (
            "Оставить только пары, у которых лучший оборот за 24 ч не меньше этой "
            "суммы в USDT. По умолчанию 1000000."
        ),
        "param.limit": "Сколько строк вернуть. По умолчанию 10, максимум 50.",
        "param.shortlist": (
            "Сколько самых ликвидных пар сравнивать после ранжирования. "
            "По умолчанию 60, максимум 200."
        ),
        "param.sort": "Порядок: 'net_bps' (по умолчанию), 'gross_bps' или 'turnover'.",
        "param.notional_usd": "Сумма в долларах на каждое плечо. По умолчанию 10000.",
        "param.buy_venue": (
            "Где покупать. Не указывать — сервер выберет самый дешёвый аск по "
            "реальным стаканам."
        ),
        "param.sell_venue": (
            "Где продавать. Не указывать — сервер выберет самый высокий бид."
        ),
        "param.probe": (
            "Если true (по умолчанию), каждая площадка опрашивается по эталонной "
            "паре, и в ответе есть реальная задержка и число пар."
        ),
        "err.empty_symbol": "Укажите пару, например 'BTC/USDT'.",
        "err.invalid_symbol": (
            "«{value}» не похоже на торговую пару. Используйте 'BTC/USDT' или "
            "'BTCUSDT'."
        ),
        "err.unknown_symbol": (
            "Ни одна из выбранных площадок не торгует {symbol}. Проверьте "
            "написание или фильтр площадок."
        ),
        "err.unknown_venue": (
            "Неизвестная площадка «{value}». Поддерживаются: bybit, binance, okx, "
            "bitget, kucoin, mexc, gate."
        ),
        "err.too_few_venues": (
            "Для спреда нужны две площадки, а ответила {count}. Добавьте площадки "
            "или повторите запрос."
        ),
        "err.invalid_limit": "{name} должно быть целым от {minimum} до {maximum}.",
        "err.invalid_number": "{name} должно быть числом, получено «{value}».",
        "err.invalid_sort": "sort должен быть одним из: net_bps, gross_bps, turnover.",
        "err.no_data": "Площадка ответила без пригодных цен по этой паре.",
        "err.timeout": "Площадка не ответила вовремя.",
        "err.network_error": "Не удалось связаться с площадкой.",
        "err.upstream_unavailable": "Площадка временно недоступна.",
        "err.upstream_rejected": "Площадка отклонила запрос.",
        "err.bad_payload": "Площадка вернула неожиданный ответ.",
        "err.no_book": (
            "Ни одна площадка не вернула стакан по {symbol}; пара может быть "
            "приостановлена или снята."
        ),
        "err.no_pair": (
            "Нет рабочей пары: меньше двух площадок дали по {symbol} и бид, и аск."
        ),
        "msg.no_opportunities": (
            "Ни одна пара не прошла фильтры. Уменьшите min_net_bps или "
            "min_turnover_24h либо расширьте скан."
        ),
        "msg.partial_venues": (
            "Не ответили ({count}): {venues}. Остальная часть ответа полная."
        ),
        "msg.suspect": (
            "Спред до комиссий выше 200 б.п. на паре, которую листят обе площадки: "
            "обычно это устаревший тикер, приостановленный рынок или два разных "
            "токена с одним именем. Проверьте через estimate_trade."
        ),
        "msg.ticker_lag": (
            "Цены — это тикеры площадок; по замерам на волатильных парах они "
            "отстают от собственного стакана на 10–60 б.п. Для реальной цифры "
            "используйте estimate_trade."
        ),
        "msg.fee_hint": (
            "Комиссия берётся за сторону и дважды за круг: {fee_bps} б.п. в каждую "
            "сторону означают, что спред должен превышать {round_trip_bps} б.п., "
            "чтобы иметь смысл."
        ),
        "msg.book_short": (
            "Стакан исчерпан раньше запрошенного объёма: исполнение неполное и "
            "покрывает только то, что стояло в стакане."
        ),
        "msg.not_profitable": (
            "После двух комиссий сделка теряет {net_usd} USD на {notional_usd} USD "
            "оборота."
        ),
    },
}

_LOCALE_RE = re.compile(r"^([a-z]{2,3})")


def detect_locale(candidates: Iterable[str | None] | None = None) -> str:
    """Resolve the requested locale, defaulting to English.

    Accepts values such as ``ru_RU.UTF-8``, ``es-419`` or ``EN`` and reduces
    them to a supported two-letter code.
    """
    if candidates is None:
        candidates = (
            os.getenv("MCP_LOCALE"),
            os.getenv("LANGUAGE"),
            os.getenv("LANG"),
        )
    elif isinstance(candidates, str):
        # A bare string is a single candidate, not a sequence of characters.
        candidates = (candidates,)
    for raw in candidates:
        if not raw:
            continue
        match = _LOCALE_RE.match(raw.strip().lower())
        if match and match.group(1) in SUPPORTED_LOCALES:
            return match.group(1)
    return DEFAULT_LOCALE


class Locale:
    """Lookup helper that never raises: falls back to English, then to the key."""

    def __init__(self, code: str | None = None) -> None:
        if code in SUPPORTED_LOCALES:
            self.code = code
        elif code:
            self.code = detect_locale((code,))
        else:
            self.code = detect_locale()
        self._table = MESSAGES[self.code]
        self._fallback = MESSAGES[DEFAULT_LOCALE]

    def t(self, key: str, **kwargs: Any) -> str:
        template = self._table.get(key) or self._fallback.get(key) or key
        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return template
