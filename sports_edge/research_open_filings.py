"""Keyless issuer statements with separate reporting and evidence dates."""

from __future__ import annotations

import calendar
import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from itertools import islice
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from . import research_sources as sources

SOURCE = "open-issuer-filings"
KIND = "company_statement"
PROVIDERS = ("us-issuer-ir", "twse", "eu-esef", "uk-companies-house")
TWSE = "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci"
TWSE_DOCUMENTATION = "https://data.gov.tw/en/datasets/91998"
ESEF = "https://filings.xbrl.org"
ESEF_CATALOG = ESEF + "/api/filings"
ESEF_ISSUERS = {
    "743700BKTW4EQIVKYY42": "Fiskars Corporation",
}
UK_CATALOG = "https://download.companieshouse.gov.uk/en_accountsdata.html"
UK_TRUSTED_HOST = "download.companieshouse.gov.uk"
UK_BULK_NAME = re.compile(r"Accounts_Bulk_Data-(\d{4}-\d{2}-\d{2})\.zip\Z")
UK_DOCUMENT_NAME = re.compile(r"_([0-9A-Z]{8})_(\d{8})\.(?:html?|xml)\Z", re.I)
CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)\Z")
US_RELEASES = (
    ("MSFT", "Microsoft Corporation", "2026-06-30", "2026-07-29", "July 29, 2026",
     "https://www.microsoft.com/en-us/investor/earnings/fy-2026-q4/press-release-webcast"),
    ("MSFT", "Microsoft Corporation", "2025-06-30", "2025-07-30", "July 30, 2025",
     "https://www.microsoft.com/en-us/investor/earnings/fy-2025-q4/press-release-webcast"),
    ("AMZN", "Amazon.com, Inc.", "2025-12-31", "2026-02-05", "February 5, 2026",
     "https://ir.aboutamazon.com/news-release/news-release-details/2026/Amazon-com-Announces-Fourth-Quarter-Results/default.aspx"),
)
TWSE_FIELDS = {
    "revenue": "營業收入", "operating_income": "營業利益（損失）",
    "net_income": "本期淨利（淨損）", "gross_profit": "營業毛利（毛損）",
    "net_income_attributable_to_parent": "淨利（淨損）歸屬於母公司業主",
}
IFRS_FIELDS = {
    "Revenue": "revenue", "ProfitLoss": "net_income", "GrossProfit": "gross_profit",
    "ProfitLossFromOperatingActivities": "operating_income",
    "ProfitLossAttributableToOwnersOfParent": "net_income_attributable_to_parent",
    "BasicEarningsLossPerShare": "basic_eps", "DilutedEarningsLossPerShare": "eps",
}
UK_FIELDS = {
    "TurnoverRevenue": "revenue", "Revenue": "revenue",
    "OperatingProfitLoss": "operating_income", "ProfitLossOnOrdinaryActivitiesBeforeTax": "pretax_income",
    "ProfitLossForPeriod": "net_income", "ProfitLoss": "net_income", "GrossProfitLoss": "gross_profit",
}


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _decimal(value: object) -> float | None:
    if not isinstance(value, (str, int, float)):
        return None
    clean = str(value).strip().replace("$", "").replace(",", "").replace("−", "-")
    if clean.startswith("(") and clean.endswith(")"):
        clean = "-" + clean[1:-1]
    return sources._number(clean) if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", clean) else None


def _statement(provider, identity, observed, *, period_end, period_kind, filing_url, **data):
    return sources._row(
        "quantitative", SOURCE, KIND, f"{provider}:{identity}", observed.isoformat(),
        source_provider=provider, period_end=period_end.isoformat(), period_kind=period_kind,
        filing_url=filing_url, url=filing_url, time_precision="day", **data,
    )


class _ReleaseTables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.stack.append({"rows": [], "row": None, "cell": None})
        if not self.stack:
            return
        top = self.stack[-1]
        if tag == "tr":
            top["row"] = []
        if tag in {"td", "th"} and top["row"] is not None:
            top["cell"] = []

    def handle_data(self, data):
        if self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["cell"].append(data)

    def handle_endtag(self, tag):
        if not self.stack:
            return
        top = self.stack[-1]
        if tag in {"td", "th"} and top["cell"] is not None:
            top["row"].append(" ".join(" ".join(top["cell"]).split()))
            top["cell"] = None
        if tag == "tr" and top["row"] is not None:
            top["rows"].append(top["row"])
            top["row"] = None
        if tag == "table":
            self.tables.append(self.stack.pop()["rows"])


