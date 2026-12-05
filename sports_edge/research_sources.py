"""Bounded, read-only adapters for the three research datasets."""
from __future__ import annotations

import csv
import gzip
import hashlib
import html
import io
import json
import math
import os
import re
import time
import zipfile
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from itertools import islice, zip_longest
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .polymarket_client import default_ssl_context, parse_polymarket_list


GAMMA = "https://gamma-api.polymarket.com"
POLYMARKET_DATA = "https://data-api.polymarket.com/v2"
KALSHI = "https://external-api.kalshi.com/trade-api/v2"
USER_AGENT = "Polymarket research collector (github.com/mcharniuk1-spec/polymarket)"
CONFIG = Path(__file__).resolve().parents[1] / "config" / "research-sources.json"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_WORKSHEET_BYTES = 32 * 1024 * 1024


class SourceError(RuntimeError):
    """The provider returned an unavailable or unexpected response."""


@lru_cache(maxsize=1)
def _config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _ssl():
    return default_ssl_context()


def _get(url: str, query=None, *, user_agent: str = USER_AGENT) -> bytes:
    if query:
        url = f"{url}?{urlencode(query, doseq=True)}"
    host = urlsplit(url).hostname
    request = Request(url, headers={"User-Agent": user_agent, "Accept-Encoding": "gzip"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=8, context=_ssl()) as response:
                stream = gzip.GzipFile(fileobj=response) if response.headers.get("Content-Encoding") == "gzip" else response
                payload = stream.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise SourceError(f"{host}: response exceeds byte budget")
            return payload
        except HTTPError as exc:
            retryable = exc.code in {408, 429, 500, 502, 503, 504}
            if attempt or not retryable:
                detail = ""
                if host in {"gamma-api.polymarket.com", "data-api.polymarket.com"} and exc.code in {400, 422}:
                    try:
                        message = json.loads(exc.read(4096)).get("error", "")
                        if isinstance(message, str):
                            detail = " " + re.sub(r"[^a-zA-Z0-9 _.,:=-]", "", message)[:140]
                    except (ValueError, AttributeError, OSError):
                        pass
                raise SourceError(f"{host} {urlsplit(url).path}: HTTP {exc.code}{detail}") from exc
            retry_after = exc.headers.get("Retry-After", "")
            if retry_after and (not retry_after.isdigit() or int(retry_after) > 5):
                raise SourceError(f"{host}: HTTP {exc.code}; retry after provider cooldown") from exc
            time.sleep(int(retry_after) if retry_after else 1)
        except (URLError, TimeoutError, OSError, EOFError) as exc:
            if attempt:
                reason = exc.reason if isinstance(exc, URLError) else exc
                detail = "request timed out" if isinstance(reason, TimeoutError) else "connection failed"
                raise SourceError(f"{host}: {detail}") from exc
    raise AssertionError("unreachable")


def _json(url: str, query=None) -> Any:
    try:
        return json.loads(_get(url, query))
    except (ValueError, UnicodeError) as exc:
        raise SourceError(f"{urlsplit(url).hostname}: expected JSON") from exc


def _csv(payload: bytes, *, delimiter: str = ",") -> csv.DictReader:
    return csv.DictReader(io.StringIO(payload.decode("utf-8-sig")), delimiter=delimiter, skipinitialspace=True)


def _xml(payload: bytes) -> ET.Element:
    # Feeds have no need for document type or entity declarations.
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", payload, flags=re.IGNORECASE):
        raise SourceError("unexpected XML declarations")
    return ET.fromstring(payload)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _number(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", ""))
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


def _probability(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and 0 <= number <= 1 else None


def _timestamp(value: str) -> datetime | None:
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            timestamp = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
    if timestamp.tzinfo is None:
        return None
    return timestamp.astimezone(timezone.utc)


def _row(domain: str, source: str, kind: str, key: str, observed_at: str, **data) -> dict:
    return {"domain": domain, "source": source, "kind": kind, "key": key, "observed_at": observed_at, "data": data}


def _interleave(iterables: Iterable[Iterable[dict]]) -> Iterator[dict]:
    for group in zip_longest(*iterables):
        yield from (row for row in group if row is not None)


def _page_items(url: str, params: dict, items: str, next_cursor: str, cursor_arg: str, max_pages: int):
    cursors = set()
    params = params.copy()
    for _ in range(max_pages):
        payload = _json(url, params)
        if not isinstance(payload, dict) or not isinstance(payload.get(items), list):
            raise SourceError(f"expected {items} array")
        yield from payload[items]
        cursor = payload.get(next_cursor)
        if not cursor:
            return
        if cursor in cursors:
            raise SourceError(f"{items}: repeated pagination cursor")
        cursors.add(cursor)
        params[cursor_arg] = cursor


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _get_child_text(item: ET.Element, *names: str) -> str:
    for name in names:
        for child in item:
            if _local_name(child.tag) == name and child.text:
                return child.text.strip()
    return ""


def _is_web_link(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in {"http", "https"} and bool(parts.hostname) and parts.username is None


def _text_markup(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value)).split())


def _rss(source: str, limit: int, lookback_days: int, now: datetime):
    publisher, endpoint, region, country, language = _config()["feeds"][source]
    fallback = _config().get("feed_fallback_sites", {}).get(source)
    indexed = False
    try:
        document = _xml(_get(endpoint))
        if _local_name(document.tag) not in {"rss", "rdf", "feed"}:
            raise SourceError("expected RSS, RDF or Atom feed")
    except SourceError:
        if not fallback:
            raise
        endpoint = "https://news.google.com/rss/search?" + urlencode({
            "q": f"site:{fallback} when:14d", "hl": "en-US", "gl": "US", "ceid": "US:en",
        })
        document = _xml(_get(endpoint))
        if _local_name(document.tag) != "rss":
            raise SourceError("secondary news index did not return RSS")
        indexed = True
    cutoff = now - timedelta(days=lookback_days)
    articles: dict[str, dict] = {}
    for item in document.iter():
        if _local_name(item.tag) not in {"item", "entry"}:
            continue
        title = _text_markup(_get_child_text(item, "title"))
        pubdate = _get_child_text(item, "pubdate", "published", "date")
        publication = _timestamp(pubdate) if pubdate else None
        timestamp = publication or _timestamp(_get_child_text(item, "updated"))
        url = _get_child_text(item, "link")
        if not url:
            url = next((child.attrib.get("href", "") for child in item
                        if _local_name(child.tag) == "link" and child.attrib.get("rel", "alternate") == "alternate"), "")
        if not title or timestamp is None or not cutoff <= timestamp <= now or not _is_web_link(url):
            continue
        if indexed:
            origin = next((child.attrib.get("url", "") for child in item if _local_name(child.tag) == "source"), "")
            host = urlsplit(origin).hostname or ""
            if host != fallback and not host.endswith("." + fallback):
                continue
        key = hashlib.sha256(url.encode()).hexdigest()
        article_publisher = _get_child_text(item, "source") or publisher
        # Retain short publisher feed descriptions, never scrape the linked article.
        summary = "" if indexed or source.endswith("-index") else _text_markup(_get_child_text(item, "description", "summary"))[:260]
        articles[key] = _row("news", source, "article", key, timestamp.isoformat(), title=title[:350], url=url,
                             summary=summary, publisher=article_publisher, region=region, country=country,
                             language=language, feed_url=endpoint, collection_method="public_news_index" if indexed else "publisher_feed",
                             published_at=publication.isoformat() if publication else None, time_precision="timestamp",
                             published_at_verified=False if indexed else None,
                             time_basis="secondary_index" if indexed else "feed_publication" if publication else "feed_update")
    yield from sorted(articles.values(), key=lambda row: row["observed_at"], reverse=True)[:limit]


def _fred_documents(payload: bytes) -> list[bytes]:
    if not payload.startswith(b"PK\x03\x04"):
        return [payload]
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        entries = [item for item in archive.infolist() if item.filename.lower().endswith(".csv")]
        if not entries or sum(item.file_size for item in entries) > MAX_RESPONSE_BYTES:
            raise SourceError("FRED archive lacks bounded CSV data")
        return [archive.read(item) for item in entries]


def _fred(source: str, limit: int, lookback_days: int, now: datetime):
    metadata = _config()[source]
    identifiers = list(metadata)
    cutoff = (now - timedelta(days=lookback_days)).date().isoformat()
    today = now.date().isoformat()
    series: dict[str, list[dict]] = {identifier: [] for identifier in identifiers}
    for start in range(0, len(identifiers), 8):
        batch = identifiers[start:start + 8]
        endpoint = "https://fred.stlouisfed.org/graph/fredgraph.csv"
        try:
            documents = _fred_documents(_get(endpoint, {"id": ",".join(batch), "cosd": cutoff}))
        except SourceError as exc:
            if "HTTP 404" not in str(exc) or len(batch) == 1:
                raise
            # FRED occasionally declines a multi-series historical export while accepting each series.
            documents = [document for identifier in batch for document in
                         _fred_documents(_get(endpoint, {"id": identifier, "cosd": cutoff}))]
        seen_columns: set[str] = set()
        for document in documents:
            reader = _csv(document)
            fields = reader.fieldnames or []
            if not fields or fields[0].lower() not in {"observation_date", "date"}:
                raise SourceError("FRED response lacks a date column")
            columns = set(fields[1:]) & set(batch)
            seen_columns.update(columns)
            for record in reader:
                day = record.get(fields[0], "")
                if not cutoff <= day <= today:
                    continue
                for identifier in columns:
                    value = _number(record.get(identifier))
                    if value is not None:
                        name, region, sector, unit, frequency = metadata[identifier]
                        series[identifier].append(_row("quantitative", source, "series", identifier, day, value=value,
                            name=name, series_key=identifier, region=region, sector=sector, unit=unit, frequency=frequency,
                            url=f"https://fred.stlouisfed.org/series/{identifier}", vintage="latest_revision",
                            asset_class="index" if sector == "Benchmarks" else None,
                            **({"country": "USA", "publisher": "U.S. Bureau of Economic Analysis",
                               "time_basis": "reference_period", "historical_publication_time": False,
                               "measure": "corporate_profits", "method_url": "https://www.bea.gov/data/income-saving/corporate-profits"}
                              if source == "bea-sector-profits" else {})))
        if seen_columns != set(batch):
            raise SourceError("FRED response lacks requested series: " + ", ".join(sorted(set(batch) - seen_columns)))
    yield from islice(_interleave(reversed(values) for values in series.values()), limit)


def _world_bank(source: str, limit: int, lookback_days: int, now: datetime):
    first_year = max(1960, (now - timedelta(days=lookback_days)).year - 1)
    metadata = _config()["world_bank"]

    def series(indicator, fields):
        name, sector, unit = fields
        endpoint = f"https://api.worldbank.org/v2/en/indicator/{indicator}"
        payload = _get(endpoint, {"downloadformat": "csv"})
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entries = archive.infolist()
            observations = next((entry for entry in entries if Path(entry.filename).name.startswith("API_")), None)
            names = next((entry for entry in entries if Path(entry.filename).name.startswith("Metadata_Country_")), None)
            if not observations or not names or observations.file_size + names.file_size > MAX_RESPONSE_BYTES:
                raise SourceError(f"World Bank {indicator}: missing bounded data and metadata files")
            territories = {item["Country Code"]: item for item in _csv(archive.read(names)) if item["Region"].strip()}
            data = archive.read(observations).decode("utf-8-sig").splitlines()
        first_row = next((index for index, line in enumerate(data) if line.startswith('"Country Name","Country Code"')), None)
        if first_row is None:
            raise SourceError(f"World Bank {indicator}: unknown observation columns")
        data_rows = list(csv.DictReader(data[first_row:]))
        for year in range(now.year, first_year - 1, -1):
            for item in data_rows:
                country_code = item["Country Code"]
                country = territories.get(country_code)
                value = _number(item.get(str(year)))
                if not country or value is None:
                    continue
                key = f"{country_code}:{indicator}"
                yield _row("quantitative", source, "series", key, f"{year:04d}-01-01", value=value,
                           name=f"{item['Country Name']} {name}", series_key=key, region=country["Region"].strip(),
                           sector=sector, unit=unit, frequency="annual", country=country_code,
                           period=str(year), vintage="latest_revision", license="CC BY 4.0",
                           url=f"https://data.worldbank.org/indicator/{indicator}?locations={country_code}")

    yield from islice(_interleave(series(indicator, details) for indicator, details in metadata.items()), limit)


def _nasdaq(source: str, limit: int, _lookback_days: int, now: datetime):
    exchanges = {"A": "XASE", "N": "XNYS", "P": "ARCX", "Z": "BATS", "V": "IEXG", "F": "XTXS"}
    streams = []
    for filename, symbol_field in (("nasdaqlisted.txt", "Symbol"), ("otherlisted.txt", "ACT Symbol")):
        endpoint = f"https://www.nasdaqtrader.com/dynamic/SymDir/{filename}"
        data = _csv(_get(endpoint), delimiter="|")
        if symbol_field not in (data.fieldnames or []):
            raise SourceError(f"Nasdaq Trader {filename}: unexpected directory format")
        rows = []
        for item in data:
            symbol, name = item[symbol_field], item.get("Security Name")
            if not symbol or not name or item.get("Test Issue") != "N":
                continue
            exchange = "XNAS" if symbol_field == "Symbol" else exchanges.get(item.get("Exchange"), item.get("Exchange"))
            key = f"{exchange}:{symbol}"
            rows.append(_row("quantitative", source, "instrument", key, now.date().isoformat(), symbol=symbol,
                             name=name, exchange=exchange, region="North America", country="US", currency="USD",
                             etf=item.get("ETF") == "Y", market_tier=item.get("Market Category"), url=endpoint))
        streams.append(rows)
    yield from islice(_interleave(streams), limit)


def _europe(source: str, limit: int, _lookback_days: int, now: datetime):
    endpoint = "https://www.data.gouv.fr/api/1/datasets/r/828f5565-207b-4031-8ca8-e68939b4f6c1"
    with zipfile.ZipFile(io.BytesIO(_get(endpoint))) as archive:
        filename = next((item for item in archive.infolist() if item.filename.endswith("/societe_cotee.csv")), None)
        if filename is None or filename.file_size > MAX_RESPONSE_BYTES:
            raise SourceError("TempoGéo listing archive lacks bounded company table")
        reader = _csv(archive.read(filename), delimiter=";")
        if not {"id_societe", "nom", "cotee_ue_eee", "mic_principal"} <= set(reader.fieldnames or ()):
            raise SourceError("TempoGéo company table has unexpected columns")
        count = 0
        for item in reader:
            if item["cotee_ue_eee"].lower() not in {"1", "oui", "true", "yes", "vrai"}:
                continue
            symbol = item["ticker_principal"] or item["isin_principal"] or item["lei"]
            yield _row("quantitative", source, "instrument", item["id_societe"], now.date().isoformat(),
                       symbol=symbol, name=item["nom"], region="Europe", country=item["pays_siege"],
                       exchange=item["mic_principal"], lei=item["lei"], isin=item["isin_principal"],
                       markets=item["liste_mic"].split(","), publisher="TempoGéo", license="Licence Ouverte 2.0",
                       url="https://www.data.gouv.fr/datasets/liste-de-societes-cotees-en-europe-et-aux-etats-unis")
            count += 1
            if count == limit:
                return


def _xlsx_first_sheet(payload: bytes) -> Iterator[dict[str, str]]:
    """Read text and numeric cells from a provider's first published worksheet."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = {entry.filename: entry for entry in archive.infolist()}

        def read_document(name):
            info = names[name]
            if info.file_size > MAX_WORKSHEET_BYTES:
                raise SourceError("listing worksheet exceeds XML byte budget")
            return _xml(archive.read(info))

        text_name = "xl/sharedStrings.xml"
        strings = []
        if text_name in names:
            strings = ["".join(text.text or "" for text in item.findall(".//{*}t")) for item in read_document(text_name)]
        sheet = read_document("xl/worksheets/sheet1.xml")
    for row in sheet.findall(".//{*}row"):
        cells = {}
        for cell in row:
            column = re.sub(r"\d+$", "", cell.attrib.get("r", ""))
            value = cell.findtext("{*}v") or ""
            if cell.attrib.get("t") == "s" and value:
                value = strings[int(value)]
            elif cell.attrib.get("t") == "inlineStr":
                value = "".join(text.text or "" for text in cell.findall(".//{*}t"))
            if column and value.strip():
                cells[column] = value.strip()
        if cells:
            yield cells


def _jpx(source: str, limit: int, _lookback_days: int, _now: datetime):
    endpoint = "https://www.jpx.co.jp/english/markets/statistics-equities/misc/tvdivq0000001vg2-att/data_e.xlsx"
    sheet = _xlsx_first_sheet(_get(endpoint))
    header = next(sheet, {})
    if (header.get("A"), header.get("B"), header.get("C"), header.get("D")) != (
        "Effective Date", "Local Code", "Name (English)", "Section/Products",
    ):
        raise SourceError("Tokyo Stock Exchange workbook has unexpected columns")
    for record in islice(sheet, limit):
        if not record.get("A") or not record.get("B") or not record.get("C"):
            continue
        day = datetime.strptime(record["A"], "%Y%m%d").date().isoformat()
        segment = record.get("D", "")
        sector = record.get("F")
        symbol = record["B"]
        yield _row("quantitative", source, "instrument", f"XTKS:{symbol}", day, symbol=symbol, name=record["C"],
                   sector=sector if sector != "-" else None, exchange="XTKS", currency="JPY", region="Asia",
                   country="JP", segment=segment, etf="ETF" in segment,
                   url="https://www.jpx.co.jp/english/markets/statistics-equities/misc/01.html")


def _hkex(source: str, limit: int, _lookback_days: int, _now: datetime):
    url = "https://www.hkex.com.hk/Services/Trading/Securities/Securities-Lists?sc_lang=en"
    endpoint = "https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx"
    sheet = _xlsx_first_sheet(_get(endpoint))
    updated = None
    for record in islice(sheet, 8):
        updated = updated or re.search(r"Updated as at (\d{2}/\d{2}/\d{4})", record.get("A", ""))
        if (record.get("A"), record.get("B"), record.get("C")) == ("Stock Code", "Name of Securities", "Category"):
            break
    else:
        raise SourceError("Hong Kong Exchange workbook has unexpected columns")
    if updated is None:
        raise SourceError("Hong Kong Exchange workbook has no effective date")
    day = datetime.strptime(updated[1], "%d/%m/%Y").date().isoformat()
    equities = (record for record in sheet if record.get("C") == "Equity" and record.get("A") and record.get("B"))
    for record in islice(equities, limit):
        symbol = record["A"]
        yield _row("quantitative", source, "instrument", f"XHKG:{symbol}", day, symbol=symbol, name=record["B"],
                   segment=record.get("D"), isin=record.get("F"), exchange="XHKG", currency=record.get("Q"),
                   region="Asia", country="HK", url=url)


def _twse(source: str, limit: int, _lookback_days: int, now: datetime):
    endpoint = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
    rows = _json(endpoint)
    if not isinstance(rows, list) or (rows and "公司代號" not in rows[0]):
        raise SourceError("TWSE listed company response has unexpected columns")
    for item in rows[:limit]:
        symbol = item["公司代號"]
        listing_date = None
        if match := re.fullmatch(r"(\d{3,4})[./-]?(\d{2})[./-]?(\d{2})", str(item.get("上市日期") or "").strip()):
            year, month, day = map(int, match.groups())
            try:
                listed = datetime(year if year >= 1900 else year + 1911, month, day).date()
                if listed <= now.date():
                    listing_date = listed.isoformat()
            except ValueError:
                pass
        yield _row("quantitative", source, "instrument", f"XTAI:{symbol}", now.date().isoformat(),
                   symbol=symbol, name=item["公司名稱"], aliases=[item["公司簡稱"], item.get("英文簡稱", "")],
                   chief_executive=item.get("總經理"), chair=item.get("董事長"), sector=f"TWSE:{item['產業別']}",
                   exchange="XTAI", country="TW", currency="TWD", region="Asia", listing_date=listing_date, url=endpoint)


def _sp500(source: str, limit: int, _lookback_days: int, now: datetime):
    endpoint = "https://datahub.io/core/s-and-p-500-companies/_r/-/data/constituents.csv"
    reader = _csv(_get(endpoint))
    if not {"Symbol", "Security", "GICS Sector", "CIK"} <= set(reader.fieldnames or ()):
        raise SourceError("S&P 500 constituents data has unexpected columns")
    for item in islice(reader, limit):
        yield _row("quantitative", source, "instrument", item["Symbol"], now.date().isoformat(),
                   symbol=item["Symbol"], name=item["Security"], sector=item["GICS Sector"],
                   industry=item["GICS Sub-Industry"], cik=item["CIK"], index="S&P 500", region="North America",
                   country="US", currency="USD", publisher="DataHub Core", url=endpoint)


def _twse_bars(source: str, limit: int, _lookback_days: int, _now: datetime):
    endpoint = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    items = _json(endpoint)
    if not isinstance(items, list) or (items and "ClosingPrice" not in items[0]):
        raise SourceError("TWSE daily trading response has unexpected columns")
    for item in islice(items, limit):
        key = f"XTAI:{item['Code']}"
        roc_date = item["Date"]
        day = f"{int(roc_date[:-4]) + 1911:04d}-{roc_date[-4:-2]}-{roc_date[-2:]}"
        close = _number(item["ClosingPrice"])
        if close is None:
            continue
        yield _row("quantitative", source, "bar", key, day, series_key=key, symbol=item["Code"], name=item["Name"],
                   region="Asia", country="TW", unit="TWD", currency="TWD", frequency="daily",
                   open=_number(item["OpeningPrice"]), high=_number(item["HighestPrice"]),
                   low=_number(item["LowestPrice"]), close=close, value=close,
                   volume=_number(item["TradeVolume"]), url=endpoint)


def _chart_series(source: str, symbol: str, metadata: list[str], lookback_days: int, now: datetime):
    start = now - timedelta(days=lookback_days)
    endpoint = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}"
    payload = _json(endpoint, {"interval": "1d", "period1": int(start.timestamp()), "period2": int(now.timestamp())})
    results = payload.get("chart", {}).get("result") if isinstance(payload, dict) else None
    if not results:
        raise SourceError(f"{symbol}: Yahoo Finance chart has no result")
    result = results[0]
    prices = result["indicators"]["quote"][0]
    adjusted = result["indicators"].get("adjclose", [{}])[0].get("adjclose") or []
    quote_metadata = result["meta"]
    currency = quote_metadata.get("currency") or "unknown"
    name, region, sector = metadata
    try:
        market_timezone = ZoneInfo(quote_metadata.get("exchangeTimezoneName") or "UTC")
    except ZoneInfoNotFoundError:
        market_timezone = timezone.utc
    regular_end = quote_metadata.get("currentTradingPeriod", {}).get("regular", {}).get("end")
    rows = []
    for index, timestamp in enumerate(result.get("timestamp") or []):
        day = datetime.fromtimestamp(timestamp, market_timezone).date()
        if day == now.astimezone(market_timezone).date() and regular_end and now.timestamp() < regular_end:
            continue
        close = _number(prices["close"][index])
        if close is None:
            continue
        bar = {field: _number(prices[field][index]) for field in ("open", "high", "low", "volume") if field in prices}
        rows.append(_row("quantitative", source, "bar", symbol, day.isoformat(), series_key=symbol, symbol=symbol,
                         name=name or quote_metadata.get("shortName") or symbol, region=region, sector=sector,
                         unit=currency, currency=currency, frequency="daily", close=close, value=close,
                         asset_class=str(quote_metadata.get("instrumentType") or "").lower(),
                         exchange=quote_metadata.get("fullExchangeName"),
                         adjusted_close=_number(adjusted[index]) if index < len(adjusted) else None,
                         publisher="Yahoo Finance", url=f"https://finance.yahoo.com/quote/{quote(symbol, safe='')}/history/",
                         distribution="review_provider_terms", **bar))
    return reversed(rows)


def _benchmarks(source: str, limit: int, lookback_days: int, now: datetime):
    if os.getenv("RESEARCH_ALLOW_YAHOO") != "1":
        raise SourceError("Enable RESEARCH_ALLOW_YAHOO only with provider permission")
    if source == "equity-watchlist":
        symbols = list(dict.fromkeys(os.getenv("RESEARCH_PRICE_SYMBOLS", "").upper().replace(" ", "").split(",")))
        symbols = [symbol for symbol in symbols if symbol]
        if not symbols or len(symbols) > 40 or any(not re.fullmatch(r"[A-Z0-9.^=-]{1,25}", symbol) for symbol in symbols):
            raise SourceError("RESEARCH_PRICE_SYMBOLS requires 1–40 comma-separated ticker symbols")
        metadata = {symbol: ["", "", "Equities"] for symbol in symbols}
    else:
        metadata = _config()["benchmarks"]
    yield from islice(_interleave(_chart_series(source, symbol, details, lookback_days, now)
                                  for symbol, details in metadata.items()), limit)


def _gamma_tag_slugs(market: dict) -> set[str]:
    return {str(tag.get("slug", "")).lower() for tag in market.get("tags", []) if isinstance(tag, dict)}


def _gamma_markets(max_rows: int):
    # IDs for the stable broad categories. Additional targeted topics use the official slug lookup.
    broad_ids = {"politics": "2", "finance": "120", "business": "107", "geopolitics": "100265"}
    known_tags = _config()["gamma_tags"]
    max_pages = min(3000, max(2, math.ceil(max_rows / 50)))

    def category_markets(category, slugs):
        for slug in slugs:
            try:
                tag_id = broad_ids[slug] if slug in broad_ids else _json(f"{GAMMA}/tags/slug/{slug}").get("id")
            except SourceError as exc:
                if "HTTP 404" in str(exc):
                    continue
                raise
            if not tag_id:
                continue
            params = {"closed": "false", "limit": 50, "tag_id": int(tag_id)}
            try:
                rows = _page_items(f"{GAMMA}/markets/keyset", params, "markets", "next_cursor", "after_cursor", max_pages)
                yield from scoped_markets(category, rows)
            except SourceError as exc:
                if "HTTP 422" not in str(exc):
                    raise
                events = _page_items(f"{GAMMA}/events/keyset", params, "events", "next_cursor", "after_cursor", max_pages)
                markets = ({**market, "events": [{"slug": event.get("slug")}], "tags": market.get("tags", event.get("tags", []))}
                           for event in events for market in event.get("markets", []))
                yield from scoped_markets(category, markets)

    def scoped_markets(category, rows):
        for market in rows:
            tags = _gamma_tag_slugs(market)
            if (market.get("closed") or market.get("sportsMarketType") or market.get("gameStartTime")
                    or tags & {"sports", "esports", "crypto"}):
                continue
            yield category, market

    seen = set()
    for category, market in _interleave(category_markets(category, tags) for category, tags in known_tags.items()):
        key = str(market.get("id") or "")
        if key and key not in seen and market.get("question"):
            seen.add(key)
            yield category, key, market
            if len(seen) == max_rows:
                return


def _gamma_outcomes(market):
    outcomes = parse_polymarket_list(market.get("outcomes"))
    tokens = parse_polymarket_list(market.get("clobTokenIds")) or parse_polymarket_list(market.get("positionIds"))
    prices = parse_polymarket_list(market.get("outcomePrices"))
    for index, outcome in enumerate(outcomes):
        if outcome:
            token = str(tokens[index]) if index < len(tokens) and tokens[index] else None
            price = _probability(prices[index]) if index < len(prices) else None
            yield str(outcome), token, price


def _gamma_url(market):
    events = market.get("events") or []
    event_slug = events[0].get("slug") if events and isinstance(events[0], dict) else None
    return f"https://polymarket.com/event/{event_slug or market.get('slug') or ''}"


def _odds(source, market_source, market_key, outcome, probability, observed_at, title, url, category, **details):
    key = f"{market_key}:{outcome}"
    return _row("prediction", source, "odds", key, observed_at, series_key=key, market_key=market_key,
                market_source=market_source, outcome=outcome, probability=probability, title=title,
                url=url, category=category, **details)


def _gamma(source: str, limit: int, _lookback_days: int, now: datetime):
    observed_at = now.replace(second=0, microsecond=0).isoformat()
    for category, key, market in _gamma_markets(limit):
        outcomes = list(_gamma_outcomes(market))
        yes = next((price for label, _, price in outcomes if label.lower() == "yes"), None)
        title = market["question"]
        url = _gamma_url(market)
        yield _row("prediction", source, "market", key, observed_at, title=title, url=url, category=category,
                   outcome="Yes" if any(label.lower() == "yes" for label, _, _ in outcomes) else None,
                   probability=yes, condition_id=market.get("conditionId"), predicted_close=market.get("endDate"),
                   volume_24h=_number(market.get("volume24hr")), liquidity=_number(market.get("liquidityNum")),
                   best_bid=_probability(market.get("bestBid")), best_ask=_probability(market.get("bestAsk")),
                   status="active" if market.get("active") else "open", rules=market.get("description"),
                   accepting_orders=market.get("acceptingOrders") is True,
                   complement_verified=market.get("enableOrderBook") is True and [label.lower() for label, _, _ in outcomes] == ["yes", "no"],
                   outcomes=[{"outcome": label, "token_id": token, "probability": price} for label, token, price in outcomes],
                   provider_updated_at=market.get("updatedAt"), price_basis="venue_outcome_price")
        for label, token, price in outcomes:
            if price is not None:
                yield _odds(source, source, key, label, price, observed_at, title, url, category,
                            token_id=token, price_basis="venue_outcome_price")


def _gamma_history(source: str, limit: int, lookback_days: int, now: datetime):
    cutoff = now - timedelta(days=lookback_days)
    end = int(now.timestamp())
    start = int(cutoff.timestamp())
    query = {"start": start, "end": end, "bucket_seconds": 10800} if lookback_days <= 15 else {
        "interval": "max", "bucket_seconds": 43200,
    }
    market_limit = min(16, max(2, math.ceil(limit / 50)))

    def market_history(category, key, market):
        for outcome, token, _ in _gamma_outcomes(market):
            if not token:
                continue
            payload = _json(f"{POLYMARKET_DATA}/prices-history", {"token_id": token, "limit": 10000, **query})
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise SourceError("Polymarket history endpoint did not return a data array")
            if (payload.get("pagination") or {}).get("next_cursor"):
                raise SourceError("Polymarket history exceeded the requested single-page bound")
            for item in reversed(payload["data"]):
                price = _probability(item.get("price"))
                timestamp = _number(item.get("timestamp"))
                resolution = _number(item.get("resolution_seconds"))
                if price is None or timestamp is None or not start <= timestamp <= end or resolution == 0:
                    continue
                yield _odds(source, "polymarket", key, outcome, price, datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
                            market["question"], _gamma_url(market), category, token_id=token,
                            resolution_seconds=resolution, price_basis="venue_historical_price")

    yield from _interleave(market_history(*market) for market in _gamma_markets(market_limit))


def _kalshi(source: str, limit: int, lookback_days: int, now: datetime):
    observed_at = now.replace(second=0, microsecond=0).isoformat()
    category_metadata = _config()["kalshi_categories"]
    cutoff = now - timedelta(days=lookback_days)
    resolved_only = source == "kalshi-resolved"
    max_series_per_category = min(120, max(12, math.ceil(limit / 3)))

    def category_markets(label, category):
        series = _json(f"{KALSHI}/series", {"category": label, "include_volume": "true"})
        if not isinstance(series, dict) or not isinstance(series.get("series"), list):
            raise SourceError(f"Kalshi {label}: expected series array")
        prioritized = sorted(series["series"], key=lambda item: _number(item.get("volume_fp")) or 0, reverse=True)
        for item in prioritized[:max_series_per_category]:
            params = {"series_ticker": item["ticker"], "status": "open", "limit": 100, "mve_filter": "exclude"}
            if resolved_only:
                params.update(status="settled", min_settled_ts=int(cutoff.timestamp()))
            for market in _page_items(f"{KALSHI}/markets", params, "markets", "cursor", "cursor", 10):
                if not market.get("ticker") or not market.get("title"):
                    continue
                key, title = market["ticker"], market["title"]
                event_ticker = market.get("event_ticker")
                url = f"https://kalshi.com/markets/{item['ticker'].lower()}" + (f"/{event_ticker.lower()}" if event_ticker else "")
                if resolved_only:
                    settled_at = _timestamp(market.get("settlement_ts") or "")
                    result = str(market.get("result") or "").lower()
                    if result in {"yes", "no"} and settled_at and cutoff <= settled_at <= now:
                        stamp = settled_at.isoformat()
                        yield _row("prediction", source, "resolution", key, stamp, title=title, url=url, category=category,
                                   market_source="kalshi", event_ticker=event_ticker, series_ticker=item["ticker"],
                                   resolved_outcome=result.title(), resolved_at=stamp, status="settled",
                                   trade_close_at=market.get("close_time"), occurrence_at=market.get("occurrence_datetime"),
                                   open_at=market.get("open_time"), rules=market.get("rules_primary"), settlement_value=_probability(market.get("settlement_value_dollars")))
                    continue
                bid, ask = _probability(market.get("yes_bid_dollars")), _probability(market.get("yes_ask_dollars"))
                valid_book = bid is not None and ask is not None and 0 < bid <= ask < 1
                last_price = _probability(market.get("last_price_dollars"))
                price = (bid + ask) / 2 if valid_book else last_price if last_price is not None and 0 < last_price < 1 else None
                price_basis = "book_midpoint" if valid_book else "last_trade"
                yield _row("prediction", source, "market", key, observed_at, title=title, url=url, probability=price,
                           outcome="Yes", category=category, event_ticker=event_ticker, series_ticker=item["ticker"],
                           volume_24h=_number(market.get("volume_24h_fp")), liquidity=_number(market.get("liquidity_dollars")),
                           best_bid=bid, best_ask=ask,
                           no_bid=_probability(market.get("no_bid_dollars")), no_ask=_probability(market.get("no_ask_dollars")),
                           yes_ask_size=_number(market.get("yes_ask_size_fp")), no_ask_size=_number(market.get("no_ask_size_fp")),
                           status=market.get("status"), predicted_close=market.get("close_time"),
                           rules=market.get("rules_primary"), price_basis=price_basis if price is not None else None)
                if price is not None:
                    yield _odds(source, source, key, "Yes", price, observed_at, title, url, category, price_basis=price_basis)

    yield from _interleave(category_markets(label, category) for label, category in category_metadata.items())


def _house(source: str, limit: int, lookback_days: int, now: datetime):
    cutoff = (now - timedelta(days=lookback_days)).date()
    endpoint = "https://disclosures-clerk.house.gov/public_disc"
    count = 0
    for year in range(now.year, max(cutoff.year, 2008) - 1, -1):
        rows = []
        with zipfile.ZipFile(io.BytesIO(_get(f"{endpoint}/financial-pdfs/{year}FD.zip"))) as archive:
            info = archive.getinfo(f"{year}FD.xml")
            if info.file_size > MAX_RESPONSE_BYTES:
                raise SourceError("House disclosure index exceeds byte budget")
            xml = _xml(archive.read(info))
        if xml.tag != "FinancialDisclosure":
            raise SourceError("House annual filing index has unexpected structure")
        for item in xml.findall("Member"):
            if item.findtext("FilingType") != "P":
                continue
            filing_date = datetime.strptime(item.findtext("FilingDate"), "%m/%d/%Y").date()
            if not cutoff <= filing_date <= now.date():
                continue
            doc_id = item.findtext("DocID")
            person = " ".join(part for field in ("First", "Last", "Suffix") if (part := item.findtext(field)))
            date_text = filing_date.isoformat()
            rows.append(_row("quantitative", source, "disclosure", doc_id, date_text,
                             person=person, role="US House filer", country="US", region="North America",
                             published_at=date_text, district=item.findtext("StateDst"), transaction_type="PTR filed",
                             coverage="filing_index_only", url=f"{endpoint}/ptr-pdfs/{year}/{doc_id}.pdf"))
        for row in sorted(rows, key=lambda row: row["observed_at"], reverse=True):
            yield row
            count += 1
            if count == limit:
                return


def _form4_items(document, accession, published_at, filing_url):
    issuer = document.find("issuer")
    if issuer is None:
        return
    company = issuer.findtext("issuerName")
    symbol = issuer.findtext("issuerTradingSymbol")
    issuer_cik = issuer.findtext("issuerCik")
    owners = document.findall("reportingOwner")
    types = {"P": "open-market or private purchase", "S": "open-market or private sale"}
    for index, transaction in enumerate(document.findall("nonDerivativeTable/nonDerivativeTransaction")):
        code = transaction.findtext("transactionCoding/transactionCode")
        if code not in types:
            continue
        for owner_index, owner in enumerate(owners):
            owner_cik = owner.findtext("reportingOwnerId/rptOwnerCik")
            role = owner.findtext("reportingOwnerRelationship/officerTitle")
            if not role and owner.findtext("reportingOwnerRelationship/isDirector") in {"1", "true"}:
                role = "Director"
            yield _row("quantitative", "sec-form4", "disclosure", f"{accession}:{index}:{owner_cik or owner_index}",
                       published_at, person=owner.findtext("reportingOwnerId/rptOwnerName"), role=role,
                       person_id=f"SEC:{owner_cik}" if owner_cik else None, company=company, symbol=symbol,
                       issuer_cik=issuer_cik, published_at=published_at,
                       transaction_date=transaction.findtext("transactionDate/value"), transaction_type=types[code],
                       transaction_code=code, shares=_number(transaction.findtext("transactionAmounts/transactionShares/value")),
                       price_per_share=_number(transaction.findtext("transactionAmounts/transactionPricePerShare/value")),
                       region="North America", country="US", url=filing_url)


def _sec_form4(source: str, limit: int, lookback_days: int, now: datetime):
    user_agent = os.getenv("SEC_USER_AGENT", "")
    if not re.search(r"(?:\S+@\S+\.\S+|https://\S+)", user_agent):
        raise SourceError("SEC_USER_AGENT must identify the collector and provide a public contact")
    cutoff = now - timedelta(days=lookback_days)
    endpoint = "https://www.sec.gov/cgi-bin/browse-edgar"
    feed = _xml(_get(endpoint, {"action": "getcurrent", "type": "4", "owner": "only", "count": 100, "output": "atom"},
                     user_agent=user_agent))
    if _local_name(feed.tag) != "feed":
        raise SourceError("SEC current filings response is not an Atom feed")
    entries = [item for item in feed if _local_name(item.tag) == "entry"]
    seen = set()
    for entry in islice(entries, min(limit, 40)):
        updated = _timestamp(_get_child_text(entry, "updated"))
        if updated is None or updated < cutoff or updated > now:
            continue
        link = next((item.attrib.get("href", "") for item in entry if _local_name(item.tag) == "link"), "")
        path = urlsplit(link)
        match = re.fullmatch(r"/Archives/edgar/data/(\d+)/(\d{18})/(\d{10}-\d{2}-\d{6})-index\.html?", path.path)
        if not match or path.hostname != "www.sec.gov" or path.scheme != "https" or match[3] in seen:
            continue
        seen.add(match[3])
        root = f"https://www.sec.gov/Archives/edgar/data/{match[1]}/{match[2]}"
        time.sleep(0.13)
        directory = json.loads(_get(f"{root}/index.json", user_agent=user_agent))
        for file in directory.get("directory", {}).get("item", []):
            name = file.get("name", "")
            if not re.fullmatch(r"[A-Za-z0-9._-]+\.xml", name):
                continue
            time.sleep(0.13)
            document = _xml(_get(f"{root}/{name}", user_agent=user_agent))
            if document.tag == "ownershipDocument":
                yield from _form4_items(document, match[3], updated.isoformat(), link)
                break


def _news_history(source: str, limit: int, lookback_days: int, now: datetime):
    from .research_news_history import collect_history

    yield from collect_history(source, limit, lookback_days, now)


COLLECTORS = {
    "news-history-2026": ("news", _news_history),
    "fred": ("quantitative", _fred),
    "bea-sector-profits": ("quantitative", _fred),
    "world-bank": ("quantitative", _world_bank),
    "nasdaq-trader": ("quantitative", _nasdaq),
    "sp500-membership": ("quantitative", _sp500),
    "europe-listings": ("quantitative", _europe),
    "jpx-listings": ("quantitative", _jpx),
    "hkex-listings": ("quantitative", _hkex),
    "twse-listings": ("quantitative", _twse),
    "twse-bars": ("quantitative", _twse_bars),
    "benchmark-bars": ("quantitative", _benchmarks),
    "equity-watchlist": ("quantitative", _benchmarks),
    "us-house-filings": ("quantitative", _house),
    "sec-form4": ("quantitative", _sec_form4),
    "polymarket": ("prediction", _gamma),
    "polymarket-history": ("prediction", _gamma_history),
    "kalshi": ("prediction", _kalshi),
    "kalshi-resolved": ("prediction", _kalshi),
}


def available_sources() -> tuple[str, ...]:
    """List executable source IDs in schedule order."""
    return (*COLLECTORS, *_config()["feeds"])


def source_domain(source: str) -> str:
    """Return the domain even if a failed or empty run has no observations."""
    if source in COLLECTORS:
        return COLLECTORS[source][0]
    if source in _config()["feeds"]:
        return "news"
    raise ValueError(f"unknown research source: {source}")


def collect(source: str, *, limit: int, lookback_days: int) -> Iterator[dict]:
    """Yield at most limit normalized rows. Upstream failures remain visible to callers."""
    source_domain(source)
    if not 1 <= limit <= 500_000 or not 1 <= lookback_days <= 365 * 100:
        raise ValueError("limit must be 1–500000 and lookback_days must be 1–36500")
    adapter = COLLECTORS[source][1] if source in COLLECTORS else _rss
    try:
        yield from islice(adapter(source, limit, lookback_days, _now()), limit)
    except (ValueError, KeyError, TypeError, ET.ParseError, OSError, zipfile.BadZipFile) as exc:
        raise SourceError(f"{source}: unexpected provider data ({type(exc).__name__})") from exc
