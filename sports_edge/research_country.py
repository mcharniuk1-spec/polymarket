"""Country statistics with period alignment and distinct policy and commercial rate definitions."""

from __future__ import annotations

import calendar
import csv
import io
import re
import statistics
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from itertools import islice
from pathlib import Path
from urllib.parse import quote, urlencode

from . import research_sources as sources


WDI_SOURCE = "world-bank-country"
NBU_POLICY = "nbu-policy-rate"
NBU_BANKS = "nbu-bank-rates"
BIS_SOURCE = "bis-policy-rates"
COUNTRY_SOURCES = (WDI_SOURCE, NBU_POLICY, NBU_BANKS, BIS_SOURCE)
WDI_DOWNLOAD = "https://api.worldbank.org/v2/en/indicator"
WDI_COUNTRIES = "https://api.worldbank.org/v2/country/all"
NBU_STATISTICS = "https://bank.gov.ua/NBUStatService/v1/statdirectory/key"
NBU_ARCHIVE = "https://bank.gov.ua/en/monetary/archive-rish"
NBU_WORKBOOK = "https://bank.gov.ua/files/4-Financial_markets_e.xlsx"
BIS_DATA = "https://stats.bis.org/api/v1/data/BIS,WS_CBPOL,1.0/M."
BIS_METHOD = "https://data.bis.org/topics/CBPOL"
MAX_UNPACKED = 16 * 1024 * 1024
PRIORITY_PEERS = ("POL", "ROU", "MDA", "SVK", "HUN", "CZE", "BGR", "GEO", "LTU", "LVA", "EST")
GLOBAL_PEERS = ("USA", "CAN", "GBR", "DEU", "FRA", "EMU", "CHN", "JPN", "IND", "THA", "BRA", "ZAF", "AUS", "NZL")
# Broad collection cohort. The dashboard calculates the 30 largest from retained aligned GDP values.
PRIORITY_HISTORY = ("UKR", "USA", "CHN", "DEU", "JPN", "IND", "GBR", "FRA", "ITA", "CAN",
                    "BRA", "RUS", "KOR", "AUS", "ESP", "MEX", "IDN", "TUR", "NLD", "SAU",
                    "CHE", "POL", "TWN", "BEL", "ARG", "SWE", "IRL", "ISR", "SGP", "ARE",
                    "AUT", "NOR", "THA", "DNK", "PHL", "VNM", "MYS", "ZAF", "ROU", "CZE",
                    "EGY", "COL", "CHL", "PAK", "BGD", "IRN")
PROFILE_LIMIT = 8
HISTORY_LIMIT = 24
HISTORY_LIMIT_UKRAINE = 48


