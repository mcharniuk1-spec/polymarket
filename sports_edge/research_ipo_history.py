"""A reviewed IPO cohort and its early, source-specific trading evidence."""

from __future__ import annotations

import calendar
import json
import re
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import islice
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from . import research_equity_history as tw_equity
from . import research_sources as sources


SOURCE = "verified-ipo-history"
US_PREVIEW_SOURCE = "market-history-ipo-preview"
US_PREVIEW_API = "https://getmarkethistory.com/api/v1"
US_PREVIEW_TERMS = "https://getmarkethistory.com/docs/terms"
US_PREVIEW_INTERVAL = 31
NY_TIME = ZoneInfo("America/New_York")
WINDOW_DAYS = 14
TW_ROSTER = "https://www.twse.com.tw/rwd/en/company/newlisting"
TW_ROSTER_PUBLIC = "https://www.twse.com.tw/en/company/newlisting?response=html"
TW_TERMS = "https://twse-regulation.twse.com.tw/m/en/LawContent.aspx?FID=FL007129"
EURONEXT_TERMS = "https://www.euronext.com/en/terms-use"
JPX_ARCHIVE = "https://www.jpx.co.jp/markets/statistics-equities/daily/03.html"
BAR_GAPS = {
    "XNAS": "No permitted no-auth daily issuer feed verified for this cohort.",
    "XNYS": "No permitted no-auth daily issuer feed verified for this cohort.",
    "XAMS": "Euronext terms restrict systematic retrieval and redistribution.",
    "XPAR": "Euronext terms restrict systematic retrieval and redistribution.",
    "XTKS": "Original archive terms reserve dataset rights and no reusable daily path was verified.",
}


@dataclass(frozen=True)
class IPO:
    exchange: str
    symbol: str
    company: str
    date: str
    country: str
    region: str
    currency: str
    security: str
    offer: float
    offering_url: str
    listing_url: str
    isin: str | None = None
    session_basis: str = "regular_listing"
    regular_trading_date: str | None = None
    offering_basis: str = "issuer_or_exchange_final_offer"

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.symbol}"


