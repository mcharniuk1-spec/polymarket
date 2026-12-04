"""Read the World Bank's published Pink Sheet price and index workbooks."""

from __future__ import annotations

import calendar
import hashlib
import io
import re
import zipfile
from datetime import date, timedelta
from itertools import islice

from . import research_sources as sources


SOURCE = "world-bank-pink-sheet"
PUBLICATION = "https://www.worldbank.org/en/research/commodity-markets"
TERMS = "https://www.worldbank.org/en/about/legal/terms-of-use-for-datasets"
RELEASE_LINK = re.compile(
    r'https://thedocs\.worldbank\.org/en/doc/[A-Za-z0-9-]+/related/CMO-Historical-Data-(Monthly|Annual)\.xlsx'
)
TABS = {
    "Monthly": {"Monthly Prices": ("monthly", "nominal", 6), "Monthly Indices": ("monthly", "nominal", None)},
    "Annual": {"Annual Prices (Nominal)": ("annual", "nominal", 8), "Annual Indices (Nominal)": ("annual", "nominal", None),
               "Annual Prices (Real)": ("annual", "real_2010", 8), "Annual Indices (Real)": ("annual", "real_2010", None)},
}
MONTHS = {label: month for month, label in enumerate(calendar.month_name) if label}
MISSING = {"…", "...", "..", "–", "—", "-", "NA", "N/A"}


def _release_urls(page: bytes) -> dict[str, str]:
    links = {edition: set() for edition in TABS}
    for match in RELEASE_LINK.finditer(page.decode("utf-8", errors="replace")):
        links[match[1]].add(match[0])
    if any(len(choices) != 1 for choices in links.values()):
        raise sources.SourceError("World Bank Commodity Markets page has ambiguous or missing Pink Sheet workbook links")
    return {edition: choices.pop() for edition, choices in links.items()}


def _sheet_rows(document, shared: list[str]) -> dict[int, dict[str, str]]:
    rows = {}
    for row in document.iterfind(".//{*}row"):
        index = int(row.attrib["r"])
        cells = {}
        for cell in row.findall("{*}c"):
            match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d*)", cell.attrib.get("r", ""))
            if not match or int(match[2]) != index or match[1] in cells:
                raise sources.SourceError("Invalid Pink Sheet cell reference")
            value = cell.findtext("{*}v") or ""
            cell_type = cell.attrib.get("t")
            if cell_type == "e":
                continue
            if cell_type == "s" and value:
                value = shared[int(value)]
            elif cell_type == "inlineStr":
                value = "".join(text.text or "" for text in cell.iterfind(".//{*}t"))
            if value.strip():
                cells[match[1]] = value.strip()
        if cells:
            if index in rows:
                raise sources.SourceError("Duplicate Pink Sheet worksheet row")
            rows[index] = cells
    return rows


def _load_tabs(payload: bytes, edition: str):
    tabs = TABS[edition]
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            def read(name: str):
                entry = archive.getinfo(name)
                if entry.file_size > sources.MAX_WORKSHEET_BYTES:
                    raise sources.SourceError("Pink Sheet worksheet exceeds XML byte budget")
                return sources._xml(archive.read(entry))

            workbook = read("xl/workbook.xml")
            relationships = {rel.get("Id"): rel.get("Target", "") for rel in read("xl/_rels/workbook.xml.rels")
                             if rel.get("TargetMode") != "External"}
            string_table = read("xl/sharedStrings.xml") if "xl/sharedStrings.xml" in archive.namelist() else ()
            shared = ["".join(text.text or "" for text in item.iterfind(".//{*}t")) for item in string_table]
            found = {}
            relationship_name = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            for sheet in workbook.iterfind(".//{*}sheet"):
                name = sheet.get("name")
                if name not in tabs:
                    continue
                if name in found or sheet.get("state", "visible") != "visible":
                    raise sources.SourceError("Pink Sheet publication sheet is hidden or duplicated")
                path = relationships.get(sheet.get(relationship_name), "")
                if not re.fullmatch(r"worksheets/sheet[1-9]\d*\.xml", path):
                    raise sources.SourceError("Pink Sheet worksheet relationship is outside the expected package path")
                found[name] = _sheet_rows(read(f"xl/{path}"), shared)
    except (zipfile.BadZipFile, KeyError, ValueError, IndexError) as exc:
        raise sources.SourceError("Malformed Pink Sheet XLSX package") from exc
    if set(found) != set(tabs):
        raise sources.SourceError(f"Missing published {edition.lower()} Pink Sheet worksheet")
    return found


