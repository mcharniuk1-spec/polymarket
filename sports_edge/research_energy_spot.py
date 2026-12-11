"""Public daily energy spot prices from EIA's dated history tables."""

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import re

from . import research_sources as api

SOURCE = "eia-energy"
SERIES = {
    "DCOILWTICO": ("Cushing WTI spot", "USD/barrel", "https://www.eia.gov/dnav/pet/hist/RWTCd.htm"),
    "DCOILBRENTEU": ("Europe Brent spot", "USD/barrel", "https://www.eia.gov/dnav/pet/hist/RBRTED.htm"),
    "DHHNGSP": ("Henry Hub natural gas spot", "USD/MMBtu", "https://www.eia.gov/dnav/ng/hist/rngwhhdD.htm"),
}
WEEK = re.compile(r"(\d{4}) ([A-Za-z]{3})-\s*(\d{1,2}) to [A-Za-z]{3}-\s*\d{1,2}")


class _HistoryTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cells = []
        self.cell = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.cells = []
        elif tag in {"td", "th"}:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None:
            self.cells.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and len(self.cells) == 6 and WEEK.fullmatch(self.cells[0]):
            self.rows.append(tuple(self.cells))


def history_rows(key, markup, since, until):
    title, unit, url = SERIES[key]
    parser = _HistoryTable()
    parser.feed(markup)
    if not parser.rows:
        raise api.SourceError("EIA daily table was unavailable")
    for label, *prices in parser.rows:
        year, month, day = WEEK.fullmatch(label).groups()
        week = datetime.strptime(f"{year} {month} {day}", "%Y %b %d").date()
        if week.weekday():
            raise api.SourceError("EIA weekly header was not Monday")
        for day_index, field in enumerate(prices):
            date = week + timedelta(days=day_index)
            value = api._number(field)
            if value is not None and since <= date <= until:
                yield api._row("quantitative", SOURCE, "series", key, date.isoformat(),
                               name=title, unit=unit, value=value, frequency="daily", sector="Energy",
                               publisher="US Energy Information Administration", price_basis="spot",
                               time_basis="reference_period", vintage="latest_revision", url=url)


def energy_spot():
    today = datetime.now(timezone.utc).date()
    since = today - timedelta(days=45)
    rows, failed = [], 0
    for key, (_, _, url) in SERIES.items():
        try:
            rows.extend(history_rows(key, api._get(url).decode("utf-8", errors="replace"), since, today))
        except (api.SourceError, OSError, ValueError):
            failed += 1
    return rows, ("partial" if failed else "published_history") if rows else "unavailable"
