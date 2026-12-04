"""Dated cash-equity price reports from the Taiwan and Bombay stock exchanges."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterator
from datetime import date, timedelta
from itertools import islice
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import research_sources as sources


TWSE_SOURCE = "twse-daily-market-history"
BSE_SOURCE = "bse-daily-market-history"
LISTING_HISTORY_SOURCES = (TWSE_SOURCE, BSE_SOURCE)
TWSE_REPORT = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TWSE_CLASSIFICATION = "https://twse-regulation.twse.com.tw/m/en/LawContent.aspx?FID=FL033103"
TWSE_PRODUCT = "https://twse-regulation.twse.com.tw/m/en/LawContent.aspx?FID=FL007129"
BSE_REPORT = "https://www.bseindia.com/download/BhavCopy/Equity"
BSE_CLASSIFICATION = "https://www.bseindia.com/downloads/About/file/Criteria_for_Group_A.pdf"
BSE_PRODUCT = "https://marketdata.bseindia.com/"
REQUEST_INTERVAL = 2.1
MAX_DAYS = 366

TWSE_COLUMNS = ("證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌(+/-)")
BSE_COLUMNS = ("TradDt", "BizDt", "Sgmt", "Src", "FinInstrmTp", "FinInstrmId", "ISIN", "TckrSymb", "SctySrs",
               "FinInstrmNm", "OpnPric", "HghPric", "LwPric", "ClsPric", "LastPric", "PrvsClsgPric", "TtlTradgVol",
               "TtlTrfVal", "TtlNbOfTxsExctd", "SsnId", "Rmks")
BSE_EQUITY_GROUPS = {"A", "B", "T", "Z", "X", "XT", "M", "MT", "MS", "TS"}


def _positive_bars(open_, high, low, close):
    fields = {key: sources._number(value) for key, value in (("open", open_), ("high", high), ("low", low), ("close", close))}
    return fields if all(value is not None and value > 0 for value in fields.values()) else None


def _whole_number(value):
    value = sources._number(value)
    if value is not None and value >= 0 and value == int(value):
        return int(value)
    return None


def _bar(source, day, exchange, symbol, name, country, currency, timezone, url, product_url, publisher, prices, **fields):
    key = f"{exchange}:{fields['venue_security_id']}"
    stamp = day.isoformat()
    return sources._row("quantitative", source, "bar", key, stamp, series_key=key, symbol=symbol, name=name, exchange=exchange,
                        country=country, region="Asia", currency=currency, unit=currency, asset_class="equity",
                        frequency="daily", venue_timezone=timezone, session_date=stamp, time_precision="day",
                        time_basis="venue_session_date", price_basis="raw_unadjusted", value=prices["close"],
                        membership_basis="observed_in_session_report", session_coverage="weekday_reports",
                        publication_precision="unknown", distribution="exchange_license_review",
                        publisher=publisher, url=url, provider_terms_reference=product_url, **prices, **fields)


def _twse_day(day: date, select: set[str]):
    params = {"date": day.strftime("%Y%m%d"), "type": "ALLBUT0999", "response": "json"}
    payload = sources._json(TWSE_REPORT, params)
    if not isinstance(payload, dict):
        raise sources.SourceError("TWSE daily quotes expected a report object")
    if payload.get("stat") in {"No data!", "查無資料!", "很抱歉，沒有符合條件的資料!"}:
        return
    if payload.get("stat") != "OK" or payload.get("date") != params["date"] or not isinstance(payload.get("tables"), list):
        raise sources.SourceError(f"TWSE daily quotes did not identify requested session {day}")
    matched = [table for table in payload["tables"] if set(TWSE_COLUMNS) <= set(table.get("fields") or ())]
    if len(matched) != 1 or not isinstance(matched[0].get("data"), list):
        raise sources.SourceError(f"TWSE {day}: unexpected cash quote table")
    table = matched[0]
    fields = table["fields"]
    if len(fields) != len(set(fields)) or len(table["data"]) > 10_000:
        raise sources.SourceError(f"TWSE {day}: quote table exceeds schema budget")
    url = f"{TWSE_REPORT}?{urlencode({**params, 'response': 'html'})}"
    for columns in table["data"]:
        if not isinstance(columns, list) or len(columns) != len(fields):
            raise sources.SourceError(f"TWSE {day}: malformed quote row")
        row = dict(zip(fields, columns))
        symbol = str(row["證券代號"]).strip()
        name = str(row["證券名稱"]).strip()
        if not re.fullmatch(r"[1-9]\d{3}", symbol) or re.search(r"[-–－]DR\s*$", name, re.IGNORECASE):
            continue
        if select and symbol not in select:
            continue
        volume = _whole_number(row["成交股數"])
        prices = _positive_bars(row["開盤價"], row["最高價"], row["最低價"], row["收盤價"])
        if volume is None or volume == 0 or prices is None:
            continue
        if not prices["low"] <= prices["open"] <= prices["high"]:
            raise sources.SourceError(f"TWSE {day} {symbol}: opening price outside venue range")
        direction = sources._text_markup(str(row["漲跌(+/-)"])).strip()
        yield _bar(TWSE_SOURCE, day, "XTAI", symbol, name or symbol, "TW", "TWD", "Asia/Taipei", url, TWSE_PRODUCT,
                   "Taiwan Stock Exchange", prices, venue_security_id=symbol,
                   instrument_classification="four_digit_stock_code", classification_source_url=TWSE_CLASSIFICATION,
                   volume=volume, volume_unit="shares", trade_value=sources._number(row["成交金額"]),
                   trade_count=_whole_number(row["成交筆數"]), previous_price_comparable=False if "X" in direction.upper() else None,
                   official_close_outside_trade_range=not prices["low"] <= prices["close"] <= prices["high"])


def _bse_day(day: date, select: set[str]):
    stamp = day.isoformat()
    url = f"{BSE_REPORT}/BhavCopy_BSE_CM_0_0_0_{day:%Y%m%d}_F_0000.CSV"
    try:
        payload = sources._get(url)
    except sources.SourceError as exc:
        if "HTTP 404" in str(exc):
            return
        raise
    # BSE serves its application shell for dates whose file does not exist.
    if (payload.lstrip().lower().startswith(b"<!doctype html") and b"data-critters-container" in payload[:600]
            and b"LIVE Stock/Share Market" in payload[:600]):
        return
    summary = sources._csv(payload)
    if not set(BSE_COLUMNS) <= set(summary.fieldnames or ()) or len(summary.fieldnames) != len(set(summary.fieldnames)):
        raise sources.SourceError(f"BSE {day}: expected an official UDiFF cash CSV")
    for row in summary:
        if row["TradDt"] != stamp or row["Sgmt"] != "CM" or row["Src"] != "BSE":
            raise sources.SourceError(f"BSE cash report did not identify requested session {day}")
        instrument = row["FinInstrmId"].strip()
        isin = row["ISIN"].strip()
        symbol = row["TckrSymb"].strip().upper()
        group = row["SctySrs"].strip()
        if (row["FinInstrmTp"] != "STK" or group not in BSE_EQUITY_GROUPS or not re.fullmatch(r"INE[A-Z0-9]{9}", isin)
                or not re.fullmatch(r"\d{6}", instrument) or not symbol or symbol.endswith("#")):
            continue
        if select and symbol not in select and instrument not in select:
            continue
        prices = _positive_bars(row["OpnPric"], row["HghPric"], row["LwPric"], row["ClsPric"])
        volume = _whole_number(row["TtlTradgVol"])
        if prices is None or volume is None or volume == 0:
            continue
        if not prices["low"] <= prices["open"] <= prices["high"]:
            raise sources.SourceError(f"BSE {day} {instrument}: opening price outside venue range")
        name = row["FinInstrmNm"].strip() or symbol
        yield _bar(BSE_SOURCE, day, "XBOM", symbol, name, "IN", "INR", "Asia/Kolkata", url, BSE_PRODUCT, "BSE Limited", prices,
                   venue_security_id=instrument, isin=isin, security_group=group, session_code=row["SsnId"],
                   instrument_classification="bse_cash_stock_series_and_isin", classification_source_url=BSE_CLASSIFICATION,
                   volume=volume, volume_unit="shares", trade_value=sources._number(row["TtlTrfVal"]),
                   trade_count=_whole_number(row["TtlNbOfTxsExctd"]), previous_close=sources._number(row["PrvsClsgPric"]),
                   last_trade_price=sources._number(row["LastPric"]), venue_remarks=row["Rmks"].strip() or None,
                   official_close_outside_trade_range=not prices["low"] <= prices["close"] <= prices["high"])


def _unique(rows, day):
    observed = {}
    for row in rows:
        prior = observed.get(row["key"])
        if prior is not None and prior != row:
            raise sources.SourceError(f"Cash report has conflicting row for {row['key']} on {day}")
        observed[row["key"]] = row
    return sorted(observed.values(), key=lambda row: (-(row["data"]["trade_value"] or 0), row["key"]))


def collect_listing_history(source: str, *, limit: int, lookback_days: int) -> Iterator[dict]:
    """Replay bounded weekday sessions. Optional environment selectors control the end date and tickers."""
    adapters = {TWSE_SOURCE: (_twse_day, "Asia/Taipei", date(2004, 2, 11)),
                BSE_SOURCE: (_bse_day, "Asia/Kolkata", date(2024, 7, 8))}
    if source not in adapters or not 1 <= limit <= 100_000 or not 1 <= lookback_days <= MAX_DAYS:
        raise ValueError(f"Expected a listed history source, limit 1–100000, and lookback 1–{MAX_DAYS}")
    provider, zone, first = adapters[source]
    last_complete = sources._now().astimezone(ZoneInfo(zone)).date() - timedelta(days=1)
    selected_day = os.getenv("RESEARCH_LISTING_HISTORY_END")
    end = date.fromisoformat(selected_day) if selected_day else last_complete
    if not first <= end <= last_complete:
        raise ValueError("History end must be a supported completed venue date")
    selected = os.getenv("RESEARCH_LISTING_HISTORY_SYMBOLS", "")
    symbols = {symbol.strip().upper() for symbol in selected.split(",") if symbol.strip()}
    if any(not re.fullmatch(r"[A-Z0-9._&-]{1,25}", symbol) for symbol in symbols):
        raise ValueError("Provide comma-separated venue symbols or BSE security IDs")
    start = max(first, end - timedelta(days=lookback_days - 1))

    def series():
        cursor = end
        next_request = 0.0
        while cursor >= start:
            if cursor.weekday() < 5:
                wait = next_request - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                next_request = time.monotonic() + REQUEST_INTERVAL
                yield from _unique(provider(cursor, symbols), cursor)
            cursor -= timedelta(days=1)

    yield from islice(series(), limit)
