"""Observed political transitions from official records and Wikidata office statements."""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import date, datetime, timedelta
from itertools import islice
from urllib.parse import urlsplit

from . import research_sources as sources


SOURCE = "political-history"
KIND = "political_event"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIDATA_USER_AGENT = (
    "PolymarketPoliticalHistory/1.0 (https://github.com/mcharniuk1-spec/polymarket)"
)
WIKIDATA_LICENSE = "https://creativecommons.org/publicdomain/zero/1.0/"
COUNTRY_ITEMS = {
    "UKR": "Q212", "POL": "Q36", "ROU": "Q218", "MDA": "Q217", "SVK": "Q214",
    "HUN": "Q28", "CZE": "Q213", "BGR": "Q219", "GEO": "Q230", "LTU": "Q37",
    "LVA": "Q211", "EST": "Q191", "USA": "Q30", "CAN": "Q16", "GBR": "Q145",
    "DEU": "Q183", "FRA": "Q142", "CHN": "Q148", "JPN": "Q17", "IND": "Q668",
    "THA": "Q869", "BRA": "Q155", "ZAF": "Q258", "AUS": "Q408", "NZL": "Q664",
    "KOR": "Q884", "TWN": "Q865", "ISR": "Q801", "IRN": "Q794", "RUS": "Q159",
    "VEN": "Q717", "ARG": "Q414", "MEX": "Q96", "TUR": "Q43", "NLD": "Q55",
    "BEL": "Q31", "ESP": "Q29", "ITA": "Q38", "PRT": "Q45", "AUT": "Q40",
    "CHE": "Q39", "SWE": "Q34", "NOR": "Q20", "DNK": "Q35", "FIN": "Q33",
    "GRC": "Q41", "SRB": "Q403", "IDN": "Q252", "PHL": "Q928", "PAK": "Q843",
    "BGD": "Q902", "HKG": "Q8646", "SGP": "Q334",
}
DEFAULT_COUNTRIES = (
    "UKR", "POL", "ROU", "MDA", "SVK", "HUN", "CZE", "BGR", "GEO", "LTU",
    "LVA", "EST", "USA", "CAN", "GBR", "DEU", "FRA", "CHN", "JPN", "IND",
    "THA", "BRA", "ZAF", "AUS", "NZL", "KOR", "TWN", "ISR", "IRN", "RUS",
)
STATE = "head_of_state"
GOVERNMENT = "head_of_government"
ROLES = {"P35": STATE, "P6": GOVERNMENT}
BOUNDARIES = {"P580": "term_start", "P582": "term_end"}
ENTITY_ID = re.compile(r"Q[1-9][0-9]*\Z")
COUNTRY_CODE = re.compile(r"[A-Z]{3}\Z")
WIKIDATA_TIME = re.compile(r"\+(\d{4})-(\d{2})-(\d{2})T\d{2}:\d{2}:\d{2}Z\Z")

US_HOUSE = "https://history.house.gov/Institution/Impeachment/Impeachment-List/"
US_SENATE = "https://www.senate.gov/about/powers-procedures/impeachment/impeachment-list.htm"
BRA_SENATE = "https://www12.senado.leg.br/noticias/materias/"
UK_TRUSS = "https://www.gov.uk/government/people/elizabeth-truss"
KOREA_YOON = "https://english.ccourt.go.kr/site/eng/ex/bbs/List.do?cbIdx=1143&searchBcIdx=4258448"
KOREA_YOON_FACTS = "https://ccourt.go.kr/site/kor/ex/bbs/View.do?bcIdx=4253958&cbIdx=1106"