COHORT = (
    IPO("XNAS", "ARM", "Arm Holdings plc", "2023-09-14", "US", "North America", "USD", "American depositary share", 51,
        "https://newsroom.arm.com/news/arm-announces-pricing-of-initial-public-offering",
        "https://investors.arm.com/investor-info/faqs"),
    IPO("XNAS", "ALAB", "Astera Labs, Inc.", "2024-03-20", "US", "North America", "USD", "common stock", 36,
        "https://www.asteralabs.com/news/astera-labs-announces-pricing-of-initial-public-offering/",
        "https://www.asteralabs.com/news/astera-labs-announces-financial-results-for-the-first-quarter-of-fiscal-year-2024/"),
    IPO("XNYS", "RDDT", "Reddit, Inc.", "2024-03-21", "US", "North America", "USD", "Class A common stock", 34,
        "https://investor.redditinc.com/news-events/news-releases/news-details/2024/Reddit-Announces-Pricing-of-Initial-Public-Offering/default.aspx",
        "https://www.nyse.com/listings-alt"),
    IPO("XPAR", "PLNW", "Planisware SA", "2024-04-18", "FR", "Europe", "EUR", "ordinary shares", 16,
        "https://planisware.com/investors/publication-events", "https://live.euronext.com/en/ipo-showcase/planisware",
        isin="FR001400PFU4", session_basis="when_issued", regular_trading_date="2024-04-23"),
    IPO("XAMS", "CVC", "CVC Capital Partners plc", "2024-04-26", "NL", "Europe", "EUR", "ordinary shares", 14,
        "https://www.cvc.com/media/news/2024/2024-04-26-pricing-notification-announcement/",
        "https://www.euronext.com/en/about/media/euronext-press-releases/cvc-capital-partners-lists-euronext-amsterdam",
        isin="JE00BRX98089", session_basis="when_issued"),
    IPO("XTAI", "6958", "Infinite Finance Co., Ltd.", "2024-08-20", "TW", "Asia", "TWD", "common stock", 30,
        TW_ROSTER_PUBLIC, "https://www.twse.com.tw/staticFiles/news/news/tsecnews/8a8216d6913637e401916a21ec1c00d1.pdf#page=1",
        offering_basis="exchange_reported_underwriting_price"),
    IPO("XTKS", "285A", "Kioxia Holdings Corporation", "2024-12-18", "JP", "Asia", "JPY", "common stock", 1455,
        "https://www.jpx.co.jp/english/news/1031/20241217_01.html",
        "https://www.kioxia-holdings.com/en-jp/news/2024/20241218-1.html"),
    IPO("XTAI", "7799", "Heron Neutron Medical Corp.", "2025-09-15", "TW", "Asia", "TWD", "common stock", 600,
        TW_ROSTER_PUBLIC, "https://twmonthly.twse.com.tw/static/upload/8a8216d6993bf15101993d7eef110034.pdf#page=1",
        offering_basis="exchange_reported_underwriting_price"),
    IPO("XTAI", "7786", "Dong Fang Offshore Co., Ltd.", "2025-11-18", "TW", "Asia", "TWD", "common stock", 168,
        TW_ROSTER_PUBLIC, "https://wwwc.twse.com.tw/staticFiles/news/news/tsecnews/8a8216d69a3d6cf9019a9115c5db01dd.pdf#page=1",
        offering_basis="exchange_reported_underwriting_price"),
)
US_PREVIEW_COHORT = (
    IPO("XNAS", "CRWV", "CoreWeave, Inc.", "2025-03-28", "US", "North America", "USD", "Class A common stock", 40,
        "https://investors.coreweave.com/news/news-details/2025/CoreWeave-Announces-Pricing-of-Initial-Public-Offering/default.aspx",
        "https://investors.coreweave.com/additional-resources/investor-faqs/default.aspx", isin="US21873S1087"),
    IPO("XNYS", "CRCL", "Circle Internet Group, Inc.", "2025-06-05", "US", "North America", "USD", "Class A common stock", 31,
        "https://www.circle.com/pressroom/circle-announces-pricing-of-upsized-initial-public-offering",
        "https://www.circle.com/pressroom/circle-reports-second-quarter-2025-results", isin="US1725731079"),
    IPO("XNYS", "FIG", "Figma, Inc.", "2025-07-31", "US", "North America", "USD", "Class A common stock", 33,
        "https://investor.figma.com/news-events/news/news-details/2025/Figma-Announces-Pricing-of-Initial-Public-Offering/default.aspx",
        "https://investor.figma.com/financials/sec-filings/sec-filings-details/default.aspx?FilingId=18653728", isin="US3168411052"),
)
ARM_REPORT = "https://apnews.com/article/a85acb60095f29d1c3689c2d669d7cd8"
REDDIT_REPORT = "https://apnews.com/article/77d428f98654dbbb87b242c2f625131d"
KIOXIA_REPORT = "https://www.investing.com/news/economy-news/bainbacked-chipmaker-kioxias-shares-rise-in-market-debut-3778391"

# Individually corroborated factual observations from issuer filings or original reporting.
# Published article text and market-data series are not copied.
PRICE_FACTS = {
    "XNAS:ARM": (("ipo_trade_open", 56.10, "Associated Press", ARM_REPORT), ("ipo_trade_close", 63.59, "Associated Press", ARM_REPORT)),
    "XNAS:ALAB": (
        ("ipo_trade_open", 52.56, "Reuters", "https://www.streetinsider.com/Reuters/Astera%2BLabs%2Bshares%2Bjump%2Bover%2B70%25%2Bin%2Bstellar%2BNasdaq%2Bdebut/22957060.html"),
        ("ipo_trade_close", 62.03, "Reuters", "https://tech.yahoo.com/ai/articles/astera-labs-extends-gains-stellar-164724690.html"),
    ),
    "XNYS:RDDT": (("ipo_trade_open", 47, "Associated Press", REDDIT_REPORT), ("ipo_trade_close", 50.44, "Associated Press", REDDIT_REPORT)),
    "XPAR:PLNW": (("ipo_listing_quote", 21.01, "Planisware annual filing",
                   "https://fr.planisware.com/sites/default/files/2025-04/Planisware%20-%20Document%20d%27Enregistrement%20Universel%202024.pdf#page=312"),),
    "XAMS:CVC": (("ipo_trade_open", 17.34, "Reuters", "https://uk.investing.com/news/stock-market-news/cvc-sets-ipo-price-at-14-euros-per-share-middle-of-range-3456590"),),
    "XTKS:285A": (("ipo_trade_open", 1440, "Reuters", KIOXIA_REPORT), ("ipo_trade_close", 1601, "Reuters", KIOXIA_REPORT)),
}


