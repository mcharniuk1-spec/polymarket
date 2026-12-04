"""Sample point-in-time news headlines from public 15-minute GDELT GKG archives."""
from __future__ import annotations

import hashlib
import html
import re
import zipfile
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from io import BytesIO, TextIOWrapper
from itertools import zip_longest
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import research_sources as sources


SOURCE = "gdelt-2026-sample"
ARCHIVE_ROOT = "https://data.gdeltproject.org/gdeltv2"
MAX_ARCHIVES = 16
MAX_DAYS = 90
MAX_COMPRESSED_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_TEXT_BYTES = 40 * 1024 * 1024
MAX_ARTICLES_PER_PUBLISHER = 12
RELEASE_ALLOWANCE = timedelta(hours=1)
TITLE = re.compile(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>")
TRACKING = {"fbclid", "gclid", "mc_cid", "mc_eid"}
PUBLIC_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
GENERIC_TITLE = {"home", "news", "breaking news", "homepage", "site map", "log in", "subscribe"}
SIGNALS = {
    "Macroeconomics": (
        ("ECON_", "TAX_ECON_", "WB_1104_MACROECONOMIC_", "WB_507_ENERGY_AND_EXTRACTIVES", "EPU_ECONOMY"),
        r"\b(?:inflation|unemployment|central banks?|interest rates?|federal reserve|monetary policy|gdp|oil prices?|commodities|opec)\b",
    ),
    "Trade and equities": (
        ("WB_698_TRADE", "TAX_FNCACT_CEO", "ECON_STOCKMARKET"),
        r"\b(?:tariffs?|stocks?|equities|stock markets?|share prices?|corporate earnings|ipo|trade deals?|nasdaq|s&p 500|dow jones)\b",
    ),
    "Politics and policy": (
        ("ELECTION", "USPEC_POLICY", "EPU_POLICY_LAW"),
        r"\b(?:elections?|ballots?|referendum|parliament|congress|executive orders?|white house|sanctions?|ceasefire|trade policy)\b",
    ),
}


def _sample_windows(now: datetime, limit: int, lookback_days: int) -> list[datetime]:
    available = (now - RELEASE_ALLOWANCE).date()
    # Completed UTC days prevent the sample set from changing within an incomplete day.
    end = available - timedelta(days=1)
    start = max((now - timedelta(days=min(lookback_days, MAX_DAYS))).date(), now.date().replace(month=1, day=1))
    days = (end - start).days + 1
    if days <= 0 or limit <= 0:
        return []
    size = min(days, MAX_ARCHIVES, max(1, (limit + 29) // 30))
    offsets = [(days - 1) * index // (size - 1) for index in range(size)] if size > 1 else [days - 1]
    result = []
    for offset in offsets:
        day = start + timedelta(days=offset)
        moment = datetime.combine(day, time((day.toordinal() % 4) * 6, 30, tzinfo=timezone.utc))
        if now - timedelta(days=lookback_days) <= moment:
            result.append(moment)
    return result


def _url(raw: str) -> str | None:
    if len(raw) > 2048 or any(char.isspace() for char in raw):
        return None
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").casefold()
        port = parts.port
    except (ValueError, UnicodeError):
        return None
    if parts.scheme != "https" or not host or parts.username is not None or port not in {None, 443} or not parts.path.strip("/"):
        return None
    if not PUBLIC_DOMAIN.fullmatch(host) or host.endswith((".localhost", ".local", ".internal", ".invalid", ".test", ".example")):
        return None
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if not key.casefold().startswith("utm_") and key.casefold() not in TRACKING]
    return urlunsplit(("https", host, parts.path, urlencode(query), ""))


def _topic(title: str, column: str) -> str | None:
    themes = tuple(item.partition(",")[0] for item in column.split(";"))
    for name, (_, words) in SIGNALS.items():
        if re.search(words, title, re.IGNORECASE):
            return name
    for name, (prefixes, _) in SIGNALS.items():
        if any(theme.startswith(prefixes) for theme in themes):
            return name
    return None


def _articles(payload: bytes, window: datetime) -> list[dict]:
    stamp = window.strftime("%Y%m%d%H%M%S")
    archive_name = f"{stamp}.gkg.csv"
    endpoint = f"{ARCHIVE_ROOT}/{archive_name}.zip"
    groups = defaultdict(list)
    try:
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            members = archive.infolist()
            if len(members) != 1 or members[0].filename != archive_name or members[0].file_size > MAX_ARCHIVE_TEXT_BYTES:
                raise sources.SourceError("GDELT: unexpected archive member or decompression size")
            with archive.open(members[0]) as member, TextIOWrapper(member, encoding="utf-8", errors="replace") as records:
                for line in records:
                    fields = line.rstrip("\r\n").split("\t")
                    if len(fields) != 27 or fields[1] != stamp or fields[2] != "1":
                        continue
                    headline = TITLE.search(fields[26])
                    if not headline:
                        continue
                    title = " ".join(html.unescape(headline[1]).split())
                    if not 12 <= len(title) <= 500 or title.casefold() in GENERIC_TITLE or not any(char.isalpha() for char in title):
                        continue
                    topic = _topic(title, fields[8])
                    url = _url(fields[4].strip()) if topic else None
                    if not url:
                        continue
                    publisher = fields[3].strip() or urlsplit(url).hostname
                    key = hashlib.sha256(url.encode()).hexdigest()
                    groups[topic].append(sources._row(
                        "news", SOURCE, "article", key, window.isoformat(),
                        title=title, url=url, publisher=publisher, category=topic, region="Global archive",
                        archive_url=endpoint, archive_record_id=fields[0],
                        available_at=(window + RELEASE_ALLOWANCE).isoformat(),
                        availability_basis="archived_snapshot", time_basis="archive_capture", time_precision="minute",
                    ))
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        if isinstance(exc, sources.SourceError):
            raise
        raise sources.SourceError("GDELT: invalid compressed headline archive") from exc
    return [row for group in zip_longest(*(groups[name] for name in SIGNALS)) for row in group if row]


def collect_gdelt(*, limit: int, lookback_days: int):
    """Yield a bounded, date-spread headline sample without synthesizing publication times."""
    windows = _sample_windows(sources._now(), limit, lookback_days)
    if not windows:
        return
    seen = set()
    publisher_counts = defaultdict(int)
    downloaded = total = fetched = 0
    for index, window in enumerate(windows):
        if downloaded > MAX_COMPRESSED_BYTES - sources.MAX_RESPONSE_BYTES:
            break
        endpoint = f"{ARCHIVE_ROOT}/{window:%Y%m%d%H%M%S}.gkg.csv.zip"
        try:
            payload = sources._get(endpoint)
        except sources.SourceError as exc:
            if "HTTP 404" in str(exc):
                continue
            raise
        fetched += 1
        downloaded += len(payload)
        quota = (limit - total + len(windows) - index - 1) // (len(windows) - index)
        taken = 0
        for row in _articles(payload, window):
            publisher = row["data"]["publisher"]
            if row["key"] in seen or publisher_counts[publisher] >= MAX_ARTICLES_PER_PUBLISHER:
                continue
            yield row
            seen.add(row["key"])
            publisher_counts[publisher] += 1
            total += 1
            taken += 1
            if taken >= quota or total >= limit:
                break
        if total >= limit:
            break
    if not fetched:
        raise sources.SourceError("GDELT: no requested archives were available")
