"""Bounded public profiles, House filing metadata and fresh GDELT headlines."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import research_gdelt as gdelt
from . import research_sources as sources


POLY_DATA = "https://data-api.polymarket.com/v2"
POLY_BOARD = "https://polymarket.com/leaderboard"
POLY_DOCS = "https://docs.polymarket.com/market-data/public-analytics"
POLY_ACTIVITY_DOCS = "https://docs.polymarket.com/trading/wallet-activity"
FILERS_SOURCE = "https://disclosures-clerk.house.gov/FinancialDisclosure"
SEC_SOURCE = "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets"
GDELT_SOURCE = "https://www.gdeltproject.org/"
ADDRESS = re.compile(r"0x[0-9a-f]{40,}", re.IGNORECASE)
SLUG = re.compile(r"[a-zA-Z0-9-]{1,160}")
TRADER_LIMIT = 100
FILER_LIMIT = 100
NEWS_LIMIT = 36
PROFILE_DETAILS = 4
POLY_WINDOW = "month"


class PublicCoverageError(ValueError):
    """A public source failed. Error labels exclude request data."""


def _get(url, query=None, *, timeout=6, max_bytes=8 * 1024 * 1024):
    request = Request(f"{url}?{urlencode(query)}" if query else url, headers={"User-Agent": sources.USER_AGENT})
    try:
        with urlopen(request, timeout=timeout, context=sources._ssl()) as response:
            data = response.read(max_bytes + 1)
    except HTTPError as exc:
        raise PublicCoverageError(f"http_{exc.code}") from None
    except (OSError, EOFError, URLError):
        raise PublicCoverageError("connection_unavailable") from None
    if len(data) > max_bytes:
        raise PublicCoverageError("response_exceeds_budget")
    return data


def _poly(endpoint, query):
    try:
        value = json.loads(_get(f"{POLY_DATA}/{endpoint}", query, max_bytes=512_000))
    except (UnicodeError, json.JSONDecodeError):
        raise PublicCoverageError("invalid_json") from None
    if not isinstance(value, dict) or "data" not in value:
        raise PublicCoverageError("unexpected_data_api_envelope")
    return value


def _clean_text(value, length):
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text or ADDRESS.search(text) or not any(char.isalpha() for char in text):
        return None
    return text[:length]


def _safe_event_slug(value):
    return value if isinstance(value, str) and SLUG.fullmatch(value) and not ADDRESS.search(value) else None


def _rank(value):
    return int(value) if type(value) is int and value > 0 else None


def _scope(status, rows, url, **details):
    return {"status": status, "count": len(rows), "rows": rows, "source_url": url, **details}


def _latest_activity(payload, user, as_of):
    if not isinstance(payload, list):
        return None
    valid = []
    for item in payload[:3]:
        if (not isinstance(item, dict) or item.get("type") != "TRADE" or type(item.get("timestamp")) is not int
                or str(item.get("proxy_wallet") or item.get("user_id") or "").casefold() != user):
            continue
        try:
            stamp = datetime.fromtimestamp(item["timestamp"], tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            continue
        if not datetime(2020, 1, 1, tzinfo=timezone.utc) <= stamp <= as_of:
            continue
        slug = _safe_event_slug(item.get("event_slug") or item.get("slug"))
        valid.append({"observed_at": stamp.isoformat(), "event_title": _clean_text(item.get("title"), 180),
                      "side": item["side"] if item.get("side") in {"BUY", "SELL"} else None,
                      "outcome": _clean_text(item.get("outcome"), 35),
                      "event_url": f"https://polymarket.com/event/{slug}" if slug else None})
    return max(valid, key=lambda row: row["observed_at"], default=None)


def _details(user, as_of):
    output = {"last_activity_at": None, "activity": None, "public_position_value": None, "position_value_unit": None}
    try:
        activity = _latest_activity(_poly("activity", {"user": user, "type": "TRADE", "limit": 3})["data"], user, as_of)
        if activity:
            output.update(activity=activity, last_activity_at=activity["observed_at"])
    except PublicCoverageError:
        pass
    try:
        summary = _poly("value", {"user": user})["data"]
        if isinstance(summary, dict) and str(summary.get("proxy_wallet") or summary.get("user_id") or "").casefold() == user:
            amount = sources._number(summary.get("value"))
            if amount is not None and amount >= 0:
                output.update(public_position_value=amount, position_value_unit="USDC",
                              position_value_label="Polymarket marked position value", activity_source_url=POLY_ACTIVITY_DOCS)
    except PublicCoverageError:
        pass
    return output


def _traders(as_of):
    output, private_users = [], []
    names, cursors = set(), set()
    query = {"time_period": POLY_WINDOW, "limit": 50}
    error = None
    for _ in range(3):
        try:
            response = _poly("leaderboard", query)
        except PublicCoverageError as exc:
            error = str(exc)
            break
        batch = response.get("data")
        if not isinstance(batch, list) or len(batch) > 50:
            error = "unexpected_leaderboard_schema"
            break
        for raw in batch:
            if not isinstance(raw, dict):
                continue
            name = _clean_text(raw.get("user_name"), 80)
            rank = _rank(raw.get("rank"))
            if not name or rank is None or name.casefold() in names:
                continue
            names.add(name.casefold())
            user = raw.get("user_id")
            private_users.append(user.casefold() if isinstance(user, str) and len(user) == 42 and ADDRESS.fullmatch(user) else None)
            output.append({"name": name, "handle": name, "rank": rank, "pnl": sources._number(raw.get("pnl")),
                           "volume": sources._number(raw.get("volume")), "verified_profile": raw.get("verified") is True,
                           "url": POLY_BOARD, "source": "polymarket-leaderboard", "period": POLY_WINDOW})
            if len(output) >= TRADER_LIMIT:
                break
        pagination = response.get("pagination")
        cursor = pagination.get("next_cursor") if isinstance(pagination, dict) else None
        if len(output) >= TRADER_LIMIT or not isinstance(cursor, str) or not cursor or len(cursor) > 2048 or cursor in cursors:
            break
        cursors.add(cursor)
        query["cursor"] = cursor
    selected = [(index, user) for index, user in enumerate(private_users) if user][:PROFILE_DETAILS]
    if selected:
        with ThreadPoolExecutor(max_workers=2) as pool:
            for (index, _), details in zip(selected, pool.map(lambda selected: _details(selected[1], as_of), selected)):
                output[index].update(details)
    status = "ready" if len(output) >= TRADER_LIMIT else "partial" if output else "unavailable" if error else "empty"
    return _scope(status, output, POLY_BOARD, provider_docs=POLY_DOCS, error=error,
                  target=TRADER_LIMIT, details_sampled=len(selected), activity_count=sum(bool(row.get("activity")) for row in output),
                  position_value_count=sum(row.get("public_position_value") is not None for row in output),
                  as_of=as_of.isoformat(), scope="Public display handles on the monthly profit leaderboard.")


def _filers(as_of):
    days = (as_of.date() - as_of.date().replace(month=1, day=1)).days + 1
    names = {}
    entries = 0
    try:
        rows = sources._house("us-house-filings", 1200, days - 1, as_of)
        for row in rows:
            data = row["data"]
            name = _clean_text(data.get("person"), 160)
            if not name:
                continue
            entries += 1
            names.setdefault(name.casefold(), {"name": name, "person": name, "role": "U.S. House periodic transaction report filer",
                                              "district": _clean_text(data.get("district"), 16), "filed_at": data["published_at"],
                                              "filing_type": "Periodic Transaction Report", "url": data["url"],
                                              "source": "us-house-filings", "coverage_basis": "official_filing_index"})
    except (sources.SourceError, OSError, ValueError, KeyError):
        return _scope("unavailable", [], FILERS_SOURCE, target=FILER_LIMIT, error="house_filing_index_unavailable",
                      sec_dataset_url=SEC_SOURCE)
    result = list(names.values())[:FILER_LIMIT]
    return _scope("ready" if len(result) >= FILER_LIMIT else "partial" if result else "empty", result, FILERS_SOURCE,
                  target=FILER_LIMIT, observed_distinct_named_filers=len(names), inspected_filing_index_entries=entries, filing_year=as_of.year,
                  latest_filed_at=max((row["filed_at"] for row in result), default=None),
                  scope="Publicly filed U.S. House periodic transaction report index entries.", sec_dataset_url=SEC_SOURCE)


def _fresh_headlines(as_of):
    released = as_of - gdelt.RELEASE_ALLOWANCE
    window = released.replace(minute=released.minute // 15 * 15, second=0, microsecond=0)
    error = None
    for minutes in (0, 15):
        sampled = window - timedelta(minutes=minutes)
        endpoint = f"{gdelt.ARCHIVE_ROOT}/{sampled:%Y%m%d%H%M%S}.gkg.csv.zip"
        try:
            candidates = gdelt._articles(_get(endpoint), sampled)
        except (PublicCoverageError, sources.SourceError) as exc:
            error = str(exc) if isinstance(exc, PublicCoverageError) else "invalid_gkg_archive"
            continue
        rows, links, publisher_counts = [], set(), {}
        for candidate in candidates:
            data = candidate["data"]
            title = _clean_text(data["title"], 300)
            publisher = _clean_text(data["publisher"], 100)
            if not title or not publisher or ADDRESS.search(data["url"]) or data["url"] in links or publisher_counts.get(publisher, 0) >= 3:
                continue
            publisher_counts[publisher] = publisher_counts.get(publisher, 0) + 1
            links.add(data["url"])
            rows.append({"title": title, "url": data["url"], "publisher": publisher, "category": data["category"],
                         "seen_at": candidate["observed_at"], "time_basis": "GDELT archive capture",
                         "source": "gdelt-gkg", "source_url": endpoint})
            if len(rows) >= NEWS_LIMIT:
                break
        if rows:
            return _scope("ready", rows, GDELT_SOURCE, capture_at=sampled.isoformat(), archive_url=endpoint,
                          publisher_count=len(publisher_counts), timestamp_meaning="Archive capture time")
    return _scope("unavailable" if error else "empty", [], GDELT_SOURCE, error=error)


def collect_public_coverage(as_of):
    """Read provider public lists. Return a bounded, publication-safe projection."""
    if isinstance(as_of, str):
        as_of = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    if not isinstance(as_of, datetime) or as_of.tzinfo is None:
        raise ValueError("An offset-aware as_of time is required")
    as_of = as_of.astimezone(timezone.utc)
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {name: pool.submit(fetch, as_of) for name, fetch in (("traders", _traders), ("filers", _filers), ("news", _fresh_headlines))}
        return {"as_of": as_of.isoformat(), **{name: job.result() for name, job in jobs.items()}}