# WDI values remain in the units published by the World Bank.
INDICATORS = {
    "NY.GDP.MKTP.CD": ("GDP", "Economy", "current USD", "nominal_output", "Gross domestic product at current US-dollar prices."),
    "FR.INR.LEND": ("Bank lending interest rate", "Banking", "% p.a.", "commercial_lending", "Bank lending rate for the private sector. Terms and borrowers vary by country."),
    "BN.CAB.XOKA.GD.ZS": ("Current account balance", "Capital flows", "% GDP", "external_balance", "Current-account net transactions as a share of GDP."),
    "SI.POV.GINI": ("Gini index", "People and health", "index 0–100", "survey_inequality", "Income or consumption inequality on a 0–100 scale. Survey concepts can differ."),
    "IC.BUS.NDNS.ZS": ("New business density", "Business", "per 1,000 people ages 15–64", "formal_entry", "Newly registered limited liability companies per 1,000 working-age people."),
    "NY.GDP.MKTP.KD.ZG": ("Real GDP growth", "Economy", "%", "real_output_growth", "Annual growth in real gross domestic product."),
    "FR.INR.DPST": ("Bank deposit interest rate", "Banking", "% p.a.", "commercial_deposit", "Bank rate on customer deposits. Deposit products and maturities vary by country."),
    "BX.KLT.DINV.WD.GD.ZS": ("Foreign direct investment net inflows", "Capital flows", "% GDP", "balance_of_payments", "Net inward FDI flows as a share of GDP."),
    "SP.DYN.LE00.IN": ("Life expectancy at birth", "People and health", "years", "population_health", "Expected lifespan of a newborn at prevailing age-specific mortality rates."),
    "NE.GDI.FTOT.ZS": ("Gross fixed capital formation", "Business", "% GDP", "fixed_investment", "Investment in fixed assets as a share of GDP."),
    "NY.GNP.MKTP.CD": ("Gross national income", "Economy", "current USD", "nominal_income", "GDP plus net primary income from abroad, in current US dollars."),
    "FR.INR.RISK": ("Risk premium on lending", "Banking", "percentage points", "lending_risk_premium", "Difference in percentage points between the WDI bank lending and Treasury-bill rates for the reference year."),
    "FI.RES.TOTL.CD": ("International reserves including gold", "Capital flows", "current USD", "reserve_assets", "Monetary authorities' reserve assets including monetary gold."),
    "SH.XPD.CHEX.GD.ZS": ("Current health expenditure", "People and health", "% GDP", "health_spending", "Current spending on healthcare goods and services as a share of GDP."),
    "NV.IND.TOTL.ZS": ("Industry value added", "Business", "% GDP", "sector_value_added", "Value added of industry, including construction, as a share of GDP."),
    "NY.GDP.PCAP.CD": ("GDP per capita", "Economy", "current USD/person", "nominal_output_per_person", "Gross domestic product in current US dollars divided by population."),
    "FR.INR.LNDP": ("Bank lending–deposit spread", "Banking", "percentage points", "commercial_lending_deposit_spread", "Commercial lending rate minus commercial deposit rate as published by WDI."),
    "BX.TRF.PWKR.DT.GD.ZS": ("Personal remittances received", "Capital flows", "% GDP", "balance_of_payments", "Personal transfers and compensation of employees received as a share of GDP."),
    "SP.POP.TOTL": ("Population", "People and health", "people", "demographics", "Midyear population estimate."),
    "NV.SRV.TOTL.ZS": ("Services value added", "Business", "% GDP", "sector_value_added", "Services value added as a share of GDP."),
    "NY.GNP.PCAP.CD": ("GNI per capita, Atlas method", "Economy", "current USD/person", "atlas_income_per_person", "GNI per person converted to US dollars using the World Bank Atlas method."),
    "FR.INR.RINR": ("Real lending interest rate", "Banking", "%", "real_commercial_lending", "Lending interest rate adjusted for inflation measured by the GDP deflator."),
    "BX.PEF.TOTL.CD.WD": ("Portfolio equity net inflows", "Capital flows", "current USD", "balance_of_payments", "Net cross-border portfolio equity flows that do not constitute direct investment."),
    "SH.DYN.MORT": ("Under-five mortality", "People and health", "per 1,000 live births", "population_health", "Probability of dying before age five, per 1,000 live births."),
    "NV.AGR.TOTL.ZS": ("Agriculture value added", "Business", "% GDP", "sector_value_added", "Agriculture, forestry and fishing value added as a share of GDP."),
    "NY.GDP.PCAP.PP.CD": ("GDP per capita, PPP", "Economy", "current international dollars/person", "ppp_output_per_person", "GDP per person converted to international dollars using purchasing power parities."),
    "FB.AST.NPER.ZS": ("Bank nonperforming loans", "Banking", "% gross loans", "asset_quality", "Nonperforming bank loans as a share of the gross loan portfolio."),
    "NE.EXP.GNFS.ZS": ("Exports of goods and services", "Capital flows", "% GDP", "international_trade", "Goods and services exported as a share of GDP."),
    "SI.POV.DDAY": ("Poverty at the international poverty line", "People and health", "% population", "survey_poverty", "Share living below the World Bank international poverty line for the published vintage."),
    "NE.IMP.GNFS.ZS": ("Imports of goods and services", "Capital flows", "% GDP", "international_trade", "Goods and services imported as a share of GDP."),
    "FP.CPI.TOTL.ZG": ("Consumer inflation", "Economy", "%", "consumer_prices", "Annual percentage change in the consumer price index."),
    "FD.AST.PRVT.GD.ZS": ("Bank credit to the private sector", "Banking", "% GDP", "credit_depth", "Financial resources provided to the private sector by deposit-taking banks as a share of GDP."),
    "SL.UEM.TOTL.ZS": ("Unemployment", "People and health", "% labor force", "labor_market", "Modeled ILO unemployment as a share of the labor force."),
    "GC.DOD.TOTL.GD.ZS": ("Central government debt", "Economy", "% GDP", "central_government_debt", "Central government debt as a share of GDP. Coverage may differ from general government debt."),
    "BN.KLT.DINV.CD": ("Foreign direct investment, net", "Capital flows", "current USD", "balance_of_payments", "Net direct investment on the balance of payments using the provider sign convention."),
    "NV.AGR.TOTL.KD.ZG": ("Agriculture value-added growth", "Business", "%", "sector_real_growth", "Annual real growth of agriculture, forestry and fishing value added."),
    "NV.IND.TOTL.KD.ZG": ("Industry value-added growth", "Business", "%", "sector_real_growth", "Annual real growth of industry value added, including construction."),
    "NV.IND.MANF.KD.ZG": ("Manufacturing value-added growth", "Business", "%", "sector_real_growth", "Annual real growth of manufacturing value added."),
    "NV.IND.MANF.ZS": ("Manufacturing value added", "Business", "% GDP", "sector_value_added", "Manufacturing value added as a share of GDP. Value added measures production."),
    "NV.SRV.TOTL.KD.ZG": ("Services value-added growth", "Business", "%", "sector_real_growth", "Annual real growth of services value added."),
    "GOV_WGI_PV_EST": ("Political stability", "Governance", "standardized estimate", "governance_perceptions", "Composite perceptions of political stability and security from unconstitutional or violent changes."),
    "GOV_WGI_GE_EST": ("Government effectiveness", "Governance", "standardized estimate", "governance_perceptions", "Composite perceptions of public services, civil service and policy implementation."),
    "GOV_WGI_RL_EST": ("Rule of law", "Governance", "standardized estimate", "governance_perceptions", "Composite perceptions of contract enforcement, property rights, policing and courts."),
    "GOV_WGI_CC_EST": ("Control of corruption", "Governance", "standardized estimate", "governance_perceptions", "Composite perceptions of use of public power for private gain."),
    "GOV_WGI_RQ_EST": ("Regulatory quality", "Governance", "standardized estimate", "governance_perceptions", "Composite perceptions of the government's ability to formulate and implement sound regulation."),
    "GOV_WGI_VA_EST": ("Voice and accountability", "Governance", "standardized estimate", "governance_perceptions", "Composite perceptions of participation, freedom of expression and media."),
    "POLICY.RATE": ("Central bank policy rate", "Banking", "% p.a.", "central_bank_policy", "Policy rate for the central bank's main monetary instrument. The BIS uses a target-band midpoint where appropriate."),
    "NBU.UAH.LOANS.NFC": ("New UAH corporate loans", "Banking", "% p.a.", "commercial_lending", "NBU monthly average rate on new hryvnia loans to resident nonfinancial corporations, including overdrafts."),
    "NBU.UAH.DEPOSITS.NFC": ("New UAH corporate deposits", "Banking", "% p.a.", "commercial_deposit", "NBU monthly average rate on new deposits in hryvnia from resident nonfinancial corporations, all published maturities."),
}
WDI_CODES = tuple(code for code in INDICATORS if code[:3] not in {"POL", "NBU"})