# Dated official acts selected for their relevance. Absence from this list has no meaning.
OFFICIAL_EVENTS = (
    ("UKR", "rada-757-vii", "2014-02-22", "constitutional_resolution", STATE, "Viktor Yanukovych",
     "Rada determines the president withdrew from performing constitutional duties and calls early elections",
     "Verkhovna Rada of Ukraine", "https://www.rada.gov.ua/news/Povidomlennya/87969.html", "Resolution 757-VII"),
    ("UKR", "zelenskyy-oath", "2019-05-20", "term_start", STATE, "Volodymyr Zelenskyy",
     "Volodymyr Zelenskyy takes the presidential oath", "President of Ukraine",
     "https://www.president.gov.ua/en/news/volodimir-zelenskij-sklav-prisyagu-prezidenta-ukrayini-55477", "Oath of office"),
    ("UKR", "svyrydenko-appointment", "2025-07-17", "term_start", GOVERNMENT, "Yulia Svyrydenko",
     "Rada appoints Yulia Svyrydenko as prime minister", "Verkhovna Rada of Ukraine",
     "https://www.rada.gov.ua/en/print/264130.html", "Parliamentary appointment"),
    ("POL", "tusk-appointment", "2023-12-13", "term_start", GOVERNMENT, "Donald Tusk",
     "Donald Tusk takes office as prime minister", "Chancellery of the Prime Minister of Poland",
     "https://www.gov.pl/web/primeminister/president-andrzej-duda-appoints-prime-minister-donald-tusk-and-a-new-council-of-ministers",
     "Appointment and commencement of office"),
    ("USA", "nixon-resignation", "1974-08-09", "resignation", STATE, "Richard Nixon",
     "Richard Nixon resigns the presidency", "US National Archives",
     "https://www.archives.gov/files/historical-docs/doc-content/images/nixon-resignation-letter.pdf", "Resignation letter"),
    ("USA", "trump-first-house-vote", "2019-12-18", "impeachment_vote", STATE, "Donald Trump",
     "The House impeaches President Donald Trump", "US House of Representatives", US_HOUSE, "H.Res.755"),
    ("USA", "trump-first-senate-acquittal", "2020-02-05", "acquittal", STATE, "Donald Trump",
     "The Senate acquits Donald Trump in the first impeachment trial", "US Senate", US_SENATE, "Final Senate action"),
    ("USA", "trump-second-house-vote", "2021-01-13", "impeachment_vote", STATE, "Donald Trump",
     "The House impeaches President Donald Trump a second time", "US House of Representatives", US_HOUSE, "H.Res.24"),
    ("USA", "trump-second-senate-acquittal", "2021-02-13", "acquittal", STATE, "Donald Trump",
     "The Senate acquits Donald Trump in the second impeachment trial", "US Senate",
     "https://www.senate.gov/legislative/LIS/roll_call_votes/vote1171/vote_117_1_00059.htm", "Senate roll call 59"),
    ("GBR", "truss-term-start", "2022-09-06", "term_start", GOVERNMENT, "Elizabeth Truss",
     "Elizabeth Truss takes office as prime minister", "UK Government", UK_TRUSS, "Dates of service"),
    ("GBR", "truss-term-end", "2022-10-25", "term_end", GOVERNMENT, "Elizabeth Truss",
     "Elizabeth Truss leaves office as prime minister", "UK Government", UK_TRUSS, "Dates of service"),
    ("GBR", "charles-proclamation", "2022-09-10", "accession_proclamation", STATE, "Charles III",
     "The Accession Council proclaims Charles III as king", "The Royal Family",
     "https://www.royal.uk/accession-council-and-principal-proclamation-0", "Accession Council proclamation"),
    ("FRA", "macron-dissolution-announcement", "2024-06-09", "dissolution_announcement", STATE, "Emmanuel Macron",
     "Emmanuel Macron announces the dissolution of the National Assembly", "Élysée",
     "https://www.elysee.fr/emmanuel-macron/2024/06/09/adresse-aux-francais-4", "Presidential address"),
    ("BRA", "rousseff-removal", "2016-08-31", "removal", STATE, "Dilma Rousseff",
     "The Senate removes Dilma Rousseff from the presidency following impeachment", "Brazilian Federal Senate",
     "https://legis.senado.leg.br/norma/562339/publicacao/15634840", "Resolution 35 of 2016, articles 1–3"),
    ("BRA", "temer-inauguration", "2016-08-31", "term_start", STATE, "Michel Temer",
     "Michel Temer is sworn in as president", "Brazilian Federal Senate",
     BRA_SENATE + "2016/08/31/dilma-rousseff-perde-o-mandato-e-temer-e-confirmado-presidente", "Presidential oath"),
    ("BRA", "lula-third-inauguration", "2023-01-01", "term_start", STATE, "Luiz Inácio Lula da Silva",
     "Luiz Inácio Lula da Silva takes the presidential oath for a third term", "Brazilian Federal Senate",
     BRA_SENATE + "2023/01/01/congresso-empossa-lula-e-alckmin-na-presidencia-da-republica", "Inauguration"),
    ("KOR", "park-removal", "2017-03-10", "removal", STATE, "Park Geun-hye",
     "The Constitutional Court removes President Park Geun-hye", "Constitutional Court of Korea",
     "https://english.ccourt.go.kr/site/eng/ex/bbs/View.do?bcIdx=984856&cbIdx=1142", "2016Hun-Na1"),
    ("KOR", "yoon-emergency-martial-law", "2024-12-03", "martial_law_declaration", STATE, "Yoon Suk-yeol",
     "Yoon Suk-yeol declares emergency martial law", "Constitutional Court of Korea", KOREA_YOON_FACTS, "2024Hun-Na8, facts"),
    ("KOR", "yoon-emergency-martial-law-lifted", "2024-12-04", "martial_law_lifted", STATE, "Yoon Suk-yeol",
     "The State Council votes to lift emergency martial law", "Constitutional Court of Korea",
     KOREA_YOON_FACTS, "2024Hun-Na8, facts"),
    ("KOR", "yoon-assembly-impeachment", "2024-12-14", "impeachment_vote", STATE, "Yoon Suk-yeol",
     "The National Assembly votes to impeach Yoon Suk-yeol", "Constitutional Court of Korea",
     KOREA_YOON_FACTS, "2024Hun-Na8, facts"),
    ("KOR", "yoon-removal", "2025-04-04", "removal", STATE, "Yoon Suk-yeol",
     "The Constitutional Court removes President Yoon Suk-yeol", "Constitutional Court of Korea",
     KOREA_YOON, "2024Hun-Na8, decision"),
)


