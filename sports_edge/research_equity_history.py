"""Taiwan Stock Exchange monthly reports with raw daily equity observations."""
from __future__ import annotations

import calendar
import os
import re
import time
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from itertools import islice
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import research_sources as sources


SOURCE = "twse-equity-history"
REPORT = "https://www.twse.com.tw/rwd/en/afterTrading/STOCK_DAY"
VENUE_TIMEZONE = ZoneInfo("Asia/Taipei")
MAX_LOOKBACK_DAYS = 550
REQUEST_INTERVAL_SECONDS = 2.1
ISSUERS = {
    "2330": ("Taiwan Semiconductor Manufacturing", "Semiconductors"),
    "2454": ("MediaTek", "Semiconductors"),
    "2303": ("United Microelectronics", "Semiconductors"),
    "2317": ("Hon Hai Precision Industry", "Electronics"),
    "2308": ("Delta Electronics", "Electronics"),
    "2382": ("Quanta Computer", "Electronics"),
    "2881": ("Fubon Financial Holding", "Financials"),
    "2882": ("Cathay Financial Holding", "Financials"),
    "2891": ("CTBC Financial Holding", "Financials"),
    "2603": ("Evergreen Marine", "Transportation"),
    "2618": ("EVA Airways", "Transportation"),
    "1216": ("Uni-President Enterprises", "Consumer Staples"),
    "2912": ("President Chain Store", "Consumer Staples"),
    "2412": ("Chunghwa Telecom", "Telecommunications"),
    "1101": ("Taiwan Cement", "Materials"),
}
DEFAULT_SYMBOLS = ("2330", "2454", "2303", "2317", "2308", "2382", "2881", "2882", "2891", "2603", "1216", "2412", "1101")
REQUIRED_FIELDS = {
    "Date", "Trade Volume", "Trade Value", "Opening Price", "Highest Price", "Lowest Price", "Closing Price",
    "Change", "Transaction", "Mark",
}


def _symbols() -> tuple[str, ...]:
    selected = os.getenv("RESEARCH_TWSE_HISTORY_SYMBOLS")
    if not selected:
        return DEFAULT_SYMBOLS
    tickers = tuple(dict.fromkeys(ticker.strip() for ticker in selected.split(",") if ticker.strip()))
    if not tickers or set(tickers) - ISSUERS.keys():
        raise ValueError(f"TWSE history requires symbols from the reviewed watchlist: {', '.join(ISSUERS)}")
    return tickers


def _month_windows(today: date, lookback_days: int):
    if month := os.getenv("RESEARCH_TWSE_HISTORY_MONTH"):
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise ValueError("RESEARCH_TWSE_HISTORY_MONTH must be YYYY-MM")
        first = date.fromisoformat(month + "-01")
        if not date(2010, 1, 1) <= first <= today:
            raise ValueError("TWSE history month must run from 2010-01 through the current month")
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        yield first, min(last, today)
        return
    start = today - timedelta(days=lookback_days - 1)
    cursor = today
    while cursor >= start:
        first = cursor.replace(day=1)
        yield max(first, start), cursor
        cursor = first - timedelta(days=1)


def _report_rows(symbol: str, first: date, last: date) -> Iterator[dict]:
    month = first.replace(day=1)
    params = {"date": month.strftime("%Y%m%d"), "stockNo": symbol, "response": "json"}
    payload = sources._json(REPORT, params)
    if not isinstance(payload, dict):
        raise sources.SourceError("TWSE monthly history expected a report object")
    if payload.get("stat") in {"No data!", "查無資料!", "很抱歉，沒有符合條件的資料!"}:
        return
    fields = payload.get("fields")
    rows = payload.get("data")
    title = str(payload.get("title") or "")
    if (payload.get("stat") != "OK" or not isinstance(fields, list) or not REQUIRED_FIELDS <= set(fields)
            or not isinstance(rows, list) or not re.search(fr"(?<!\d){symbol}(?!\d)", title)):
        raise sources.SourceError(f"TWSE {symbol} {month:%Y-%m}: invalid monthly report")
    if len(fields) != len(set(fields)) or len(rows) > 31:
        raise sources.SourceError(f"TWSE {symbol} {month:%Y-%m}: unexpected daily row schema")
    if payload.get("total") is not None and payload["total"] != len(rows):
        raise sources.SourceError(f"TWSE {symbol} {month:%Y-%m}: report row total mismatch")
    name, sector = ISSUERS[symbol]
    seen: set[date] = set()
    for values in rows:
        if not isinstance(values, list) or len(values) != len(fields):
            raise sources.SourceError(f"TWSE {symbol} {month:%Y-%m}: unexpected daily row")
        item = dict(zip(fields, values))
        trading_date = datetime.strptime(item["Date"], "%Y/%m/%d").date()
        if trading_date.replace(day=1) != month or trading_date in seen:
            raise sources.SourceError(f"TWSE {symbol} {month:%Y-%m}: invalid or duplicate trading date")
        seen.add(trading_date)
        if not first <= trading_date <= last:
            continue
        price = {key: sources._number(item[field]) for key, field in (
            ("open", "Opening Price"), ("high", "Highest Price"), ("low", "Lowest Price"), ("close", "Closing Price"),
        )}
        if any(value is None or value <= 0 for value in price.values()):
            continue  # Trade suspensions may have placeholder prices and no eligible bar.
        if not (price["low"] <= min(price["open"], price["close"]) <= max(price["open"], price["close"]) <= price["high"]):
            raise sources.SourceError(f"TWSE {symbol} {trading_date}: inconsistent OHLC range")
        volume = sources._number(item["Trade Volume"])
        if volume is None or volume < 0 or int(volume) != volume:
            raise sources.SourceError(f"TWSE {symbol} {trading_date}: invalid share volume")
        stamp = trading_date.isoformat()
        key = f"XTAI:{symbol}"
        yield sources._row(
            "quantitative", SOURCE, "bar", key, stamp, series_key=key, symbol=symbol, name=name, sector=sector,
            exchange="XTAI", country="TW", region="Asia", currency="TWD", unit="TWD", asset_class="equity",
            frequency="daily", value=price["close"], volume=int(volume), venue_timezone="Asia/Taipei",
            session_date=stamp, time_precision="day", time_basis="venue_session_date", price_basis="raw_unadjusted",
            corporate_action_marker=str(item["Mark"] or "").strip() or None,
            previous_price_comparable=not str(item["Change"] or "").startswith("X"),
            publisher="Taiwan Stock Exchange", url=f"{REPORT}?{urlencode({**params, 'response': 'html'})}", **price,
        )


def collect_equity_history(*, limit: int, lookback_days: int) -> Iterator[dict]:
    """Replay up to 550 calendar days, or one explicitly selected TWSE reporting month."""
    if not 1 <= limit <= 100_000 or not 1 <= lookback_days <= MAX_LOOKBACK_DAYS:
        raise ValueError(f"TWSE history requires limit 1–100000 and lookback 1–{MAX_LOOKBACK_DAYS} days")
    today = sources._now().astimezone(VENUE_TIMEZONE).date()
    symbols = _symbols()

    def reports():
        next_request = 0.0
        for first, last in _month_windows(today, lookback_days):
            for symbol in symbols:
                before = time.monotonic()
                if next_request > before:
                    time.sleep(next_request - before)
                next_request = time.monotonic() + REQUEST_INTERVAL_SECONDS
                yield from _report_rows(symbol, first, last)

    yield from islice(reports(), limit)