def _zip_read(archive: zipfile.ZipFile, entry: str) -> bytes:
    info = archive.getinfo(entry)
    if info.file_size > MAX_UNPACKED:
        raise sources.SourceError("country source archive exceeds decompression limit")
    return archive.read(info)


def _seed(country: str, country_name: str, region: str | None, income_group: str | None,
          indicator: str, source: str, value: float, day: date, period: str,
          frequency: str, url: str, vintage: str, **details) -> dict:
    label, group, unit, basis, _ = INDICATORS[indicator]
    key = f"{country}:{indicator}"
    return sources._row("quantitative", source, "series", key, day.isoformat(), series_key=key, indicator_id=indicator,
                        country=country, country_name=country_name, name=f"{country_name} {label}", region=region,
                        income_group=income_group, sector=group, value=value, unit=unit, basis=basis,
                        frequency=frequency, period=period, url=url, vintage=vintage, **details)


def _world_bank_indicator(code: str, cutoff: date, today: date) -> dict[str, list[dict]]:
    endpoint = f"{WDI_DOWNLOAD}/{code}"
    payload = sources._get(endpoint, {"downloadformat": "csv"})
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        files = {prefix: next((name for name in archive.namelist() if Path(name).name.startswith(prefix)), None)
                 for prefix in ("API_", "Metadata_Country_", "Metadata_Indicator_")}
        if not all(files.values()):
            raise sources.SourceError(f"World Bank {code}: country and indicator metadata required")
        rows = _zip_read(archive, files["API_"]).decode("utf-8-sig").splitlines()
        metadata = {row["Country Code"]: row for row in sources._csv(_zip_read(archive, files["Metadata_Country_"]))
                    if row["Region"].strip()}
        indicator = next(sources._csv(_zip_read(archive, files["Metadata_Indicator_"])), {})
    header = next((index for index, row in enumerate(rows) if row.startswith('"Country Name","Country Code"')), None)
    if header is None or indicator.get("INDICATOR_CODE") != code:
        raise sources.SourceError(f"World Bank {code}: unexpected indicator archive schema")
    release = next((fields[1] for fields in csv.reader(rows[:header])
                    if len(fields) > 1 and fields[0] == "Last Updated Date"), "latest revision")
    panel = {}
    for row in csv.DictReader(rows[header:]):
        country = row["Country Code"]
        if country not in metadata or row.get("Indicator Code") != code:
            continue
        country_metadata = metadata[country]
        points = []
        for year in range(today.year, 1959, -1):
            day = date(year, 12, 31)
            if day > today:
                continue
            value = sources._number(row.get(str(year)))
            if value is None:
                continue
            if day < cutoff and points:
                break
            publisher = "World Bank, Worldwide Governance Indicators" if code.startswith("GOV_WGI_") else "World Bank, World Development Indicators"
            points.append(_seed(country, row["Country Name"], country_metadata["Region"].strip(), country_metadata["IncomeGroup"].strip() or None,
                                code, WDI_SOURCE, value, day, str(year), "annual", f"https://data.worldbank.org/indicator/{code}?locations={country}",
                                release, time_precision="year", time_basis="reference_period", outside_requested_window=day < cutoff,
                                publisher=publisher))
            # Keep one older latest observation for sparse series, with an explicit stale-window flag.
            if day < cutoff:
                break
        if points:
            panel[country] = points
    return panel