def _us_table(document: str, symbol: str, year: int):
    parser = _ReleaseTables()
    parser.feed(document)
    labels = {"total revenue": "revenue", "total net sales": "revenue", "operating income": "operating_income",
              "net income": "net_income", "gross margin": "gross_profit", "diluted": "eps",
              "diluted earnings per share": "eps", "diluted earnings per share:": "eps",
              "diluted earnings per share of common stock": "eps"}
    for table in parser.tables:
        headers = " ".join(" ".join(row) for row in table[:8]).casefold()
        if not ("ended" in headers and str(year) in headers):
            continue
        if symbol == "MSFT" and "year ended june" not in headers and "twelve months ended june" not in headers:
            continue
        if symbol == "AMZN" and "twelve months ended december" not in headers and "year ended december" not in headers:
            continue
        values = {}
        for row in table:
            cells = [cell for cell in row if cell]
            if not cells:
                continue
            label = cells[0].casefold().rstrip(":")
            metric = labels.get(label)
            numbers = [number for cell in cells[1:] if (number := _decimal(cell)) is not None]
            if metric and len(numbers) in {2, 4} and metric not in values:
                if symbol == "MSFT":
                    val = numbers[2] if len(numbers) == 4 else numbers[0]
                else:
                    val = numbers[-1]
                values[metric] = val * (1 if metric == "eps" else 1_000_000)
        if {"revenue", "operating_income", "net_income", "eps"} <= values.keys():
            return values
    return None


def _issuer_ir(start: date, today: date):
    for symbol, issuer, end_text, release_text, date_label, url in US_RELEASES:
        release, end = date.fromisoformat(release_text), date.fromisoformat(end_text)
        if not start <= end <= release <= today:
            continue
        html = sources._get(url).decode("utf-8", errors="replace")
        # A portal may return an older release or a challenge with HTTP 200.
        if date_label.casefold() not in html.casefold():
            continue
        metrics = _us_table(html, symbol, end.year)
        if metrics:
            yield _statement(
                "us-issuer-ir", f"{symbol}:annual:{end}", release, period_end=end, period_kind="annual",
                filing_url=url, issuer=issuer, symbol=symbol, country="USA", currency="USD",
                period_start=(end.replace(year=end.year - 1) + timedelta(days=1)).isoformat(),
                period_label=f"Fiscal {end.year}", released_at=release.isoformat(), filed_at=None,
                date_basis="issuer_release_date", statement_basis="consolidated_us_gaap",
                eps_basis="diluted", source_table="Consolidated annual income statement", **metrics,
            )


def _twse_rows(documents: list[dict], start: date, today: date):
    for doc in documents:
        if not isinstance(doc, dict):
            continue
        symbol = str(doc.get("公司代號") or "")
        issuer = str(doc.get("公司名稱") or "").strip()
        try:
            year, quarter = int(doc["年度"]) + 1911, int(doc["季別"])
            stamp = re.fullmatch(r"(\d{3})(\d{2})(\d{2})", str(doc["出表日期"]))
            if quarter not in {1, 2, 3, 4} or not stamp:
                continue
            snapshot = date(int(stamp[1]) + 1911, int(stamp[2]), int(stamp[3]))
            month = quarter * 3
            period_end = date(year, month, calendar.monthrange(year, month)[1])
        except (KeyError, TypeError, ValueError):
            continue
        if not symbol.isdigit() or not issuer or not start <= period_end <= snapshot <= today:
            continue
        values = {key: value * 1000 for key, label in TWSE_FIELDS.items()
                  if (value := _decimal(doc.get(label))) is not None}
        if (basic := _decimal(doc.get("基本每股盈餘（元）"))) is not None:
            values["basic_eps"] = basic
        if "revenue" not in values or "net_income" not in values:
            continue
        yield _statement(
            "twse", f"XTAI:{symbol}:{year}Q{quarter}", snapshot, period_end=period_end,
            period_kind="annual" if quarter == 4 else "year_to_date", filing_url=TWSE,
            issuer=issuer, symbol=symbol, country="TWN", currency="TWD", exchange="XTAI",
            period_start=date(year, 1, 1).isoformat(), period_label=f"{year} YTD through Q{quarter}",
            filed_at=None, released_at=None, snapshot_date=snapshot.isoformat(), date_basis="exchange_snapshot_date",
            statement_basis="twse_general_industry_reported_ytd", source_documentation=TWSE_DOCUMENTATION,
            source_table="General-industry income statement; monetary source columns in thousands of TWD", **values,
        )


