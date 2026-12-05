"""Replay-safe, source-linked public evidence for Zeta paper research."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from ipaddress import ip_address
from itertools import zip_longest
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .research_fundamentals import ALIASES
from .research_insights import MIN_ALIGNED_DAYS
from .research_scope import normalize_category_id


MAX_MARKETS = 28
MAX_NODES = 160
MAX_LINKS = 260
MAX_CONTENT_BYTES = 320_000
PRIVATE_SOURCE = "keyless-us-equity"
COUNTRIES = {
    "UKR": "Ukraine", "USA": "United States", "GBR": "United Kingdom", "CHN": "China",
    "TWN": "Taiwan", "POL": "Poland", "ROU": "Romania", "MDA": "Moldova", "DEU": "Germany",
    "FRA": "France", "JPN": "Japan", "IND": "India", "KOR": "South Korea", "CAN": "Canada",
    "BRA": "Brazil", "AUS": "Australia", "ISR": "Israel", "IRN": "Iran", "RUS": "Russia",
    "TUR": "Türkiye", "VEN": "Venezuela", "MEX": "Mexico", "ITA": "Italy", "ESP": "Spain",
}
COUNTRY_ALIASES = {"USA": ("USA", "U.S.", "United States of America"), "GBR": ("Britain", "U.K."),
                   "KOR": ("Republic of Korea",), "TUR": ("Turkey",)}
ISO2_TO_ISO3 = {
    "UA": "UKR", "US": "USA", "GB": "GBR", "CN": "CHN", "TW": "TWN", "PL": "POL",
    "RO": "ROU", "MD": "MDA", "DE": "DEU", "FR": "FRA", "JP": "JPN", "IN": "IND",
    "KR": "KOR", "CA": "CAN", "BR": "BRA", "AU": "AUS", "IL": "ISR", "IR": "IRN",
    "RU": "RUS", "TR": "TUR", "VE": "VEN", "MX": "MEX", "IT": "ITA", "ES": "ESP",
}
PUBLIC_QUERY_KEYS = {"bcidx", "cbidx", "country", "id", "locations", "oldid", "series_id", "symbol"}
KINDS = {name: index for index, name in enumerate(
    ("architecture", "market", "decision", "factor", "event", "news", "country", "company", "person", "asset", "topic")
)}
FACTORS = {
    "probability": ("Research estimate", "probability"),
    "side_probability": ("Research estimate for selected side", "probability"),
    "venue_quote": ("Observed side ask", "price per outcome share"),
    "entry_price": ("Assumed paper entry after costs", "price per outcome share"),
    "limit_price": ("Paper price limit", "price per outcome share"),
    "net_edge": ("Recorded edge after costs", "probability difference"),
    "expected_pnl": ("Expected paper P&L", "paper units"),
    "stake": ("Paper stake", "paper units"),
    "liquidity": ("Venue-reported liquidity", "venue units"),
}
ARCHITECTURE = (
    ("collect", "Public source collection", "sports_edge/research.py"),
    ("learn", "Dated hypotheses and held-out comparisons", "sports_edge/research_learning.py"),
    ("policy", "Paper selection and risk rules", "sports_edge/research_zeta_portfolio.py"),
    ("ledger", "Paper slots and bankroll ledger", "sports_edge/research_zeta_portfolio.py"),
    ("snapshot", "Zeta evidence and snapshot", "sports_edge/research_zeta.py"),
    ("dashboard", "Zeta dashboard", "web/zeta.html"),
)
REPO = "https://github.com/mcharniuk1-spec/polymarket/blob/main/"


def _text(value, limit=180):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _sequence(value):
    return value if isinstance(value, (tuple, list)) else ()


def _objects(value):
    return [item for item in _sequence(value) if isinstance(item, dict)]


def _object(value):
    return value if isinstance(value, dict) else {}


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _clock(value):
    if isinstance(value, str) and ("T" in value or " " in value):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value.astimezone(timezone.utc) if isinstance(value, datetime) and value.tzinfo else None


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _timestamp(value):
    if stamp := _clock(value):
        return stamp.isoformat()
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) and _day(value):
        return value
    return None


def _public_url(value):
    if not isinstance(value, str) or len(value) > 1600:
        return None
    try:
        parts = urlsplit(value.strip())
        host = parts.hostname or ""
        if (parts.scheme != "https" or "." not in host or parts.username is not None
                or parts.password is not None or host.endswith((".local", ".internal"))):
            return None
        try:
            if not ip_address(host).is_global:
                return None
        except ValueError:
            pass
        query = urlencode([(name, item) for name, item in parse_qsl(parts.query)
                           if name.casefold() in PUBLIC_QUERY_KEYS and re.fullmatch(r"[a-zA-Z0-9._,;-]{1,60}", item)])
        fragment = parts.fragment if re.fullmatch(r"[a-zA-Z0-9._-]{1,55}", parts.fragment) else ""
        return urlunsplit(("https", parts.netloc.lower(), parts.path, query, fragment))
    except ValueError:
        return None


def _identity(source, key):
    if not isinstance(key, (str, int)) or isinstance(key, bool):
        return None
    venue, market = _text(source, 35).lower(), str(key).strip()
    if re.fullmatch(r"[a-z0-9_-]+", venue) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,150}", market):
        return venue, market
    return None


def _market_identity(data):
    return _identity(data.get("market_source") or data.get("source"), data.get("market_key") or data.get("key"))


def _safe_record(row):
    return (row.get("source") != PRIVATE_SOURCE and row.get("market_source") != PRIVATE_SOURCE
            and row.get("distribution") != "private_internal_only")


def _provenance(label, url, observed_at=None, *, source=None, kind=None):
    return {"label": _text(label, 150), "url": _public_url(url), "observed_at": _timestamp(observed_at),
            "source": _text(source, 55) or None, "kind": _text(kind, 45) or None}


def _first_proof(proof):
    return next((entry for entry in proof if entry["url"]), proof[0] if proof else {})


def _node_id(kind, identity):
    if kind in {"architecture", "country", "market", "decision"}:
        return f"{kind}:{identity}"
    digest = hashlib.sha256(identity.encode()).hexdigest()[:20]
    return f"{kind}:{digest}"


class _Graph:
    def __init__(self):
        self.nodes = {}
        self.links = {}
        self.total_bytes = 0
        self.truncated = False

    def _accept(self, item, count, limit):
        length = len(json.dumps(item, separators=(",", ":"), allow_nan=False)) + 1
        if count >= limit or self.total_bytes + length > MAX_CONTENT_BYTES:
            self.truncated = True
            return False
        self.total_bytes += length
        return True

    def node(self, kind, identity, label, *, metrics=None, proof=(), source_file=None):
        label = _text(label)
        if not label:
            return None
        key = _node_id(kind, identity)
        if key in self.nodes:
            return key
        first = _first_proof(proof)
        item = {"id": key, "type": kind, "label": label, "norm_label": label.casefold(),
                "file_type": "code" if kind == "architecture" else "document",
                "source_file": source_file or first.get("url") or "",
                "source_location": first.get("observed_at") or "",
                "community": KINDS[kind], "metrics": metrics or {}, "provenance": list(proof)}
        if not self._accept(item, len(self.nodes), MAX_NODES):
            return None
        self.nodes[key] = item
        return key

    def link(self, source, target, relation, *, strength=1.0, proof=(), attributes=None,
             key=None, workflow=False):
        if source not in self.nodes or target not in self.nodes or source == target:
            return
        key = key or relation
        identity = (source, target, key)
        if identity in self.links:
            return
        first = _first_proof(proof)
        confidence = "EXTRACTED" if strength == 1 else "INFERRED" if strength >= 0.6 else "AMBIGUOUS"
        item = {"source": source, "target": target, "key": key, "relation": relation,
                "confidence": confidence, "confidence_score": strength, "weight": strength,
                "weight_basis": "workflow_topology" if workflow else "ordinal_evidence_qualification",
                "source_file": self.nodes[source]["source_file"] if workflow else first.get("url") or "",
                "source_location": first.get("observed_at") or "", "attributes": attributes or {},
                "provenance": list(proof)}
        if self._accept(item, len(self.links), MAX_LINKS):
            self.links[identity] = item


def _workflow(graph):
    nodes = []
    for ident, label, path in ARCHITECTURE:
        proof = (_provenance(label, REPO + path, kind="repository_source"),)
        nodes.append(graph.node("architecture", ident, label, proof=proof, source_file=path))
    for left, right in zip(nodes, nodes[1:]):
        graph.link(left, right, "feeds_workflow_step", workflow=True, attributes={"evidence_relation": False})


def _markets(snapshot, decisions, cutoff):
    available = {}
    for item in _objects(_object(snapshot.get("prediction")).get("markets")):
        identity = _market_identity(item)
        observed = _clock(item.get("observed_at"))
        if identity and _safe_record(item) and normalize_category_id(item.get("category")) and (
            not cutoff or not observed or observed <= cutoff
        ):
            previous = available.get(identity, {})
            if (_timestamp(item.get("observed_at")) or "") >= (_timestamp(previous.get("observed_at")) or ""):
                available[identity] = item
    ranked = {"approved": 0, "open": 0, "watch": 1, "watchlist": 1, "rejected": 2, "already_processed": 3}
    decision_index = {}
    for item in decisions:
        identity = _market_identity(item)
        stamp = _clock(item.get("quote_at") or item.get("observed_at"))
        if not identity or not _safe_record(item) or (cutoff and stamp and stamp > cutoff):
            continue
        if identity not in available and not normalize_category_id(item.get("category")):
            continue
        score = (_timestamp(item.get("quote_at") or item.get("observed_at")) or "",
                 -ranked.get(item.get("status"), 4))
        existing = decision_index.get(identity)
        if existing is None or score > existing[0]:
            decision_index[identity] = score, item
    priorities = sorted(decision_index, key=lambda key: (ranked.get(decision_index[key][1].get("status"), 4), *key))
    prioritized = priorities[: MAX_MARKETS // 2]
    queues = defaultdict(list)
    for identity, item in available.items():
        if identity not in prioritized:
            volume = _number(item.get("volume_24h"))
            queues[identity[0]].append((item.get("quote_status") != "current", -(volume or 0), identity))
    ranked_per_venue = [[key for _, _, key in sorted(queues[venue])] for venue in sorted(queues)]
    others = (pick for group in zip_longest(*ranked_per_venue) for pick in group if pick)
    selected = list(dict.fromkeys([*prioritized, *others, *priorities]))[:MAX_MARKETS]
    return [(identity, available.get(identity, {}), decision_index.get(identity, (None, {}))[1]) for identity in selected]


def _market_node(graph, identity, market, decision):
    source, key = identity
    title = market.get("title") or decision.get("title") or key
    quote_at = market.get("observed_at") or decision.get("quote_at")
    volume = _number(market.get("volume_24h"))
    liquidity = _number(market.get("liquidity", decision.get("liquidity")))
    volume = volume if volume is not None and volume >= 0 else None
    liquidity = liquidity if liquidity is not None and liquidity >= 0 else None
    basis = "volume_24h" if volume is not None else "liquidity" if liquidity is not None else "unavailable"
    weight_input = volume if volume is not None else liquidity
    proof = (_provenance(title, market.get("url") or decision.get("url"), quote_at,
                         source=source, kind="venue_market"),)
    metrics = {"source": source, "market_key": key, "category": normalize_category_id(market.get("category") or decision.get("category")),
               "quote": _number(market.get("latest_probability", decision.get("venue_quote"))),
               "quote_status": _text(market.get("quote_status"), 35) or None, "quote_at": _timestamp(quote_at),
               "volume_24h": volume, "liquidity": liquidity,
               "volume_unit": "contracts" if source == "kalshi" else "venue-reported volume",
               "market_weight": math.log1p(weight_input) if weight_input is not None else None, "market_weight_basis": basis}
    node = graph.node("market", f"{source}:{key}", title, metrics=metrics, proof=proof)
    event = _text(market.get("event_ticker") or market.get("event_key") or decision.get("event_key"), 115)
    if event:
        group = graph.node("event", f"venue:{source}:{event}", market.get("event_title") or event,
                           metrics={"event_kind": "venue_event", "event_key": event, "source": source}, proof=proof)
        graph.link(node, group, "belongs_to_venue_event", proof=proof)
    return node, proof


def _decision_node(graph, identity, market_node, decision, market_proof, market):
    if not decision:
        return None
    source, key = identity
    title = graph.nodes[market_node]["label"]
    status = _text(decision.get("status"), 35).lower()
    stamp = decision.get("quote_at") or decision.get("observed_at")
    proof = (_provenance(title, decision.get("url") or market_proof[0]["url"], stamp,
                         source=source, kind="paper_decision_inputs"),)
    reason_codes = sorted({item for item in _sequence(decision.get("reason_codes"))
                           if isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,42}", item)})
    inputs = []
    probability, ask, entry, edge = (_number(decision.get(name)) for name in (
        "side_probability", "venue_quote", "entry_price", "net_edge",
    ))
    for name, (label, unit) in FACTORS.items():
        if (number := _number(decision.get(name))) is not None:
            check = {}
            if name == "net_edge" and probability is not None and entry is not None and math.isclose(edge, probability - entry, abs_tol=0.000001):
                check = {"formula": "side_probability - entry_price", "operands": {"side_probability": probability, "entry_price": entry}}
            inputs.append((name, label, unit, number, check))
    if probability is not None and ask is not None and 0 <= probability <= 1 and 0 < ask <= 1:
        inputs.append(("raw_edge", "Calculated edge before costs", "probability difference", probability - ask,
                       {"formula": "side_probability - venue_quote",
                        "operands": {"side_probability": probability, "venue_quote": ask}}))
    existing = {name for name, *_ in inputs}
    for item in (_objects(market.get("factors")) + _objects(decision.get("factors")))[:15]:
        name, value = _text(item.get("type") or item.get("name"), 55), _number(item.get("value"))
        key_name = name.casefold().replace(" ", "_")
        if (value is None or not re.fullmatch(r"[A-Za-z0-9_. -]+", name)
                or re.search(r"password|credential|secret|reasoning|prompt|api[_ ]?key", name, re.I)):
            continue
        weight = _number(item.get("model_weight", item.get("weight")))
        if key_name in existing:
            if weight is not None:
                for prior_name, _, _, _, calculation in inputs:
                    if prior_name == key_name:
                        calculation["reported_weight"] = weight
            continue
        extra = {"reported_weight": weight} if weight is not None else {}
        label = _text(item.get("label") or name.replace("_", " "), 75)
        inputs.append((key_name, label, _text(item.get("unit"), 48), value, extra))
        existing.add(key_name)
    factor_data = [{"name": name, "label": label, "value": value, "unit": unit, **calculation}
                   for name, label, unit, value, calculation in inputs[:16]]
    metrics = {"source": source, "market_key": key, "status": status, "quote_at": _timestamp(stamp),
               "action": _text(decision.get("action"), 35), "side": _text(decision.get("side"), 12),
               "reason_codes": reason_codes[:12], "factors": factor_data,
               "group_keys": [_text(item, 65) for item in _sequence(decision.get("risk_groups") or decision.get("group_keys"))
                              if isinstance(item, str)][:6]}
    node = graph.node("decision", f"{source}:{key}", f"{status.capitalize() or 'Paper review'} · {title}", metrics=metrics, proof=proof)
    graph.link(node, market_node, "reviews_market", proof=proof)
    factor_order = {"raw_edge": 0, "net_edge": 1, "probability": 2, "stake": 3, "venue_quote": 4}
    for attributes in sorted(factor_data, key=lambda row: factor_order.get(row["name"], 9))[:3]:
        name, label = attributes["name"], attributes["label"]
        factor = graph.node("factor", f"decision:{source}:{key}:{name}", label, metrics=attributes, proof=proof)
        graph.link(node, factor, "records_decision_factor", proof=proof, attributes=attributes)
    return node


def _named_record(item):
    name = _text(item.get("person") or item.get("name"))
    ident = _text(item.get("person_id"), 50) or name.casefold()
    return (ident, name) if ident and name else None


def _catalog(snapshot, records):
    quant, news, briefing = (_object(snapshot.get(section)) for section in ("quantitative", "news", "briefing"))
    country = _object(briefing.get("country"))
    countries = {**COUNTRIES}
    for row in _objects(country.get("country_index")) + _objects(country.get("countries")):
        code = _text(row.get("code"), 12)
        name = _text(row.get("name"))
        if re.fullmatch(r"[A-Z]{3}", code) and name:
            countries[code] = name
    names = defaultdict(set)
    assets = {}
    companies = {}
    people = {}
    articles = {}
    political = _objects(briefing.get("political_events")) + _objects(snapshot.get("political_events"))
    disclosures = _objects(quant.get("disclosures"))
    for row in _objects(_object(briefing.get("company")).get("companies")) + _objects(quant.get("valuations")):
        symbol = _text(row.get("symbol"), 40)
        name = _text(row.get("name") or row.get("company"))
        if not symbol or not name or not _safe_record(row):
            continue
        latest = _object(row.get("latest") or row.get("annual"))
        companies[symbol] = {"name": name, "source": latest.get("source") or row.get("source"),
                             "country": row.get("country"), "url": latest.get("filing_url") or row.get("filing_url"),
                             "observed_at": latest.get("filed_at"), "sector": row.get("sector")}
        names[name.casefold()].add(("company", symbol))
        for alias in ALIASES.get(symbol, ()):
            names[alias.casefold()].add(("company", symbol))
    for row in _objects(quant.get("assets")):
        asset = _identity(row.get("source"), row.get("key"))
        if asset and _safe_record(row):
            assets[asset] = row
            symbol, name = _text(row.get("symbol"), 40), _text(row.get("name"))
            if row.get("is_equity") and symbol and name:
                # Identical local symbols may refer to different issuers; defer to the named listing.
                security = f"{symbol}:{name.casefold()}"
                matching = companies.get(symbol)
                company = symbol if matching and matching["name"].casefold() == name.casefold() else security
                companies.setdefault(company, {"name": name, "source": row.get("source"),
                                                "country": row.get("country"), "url": row.get("url"),
                                                "observed_at": row.get("observed_at"), "sector": row.get("sector")})
                names[name.casefold()].add(("company", company))
    for row in records:
        data = _object(row.get("data"))
        if not _safe_record(row) or not _safe_record(data):
            continue
        if row.get("kind") == "political_event":
            political.append(data)
        if row.get("kind") == "disclosure":
            disclosures.append({**data, "source": row.get("source"), "observed_at": row.get("observed_at")})
    for row in _objects(news.get("people")) + disclosures + political:
        if person := _named_record(row):
            ident, name = person
            old = people.get(ident, {})
            if not old or (row.get("url") and not old.get("url")):
                people[ident] = {"name": name, "url": row.get("person_url"), "source": row.get("source") or row.get("provider")}
            names[name.casefold()].add(("person", ident))
    # A name without a stable ID is an alias only when it maps uniquely to a named public person.
    for label, identities in names.items():
        stable_people = {ident for kind, ident in identities if kind == "person" and ident != label}
        if len(stable_people) == 1:
            identities.discard(("person", label))
    for row in _objects(news.get("articles")):
        if (url := _public_url(row.get("url"))) and _safe_record(row):
            articles[url] = row
    return countries, names, companies, people, articles, assets, political, disclosures


def _country_node(graph, countries, code):
    if not re.fullmatch(r"[A-Z]{3}", code):
        return None
    return graph.node("country", code, countries.get(code, code), metrics={"country": code})


def _country_links(graph, node, item, countries, proof, *, match_title=False):
    direct = {_text(item.get(name), 12).upper() for name in ("country", "country_code")}
    direct = {ISO2_TO_ISO3.get(code, code) for code in direct}
    direct = {code for code in direct if re.fullmatch(r"[A-Z]{3}", code)}
    for code in sorted(direct):
        graph.link(node, _country_node(graph, countries, code), "reports_country", proof=proof)
    title = _text(item.get("title"), 240)
    matched = set()
    if match_title and title:
        for code, name in countries.items():
            if code in direct:
                continue
            for term in (name, *COUNTRY_ALIASES.get(code, ())):
                if len(term) >= 3 and re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", title, re.IGNORECASE):
                    matched.add(code)
                    break
        for code in sorted(matched)[:4]:
            graph.link(node, _country_node(graph, countries, code), "mentions_country", proof=proof,
                       strength=0.6, attributes={"basis": "exact country name in the question"})
    return direct | matched


def _named_mentions(market, decision, names):
    title = _text(market.get("title") or decision.get("title"), 240)
    if not title:
        return []
    category = normalize_category_id(market.get("category") or decision.get("category"))
    return [label for label, identities in sorted(names.items()) if len(identities) == 1
            and (len(label.split()) > 1 or (len(label) >= 5 and category == "stocks_trade"
                                           and next(iter(identities))[0] == "company"))
            and re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", title, re.IGNORECASE)][:5]


def _entity_links(graph, home, labels, names, companies, people, countries, proof, relation):
    for shown in _sequence(labels)[:8]:
        label = _text(shown).casefold()
        matches = names.get(label, set())
        if len(matches) != 1:
            continue
        kind, ident = next(iter(matches))
        meta = companies[ident] if kind == "company" else people[ident]
        item_proof = (_provenance(meta["name"], meta.get("url"), meta.get("observed_at"),
                                  source=meta.get("source"), kind=kind),)
        node = graph.node(kind, ident, meta["name"], proof=item_proof,
                          metrics={"country": _text(meta.get("country"), 12) or None,
                                   "sector": _text(meta.get("sector"), 60) or None})
        graph.link(home, node, relation, strength=0.6, proof=proof, attributes={"basis": "uniquely matched named entity"})
        if kind == "company":
            _country_links(graph, node, meta, countries, item_proof)


def _news_node(graph, item, url, cutoff):
    if not _safe_record(item):
        return None, ()
    title = _text(item.get("title") or item.get("label")) or urlsplit(url).hostname
    publication, observed, available = (_timestamp(item.get(name)) for name in ("published_at", "observed_at", "available_at"))
    basis = _text(item.get("time_basis") or item.get("availability_basis"), 45)
    if cutoff and any((stamp := _clock(value)) and stamp > cutoff or ((day := _day(value)) and day > cutoff.date())
                      for value in (publication, observed, available)):
        return None, ()
    exact_publication = publication if item.get("published_at_verified") is not False and basis not in {
        "archive_capture", "archive_event_date", "archived_snapshot", "feed_update"
    } and item.get("time_precision") != "day" else None
    proof = (_provenance(title, url, exact_publication or observed or publication,
                         source=item.get("source") or item.get("publisher") or item.get("source_id"), kind="news"),)
    metrics = {"published_at": exact_publication, "observed_at": observed, "available_at": available,
               "time_basis": basis or None, "publisher": _text(item.get("publisher"), 70) or None}
    return graph.node("news", url, title, metrics=metrics, proof=proof), proof


def _market_news(graph, market_node, decision_node, market, decision, articles, subjects, cutoff):
    names, companies, people, countries = subjects
    for item in _objects(market.get("news"))[:3]:
        if not (url := _public_url(item.get("url"))):
            continue
        article = {**articles.get(url, {}), **item}
        node, proof = _news_node(graph, article, url, cutoff)
        graph.link(market_node, node, "shares_news_context", strength=0.6, proof=proof,
                   attributes={"basis": "entity or topic co-occurrence", "evidence_of_market_impact": False})
        _entity_links(graph, node, article.get("entities"), names, companies, people, countries, proof, "mentions_entity")
        _country_links(graph, node, article, countries, proof)
    decision_at = _clock(decision.get("quote_at") or decision.get("observed_at"))
    if not decision_node or not decision_at:
        return
    for item in _objects(decision.get("evidence"))[:4]:
        if not (url := _public_url(item.get("url"))):
            continue
        article = {**articles.get(url, {}), **{key: value for key, value in item.items() if value is not None}}
        basis = article.get("availability_basis")
        published = _clock(article.get("published_at"))
        available = _clock(article.get("available_at") or article.get("first_seen_at"))
        publication_day = _day(article.get("published_at"))
        if ((available and available > decision_at) or (published and published > decision_at)
                or (publication_day and publication_day > decision_at.date())):
            continue
        qualified = bool(available and (not published or published <= available) and (
            basis in {"archived_snapshot", "archived_original_publication", "recorded_observation"}
            or article.get("first_seen_at")
        ))
        node, proof = _news_node(graph, article, url, cutoff)
        graph.link(decision_node, node, "cites_dated_evidence" if qualified else "lists_evidence_reference",
                   strength=1 if qualified else 0.4, proof=proof,
                   attributes={"availability_verified_at_quote": qualified, "cutoff_at": decision_at.isoformat(),
                               "available_at": available.isoformat() if available else None})
        _entity_links(graph, node, article.get("entities"), names, companies, people, countries, proof, "mentions_entity")


def _relationships(graph, market_node, rows, assets, market_proof):
    selected = []
    for row in rows:
        asset = _identity(row.get("asset_source"), row.get("asset_key"))
        correlation, count, lag = (_number(row.get(name)) for name in ("correlation", "sample_size", "lag_days"))
        if (asset and asset[0] != PRIVATE_SOURCE and _safe_record(row)
                and correlation is not None and -1 <= correlation <= 1
                and count is not None and count.is_integer() and count >= MIN_ALIGNED_DAYS
                and lag is not None and lag.is_integer() and 0 <= lag <= 30):
            selected.append((asset, correlation, int(count), int(lag), row))
    selected.sort(key=lambda item: (-item[2], -abs(item[1]), item[0], item[3]))
    for asset, correlation, count, lag, row in selected[:3]:
        details = assets.get(asset, {})
        label = details.get("name") or row.get("asset") or asset[1]
        proof = (_provenance(label, details.get("url"), details.get("observed_at"), source=asset[0], kind="quantitative_series"),
                 *market_proof)
        node = graph.node("asset", f"{asset[0]}:{asset[1]}", label, proof=proof,
                          metrics={"source": asset[0], "series_key": asset[1], "unit": _text(details.get("unit"), 45)})
        attributes = {"correlation": correlation, "sample_size": count, "lag_days": lag,
                      "slope": _number(row.get("slope")), "slope_unit": _text(row.get("slope_unit"), 100),
                      "status": "exploratory", "method": "Pearson and OLS on aligned observed daily changes"}
        graph.link(market_node, node, "has_observed_co_movement", key=f"co_movement:{lag}", strength=0.7,
                   proof=proof, attributes=attributes)


def _political_events(graph, political, country_set, countries, names, cutoff):
    eligible = []
    for item in political:
        code = _text(item.get("country"), 12)
        start, end = _day(item.get("date_start")), _day(item.get("date_end"))
        verification = item.get("verification")
        url = _public_url(item.get("url"))
        if (code in country_set and start and end and start <= end and (not cutoff or end <= cutoff.date())
                and verification in {"official_record", "structured_secondary"} and item.get("time_precision") in {"day", "month", "year"}
                and url and _safe_record(item)):
            eligible.append((item, code, start, end, verification, url))
    eligible.sort(key=lambda item: (-int(item[4] == "official_record"), -item[3].toordinal(),
                                    item[1], _text(item[0].get("title"))))
    coverage = Counter()
    for item, code, start, end, verification, url in eligible:
        if coverage[code] >= 2 or sum(coverage.values()) >= 12:
            continue
        label = _text(item.get("title"))
        if not label:
            continue
        coverage[code] += 1
        provider = item.get("provider")
        proof = [_provenance(label, url, end.isoformat(), source=provider, kind="historical_record")]
        for entry in _sequence(item.get("reference_urls"))[:2]:
            if (reference := _public_url(entry)) and reference != url:
                proof.append(_provenance("Published source reference", reference, source=provider, kind="cited_record"))
        operation = _text(item.get("operation"), 45)
        metrics = {"event_kind": "political", "operation": operation, "country": code,
                   "verification": verification, "time_precision": item["time_precision"],
                   "date_start": start.isoformat(), "date_end": end.isoformat(),
                   "date_basis": _text(item.get("date_basis"), 65), "available_at_event": None,
                   "availability_basis": "historical_record"}
        node_key = f"political:{code}:{start}:{end}:{operation}:{label.casefold()}"
        node = graph.node("event", node_key, label, proof=proof, metrics=metrics)
        strength = 1.0 if verification == "official_record" else 0.6
        graph.link(node, _country_node(graph, countries, code), "recorded_in_country", strength=strength, proof=proof)
        if person := _named_record(item):
            ident, name = person
            matches = {person_id for kind, person_id in names.get(name.casefold(), ()) if kind == "person"}
            if len(matches) == 1:
                ident = next(iter(matches))
            peer = graph.node("person", ident, name, proof=proof)
            graph.link(node, peer, "records_named_person", strength=strength, proof=proof,
                       attributes={"office_as_recorded": _text(item.get("role"), 50)})


def _disclosure_links(graph, disclosures, names, companies, cutoff):
    matched, count = set(), 0
    for item in sorted(disclosures, key=lambda row: (_timestamp(row.get("published_at")) or "",
                                                      _text(row.get("company")), _text(row.get("person"))), reverse=True):
        if count >= 12 or not _safe_record(item):
            continue
        company, person = _text(item.get("company")).casefold(), _text(item.get("person")).casefold()
        issuer_matches = {ident for kind, ident in names.get(company, ()) if kind == "company"}
        person_matches = {ident for kind, ident in names.get(person, ()) if kind == "person"}
        if len(issuer_matches) != 1 or len(person_matches) != 1:
            continue
        issuer, owner = next(iter(issuer_matches)), next(iter(person_matches))
        company_node = _node_id("company", issuer)
        person_node = _node_id("person", owner)
        if not (company_node in graph.nodes or person_node in graph.nodes):
            continue
        url = _public_url(item.get("url") or item.get("filing_url"))
        filing_day = _day(item.get("published_at") or item.get("observed_at"))
        if not url or not filing_day or (cutoff and filing_day > cutoff.date()) or (issuer, owner, url) in matched:
            continue
        matched.add((issuer, owner, url))
        proof = (_provenance("Public disclosure", url, filing_day.isoformat(), source=item.get("source"), kind="disclosure"),)
        company_node = graph.node("company", issuer, companies[issuer]["name"], proof=proof)
        person_node = graph.node("person", owner, _text(item.get("person")), proof=proof)
        graph.link(person_node, company_node, "named_in_company_disclosure",
                   key=f"disclosure:{_node_id('news', url)}", proof=proof,
                   attributes={"recorded_role": _text(item.get("role"), 55),
                               "transaction_type": _text(item.get("transaction_type"), 65)})
        count += 1


def build_zeta_graph(snapshot, decisions=(), *, records=(), as_of=None):
    """Produce a bounded Graphify/NetworkX graph from publicly inspectable observations."""
    snapshot = _object(snapshot)
    cutoff = _clock(as_of or snapshot.get("generated_at") or snapshot.get("as_of"))
    if isinstance(decisions, dict):
        decisions = decisions.get("decisions") or decisions.get("rows") or ()
    decisions = [row for row in decisions if isinstance(row, dict)]
    catalog = _catalog(snapshot, (row for row in records if isinstance(row, dict)))
    countries, names, companies, people, articles, assets, political, disclosures = catalog
    relationships = defaultdict(list)
    for row in _objects(_object(snapshot.get("prediction")).get("relationships")):
        if identity := _market_identity(row):
            relationships[identity].append(row)
    graph = _Graph()
    _workflow(graph)
    markets = _markets(snapshot, decisions, cutoff)
    connected_countries = set()
    for identity, market, decision in markets:
        node, proof = _market_node(graph, identity, market, decision)
        connected_countries.update(_country_links(graph, node, {**decision, **market}, countries, proof, match_title=True))
    for rank, (identity, market, decision) in enumerate(markets):
        if rank >= 14 and not market.get("news") and not market.get("entities") and not market.get("relationships"):
            continue
        node = _node_id("market", ":".join(identity))
        if node not in graph.nodes:
            continue
        proof = tuple(graph.nodes[node]["provenance"])
        decision_node = _decision_node(graph, identity, node, decision, proof, market) if rank < 14 else None
        _market_news(graph, node, decision_node, market, decision, articles, (names, companies, people, countries), cutoff)
        _entity_links(graph, node, [*_sequence(market.get("entities")), *_named_mentions(market, decision, names)],
                      names, companies, people, countries, proof, "mentions_entity")
        _relationships(graph, node, _objects(market.get("relationships")) + relationships[identity], assets, proof)
    _political_events(graph, political, connected_countries, countries, names, cutoff)
    _disclosure_links(graph, disclosures, names, companies, cutoff)
    nodes, links = list(graph.nodes.values()), list(graph.links.values())
    return {
        "directed": True, "multigraph": True, "nodes": nodes, "links": links, "hyperedges": [],
        "graph": {"schema_version": 1, "as_of": cutoff.isoformat() if cutoff else None,
                  "method": "Public records and matched context; associations do not measure market influence.",
                  "paper_only": True, "scope": "macroeconomics, politics, stocks and trade"},
        "summary": {
            "node_counts": dict(sorted(Counter(node["type"] for node in nodes).items())),
            "relation_counts": dict(sorted(Counter(link["relation"] for link in links).items())),
            "market_weight_basis": "log1p of reported 24-hour volume, or reported liquidity when volume is absent; compare only within venue and basis",
            "evidence_weight_basis": "ordinal qualification of documented, matched, or ambiguous evidence",
            "sample_market_cap": MAX_MARKETS, "graph_budget_reached": graph.truncated,
            "sampled_markets": sum(node["type"] == "market" for node in nodes),
        },
    }