def _coverage_order(region_by_country: dict[str, str]) -> list[str]:
    priority = [code for code in ("UKR", *PRIORITY_PEERS, *GLOBAL_PEERS) if code in region_by_country]
    queues = defaultdict(list)
    for country, region in sorted(region_by_country.items()):
        if country not in priority:
            queues[region].append(country)
    return priority + list(sources._interleave(queues[region] for region in sorted(queues)))


def _fair_world_bank(indicators: tuple[str, ...], panel: dict[str, dict[str, list[dict]]], limit: int):
    region_by_country = {country: points[0]["data"]["region"] for countries in panel.values() for country, points in countries.items()}
    countries = _coverage_order(region_by_country)
    cells = {(country, indicator): iter(panel[indicator][country]) for indicator in indicators for country in countries
             if country in panel[indicator]}
    ukraine = [("UKR", indicator) for indicator in indicators if ("UKR", indicator) in cells]
    for key in ukraine:
        if limit <= 0:
            return
        yield next(cells[key])
        limit -= 1
    ukraine_budget = min(len(ukraine) * 2, limit // 4)
    for point in islice(sources._interleave(cells[key] for key in ukraine), ukraine_budget):
        yield point
        limit -= 1
    # Rotate metric order by country while giving each region a chance at the same sample depth.
    breadth_queues = []
    for index, country in enumerate(code for code in countries if code != "UKR"):
        keys = [(country, indicator) for indicator in indicators if (country, indicator) in cells]
        if keys:
            offset = index % len(keys)
            breadth_queues.append(keys[offset:] + keys[:offset])
    rest = list(sources._interleave(breadth_queues))
    yield from islice(sources._interleave(cells[key] for key in (*rest, *ukraine)), limit)


def _collect_world_bank(limit: int, cutoff: date, today: date, *, countries=(), indicators=()):
    codes = tuple(indicators) or WDI_CODES
    requested = set(countries)
    if set(codes).difference(WDI_CODES):
        raise ValueError("Unsupported World Bank indicator")
    with ThreadPoolExecutor(max_workers=4) as pool:
        downloads = pool.map(lambda code: _world_bank_indicator(code, cutoff, today), codes)
        panel = {code: {country: points for country, points in records.items() if not requested or country in requested}
                 for code, records in zip(codes, downloads)}
    yield from _fair_world_bank(codes, panel, limit)


def _collect_nbu_policy(limit: int, cutoff: date, today: date):
    start = max(cutoff, date(1992, 6, 25))
    for year in range(today.year, start.year - 1, -1):
        first = max(start, date(year, 1, 1))
        last = min(today, date(year, 12, 31))
        params = urlencode({"start": first.strftime("%Y%m%d"), "end": last.strftime("%Y%m%d")})
        payload = sources._json(f"{NBU_STATISTICS}?{params}&json")
        if not isinstance(payload, list):
            raise sources.SourceError("NBU expected a policy-rate array")
        points = {}
        for item in payload:
            if item.get("id_api") != "KEY_PolicyRate" or item.get("freq") != "D":
                continue
            day = datetime.strptime(item["dt"], "%Y%m%d").date()
            value = sources._number(item.get("value"))
            if value is not None and first <= day <= last:
                if day in points and points[day] != value:
                    raise sources.SourceError(f"NBU conflicting key policy rates for {day}")
                points[day] = value
        for day in islice(sorted(points, reverse=True), limit):
            yield _seed("UKR", "Ukraine", "Europe & Central Asia", None, "POLICY.RATE", NBU_POLICY, points[day], day,
                        day.isoformat(), "daily", NBU_ARCHIVE, "official series as retrieved",
                        publisher="National Bank of Ukraine", time_precision="day", time_basis="effective_date")
            limit -= 1
        if not limit:
            return


def _workbook_rows(archive: zipfile.ZipFile, entry: str, shared: list[str]):
    sheet = sources._xml(_zip_read(archive, entry))
    for row in sheet.findall(".//{*}row"):
        values = {}
        for cell in row:
            coordinate = cell.get("r", "")
            content = cell.findtext("{*}v")
            if content is None:
                continue
            column = coordinate.rstrip("0123456789")
            values[column] = shared[int(content)] if cell.get("t") == "s" else content
        yield values


def _collect_nbu_banks(limit: int, cutoff: date, today: date):
    selection = {"4.1.1.3": ("NBU.UAH.LOANS.NFC", "H"), "4.1.3.3": ("NBU.UAH.DEPOSITS.NFC", "G")}
    month_names = {name.casefold(): index for index, name in enumerate(calendar.month_name) if name}
    by_metric = []
    with zipfile.ZipFile(io.BytesIO(sources._get(NBU_WORKBOOK))) as archive:
        workbook = sources._xml(_zip_read(archive, "xl/workbook.xml"))
        relationships = sources._xml(_zip_read(archive, "xl/_rels/workbook.xml.rels"))
        references = {node.get("Id"): node.get("Target") for node in relationships}
        strings = ["".join(text.text or "" for text in item.findall(".//{*}t"))
                   for item in sources._xml(_zip_read(archive, "xl/sharedStrings.xml"))]
        entries = {sheet.get("name"): references.get(next((value for key, value in sheet.attrib.items() if key.endswith("}id")), ""))
                   for sheet in workbook.findall(".//{*}sheet")}
        for sheet_name, (code, column) in selection.items():
            target = entries.get(sheet_name) or ""
            if not re.fullmatch(r"(?:/xl/)?worksheets/sheet\d+\.xml", target):
                raise sources.SourceError(f"NBU workbook is missing table {sheet_name}")
            reader = _workbook_rows(archive, target.lstrip("/") if target.startswith("/") else f"xl/{target}", strings)
            title_rows = list(islice(reader, 9))
            if not any(row.get("A", "").startswith(sheet_name + ". Interest rates of new business") for row in title_rows):
                raise sources.SourceError(f"NBU workbook table {sheet_name} does not describe new business rates")
            headers = {row.get(column, "").strip().casefold() for row in title_rows}
            if not {"in national currency", "total"} <= headers:
                raise sources.SourceError(f"NBU workbook table {sheet_name}: no UAH total in column {column}")
            current_year = None
            points = {}
            for row in reader:
                period = row.get("A", "").strip()
                if re.fullmatch(r"20\d{2}", period):
                    current_year = int(period)
                    continue  # Separately reported annual means must remain out of the monthly series.
                month = month_names.get(period.casefold())
                if not current_year or not month:
                    continue
                day = date(current_year, month, calendar.monthrange(current_year, month)[1])
                value = sources._number(row.get(column))
                if value is not None and cutoff <= day <= today:
                    points[day] = value
            by_metric.append([_seed("UKR", "Ukraine", "Europe & Central Asia", None, code, NBU_BANKS, points[day],
                                    day, day.strftime("%Y-%m"), "monthly", NBU_WORKBOOK, "latest workbook as retrieved",
                                    publisher="National Bank of Ukraine", time_precision="month", time_basis="period_average",
                                    table=f"{sheet_name} column {column}", currency="UAH") for day in sorted(points, reverse=True)])
    yield from islice(sources._interleave(by_metric), limit)


def _collect_bis_policy(limit: int, cutoff: date, today: date):
    metadata = sources._json(WDI_COUNTRIES, {"format": "json", "per_page": 400})
    if not isinstance(metadata, list) or len(metadata) != 2 or not isinstance(metadata[1], list):
        raise sources.SourceError("World Bank country metadata unavailable for BIS area codes")
    countries = {row["iso2Code"]: (row["id"], row["name"], row["region"]["value"].strip(), row["incomeLevel"]["value"])
                 for row in metadata[1] if row["region"]["value"] != "Aggregates"}
    countries["XM"] = ("EMU", "Euro area", "Europe & Central Asia", None)
    payload = sources._get(BIS_DATA, {"startPeriod": cutoff.strftime("%Y-%m"), "endPeriod": today.strftime("%Y-%m"),
                                     "detail": "dataonly", "format": "csv"})
    rows = sources._csv(payload)
    if not {"FREQ", "REF_AREA", "TIME_PERIOD", "OBS_VALUE"} <= set(rows.fieldnames or ()):
        raise sources.SourceError("BIS expected a monthly policy-rate CSV")
    groups = defaultdict(list)
    areas = {}
    for row in rows:
        area = row["REF_AREA"]
        value = sources._number(row["OBS_VALUE"])
        if row["FREQ"] != "M" or area not in countries or value is None:
            continue
        country, country_name, region, income = countries[area]
        year, month = map(int, row["TIME_PERIOD"].split("-"))
        day = date(year, month, calendar.monthrange(year, month)[1])
        if not cutoff <= day <= today:
            continue
        areas[country] = region
        url = f"{BIS_DATA}{quote(area, safe='')}?{urlencode({'startPeriod': row['TIME_PERIOD'], 'endPeriod': row['TIME_PERIOD'], 'format': 'csv'})}"
        groups[country].append(_seed(country, country_name, region, income, "POLICY.RATE", BIS_SOURCE, value, day,
                                     row["TIME_PERIOD"], "monthly", url, "latest revision as retrieved",
                                     publisher="Bank for International Settlements", time_precision="month",
                                     time_basis="last_business_day_value", method_url=BIS_METHOD))
    ordered = (sorted(groups[country], key=lambda row: row["observed_at"], reverse=True) for country in _coverage_order(areas))
    yield from islice(sources._interleave(ordered), limit)


def collect_country(source: str, *, limit: int, lookback_days: int, countries=(), indicators=()):
    """Collect an official country source under explicit observation and date limits."""
    adapters = {WDI_SOURCE: _collect_world_bank, NBU_POLICY: _collect_nbu_policy,
                NBU_BANKS: _collect_nbu_banks, BIS_SOURCE: _collect_bis_policy}
    if source not in adapters or not 1 <= limit <= 100_000 or not 1 <= lookback_days <= 30_000:
        raise ValueError("unsupported country source or collection limits")
    today = sources._now().date()
    cutoff = today - timedelta(days=lookback_days - 1)
    if source == WDI_SOURCE:
        yield from _collect_world_bank(limit, cutoff, today, countries=countries, indicators=indicators)
        return
    if countries or indicators:
        raise ValueError("Country and indicator filters require the World Bank archive")
    yield from adapters[source](limit, cutoff, today)


def _reference_point(row: dict, today: date):
    data = row.get("data", {})
    source = row.get("source")
    if row.get("domain") != "quantitative" or row.get("kind") != "series" or source not in (*COUNTRY_SOURCES, "world-bank"):
        return None
    if not isinstance(data, dict):
        return None
    country = str(data.get("country") or "")
    indicator = data.get("indicator_id") or str(data.get("series_key") or row.get("key") or "").partition(":")[2]
    value = sources._number(data.get("value"))
    url = data.get("url")
    if (re.fullmatch(r"[A-Z]{3}", country) is None or indicator not in INDICATORS or value is None
            or not isinstance(url, str) or not sources._is_web_link(url)):
        return None
    raw_day = str(row.get("observed_at") or "")[:10]
    frequency = data.get("frequency") or "annual"
    try:
        observed_day = date.fromisoformat(raw_day)
        if frequency == "annual":
            year = int(data.get("period") or observed_day.year)
            observed_day = date(year, 12, 31)
        elif frequency == "monthly":
            year, month = map(int, str(data.get("period") or observed_day.strftime("%Y-%m")).split("-"))
            observed_day = date(year, month, calendar.monthrange(year, month)[1])
    except (ValueError, TypeError):
        return None
    if observed_day > today:
        return None
    style = {"annual": ("%Y", "year"), "monthly": ("%Y-%m", "month"), "daily": ("%Y-%m-%d", "day")}.get(frequency)
    if not style:
        return None
    period_format, precision = style
    stamp = observed_day.isoformat()
    point = {"date": stamp, "period": observed_day.strftime(period_format), "value": value, "source": source, "url": url,
             "vintage": data.get("vintage") or "latest revision as retrieved", "time_precision": precision,
             "time_basis": data.get("time_basis") or "reference_period",
             "publisher": data.get("publisher") or ("World Bank, World Development Indicators" if source == "world-bank" else source)}
    if data.get("outside_requested_window"):
        point["outside_requested_window"] = True
    name = data.get("country_name")
    if not name and source == "world-bank":
        # Legacy WDI stored the provider country and metric in one name field.
        label = INDICATORS[indicator][0]
        text = str(data.get("name") or "")
        name = text.removesuffix(f" {label}") if text.endswith(f" {label}") else None
    return country, indicator, frequency, point, {"name": name, "region": data.get("region"), "income_group": data.get("income_group")}


def _index_points(rows, today: date):
    indexed = defaultdict(lambda: defaultdict(dict))
    place_metadata = {}
    priority = {"world-bank": 0, BIS_SOURCE: 1, WDI_SOURCE: 2, NBU_POLICY: 3, NBU_BANKS: 3}
    for row in rows:
        reference = _reference_point(row, today)
        if reference is None:
            continue
        country, indicator, frequency, point, fields = reference
        key = indicator, frequency
        old = indexed[country][key].get(point["date"])
        if not old or priority[point["source"]] >= priority[old["source"]]:
            indexed[country][key][point["date"]] = point
        place = place_metadata.setdefault(country, {"code": country, "name": "Ukraine" if country == "UKR" else None})
        for field in ("name", "region", "income_group"):
            if fields.get(field) and (not place.get(field) or point["source"] == WDI_SOURCE):
                place[field] = fields[field]
    return indexed, place_metadata


def _chart(points: list[dict], limit: int) -> list[dict]:
    if len(points) <= limit:
        return points
    # Keep both the latest and immediately previous observation, then sample the rest evenly.
    older = len(points) - 2
    sampled = [points[index * (older - 1) // (limit - 3)] for index in range(limit - 2)]
    return [*sampled, *points[-2:]]


def _indicator_profile(indicator: str, frequency: str, raw_points: dict, limit: int):
    label, group, unit, basis, definition = INDICATORS[indicator]
    points = [raw_points[stamp] for stamp in sorted(raw_points)]
    latest = points[-1]
    prior = points[-2] if len(points) > 1 else None
    previous_different = next((point for point in reversed(points[:-1]) if point["value"] != latest["value"]), None)
    history = [{field: point[field] for field in ("date", "period", "value", "url")} for point in _chart(points, limit)]
    return {"id": indicator, "label": label, "group": group, "definition": definition, "unit": unit,
            "frequency": frequency, "basis": basis, "latest": latest, "prior": prior,
            "prior_different": previous_different if basis == "central_bank_policy" else None,
            "change": latest["value"] - prior["value"] if prior else None,
            "change_unit": "percentage points" if unit.startswith("%") else unit,
            "history": history, "history_count": len(points)}


def _latest_point(points: dict) -> dict | None:
    return points[max(points)] if points else None


def _cohort(indexed: dict, identifier: str, name: str, configured_members: tuple[str, ...], today: date):
    members = tuple(code for code in configured_members if code in indexed and code != "UKR")
    comparisons = []
    reference_data = indexed.get("UKR", {})
    comparison_indicators = ("NY.GDP.MKTP.KD.ZG", "NY.GDP.PCAP.PP.CD", "NY.GNP.PCAP.CD", "FP.CPI.TOTL.ZG", "SI.POV.GINI",
                             "FR.INR.LEND", "FR.INR.RISK", "BX.KLT.DINV.WD.GD.ZS", "SP.DYN.LE00.IN", "POLICY.RATE")
    for indicator in comparison_indicators:
        monthly = indicator == "POLICY.RATE"
        frequency = "monthly" if monthly else "annual"
        if monthly:
            known = reference_data.get((indicator, "daily"), {}) or reference_data.get((indicator, "monthly"), {})
            # Compare completed months, using the last observed policy value in the month.
            previous_month = today.replace(day=1) - timedelta(days=1)
            month_end = previous_month.isoformat()
            reference = _latest_point({stamp: point for stamp, point in known.items() if stamp <= month_end})
            compare_date = month_end if reference and reference["date"][:7] == month_end[:7] else None
        else:
            reference = _latest_point(reference_data.get((indicator, frequency), {}))
            compare_date = reference["date"] if reference else None
        if not compare_date:
            continue
        peers = []
        for code in members:
            point = indexed[code].get((indicator, frequency), {}).get(compare_date)
            if point:
                peers.append({"country": code, "value": point["value"], "url": point["url"], "source": point["source"]})
        if not peers:
            continue
        median = statistics.median(peer["value"] for peer in peers)
        label, _, unit, _, _ = INDICATORS[indicator]
        comparisons.append({"indicator_id": indicator, "label": label, "period": compare_date[:7 if monthly else 4],
                            "unit": unit, "reference_value": reference["value"], "reference_url": reference["url"],
                            "peer_median": median, "difference": reference["value"] - median, "peer_count": len(peers), "peers": peers})
    return {"id": identifier, "name": name, "method": "Unweighted median of observed peer values in the same year or completed policy-rate month.",
            "members": list(members), "reference_country": "UKR", "comparisons": comparisons}


def _risk_profile(code: str, series: dict) -> dict:
    credit = []
    premium = _latest_point(series.get(("FR.INR.RISK", "annual"), {}))
    if premium:
        credit.append({"title": "Commercial lending risk premium", "as_of": premium["period"],
                       "summary": f"{premium['value']:.2f} percentage points. The World Bank compares the bank lending rate with the Treasury-bill rate.",
                       "source": premium["publisher"], "url": premium["url"]})
    elif code == "UKR":
        credit.append({"title": "Commercial lending risk premium", "status": "unavailable",
                       "summary": "The World Bank series has no Ukrainian observation in the retained dataset.",
                       "source": "World Bank, World Development Indicators",
                       "url": "https://data.worldbank.org/indicator/FR.INR.RISK?locations=UKR"})
    nonperforming = _latest_point(series.get(("FB.AST.NPER.ZS", "annual"), {}))
    if nonperforming:
        credit.append({"title": "Bank loan quality", "as_of": nonperforming["period"],
                       "summary": f"Nonperforming loans account for {nonperforming['value']:.2f}% of bank gross loans in the observed year.",
                       "source": nonperforming["publisher"], "url": nonperforming["url"]})
    return {"credit": credit} if credit else {}


def major_economies(indexed, metadata, today: date) -> dict:
    gdp = ("NY.GDP.MKTP.CD", "annual")
    for year in range(today.year - 1, today.year - 4, -1):
        stamp = f"{year}-12-31"
        ranked = [(series[gdp][stamp]["value"], code) for code, series in indexed.items()
                  if code != "EMU" and stamp in series.get(gdp, {}) and series[gdp][stamp]["value"] > 0]
        if len(ranked) >= 30:
            break
    else:
        return {"year": None, "rows": []}
    result = []
    for rank, (value, code) in enumerate(sorted(ranked, key=lambda row: (-row[0], row[1]))[:30], start=1):
        series = indexed[code]
        annual = {indicator: points for (indicator, frequency), points in series.items() if frequency == "annual"}
        dated = [point for points in series.values() for point in points]
        result.append({"rank": rank, "code": code, "name": metadata[code].get("name") or code, "gdp": value,
                       "indicators": len({indicator for indicator, _ in series}),
                       "annual_10_years": sum(all(f"{period}-12-31" in points for period in range(year - 9, year + 1))
                                              for points in annual.values()),
                       "first": min(dated), "last": max(dated),
                       "policy_rate_history": sum(len(points) for (indicator, _), points in series.items()
                                                  if indicator == "POLICY.RATE")})
    return {"year": year, "rows": result}


def country_report(rows, as_of: datetime | date, *, country_code: str | None = None, focus_codes=()) -> dict:
    """Build country profiles with a bounded dashboard view and aligned Ukrainian comparators."""
    today = as_of.date() if isinstance(as_of, datetime) else as_of
    indexed, place_metadata = _index_points(rows, today)
    countries = _coverage_order({code: record.get("region") or "" for code, record in place_metadata.items()})
    index = [{**place_metadata[code], "name": place_metadata[code].get("name") or code,
              "indicator_count": len({indicator for indicator, _ in indexed[code]})} for code in countries]
    codes = [country_code.upper()] if country_code else list(focus_codes) or countries[:PROFILE_LIMIT]
    selected = set(codes)
    profiles = []
    for geographic in index:
        code = geographic["code"]
        if code not in selected:
            continue
        metric_series = indexed[code]
        limit = HISTORY_LIMIT_UKRAINE if code == "UKR" or country_code else HISTORY_LIMIT
        indicators = [_indicator_profile(indicator, frequency, metric_series[indicator, frequency],
                                         82 if country_code and frequency == "annual" else limit)
                      for indicator in INDICATORS for frequency in ("annual", "monthly", "daily")
                      if (indicator, frequency) in metric_series]
        profiles.append({**geographic, "indicators": indicators, "risk": _risk_profile(code, metric_series)})
    covered_indicators = {indicator for series in indexed.values() for indicator, _ in series}
    points = sum(len(series) for country in indexed.values() for series in country.values())
    cohorts = [_cohort(indexed, "regional-peers", "Ukraine regional peers", PRIORITY_PEERS, today),
               _cohort(indexed, "global-benchmarks", "Global benchmarks", GLOBAL_PEERS, today)]
    return {"status": "ready" if profiles else "no_data", "as_of": today.isoformat(), "countries": profiles,
            "country_index": index, "cohorts": cohorts,
            "major_economies": major_economies(indexed, place_metadata, today),
            "indicators": [{"id": indicator, "label": data[0], "group": data[1], "unit": data[2], "basis": data[3],
                            "definition": data[4]} for indicator, data in INDICATORS.items()],
            "coverage": {"countries": len(countries) - int("EMU" in countries), "currency_areas": int("EMU" in countries),
                         "displayed_countries": len(profiles), "observations": points,
                         "indicators": len(covered_indicators), "configured_indicators": len(INDICATORS)},
            "limits": ["World Bank values use the most recent source revision. The reference period has annual precision. Historical publication timestamps are unavailable in these files.",
                       "Annual surveying and reporting are uneven. Some latest observations come from older years. Values are used as reported.",
                       "Policy rates, commercial lending rates, deposit rates and lending-minus-Treasury-bill risk premiums describe different measures.",
                       "Peer medians include countries with data in the exact reference period. Definitions of lending products, policy instruments and survey methods vary by source.",
                       f"The dashboard displays at most {PROFILE_LIMIT} detailed country profiles and samples chart points from retained history."]}
