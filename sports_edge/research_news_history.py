"""Curated current-events dates with cited publisher links and explicit time provenance."""
from __future__ import annotations

import calendar
import hashlib
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from itertools import islice
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from . import research_sources as sources


SOURCE = "news-history-2026"
ARCHIVE_YEAR = 2026
ARCHIVE_ROOT = "https://en.wikipedia.org/wiki/Portal:Current_events"
NEWS_TIMEZONE = ZoneInfo("Europe/Sofia")
DAILY_BUDGET = 8
CATEGORIES = (
    "business and economy", "politics and elections", "international relations",
    "armed conflicts and attacks", "science and technology", "law and crime",
    "health and environment", "disasters and accidents",
)
CATEGORY_ORDER = {label: index for index, label in enumerate(CATEGORIES)}
TRACKING_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


def _text(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


def _publisher_url(url: str) -> str | None:
    if url.startswith("//"):
        url = "https:" + url
    parsed = urlsplit(url)
    if not sources._is_web_link(url) or parsed.hostname.endswith((".wikipedia.org", ".wikimedia.org")):
        return None
    retained = [(name, value) for name, value in parse_qsl(parsed.query, keep_blank_values=True)
                if not name.lower().startswith("utm_") and name.lower() not in TRACKING_KEYS]
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path, urlencode(retained), ""))


def _explicit_url_day(url: str) -> date | None:
    path = urlsplit(url).path
    match = re.search(r"(?<!\d)(20\d{2})[-/](\d{1,2})[-/](\d{1,2})(?!\d)", path)
    if match is None:
        match = re.search(r"/(20\d{2})(\d{2})(\d{2})[-/]", path)
    if match:
        try:
            return date(*map(int, match.groups()))
        except ValueError:
            return None
    return None


@dataclass
class _Entry:
    category: str
    text: list[str] = field(default_factory=list)
    citations: list[tuple[str, str]] = field(default_factory=list)


class _ArchiveParser(HTMLParser):
    def __init__(self, year: int, month: int):
        super().__init__(convert_charrefs=True)
        self.year = year
        self.month = month
        self.day: date | None = None
        self.content_depth = 0
        self.div_depth = 0
        self.category = ""
        self.heading: list[str] | None = None
        self.entries: list[_Entry] = []
        self.link_url: str | None = None
        self.link_label: list[str] = []
        self.items: dict[date, list[tuple[str, str, str, str]]] = defaultdict(list)

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        attrs = dict(attributes)
        classes = (attrs.get("class") or "").split()
        if tag == "div":
            self.div_depth += 1
            if "current-events-main" in classes:
                self.category = ""
                identifier = attrs.get("id") or ""
                day_match = re.fullmatch(fr"{self.year}_{calendar.month_name[self.month]}_(\d{{1,2}})", identifier)
                self.day = date(self.year, self.month, int(day_match[1])) if day_match else None
            if "current-events-content" in classes and self.day:
                self.content_depth = self.div_depth
        if not self.content_depth:
            return
        if tag == "p" and not self.entries:
            self.heading = []
        elif tag == "li":
            self.entries.append(_Entry(self.category))
        elif tag == "a" and self.entries and "external" in classes:
            self.link_url = _publisher_url(attrs.get("href") or "")
            self.link_label = []

    def handle_data(self, data: str) -> None:
        if not self.content_depth:
            return
        if self.link_url:
            self.link_label.append(data)
        elif self.entries:
            self.entries[-1].text.append(data)
        elif self.heading is not None:
            self.heading.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.content_depth:
            if tag == "p" and self.heading is not None:
                self.category = _text(self.heading).lower()
                self.heading = None
            elif tag == "a" and self.link_url and self.entries:
                publisher = _text(self.link_label).strip("()[] ")
                self.entries[-1].citations.append((self.link_url, publisher))
                self.link_url = None
            elif tag == "li" and self.entries:
                entry = self.entries.pop()
                title = _text(entry.text).rstrip(" .;:")
                if title and self.day and entry.category in CATEGORY_ORDER:
                    self.items[self.day].extend((entry.category, title, url, publisher)
                                                for url, publisher in entry.citations)
        if tag == "div":
            if self.content_depth == self.div_depth:
                self.content_depth = 0
                self.day = None
                self.entries.clear()
                self.link_url = None
                self.heading = None
            self.div_depth -= 1