def _official(countries: set[str], cutoff: date, today: date) -> Iterator[dict]:
    for country, key, stamp, operation, role, person, title, provider, url, locator in OFFICIAL_EVENTS:
        if country in countries and cutoff <= date.fromisoformat(stamp) <= today:
            yield sources._row(
                "quantitative", SOURCE, KIND, f"{country}:official:{key}", stamp,
                country=country, operation=operation, role=role, person=person, title=title,
                provider=provider, url=url, reference_urls=[url], reference_locator=locator,
                time_precision="day", date_basis="official_event_date", date_start=stamp, date_end=stamp,
                verification="official_record", coverage_scope="selected_official_events",
                availability_basis="historical_record",
            )


def _date_range(snak: dict) -> tuple[date, date, str] | None:
    value = snak.get("datavalue", {}).get("value")
    if not isinstance(value, dict) or value.get("before") or value.get("after"):
        return None
    if not str(value.get("calendarmodel", "")).endswith("/Q1985727"):
        return None
    match = WIKIDATA_TIME.fullmatch(str(value.get("time", "")))
    if not match:
        return None
    year, month, day = map(int, match.groups())
    try:
        if value.get("precision") == 11:
            day = date(year, month, day)
            return day, day, "day"
        if value.get("precision") == 10:
            return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1]), "month"
        if value.get("precision") == 9:
            return date(year, 1, 1), date(year, 12, 31), "year"
    except ValueError:
        return None
    return None


def _one_boundary(statement: dict, field: str) -> tuple[date, date, str] | None:
    values = statement.get("qualifiers", {}).get(field, [])
    ranges = {_date_range(value) for value in values}
    if len(ranges) == 1:
        return ranges.pop()
    return None


def _references(statement: dict) -> list[str]:
    urls = []
    for reference in statement.get("references", []):
        for snak in reference.get("snaks", {}).get("P854", []):
            candidate = snak.get("datavalue", {}).get("value")
            try:
                parts = urlsplit(candidate) if isinstance(candidate, str) else None
                if parts and parts.scheme == "https" and parts.hostname and not (parts.username or parts.password):
                    urls.append(candidate)
            except ValueError:
                continue
    return list(dict.fromkeys(urls))[:8]


def _entities(ids: list[str], props: str) -> dict:
    import json

    try:
        result = json.loads(sources._get(WIKIDATA_API, {
            "action": "wbgetentities", "ids": "|".join(ids), "props": props, "languages": "en",
            "languagefallback": 1, "format": "json", "maxlag": 5,
        }, user_agent=WIKIDATA_USER_AGENT))
    except (ValueError, UnicodeError) as exc:
        raise sources.SourceError("Wikidata: expected JSON entity data") from exc
    entities = result.get("entities") if isinstance(result, dict) else None
    if not isinstance(entities, dict):
        raise sources.SourceError("Wikidata: entity data unavailable")
    return entities