def _same_service(path: object, origin: str) -> str | None:
    parts = urlsplit(urljoin(origin, path)) if isinstance(path, str) and path else None
    if parts and parts.scheme == "https" and parts.hostname == urlsplit(origin).hostname and not parts.username:
        return parts.geturl()
    return None


def _matches_annual_period(period: object, period_end: date) -> date | None:
    if not isinstance(period, str) or period.count("/") != 1:
        return None
    first, after = period.split("/")
    start, end = _day(first), _day(after)
    if start and end == period_end + timedelta(days=1) and 350 <= (end - start).days <= 380:
        return start
    return None


def _esef_facts(document: object, period_end: date):
    values = defaultdict(set)
    periods = set()
    if not isinstance(document, dict) or not isinstance(document.get("facts"), dict):
        return None
    for fact in document["facts"].values():
        dim = fact.get("dimensions", {}) if isinstance(fact, dict) else {}
        if set(dim) - {"concept", "entity", "period", "unit"}:
            continue
        prefix, _, concept = str(dim.get("concept", "")).partition(":")
        metric = IFRS_FIELDS.get(concept) if prefix == "ifrs-full" else None
        period_start = _matches_annual_period(dim.get("period"), period_end)
        unit = re.fullmatch(r"(?:iso4217:)?([A-Z]{3})(?:/xbrli:shares)?", str(dim.get("unit")))
        if not metric or not period_start or not unit:
            continue
        is_per_share = "/" in str(dim.get("unit"))
        if (metric in {"eps", "basic_eps"}) != is_per_share:
            continue
        if (value := sources._number(fact.get("value"))) is not None:
            periods.add(period_start)
            values[(unit[1], metric)].add(value)
    currencies = {currency for currency, _ in values}
    if len(currencies) != 1 or len(periods) != 1:
        return None
    currency = currencies.pop()
    measures = {metric: tagged.pop() for (_, metric), tagged in values.items() if len(tagged) == 1}
    return (periods.pop(), currency, measures) if {"revenue", "net_income"} <= measures.keys() else None


def _esef(start: date, today: date, limit: int):
    period_end = date(today.year - 1, 12, 31)
    candidates = sources._json(ESEF_CATALOG, {"page[size]": min(max(limit, 5), 14),
                                            "filter[period_end]": period_end.isoformat(),
                                            "filter[country]": "FI", "include": "entity"})
    included = {}
    for item in candidates.get("included", []):
        if isinstance(item, dict) and item.get("type") == "entity":
            attr = item.get("attributes", {})
            identity = attr.get("identifier") or attr.get("lei") or item.get("id")
            if identity and attr.get("name"):
                included[identity] = attr["name"]
    count = 0
    for item in candidates.get("data", []):
        data = item.get("attributes", {})
        end, release = _day(data.get("period_end")), _day(data.get("published"))
        added = _day(data.get("date_added"))
        observed = release or added
        fxo_id = str(data.get("fxo_id", ""))
        pieces = re.fullmatch(r"([0-9A-Z]{20})-\d{4}-\d{2}-\d{2}-ESEF-([A-Z]{2})-\d+", fxo_id)
        url = _same_service(data.get("report_url"), ESEF)
        json_url = _same_service(data.get("json_url"), ESEF)
        if not (end and observed and start <= end <= observed <= today and pieces and url and json_url):
            continue
        try:
            result = _esef_facts(json.loads(sources._get(json_url)), end)
        except (sources.SourceError, ValueError):
            continue
        if not result:
            continue
        period_start, currency, metrics = result
        lei, country = pieces.groups()
        issuer = included.get(lei) or ESEF_ISSUERS.get(lei, lei)
        yield _statement(
            "eu-esef", f"{fxo_id}:annual", observed, period_end=end, period_kind="annual", filing_url=url,
            issuer=issuer, symbol=None, lei=lei, country="FIN" if country == "FI" else None,
            jurisdiction=country, currency=currency,
            period_start=period_start.isoformat(), period_label=f"Fiscal year ended {end}",
            filed_at=None, released_at=release.isoformat() if release else None,
            snapshot_date=added.isoformat() if added else None,
            date_basis="oam_publication_date_reported_by_catalog" if release else "mirror_index_added_date",
            statement_basis="issuer_esef_ifrs_undimensioned", source_table="Issuer ESEF report tagged IFRS facts",
            source_catalog=ESEF_CATALOG, source_document=json_url, **metrics,
        )
        count += 1
        if count >= limit:
            return