def _month_rows(page: str, year: int, month: int, start: date, end: date, archive_url: str):
    parser = _ArchiveParser(year, month)
    parser.feed(page)
    parser.close()
    if not parser.items:
        raise sources.SourceError(f"Wikipedia {year}-{month:02}: cited event table unavailable")
    revision = re.search(r'"wgRevisionId"\s*:\s*(\d+)', page)
    archive_revision = f"https://en.wikipedia.org/w/index.php?oldid={revision[1]}" if revision else archive_url
    for day, entries in sorted(parser.items.items()):
        if not start <= day <= end:
            continue
        groups: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
        seen: set[str] = set()
        for category, title, url, publisher in entries:
            # A citation can be added later. Reject links that explicitly advertise a future date.
            url_day = _explicit_url_day(url)
            if url_day and url_day > end:
                continue
            if url not in seen:
                seen.add(url)
                groups[category].append((category, title, url, publisher))
        # Sample across topics to avoid letting conflict coverage crowd out rates, politics and trade.
        queues = (groups.get(category, []) for category in CATEGORIES)
        for category, title, url, publisher in islice(sources._interleave(queues), DAILY_BUDGET):
            stamp = day.isoformat()
            key = hashlib.sha256(url.encode()).hexdigest()
            yield sources._row(
                "news", SOURCE, "article", key, stamp, title=title[:350], title_source="archive_event_abstract",
                url=url, summary="", publisher=publisher or urlsplit(url).hostname, region="Global", language="en",
                category=category, published_at=None, event_date=stamp, time_precision="day",
                time_basis="archive_event_date", citation_status="publisher_link_in_archive",
                archive_url=f"{archive_url}#{year}_{calendar.month_name[month]}_{day.day}",
                archive_revision_url=archive_revision, archive_license="CC BY-SA 4.0",
            )


def collect_history(source: str, limit: int, lookback_days: int, now: datetime):
    """Replay recent 2026 days and deduplicate linked URLs across page/month boundaries."""
    if source != SOURCE:
        raise ValueError(f"unexpected news archive source: {source}")
    today = now.astimezone(NEWS_TIMEZONE).date()
    end = min(today, date(ARCHIVE_YEAR, 12, 31))
    start = max(today - timedelta(days=lookback_days - 1), date(ARCHIVE_YEAR, 1, 1))
    month_override = os.environ.get("RESEARCH_NEWS_HISTORY_MONTH")
    if month_override:
        match = re.fullmatch(fr"{ARCHIVE_YEAR}-(0[1-9]|1[0-2])", month_override)
        if match is None:
            raise ValueError(f"RESEARCH_NEWS_HISTORY_MONTH must be {ARCHIVE_YEAR}-MM")
        month = int(match[1])
        start = max(start, date(ARCHIVE_YEAR, month, 1))
        end = min(end, date(ARCHIVE_YEAR, month, calendar.monthrange(ARCHIVE_YEAR, month)[1]))
    if start > end:
        return
    seen: set[str] = set()
    for month in range(end.month, start.month - 1, -1):
        archive_url = f"{ARCHIVE_ROOT}/{calendar.month_name[month]}_{ARCHIVE_YEAR}"
        page = sources._get(archive_url).decode("utf-8")
        for row in _month_rows(page, ARCHIVE_YEAR, month, start, end, archive_url):
            if row["key"] not in seen:
                seen.add(row["key"])
                yield row
                if len(seen) == limit:
                    return