def _base(ipo: IPO):
    return dict(series_key=ipo.key, symbol=ipo.symbol, company=ipo.company, name=ipo.company, exchange=ipo.exchange,
                country=ipo.country, region=ipo.region, currency=ipo.currency, unit=ipo.currency, asset_class="equity",
                security_type=ipo.security, isin=ipo.isin, listing_date=ipo.date, debut_session_basis=ipo.session_basis)


def _listing(ipo: IPO, source: str = SOURCE):
    return sources._row("quantitative", source, "listing_event", ipo.key, ipo.date, **_base(ipo), event_type="ipo",
                        offering_price=ipo.offer, offering_basis=ipo.offering_basis, offering_url=ipo.offering_url,
                        listing_url=ipo.listing_url, url=ipo.listing_url, regular_trading_date=ipo.regular_trading_date,
                        time_precision="day", evidence_kind="issuer_or_exchange_disclosure")


def _documentary_prices(ipo: IPO):
    for kind, value, publisher, url in PRICE_FACTS.get(ipo.key, ()):
        yield sources._row("quantitative", SOURCE, kind, ipo.key, ipo.date, **_base(ipo), value=value, publisher=publisher,
                           url=url, time_precision="day", evidence_kind="issuer_or_reporter_debut_fact",
                           available_at_precision="unknown", distribution="individual_reported_fact")


def _validate_tw_roster(issuers: Iterable[IPO]):
    payload = sources._json(TW_ROSTER, {"response": "json"})
    if not isinstance(payload, dict) or payload.get("stat") != "OK":
        raise sources.SourceError("TWSE did not return its listing roster")
    fields, rows = payload.get("fields"), payload.get("data")
    if (not isinstance(fields, list) or not isinstance(rows, list) or len(set(fields)) != len(fields)
            or not {"Code", "Listing Date", "Underwriting price"} <= set(fields)):
        raise sources.SourceError("Unexpected TWSE listing roster structure")
    selected = {ipo.symbol: ipo for ipo in issuers}
    matched = set()
    for row in rows:
        if not isinstance(row, list) or len(fields) != len(row):
            raise sources.SourceError("Malformed TWSE listing roster record")
        record = dict(zip(fields, row))
        symbol = str(record["Code"])
        if symbol not in selected:
            continue
        ipo = selected[symbol]
        if (symbol in matched or record["Listing Date"] != ipo.date.replace("-", "/")
                or sources._number(record["Underwriting price"]) != ipo.offer):
            raise sources.SourceError(f"TWSE listing roster conflicts with reviewed facts for {symbol}")
        matched.add(symbol)
    if matched != set(selected):
        raise sources.SourceError("Reviewed Taiwan IPOs were missing from the exchange roster")


def _tw_bars(ipo: IPO, month: date, last: date) -> Iterator[dict]:
    params = {"date": f"{month:%Y%m%d}", "stockNo": ipo.symbol, "response": "json"}
    payload = sources._json(tw_equity.REPORT, params)
    if isinstance(payload, dict) and payload.get("stat") in {"No data!", "查無資料!", "很抱歉，沒有符合條件的資料!"}:
        return
    fields = payload.get("fields") if isinstance(payload, dict) else None
    rows = payload.get("data") if isinstance(payload, dict) else None
    title = str(payload.get("title", "")) if isinstance(payload, dict) else ""
    if (not isinstance(fields, list) or not isinstance(rows, list) or payload.get("stat") != "OK"
            or not tw_equity.REQUIRED_FIELDS <= set(fields) or len(set(fields)) != len(fields) or len(rows) > 31
            or payload.get("total", len(rows)) != len(rows) or not re.search(rf"(?<!\d){ipo.symbol}(?!\d)", title)):
        raise sources.SourceError(f"TWSE IPO equity report did not identify {ipo.symbol} {month:%Y-%m}")
    seen = set()
    listed = date.fromisoformat(ipo.date)
    url = f"{tw_equity.REPORT}?{urlencode({**params, 'response': 'html'})}"
    for item in rows:
        if not isinstance(item, list) or len(item) != len(fields):
            raise sources.SourceError("Malformed TWSE IPO quote row")
        row = dict(zip(fields, item))
        session = datetime.strptime(row["Date"], "%Y/%m/%d").date()
        if session in seen or session.replace(day=1) != month:
            raise sources.SourceError("Duplicate or incorrect TWSE IPO quote date")
        seen.add(session)
        if not listed <= session <= last:
            continue
        prices = {field: sources._number(row[label]) for field, label in (("open", "Opening Price"), ("high", "Highest Price"),
                                                                         ("low", "Lowest Price"), ("close", "Closing Price"))}
        volume = sources._number(row["Trade Volume"])
        if any(value is None or value <= 0 for value in prices.values()) or volume == 0:
            continue
        if volume is None or volume < 0 or volume != int(volume) or not prices["low"] <= prices["open"] <= prices["high"]:
            raise sources.SourceError("Invalid TWSE IPO OHLCV quote")
        stamp = session.isoformat()
        yield sources._row("quantitative", SOURCE, "bar", ipo.key, stamp, **_base(ipo), **prices, volume=int(volume),
                           value=prices["close"], frequency="daily", venue_timezone="Asia/Taipei", session_date=stamp,
                           time_precision="day", time_basis="venue_session_date", price_basis="raw_unadjusted",
                           publisher="Taiwan Stock Exchange", publication_precision="unknown", url=url,
                           evidence_kind="official_exchange_bar", distribution="exchange_license_review",
                           provider_terms_reference=TW_TERMS,
                           official_close_outside_trade_range=not prices["low"] <= prices["close"] <= prices["high"])