class _UKLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.archives = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        url = _same_service(dict(attrs).get("href"), UK_CATALOG)
        name = urlsplit(url).path.split("/")[-1] if url else ""
        if match := UK_BULK_NAME.fullmatch(name):
            if stamp := _day(match[1]):
                self.archives[stamp] = url


class _UKZip(io.RawIOBase):
    """Read selected original ZIP members using the provider's HTTP byte ranges."""

    def __init__(self, url):
        self.url = url
        self.position = 0
        self.byte_count = 0
        self.request_count = 0
        self.mark = 0
        self.data = b""
        self.size = None
        self._get_range("bytes=-65536", 65536)

    def _get_range(self, request_range, maximum):
        max_bytes = 12 * 1024 * 1024
        if self.request_count >= 42 or not 1 <= maximum <= max_bytes - self.byte_count:
            raise sources.SourceError("Companies House: byte-range sample budget reached")
        self.request_count += 1
        request = Request(self.url, headers={"Range": request_range, "User-Agent": sources.USER_AGENT})
        with urlopen(request, timeout=16, context=sources._ssl()) as response:
            match = CONTENT_RANGE.fullmatch(response.headers.get("Content-Range", ""))
            if response.status != 206 or not match or urlsplit(response.url).hostname != UK_TRUSTED_HOST:
                raise sources.SourceError("Companies House: ZIP did not honor the requested byte range")
            first, final, size = map(int, match.groups())
            expected = final - first + 1
            wanted = (max(0, size - maximum), size - 1) if self.size is None else (
                self.position, self.position + maximum - 1,
            )
            if (first, final) != wanted or expected > maximum or (self.size is not None and size != self.size):
                raise sources.SourceError("Companies House: inconsistent archive range")
            self.data = response.read(expected + 1)
            if len(self.data) != expected:
                raise sources.SourceError("Companies House: incomplete archive range")
            self.size, self.mark = size, first
            self.byte_count += expected

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=io.SEEK_SET):
        origin = {io.SEEK_SET: 0, io.SEEK_CUR: self.position, io.SEEK_END: self.size}[whence]
        if origin + offset < 0:
            raise ValueError("Negative ZIP position")
        self.position = origin + offset
        return self.position

    def read(self, size=-1):
        remaining = max(0, self.size - self.position)
        size = min(size, remaining) if size >= 0 else remaining
        if not size:
            return b""
        offset = self.position - self.mark
        if offset < 0 or offset + size > len(self.data):
            length = min(max(size, 65_536), remaining)
            self._get_range(f"bytes={self.position}-{self.position + length - 1}", length)
            offset = 0
        chunk = self.data[offset:offset + size]
        self.position += len(chunk)
        return chunk


def _local(tag):
    return tag.rpartition("}")[2]