def _vintage(sheet: dict, today: date) -> date:
    label = sheet.get(4, {}).get("A", "")
    match = re.fullmatch(r"Updated on ([A-Z][a-z]+) (\d{1,2}), (\d{4})", label)
    if not match or match[1] not in MONTHS:
        raise sources.SourceError("Missing Pink Sheet publisher revision date")
    try:
        revision = date(int(match[3]), MONTHS[match[1]], int(match[2]))
    except ValueError as exc:
        raise sources.SourceError("Invalid Pink Sheet publisher revision date") from exc
    if revision > today:
        raise sources.SourceError("Pink Sheet revision date is in the future")
    return revision


def _series_labels(sheet: dict, units_row: int | None):
    if units_row:
        labels = sheet.get(units_row - 1, {})
        units = sheet.get(units_row, {})
        if not labels or set(labels) != set(units):
            raise sources.SourceError("Pink Sheet price labels and units do not match")
    else:
        headers = [(column, label) for index in range(6, 10) for column, label in sheet.get(index, {}).items()]
        labels = dict(headers)
        if len(labels) != len(headers):
            raise sources.SourceError("Pink Sheet index header has overlapping labels")
        units = dict.fromkeys(labels, "2010=100")
        if not {"B", "C", "Q"} <= set(labels):
            raise sources.SourceError("Pink Sheet index header is missing expected columns")
    return labels, {column: unit.strip("() ") for column, unit in units.items()}


def _period(label: str, frequency: str) -> tuple[str, date] | None:
    if frequency == "annual" and re.fullmatch(r"\d{4}", label):
        return label, date(int(label), 12, 31)
    monthly = re.fullmatch(r"(\d{4})M(0[1-9]|1[0-2])", label)
    if frequency == "monthly" and monthly:
        year, month = map(int, monthly.groups())
        return f"{year:04d}-{month:02d}", date(year, month, calendar.monthrange(year, month)[1])
    return None


def _series_meta(name, provider_unit, frequency, basis):
    method_change = name.endswith("**")
    name = " ".join(name.removesuffix("**").split())
    is_index = provider_unit == "2010=100"
    is_deflator = name in {"MUV Index", "Deflator MUV Index"}
    if name in {"Total Index", "World Bank Commodity Price Index"}:
        name = "World Bank Commodity Price Index"
    if is_deflator:
        name = "Deflator MUV Index"
    measure = "deflator" if is_deflator else "index" if is_index else "price"
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    dollars = "2010 USD" if basis == "real_2010" else "USD"
    if provider_unit.startswith("$/"):
        unit = provider_unit.replace("$", dollars, 1)
    elif provider_unit in {"cents/sheet", "¢/sheet"}:
        unit = f"{'2010 ' if basis == 'real_2010' else ''}US cents/sheet"
    else:
        unit = provider_unit
    return name, f"WB-PINK:{frequency}:{basis}:{measure}:{slug}", measure, unit, method_change