def collect_ipo_history(*, limit: int, lookback_days: int, history_through_latest: bool = False) -> Iterator[dict]:
    """Collect the debut window, optionally replaying Taiwan bars to the latest completed day."""
    if not 1 <= limit <= 100_000 or not 1 <= lookback_days <= 30_000:
        raise ValueError("IPO history requires limit 1–100000 and lookback 1–30000 days")
    now = sources._now()
    today = now.date()
    taiwan_end = now.astimezone(tw_equity.VENUE_TIMEZONE).date() - timedelta(days=1)
    cutoff = today - timedelta(days=lookback_days)
    selected = [ipo for ipo in reversed(COHORT) if cutoff <= date.fromisoformat(ipo.date) <= today]
    taiwan = [ipo for ipo in selected if ipo.exchange == "XTAI"]

    def observations():
        if taiwan:
            _validate_tw_roster(taiwan)
        yield from map(_listing, selected)
        for ipo in selected:
            yield from _documentary_prices(ipo)
        deadline = 0.0
        for ipo in taiwan:
            listed = date.fromisoformat(ipo.date)
            last = taiwan_end if history_through_latest else min(listed + timedelta(days=WINDOW_DAYS - 1), taiwan_end)
            month = listed.replace(day=1)
            while month <= last:
                delay = deadline - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                deadline = time.monotonic() + tw_equity.REQUEST_INTERVAL_SECONDS
                yield from _tw_bars(ipo, month, last)
                month += timedelta(days=calendar.monthrange(month.year, month.month)[1])

    yield from islice(observations(), limit)


def _validate_us_catalog(ipo: IPO, catalog):
    if not isinstance(catalog, dict):
        raise sources.SourceError("Market History returned no security catalog object")
    ref = catalog.get("reference") or {}
    if (catalog.get("ticker"), catalog.get("dataset"), catalog.get("currency"), (ref.get("listing") or {}).get("mic"),
            (ref.get("identifiers") or {}).get("isin")) != (ipo.symbol, "stocks/us", "USD", ipo.exchange, ipo.isin):
        raise sources.SourceError(f"Market History identity differs from reviewed listing for {ipo.symbol}")
    feed = [bar for bar in catalog.get("bars", {}).get("timeframes", []) if bar.get("feed") == "consolidated"]
    if not any(str(bar.get("first", "")).startswith(ipo.date + "T") for bar in feed):
        raise sources.SourceError(f"Market History consolidated coverage does not start on the reviewed {ipo.symbol} debut")


def _us_request(ipo: IPO):
    start = date.fromisoformat(ipo.date)
    end = start + timedelta(days=WINDOW_DAYS)
    query = {"start": f"{start}T00:00:00Z", "end": f"{end}T00:00:00Z", "limit": 20, "feed": "consolidated", "adjust": "raw"}
    return f"{US_PREVIEW_API}/bars/stocks/us/{ipo.symbol}/1d", query


