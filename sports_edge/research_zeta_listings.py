"""Compact daily snapshots of observed listings and index constituents."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

from . import research_sources


MAX_BYTES = 2_500_000
COLUMNS = ("source", "id", "symbol", "name", "exchange", "country", "etf", "listing_date", "classification", "observed_at")
EUROPE_URL = "https://www.data.gouv.fr/datasets/liste-de-societes-cotees-en-europe-et-aux-etats-unis"
EUROPE_API = "https://www.data.gouv.fr/api/1/datasets/liste-de-societes-cotees-en-europe-et-aux-etats-unis/"
EUROPE_RESOURCE = "828f5565-207b-4031-8ca8-e68939b4f6c1"
EDINET_FILE = "https://disclosure2dl.edinet-fsa.go.jp/searchdocument/codelist/Edinetcode.zip"
EDINET_DATASET = "https://data.e-gov.go.jp/data/en/dataset/fsa_20140901_0095/resource/de39fd6a-54e4-48ca-b79b-057f7793fa03"
SOURCES = (
    {"name": "sp500-membership", "label": "S&P 500 constituent securities", "provider": "DataHub Core / Wikipedia",
     "source_type": "secondary_constituent_directory", "region": "North America", "cap": 1200, "floor": 450,
     "url": "https://datahub.io/core/s-and-p-500-companies",
     "attribution": "Wikipedia contributors, List of S&P 500 companies, via DataHub Core. Selected normalized fields.",
     "attribution_url": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
     "license": "CC BY-SA 4.0", "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
     "redistribution": "attribution_and_share_alike",
     "scope": "Index security membership from a secondary source. Share classes can share an issuer. Country is index scope."},
    {"name": "nasdaq-trader", "label": "Nasdaq and other US exchange directories", "provider": "Nasdaq Trader",
     "source_type": "official_exchange_directory", "region": "North America", "cap": 28000, "floor": 8000,
     "url": "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
     "attribution": "Nasdaq Trader symbol directory. Non-test securities.",
     "rights_url": "https://www.nasdaqtrader.com/trader.aspx?id=symbollookup&iss=z&typ=All_Issues",
     "redistribution": "exchange_symbol_directory_only",
     "scope": "Includes non-common shares and ETFs. Country is listing venue rather than issuer domicile."},
    {"name": "europe-listings", "label": "EU/EEA listed-company directory", "provider": "TempoGéo",
     "source_type": "open_aggregated_directory", "region": "Europe", "cap": 14000, "floor": 4000,
     "url": EUROPE_URL,
     "attribution": "© TempoGéo, Sociétés cotées en Europe et aux États-Unis. Sources ESMA (FIRDS), GLEIF, SEC (EDGAR), © OpenStreetMap contributors. Selected normalized fields.",
     "license": "Licence Ouverte 2.0", "license_url": "https://www.data.gouv.fr/pages/legal/licences/etalab-2-0",
     "redistribution": "attribution_and_source_update_date",
     "scope": "One row per issuer from the EU/EEA cohort, showing its recorded principal listing. Country is head-office country. UK listings excluded."},
    {"name": "jpx-listings", "label": "Tokyo Stock Exchange listings", "provider": "Japan Exchange Group",
     "source_type": "official_exchange_directory", "region": "Asia", "cap": 10000, "floor": 2500,
     "url": "https://www.jpx.co.jp/english/markets/statistics-equities/misc/01.html",
     "attribution": "Japan Exchange Group, Tokyo Stock Exchange listed issues.",
     "redistribution": "source_link_only", "source_link_only": True,
     "scope": "Exchange source link. Japanese issuer rows in this catalog come from FSA EDINET."},
    {"name": "hkex-listings", "label": "Hong Kong Exchange equity directory", "provider": "Hong Kong Exchanges and Clearing",
     "source_type": "official_exchange_directory", "region": "Asia", "cap": 8000, "floor": 1700,
     "url": "https://www.hkex.com.hk/Services/Trading/Securities/Securities-Lists?sc_lang=en",
     "attribution": "Hong Kong Exchanges and Clearing, List of Securities.",
     "redistribution": "source_link_only", "source_link_only": True,
     "scope": "Exchange source link only under HKEX automated-access and redistribution terms."},
    {"name": "twse-listings", "label": "Taiwan Stock Exchange listed-company directory", "provider": "Taiwan Stock Exchange",
     "source_type": "official_exchange_directory", "region": "Asia", "cap": 5000, "floor": 750,
     "url": "https://data.gov.tw/dataset/18419",
     "data_url": "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
     "attribution": "Taiwan Stock Exchange, listed-company directory, provided by the Securities and Futures Bureau, Financial Supervisory Commission. Selected normalized fields.",
     "license": "Taiwan Open Government Data License 1.0", "license_url": "https://data.gov.tw/license",
     "redistribution": "attribution_required",
     "scope": "Issuer directory, with venue country. A listing record does not imply price-history coverage."},
    {"name": "japan-edinet-listings", "label": "Japan FSA EDINET listed issuers", "provider": "Financial Services Agency of Japan",
     "source_type": "official_regulator_directory", "region": "Asia", "cap": 8000, "floor": 3000,
     "url": EDINET_DATASET, "data_url": EDINET_FILE,
     "attribution": "Financial Services Agency of Japan, EDINET Code List. Selected listed issuers with securities codes.",
     "license": "CC BY 4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/",
     "redistribution": "attribution_required",
     "scope": "Filers explicitly designated listed by EDINET. Symbols are the published securities codes. EDINET provides no exchange MIC or IPO date."},
)


def _read_day(value):
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _text(value, maximum=180):
    if isinstance(value, str):
        value = " ".join(value.split())
        return value if 0 < len(value) <= maximum else None
    return None


def _clock(as_of):
    if isinstance(as_of, str):
        as_of = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    if not isinstance(as_of, datetime) or as_of.tzinfo is None:
        raise ValueError("A timezone-aware as_of is required")
    return as_of.astimezone(timezone.utc)


def _upstream_europe(today):
    doc = research_sources._json(EUROPE_API)
    if not isinstance(doc, dict):
        raise research_sources.SourceError("Failed to verify TempoGéo release metadata")
    for resource in doc.get("resources", ()):
        if resource.get("id") != EUROPE_RESOURCE:
            continue
        val = resource.get("last_modified") or resource.get("modified")
        if (stamp := _read_day(val)) and stamp <= today:
            return stamp.isoformat()
    raise research_sources.SourceError("Failed to verify exact TempoGéo resource update date")


def _edinet():
    with zipfile.ZipFile(io.BytesIO(research_sources._get(EDINET_FILE))) as archive:
        members = [entry for entry in archive.infolist() if entry.filename.lower().endswith(".csv")]
        if len(members) != 1 or members[0].file_size > 8 * 1024 * 1024:
            raise research_sources.SourceError("Unexpected EDINET directory ZIP")
        document = archive.read(members[0]).decode("cp932")
    stream = io.StringIO(document)
    header = stream.readline()
    stamp = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日現在", header)
    total = re.search(r"件数,(\d+)件", header)
    if not stamp or not total:
        raise research_sources.SourceError("Missing EDINET directory date or declared count")
    observed = date(*(int(part) for part in stamp.groups())).isoformat()
    reader = csv.DictReader(stream)
    required = {"ＥＤＩＮＥＴコード", "上場区分", "証券コード", "提出者名", "提出者名（英字）", "提出者業種"}
    if not required.issubset(reader.fieldnames or ()):
        raise research_sources.SourceError("Unexpected EDINET fields")
    rows = list(reader)
    if len(rows) != int(total[1]):
        raise research_sources.SourceError("EDINET directory count did not match the header")
    for row in rows:
        if row["上場区分"] != "上場" or not row["証券コード"]:
            continue
        yield research_sources._row(
            "quantitative", "japan-edinet-listings", "instrument", row["ＥＤＩＮＥＴコード"], observed,
            symbol=row["証券コード"], name=row["提出者名（英字）"] or row["提出者名"],
            sector=row["提出者業種"], country="JP",
        )


def _stage_provider(spec, index, as_of, prior_rows):
    name = spec["name"]
    today = as_of.date()
    entries, seen, days, cik = [], set(), set(), set()
    observed_rows = _edinet() if name == "japan-edinet-listings" else research_sources.collect(
        name, limit=spec["cap"], lookback_days=1,
    )
    for row in observed_rows:
        if (row.get("source"), row.get("domain"), row.get("kind")) != (name, "quantitative", "instrument"):
            raise research_sources.SourceError("Unexpected listing row identity")
        data = row.get("data")
        if not isinstance(data, dict):
            raise research_sources.SourceError("Unexpected listing record")
        key, symbol = _text(row.get("key"), 140), _text(data.get("symbol"), 45)
        label = _text(data.get("name"), 400)
        exchange, country = _text(data.get("exchange"), 14), _text(data.get("country"), 8)
        observation = _read_day(row.get("observed_at"))
        if not key or not label or not observation or observation > today or (not symbol and name != "europe-listings"):
            raise research_sources.SourceError("Invalid listing name, identity or observation date")
        if key in seen:
            raise research_sources.SourceError("Duplicate listing identity in provider directory")
        seen.add(key)
        days.add(observation.isoformat())
        raw_etf = data.get("etf")
        classification = _text(data.get("market_tier") or data.get("segment") or data.get("sector"), 100)
        etf = raw_etf if isinstance(raw_etf, bool) and not (
            name == "jpx-listings" and classification and "ETN" in classification.upper()
        ) else None
        listing_date = _read_day(data.get("listing_date") or data.get("listed_at"))
        listing_date = listing_date.isoformat() if listing_date and listing_date <= observation else None
        if name == "sp500-membership" and (cik_id := _text(data.get("cik"), 15)) and cik_id.isdigit():
            cik.add(cik_id.lstrip("0") or "0")
        compact_key = None if key == (f"{exchange}:{symbol}" if exchange else symbol) else key
        entries.append([index, compact_key, symbol, label, exchange, country, etf, listing_date, classification, observation.isoformat()])
    minimum = max(spec["floor"], int(len(prior_rows) * 0.75))
    if not minimum <= len(entries) < spec["cap"]:
        raise research_sources.SourceError("No complete directory observed within provider bounds")
    entries.sort(key=lambda row: (row[4] or "", row[2] or "", row[1] or ""))
    last_observed = max(days)
    for row in entries:
        if row[-1] == last_observed:
            row[-1] = None
    update = _upstream_europe(today) if name == "europe-listings" else (
        last_observed if name == "japan-edinet-listings" else None
    )
    return entries, {"observed_from": min(days), "observed_through": last_observed,
                     "upstream_updated_at": update, "distinct_cik_issuers": len(cik) if cik else None}


def _prior_groups(previous, today):
    if (not isinstance(previous, dict) or previous.get("schema") != 1
            or list(COLUMNS) != previous.get("columns") or not isinstance(previous.get("rows"), list)
            or not isinstance(previous.get("sources"), list)):
        return {}
    grouped = {i: [] for i in range(len(SOURCES))}
    for row in previous["rows"]:
        if isinstance(row, list) and len(row) == len(COLUMNS) and type(row[0]) is int and row[0] in grouped:
            grouped[row[0]].append(row)
    result = {}
    for row in previous["sources"]:
        if not isinstance(row, dict):
            continue
        index = row.get("index")
        if type(index) is not int or index not in grouped or SOURCES[index]["name"] != row.get("name"):
            continue
        checked = _read_day(row.get("checked_at"))
        verified = _read_day(row.get("verified_at"))
        if not checked or checked > today:
            continue
        rows = grouped[index]
        if not verified or verified > checked or row.get("rows") != len(rows):
            rows = []
        result[index] = row, rows
    return result


def _provider_snapshot(spec, index, as_of, previous):
    fields = ("observed_from", "observed_through", "upstream_updated_at", "distinct_cik_issuers", "verified_at")
    metadata = {key: value for key, value in spec.items() if key not in {"cap", "floor"}}
    if spec.get("source_link_only"):
        return [], {**metadata, "index": index, "status": "source_link_only", "rows": 0}
    old_meta, old_rows = previous.get(index, ({}, []))
    if _read_day(old_meta.get("checked_at")) == as_of.date():
        return old_rows, {
            **metadata, **{key: old_meta.get(key) for key in fields}, "index": index,
            "checked_at": old_meta["checked_at"], "rows": len(old_rows), "cache_status": "daily_cache",
            "status": old_meta.get("status", "unavailable") if old_rows else "unavailable",
        }
    checked_at = as_of.isoformat()
    try:
        rows, evidence = _stage_provider(spec, index, as_of, old_rows)
        return rows, {**metadata, **evidence, "index": index, "status": "ready", "rows": len(rows),
                      "checked_at": checked_at, "verified_at": checked_at, "cache_status": "refreshed"}
    except (research_sources.SourceError, OSError, TypeError, KeyError, ValueError, csv.Error, zipfile.BadZipFile):
        return old_rows, {
            **metadata, **{key: old_meta.get(key) for key in fields if old_rows}, "index": index,
            "status": "retained" if old_rows else "unavailable", "rows": len(old_rows), "checked_at": checked_at,
            "cache_status": "prior_verified" if old_rows else "none",
            "detail": "Provider did not produce a complete validated directory for this UTC day.",
        }


def collect_listing_catalog(as_of, previous=None):
    """Collect at most once per source per UTC day when the last snapshot is supplied.

    The source number indexes sources. The corresponding source supplies the region
    and observation date for rows with null observed_at. Derive a null id from the
    displayed symbol and, when present, its exchange.
    """
    as_of = _clock(as_of)
    prior = _prior_groups(previous, as_of.date())
    with ThreadPoolExecutor(max_workers=4) as pool:
        staged = list(pool.map(lambda item: _provider_snapshot(item[1], item[0], as_of, prior), enumerate(SOURCES)))
    output = {"schema": 1, "as_of": as_of.isoformat(), "columns": list(COLUMNS),
              "method": "Each verified provider group is complete for its stated scope. Source directory counts may overlap.",
              "row_defaults": {"source": "index in sources", "id": "exchange:symbol, or symbol when exchange is absent",
                               "observed_at": "source.observed_through when null", "region": "source.region"},
              "sources": [metadata for _, metadata in staged], "rows": [row for rows, _ in staged for row in rows]}
    if len(json.dumps(output, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()) > MAX_BYTES:
        raise ValueError("Combined listing catalog exceeds its compact snapshot budget")
    return output