def _tab_records(sheet, tab, specification, url, sha256, today, cutoff):
    frequency, basis, units_row = specification
    revision = _vintage(sheet, today)
    labels, units = _series_labels(sheet, units_row)
    periods = set()
    columns = {column: _series_meta(label, units[column], frequency, basis) for column, label in labels.items()}
    if len(columns) != len({meta[1] for meta in columns.values()}):
        raise sources.SourceError("Duplicate Pink Sheet series in worksheet")
    for index, row in sorted(sheet.items(), reverse=True):
        if index <= (units_row or 9):
            continue
        result = _period(row.get("A", ""), frequency)
        if result is None:
            if row.get("A") and not any(column in columns for column in row if column != "A"):
                continue
            raise sources.SourceError("Unexpected Pink Sheet observation period")
        period, end = result
        if period in periods:
            raise sources.SourceError(f"Duplicate Pink Sheet period {period}")
        periods.add(period)
        if not cutoff <= end < revision:
            continue
        if set(row) - {"A", *columns}:
            raise sources.SourceError("Pink Sheet observation has an unnamed series column")
        for column, (name, key, measure, unit, method_change) in columns.items():
            value = row.get(column)
            if value is None or value.upper() in MISSING:
                continue
            if measure == "deflator" and units_row is not None:
                # Identical MUV deflator is published in both annual real sheets.
                continue
            number = sources._number(value)
            if number is None:
                raise sources.SourceError(f"Pink Sheet observation is not numeric: {tab} {period} {column}")
            yield sources._row(
                "quantitative", SOURCE, "series", key, end.isoformat(), series_key=key, name=name, value=number, unit=unit,
                provider_unit=units[column], provider_label=labels[column], period=period, frequency=frequency, measure=measure,
                price_basis=basis, asset_class="commodity", sector="Commodities", region="Global", publisher="World Bank",
                benchmark_index_base_year=2010 if measure != "price" else None, methodology_break_marked=method_change,
                time_basis="period_end", vintage="latest_publisher_revision", publisher_revision_date=revision.isoformat(),
                original_publication_precision="unknown", url=url, source_page=PUBLICATION, worksheet=tab,
                workbook_sha256=sha256, distribution="provider_terms_apply", provider_terms_reference=TERMS,
            )


def _cross_check_deflator(worksheets):
    prices = worksheets["Annual Prices (Real)"]
    indices = worksheets["Annual Indices (Real)"]
    labels, _ = _series_labels(prices, 8)
    price_columns = [column for column, label in labels.items() if label == "MUV Index"]
    if not price_columns:
        return
    index_labels, _ = _series_labels(indices, None)
    index_columns = [column for column, label in index_labels.items() if label == "Deflator MUV Index"]
    if len(price_columns) != 1 or len(index_columns) != 1:
        raise sources.SourceError("Pink Sheet duplicate deflator cannot be matched")

    def values(sheet, header, column):
        return {row["A"]: number for index, row in sheet.items() if index > header and "A" in row
                if (number := sources._number(row.get(column))) is not None}

    if values(prices, 8, price_columns[0]) != values(indices, 9, index_columns[0]):
        raise sources.SourceError("Pink Sheet deflator differs between published real worksheets")


def _workbook_records(payload, edition, url, today, cutoff):
    digest = hashlib.sha256(payload).hexdigest()
    worksheets = _load_tabs(payload, edition)
    if edition == "Annual":
        _cross_check_deflator(worksheets)
    yield from sources._interleave(_tab_records(worksheets[tab], tab, specification, url, digest, today, cutoff)
                                  for tab, specification in TABS[edition].items())


def collect_commodity_history(*, limit: int, lookback_days: int):
    """Collect completed observation periods within the requested day window."""
    if not 1 <= limit <= 100_000 or not 1 <= lookback_days <= 30_000:
        raise ValueError("Pink Sheet limit must be 1–100000 and lookback_days 1–30000")
    today = sources._now().date()
    cutoff = today - timedelta(days=lookback_days)
    urls = _release_urls(sources._get(PUBLICATION))
    yield from islice(sources._interleave(_workbook_records(sources._get(url), edition, url, today, cutoff)
                                        for edition, url in urls.items()), limit)