def _get_us_preview(endpoint, query):
    request = Request(f"{endpoint}?{urlencode(query)}", headers={"User-Agent": sources.USER_AGENT, "Accept": "application/json"})
    try:
        # A failed request can still count toward the dated preview limit.
        with urlopen(request, timeout=12, context=sources._ssl()) as response:
            if response.headers.get("X-Feed") != "consolidated":
                raise sources.SourceError("Market History preview did not confirm the requested feed")
            return response.read(128_001)
    except HTTPError as exc:
        exc.close()
        raise sources.SourceError(f"Market History preview HTTP {exc.code}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise sources.SourceError("Market History preview request failed") from exc


def _us_bars(ipo: IPO, payload: bytes) -> Iterator[dict]:
    start = date.fromisoformat(ipo.date)
    end = start + timedelta(days=WINDOW_DAYS)
    if len(payload) > 128_000:
        raise sources.SourceError("Market History exceeded the fixed IPO preview byte budget")
    try:
        rows = [json.loads(line) for line in payload.splitlines() if line.strip()]
    except (ValueError, UnicodeError) as exc:
        raise sources.SourceError("Market History returned invalid NDJSON bars") from exc
    if not 1 <= len(rows) <= WINDOW_DAYS:
        raise sources.SourceError("Market History IPO preview is empty or outside its fixed day budget")
    endpoint, query = _us_request(ipo)
    seen, venue_ids = set(), set()
    for row in rows:
        if not isinstance(row, dict) or row.get("symbol") != ipo.symbol or not isinstance(row.get("symbol_id"), int):
            raise sources.SourceError("Market History IPO bar security does not match the reviewed symbol")
        venue_ids.add(row["symbol_id"])
        try:
            timestamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
        except (KeyError, AttributeError, ValueError) as exc:
            raise sources.SourceError("Market History IPO bar has an invalid timestamp") from exc
        if timestamp.tzinfo is None:
            raise sources.SourceError("Market History IPO bar timestamp is missing its offset")
        session_time = timestamp.astimezone(NY_TIME)
        session = session_time.date()
        if not start <= session < end or session in seen or session_time.time() != datetime.min.time():
            raise sources.SourceError("Market History IPO bar has an invalid or repeated venue session")
        seen.add(session)
        if row.get("is_gap") is not False:
            continue
        prices = {field: sources._number(row.get(field)) for field in ("open", "high", "low", "close")}
        volume = sources._number(row.get("volume"))
        if (any(value is None or value <= 0 for value in prices.values()) or volume is None or volume <= 0
                or not prices["low"] <= min(prices["open"], prices["close"]) <= max(prices["open"], prices["close"]) <= prices["high"]):
            raise sources.SourceError("Market History IPO bar contains invalid OHLCV")
        stamp = session.isoformat()
        yield sources._row("quantitative", US_PREVIEW_SOURCE, "bar", ipo.key, stamp, **_base(ipo), **prices, volume=volume,
                           value=prices["close"], frequency="daily", venue_timezone="America/New_York", session_date=stamp,
                           time_precision="day", time_basis="venue_session_date", provider_bar_timestamp=row["timestamp"],
                           publication_precision="unknown", price_basis="raw_unadjusted", feed="consolidated",
                           session_scope="provider_daily_aggregation", publisher="Market History", evidence_kind="licensed_preview_bar",
                           distribution="internal_use_only", provider_terms_reference=US_PREVIEW_TERMS,
                           source_page=f"{US_PREVIEW_API}/stocks/us/{ipo.symbol}", url=f"{endpoint}?{urlencode(query)}")
    if len(venue_ids) != 1 or start not in seen:
        raise sources.SourceError("Market History IPO bars lack a consistent instrument ID or reviewed debut date")


def collect_us_ipo_preview(*, limit: int, lookback_days: int) -> Iterator[dict]:
    """Use the no-key, dated preview in private archives with the documented request spacing."""
    if not 1 <= limit <= 100_000 or not 1 <= lookback_days <= 30_000:
        raise ValueError("IPO preview requires limit 1–100000 and lookback 1–30000 days")
    today = sources._now().astimezone(NY_TIME).date()
    cutoff = today - timedelta(days=lookback_days)
    selected = [ipo for ipo in US_PREVIEW_COHORT if cutoff <= date.fromisoformat(ipo.date) <= today]

    def observations():
        deadline = 0.0
        for ipo in selected:
            _validate_us_catalog(ipo, sources._json(f"{US_PREVIEW_API}/stocks/us/{ipo.symbol}"))
            endpoint, query = _us_request(ipo)
            delay = deadline - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            deadline = time.monotonic() + US_PREVIEW_INTERVAL
            bars = list(_us_bars(ipo, _get_us_preview(endpoint, query)))
            if not bars or bars[0]["data"]["session_date"] != ipo.date:
                raise sources.SourceError(f"Market History {ipo.symbol} preview does not show the actual debut session")
            yield _listing(ipo, US_PREVIEW_SOURCE)
            yield from bars

    yield from islice(observations(), limit)


def ipo_summary(rows: Iterable[dict], *, taiwan_requested_through: date | None = None):
    """Return source references, dated coverage, and public offer facts for the dashboard."""
    listings, evidence = {}, defaultdict(list)
    for row in rows:
        if row.get("source") not in {SOURCE, US_PREVIEW_SOURCE}:
            continue
        if row["kind"] == "listing_event":
            listings[row["key"]] = row["data"]
        elif row["kind"] in {"bar", "ipo_trade_open", "ipo_trade_close", "ipo_listing_quote"}:
            evidence[row["key"]].append(row)
    results = []
    for key, data in listings.items():
        facts = evidence[key]
        bars = sorted((row for row in facts if row["kind"] == "bar"), key=lambda row: row["observed_at"])
        documents = [row for row in facts if row["kind"] != "bar"]
        debut = date.fromisoformat(data["listing_date"])
        debut_end = debut + timedelta(days=WINDOW_DAYS - 1)
        exchange = data["exchange"]
        window_end = taiwan_requested_through if exchange == "XTAI" and taiwan_requested_through else debut_end
        details = {name: data[name] for name in ("symbol", "company", "exchange", "country", "region", "currency",
                                                 "security_type", "isin", "listing_date", "debut_session_basis", "regular_trading_date",
                                                 "offering_price", "offering_basis", "offering_url", "listing_url")}
        bar_status = "daily_bars_verified" if bars else "debut_document_only" if documents else "listing_verified"
        price_urls = sorted({row["data"].get("source_page", row["data"]["url"]) for row in bars})
        price_publisher = bars[0]["data"]["publisher"] if bars else None
        results.append(dict(key=key, **details, coverage=bar_status, bar_count=len(bars),
                            early_bar_count=sum(row["data"]["session_date"] <= debut_end.isoformat() for row in bars),
                            requested_window_start=debut.isoformat(), requested_window_end=window_end.isoformat(),
                            first_bar=bars[0]["data"]["session_date"] if bars else None,
                            last_bar=bars[-1]["data"]["session_date"] if bars else None,
                            price_url=price_urls[0] if price_urls else None, price_urls=price_urls, price_publisher=price_publisher,
                            debut_evidence=[dict(kind=row["kind"], url=row["data"]["url"], publisher=row["data"]["publisher"])
                                            for row in documents],
                            gap=BAR_GAPS.get(exchange) if not bars else None,
                            rights_url=(bars[0]["data"]["provider_terms_reference"] if bars else
                                        {"XAMS": EURONEXT_TERMS, "XPAR": EURONEXT_TERMS, "XTKS": JPX_ARCHIVE}.get(exchange))))
    results.sort(key=lambda result: (result["region"], result["exchange"], result["listing_date"]))
    return dict(status="ready" if results else "empty", method="Reviewed listing and underwriting facts, distinct debut-price evidence, and cited daily bar coverage. Regions follow trading venues.",
                rows=results, totals=dict(issuers=len(results), bars=sum(row["bar_count"] for row in results),
                                          issuers_with_bars=sum(bool(row["bar_count"]) for row in results),
                                          documentary_observations=sum(len(row["debut_evidence"]) for row in results),
                                          by_region=dict(Counter(row["region"] for row in results))),
                limitations=["The fixed cohort is a convenience sample and cannot represent IPO market performance.",
                             "The early window spans 14 calendar days. Total bars count reported trading sessions across the stated window.",
                             "Debut documentary quotes are separate from raw bars. A dated opening quote does not establish a timestamped first execution.",
                             "The public summary excludes exchange bar values. The underlying reports remain subject to publisher terms."])