def _wikidata_terms(country: str, item: str, entity: dict, cutoff: date, today: date) -> Iterator[dict]:
    revision = entity.get("lastrevid")
    for prop, role in ROLES.items():
        for claim in entity.get("claims", {}).get(prop, []):
            value = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
            person_id = value.get("id") if isinstance(value, dict) else None
            statement_id = claim.get("id")
            if (claim.get("rank") == "deprecated" or not ENTITY_ID.fullmatch(str(person_id))
                    or not isinstance(statement_id, str) or not statement_id.startswith(f"{item}$")):
                continue
            start, end = (_one_boundary(claim, field) for field in BOUNDARIES)
            if start and end and start[0] > end[1]:
                continue
            for (field, operation), boundary in zip(BOUNDARIES.items(), (start, end)):
                if not boundary:
                    continue
                earliest, latest, precision = boundary
                if latest > today or latest < cutoff:
                    continue
                yield sources._row(
                    "quantitative", SOURCE, KIND, f"{country}:{statement_id}:{field}", latest.isoformat(),
                    country=country, operation=operation, role=role, person=None, person_id=person_id,
                    provider="Wikidata", url=f"https://www.wikidata.org/wiki/{item}#{prop}",
                    person_url=f"https://www.wikidata.org/wiki/{person_id}", country_item=item,
                    reference_urls=_references(claim), statement_id=statement_id, revision=revision,
                    time_precision=precision, date_start=earliest.isoformat(), date_end=latest.isoformat(),
                    date_basis="wikidata_term_qualifier", qualifier=field, verification="structured_secondary",
                    coverage_scope="available_country_statements", availability_basis="historical_record",
                    license_url=WIKIDATA_LICENSE,
                )


def _fill_titles(rows: list[dict]) -> None:
    people = sorted({row["data"]["person_id"] for row in rows if row["data"].get("person_id")})
    labels = {}
    for start in range(0, len(people), 50):
        batch = people[start:start + 50]
        for ident, record in _entities(batch, "labels").items():
            label = record.get("labels", {}).get("en", {}).get("value")
            if isinstance(label, str) and label.strip():
                labels[ident] = label
    for row in rows:
        data = row["data"]
        if ident := data.get("person_id"):
            data["person"] = labels.get(ident)
            label = data["person"] or ident
            office = data["role"].removeprefix("head_of_")
            action = "term starts" if data["operation"] == "term_start" else "term ends"
            data["title"] = f"{label} · Head of {office} {action}"


def _identity(row: dict) -> tuple:
    data = row["data"]
    person = str(data["person"] or data.get("person_id")).casefold()
    return data["country"], data["operation"], data["role"], row["observed_at"], data["time_precision"], person


def collect_political_history(
    *, limit: int, lookback_days: int, countries: Iterable[str] = DEFAULT_COUNTRIES,
    country_items: Mapping[str, str] | None = None, now: date | datetime | None = None,
    include_structured: bool = True,
) -> Iterator[dict]:
    """Return a bounded retrospective sample across country and source groups.

    There is no complete impeachment register. Structured claims may omit dates, people,
    acting terms or entire periods. They do not prove availability on the event date.
    """
    selected = tuple(dict.fromkeys(countries))
    items = COUNTRY_ITEMS if country_items is None else {**COUNTRY_ITEMS, **country_items}
    if not 1 <= limit <= 20_000 or not 1 <= lookback_days <= 73_050:
        raise ValueError("Political history requires 1–20,000 rows and up to 200 years")
    if (not selected or len(selected) > 40 or any(
        not COUNTRY_CODE.fullmatch(country) or not ENTITY_ID.fullmatch(items.get(country, ""))
        for country in selected
    )):
        raise ValueError("Select 1–40 registered country ISO3 codes")
    clock = now or sources._now()
    today = clock.date() if isinstance(clock, datetime) else clock
    cutoff = today - timedelta(days=lookback_days)
    official = list(_official(set(selected), cutoff, today))
    # Keep one evidence row for each exact identity. Priority source rows survive duplicates.
    seen = {_identity(row) for row in official}
    groups = {country: [] for country in selected}
    for row in sorted(official, key=lambda row: row["observed_at"], reverse=True):
        groups[row["data"]["country"]].append(row)
    if include_structured:
        terms = {country: [] for country in selected}
        for start in range(0, len(selected), 3):
            batch = selected[start:start + 3]
            entities = _entities([items[country] for country in batch], "claims|info")
            for country in batch:
                item = items[country]
                terms[country] = sorted(
                    _wikidata_terms(country, item, entities.get(item, {}), cutoff, today),
                    key=lambda row: (row["observed_at"], row["key"]), reverse=True,
                )[:limit]
        retained = list(islice(sources._interleave(terms.values()), limit))
        _fill_titles(retained)
        for row in retained:
            identity = _identity(row)
            if identity not in seen:
                groups[row["data"]["country"]].append(row)
                seen.add(identity)
        for rows in groups.values():
            rows.sort(key=lambda row: (row["observed_at"], row["data"]["verification"] == "official_record"), reverse=True)
    yield from islice(sources._interleave(groups.values()), limit)