def _uk_xbrl(xml: bytes, company: str, end: date):
    try:
        # Standard XHTML has a simple doctype. Reject external declarations and entities.
        clean = re.sub(rb"<!DOCTYPE\s+html\s*>", b"", xml, count=1, flags=re.I)
        document = sources._xml(clean)
    except (ElementTree.ParseError, sources.SourceError, ValueError):
        return None
    contexts, units, dates = {}, {}, set()
    for node in document.iter():
        tag = _local(node.tag)
        if tag == "context" and node.get("id"):
            fields = {_local(child.tag): child.text for child in node.iter() if child.text}
            has_dimensions = any(_local(child.tag) in {"explicitMember", "typedMember"} for child in node.iter())
            first, last = _day(fields.get("startDate")), _day(fields.get("endDate"))
            if first and last == end and 330 <= (last - first).days <= 400 and not has_dimensions:
                contexts[node.get("id")] = first
        if tag == "unit" and node.get("id"):
            measures = [child.text for child in node if _local(child.tag) == "measure"]
            if len(measures) == 1 and (currency := re.fullmatch(r"iso4217:([A-Z]{3})", str(measures[0]))):
                units[node.get("id")] = currency[1]
    metrics = defaultdict(set)
    names = set()
    for node in document.iter():
        concept = node.get("name", _local(node.tag)).rpartition(":")[2]
        text = "".join(node.itertext()).strip()
        if concept in {"EntityCurrentLegalOrRegisteredName", "NameOfEntity"} and 1 <= len(text) <= 200:
            names.add(text)
        metric = UK_FIELDS.get(concept)
        currency = units.get(node.get("unitRef"))
        period_start = contexts.get(node.get("contextRef"))
        if not metric or not currency or not period_start:
            continue
        fmt = node.get("format", "").rpartition(":")[2]
        if fmt and fmt not in {"numdotdecimal", "num-dot-decimal", "numcommadot", "num-dot-decimal-in"}:
            continue
        try:
            scale = int(node.get("scale", "0"))
        except ValueError:
            continue
        if not -6 <= scale <= 9 or (value := _decimal(text)) is None:
            continue
        sign = -1 if node.get("sign") == "-" else 1
        dates.add(period_start)
        metrics[(currency, metric)].add(value * 10 ** scale * sign)
    currencies = {currency for currency, _ in metrics}
    if len(currencies) != 1 or len(dates) != 1:
        return None
    values = {metric: tagged.pop() for (_, metric), tagged in metrics.items() if len(tagged) == 1}
    if len(values) >= 2 and ({"net_income", "revenue"} & values.keys()):
        return (next(iter(names)) if len(names) == 1 else company, dates.pop(), currencies.pop(), values)
    return None


def _uk(start: date, today: date, limit: int):
    parser = _UKLinks()
    parser.feed(sources._get(UK_CATALOG).decode("utf-8", errors="replace"))
    eligible = [(stamp, url) for stamp, url in parser.archives.items() if start <= stamp <= today]
    if not eligible:
        return
    count = 0
    snapshot, url = max(eligible)
    seen = set()
    with _UKZip(url) as remote, zipfile.ZipFile(remote) as archive:
        members = sorted(archive.infolist(), key=lambda entry: (entry.file_size, entry.filename), reverse=True)
        for entry in members:
            match = UK_DOCUMENT_NAME.search(entry.filename)
            if not match or not 12_000 <= entry.file_size <= 2 * 1024 * 1024:
                continue
            company, raw_end = match.groups()
            end = _day(f"{raw_end[:4]}-{raw_end[4:6]}-{raw_end[6:]}")
            if not end or not start <= end <= snapshot or (company, end) in seen:
                continue
            if remote.request_count >= 38:
                return
            try:
                result = _uk_xbrl(archive.read(entry), company, end)
            except zipfile.BadZipFile:
                continue
            if not result:
                continue
            issuer, period_start, currency, metrics = result
            seen.add((company, end))
            yield _statement(
                "uk-companies-house", f"{company}:annual:{end}:{snapshot}", snapshot,
                period_end=end, period_kind="annual", filing_url=url, issuer=issuer, symbol=None,
                country="GBR", company_number=company, currency=currency,
                period_start=period_start.isoformat(), period_label=f"Accounts ended {end}",
                filed_at=None, released_at=None, snapshot_date=snapshot.isoformat(), date_basis="bulk_edition_date",
                registrar_url=f"https://find-and-update.company-information.service.gov.uk/company/{company}/filing-history",
                source_table="Accounts Data Product iXBRL; undimensioned statement tags",
                archive_member=entry.filename, statement_basis="uk_open_accounts_scope_unspecified", **metrics,
            )
            count += 1
            if count >= limit:
                return


def collect_open_filings(provider: str, *, limit: int, lookback_days: int, now: date | datetime | None = None):
    """Collect bounded statement evidence from one explicitly named public provider."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown open filing provider: {provider}")
    if not 1 <= limit <= 5_000 or not 1 <= lookback_days <= 15_000:
        raise ValueError("Open filing collection requires 1–5000 rows and up to 15000 days")
    clock = now or sources._now()
    today = clock.date() if isinstance(clock, datetime) else clock
    start = today - timedelta(days=lookback_days)
    if provider == "us-issuer-ir":
        rows = _issuer_ir(start, today)
    elif provider == "twse":
        payload = sources._json(TWSE)
        if not isinstance(payload, list):
            raise sources.SourceError("TWSE: expected the general-industry statement list")
        rows = _twse_rows(payload, start, today)
    elif provider == "eu-esef":
        rows = _esef(start, today, min(limit, 8))
    else:
        rows = _uk(start, today, min(limit, 12))
    yield from islice(rows, limit)
