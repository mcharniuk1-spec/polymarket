"""Collect a private research watchlist from Market History's free US daily preview."""

from __future__ import annotations

import json
import math
import os
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
from zoneinfo import ZoneInfo

from .polymarket_client import default_ssl_context
from .research_fundamentals import FOCUS


SOURCE = "keyless-us-equity"
BASE_URL = "https://getmarkethistory.com/api/v1/bars/stocks/us"
LICENSE_URL = "https://getmarkethistory.com/docs/terms"
MAX_LOOKBACK_DAYS = 730
MAX_BYTES = 1_048_576
NEW_YORK = ZoneInfo("America/New_York")
DATE_REQUEST_SECONDS = 31.0
PACE_LOCK = Lock()
_next_dated_request = 0.0


class MarketHistoryError(RuntimeError):
    """The documented preview was unavailable or returned incompatible data."""

    def __init__(self, message: str, *, status: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _number(value: object) -> float | None:
    if type(value) not in {int, float}:
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _equities() -> tuple[str, ...]:
    supplied = os.getenv("RESEARCH_PRIVATE_EQUITY_SYMBOLS", "").strip()
    if not supplied:
        return tuple(FOCUS)
    tickers = tuple(dict.fromkeys(symbol.strip().upper() for symbol in supplied.split(",")))
    if not all(ticker in FOCUS for ticker in tickers):
        raise ValueError("RESEARCH_PRIVATE_EQUITY_SYMBOLS must contain only registered issuer focus tickers")
    return tickers


def _pace_dated_request() -> None:
    global _next_dated_request
    with PACE_LOCK:
        delay = _next_dated_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _next_dated_request = time.monotonic() + DATE_REQUEST_SECONDS


def _retry_after(value: str) -> int | None:
    if len(value) <= 8 and value.isascii() and value.isdecimal():
        return int(value)
    try:
        expires = parsedate_to_datetime(value)
        if expires.tzinfo is not None:
            return max(0, math.ceil((expires - datetime.now(timezone.utc)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _fetch(url: str, *, dated: bool) -> tuple[bytes, dict]:
    if dated:
        _pace_dated_request()
    request = Request(url, headers={"User-Agent": "Polymarket research collector (github.com/mcharniuk1-spec/polymarket)"})
    opener = build_opener(NoRedirect(), HTTPSHandler(context=default_ssl_context()))
    try:
        with opener.open(request, timeout=15) as response:
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise MarketHistoryError("Market History preview exceeded its response budget")
            headers = dict(response.headers.items())
    except HTTPError as exc:
        cooldown = _retry_after(exc.headers.get("Retry-After", "")) if exc.headers else None
        exc.close()
        message = f"Market History preview returned HTTP {exc.code}"
        if cooldown is not None:
            message += f"; Retry-After {cooldown}s"
        raise MarketHistoryError(message, status=exc.code, retry_after=cooldown) from None
    except (TimeoutError, URLError, OSError):
        raise MarketHistoryError("Market History preview connection failed") from None
    return body, {name.casefold(): value for name, value in headers.items()}


def _parse(body: bytes, headers: dict, symbol: str, since: date, through: date) -> list[dict]:
    if headers.get("x-feed", "").casefold() != "consolidated" or headers.get("x-hours", "").casefold() != "regular":
        raise MarketHistoryError("Market History did not confirm consolidated regular-session coverage")
    records, count = {}, 0
    try:
        for line in body.splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ValueError
            count += 1
            observed = _timestamp(item.get("timestamp"))
            session = observed.astimezone(NEW_YORK).date() if observed else None
            if (not session or not since <= session <= through or item.get("symbol") != symbol
                    or item.get("is_gap") is not False):
                continue
            identifier = item.get("symbol_id")
            if type(identifier) is not int or identifier <= 0:
                continue
            prices = {field: _number(item.get(field)) for field in ("open", "high", "low", "close", "volume")}
            low, high, opening, closing, volume = (prices[field] for field in ("low", "high", "open", "close", "volume"))
            if (any(value is None for value in prices.values()) or not 0 < low <= min(opening, closing) <= max(opening, closing) <= high or volume < 0):
                continue
            data = {**prices, "symbol_id": identifier, "provider_bar_timestamp": observed.isoformat()}
            if session in records and records[session] != data:
                raise MarketHistoryError("Market History returned conflicting prices for one session")
            records[session] = data
        if int(headers.get("x-row-count", count)) != count:
            raise MarketHistoryError("Market History response row count disagrees with its header")
    except (ValueError, UnicodeError, TypeError):
        raise MarketHistoryError("Market History response is not a valid JSON Lines preview") from None
    if len({item["symbol_id"] for item in records.values()}) > 1:
        raise MarketHistoryError("Market History returned multiple issuer identifiers for one symbol")
    return [{**record, "session_date": day.isoformat()} for day, record in sorted(records.items())]


def _bars(symbol: str, since: date, through: date, *, dated: bool) -> list[dict]:
    endpoint = f"{BASE_URL}/{symbol}/1d"
    query = {"start": since.isoformat(), "end": through.isoformat()} if dated else {}
    rows = {}
    visited = set()
    for _ in range(10):
        url = f"{endpoint}?{urlencode(query)}" if query else endpoint
        body, headers = _fetch(url, dated=dated)
        for bar in _parse(body, headers, symbol, since, through):
            session = bar["session_date"]
            if session in rows and rows[session] != bar:
                raise MarketHistoryError("Market History pages disagree on a session")
            rows[session] = bar
        cursor = headers.get("x-next-cursor") if dated else None
        if not cursor:
            if len({bar["symbol_id"] for bar in rows.values()}) > 1:
                raise MarketHistoryError("Market History pages disagree on issuer identity")
            return [rows[session] for session in sorted(rows)]
        if cursor in visited:
            raise MarketHistoryError("Market History repeated a pagination cursor")
        visited.add(cursor)
        query["cursor"] = cursor
    raise MarketHistoryError("Market History preview exceeded its page budget")


def collect_equity(*, limit: int, lookback_days: int):
    """Yield raw daily bars for internal research. Regular session dates are in New York."""
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    if type(lookback_days) is not int or not 1 <= lookback_days <= MAX_LOOKBACK_DAYS:
        raise ValueError(f"lookback_days must be between 1 and {MAX_LOOKBACK_DAYS}")
    now = datetime.now(NEW_YORK)
    # The latest same-day preview can contain an in-progress bar even after a delayed close.
    through = now.date() - timedelta(days=1)
    since = now.date() - timedelta(days=lookback_days)
    dated = lookback_days > 130
    tickers = _equities()[:limit]
    per_ticker, remainder = divmod(limit, len(tickers))
    for index, ticker in enumerate(tickers):
        _, name, sector = FOCUS[ticker]
        bars = _bars(ticker, since, through, dated=dated)
        for bar in bars[-(per_ticker + (index < remainder)):]:
            yield {
                "domain": "quantitative", "source": SOURCE, "kind": "bar", "key": ticker,
                "observed_at": bar["session_date"],
                "data": {**bar, "series_key": ticker, "symbol": ticker,
                         "name": name, "sector": sector, "region": "North America", "country": "US",
                         "currency": "USD", "unit": "USD", "asset_class": "equity", "frequency": "daily",
                         "value": bar["close"], "price_basis": "raw_unadjusted", "adjustment": "none",
                         "adjusted_close": None, "corporate_actions_verified": False,
                         "time_basis": "venue_session_date", "time_precision": "day",
                         "feed": "consolidated", "session": "regular", "publisher": "Market History",
                         "distribution": "private_internal_only", "license_url": LICENSE_URL,
                         "url": f"{BASE_URL}/{ticker}/1d"},
            }
