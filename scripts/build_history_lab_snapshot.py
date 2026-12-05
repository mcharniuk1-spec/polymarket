"""Assemble the public History Lab snapshot from audited source receipts and model metrics."""

from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


IPO_KEYS = ("symbol", "company", "exchange", "country", "region", "currency", "listing_date", "regular_trading_date",
            "debut_session_basis", "offering_price", "offering_basis", "offering_url", "listing_url",
            "coverage", "bar_count", "first_bar", "last_bar", "price_url", "gap", "rights_url")
SOURCE_LABELS = {
    "polymarket-data": "Polymarket · Data API",
    "polymarket-clob": "Polymarket · CLOB",
    "kalshi-current": "Kalshi · поточні контракти",
    "kalshi-archive": "Kalshi · історичний API",
}
FILING_LABELS = {
    "us-issuer-ir": ("Звітність емітентів", "США", "Річні звіти US GAAP Microsoft і Amazon."),
    "twse": ("TWSE", "Тайвань", "Дані за дев’ять місяців 2026 року для компаній загальних галузей."),
    "uk-companies-house": ("Companies House", "Велика Британія", "Вибірка річних звітів з офіційного архіву iXBRL."),
    "eu-esef": ("ESEF", "Європейський Союз", "Річний звіт Fiskars, зіставлений із публікацією емітента."),
}


def read(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain one object")
    return value


def link(value):
    if not isinstance(value, str):
        return None
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.hostname.endswith(".local"):
        return None
    return value


def ipos(raw):
    rows = []
    for item in raw["rows"]:
        row = {key: link(item.get(key)) if key.endswith("_url") else item.get(key) for key in IPO_KEYS}
        if not row["company"] or not row["listing_date"] or not row["listing_url"]:
            raise ValueError("An IPO requires an identified issuer, date and source")
        row["debut_evidence"] = [{"kind": note["kind"], "url": link(note.get("url"))}
                                 for note in item.get("debut_evidence", ()) if link(note.get("url"))]
        rows.append(row)
    keys = [(row["exchange"], row["symbol"]) for row in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate IPO venue identities")
    return {"rows": rows,
            "totals": {"issuers": len(rows), "bars": sum(row["bar_count"] or 0 for row in rows),
                       "regions": dict(Counter(row["region"] for row in rows))},
            "limitations": [
                "Це перевірена вибірка компаній. Історія всіх біржових лістингів потребує додаткових джерел.",
                "Свідчення про відкриття, першу зафіксовану ціну та закриття сесії позначені окремо.",
                "Біржові ціни зберігаються у дослідницькому архіві. Тут опубліковані дати, обсяги покриття й джерела.",
            ]}


def filings(raw):
    rows = []
    items = raw.get("rows") or raw.get("providers") or raw.get("sources") or []
    if isinstance(items, dict):
        items = [{"provider": key, **value} for key, value in items.items()]
    for item in items:
        name = item.get("provider") or item.get("source_provider") or item.get("name") or item.get("id")
        count = next((item[key] for key in ("observations", "records", "statements", "row_count", "count", "rows")
                      if type(item.get(key)) is int), None)
        example = item.get("example") or item.get("scope") or item.get("coverage")
        title, region, text = FILING_LABELS.get(name, (name, item.get("region") or item.get("country"), example))
        samples = []
        for sample in item.get("examples", ())[:2]:
            keys = ("issuer", "symbol", "period_kind", "period_end", "currency", "date_basis", "released_at",
                    "filed_at", "revenue", "operating_income", "net_income")
            samples.append({**{key: sample.get(key) for key in keys}, "url": link(sample.get("filing_url"))})
        rows.append({"provider": title, "region": region, "status": item["status"], "observations": count,
                     "example": text if isinstance(text, str) else None,
                     "url": link(item.get("url") or item.get("source_url") or item.get("catalog") or item.get("catalog_url")),
                     "docs_url": link(item.get("docs_url")), "samples": samples})
    statements = sum(row["observations"] or 0 for row in rows)
    declared = raw.get("totals", {}).get("statements")
    if type(declared) is int and statements != declared:
        raise ValueError(f"Filing total disagrees with providers: {declared} vs {statements}")
    return {"rows": rows, "totals": {"statements": statements},
            "limitations": [
                "Річні, квартальні та накопичені з початку року звіти мають різні звітні періоди.",
                "Зіставляйте валюту, одиницю, період і основу обліку перед порівнянням.",
            ]}


def minute(raws, archive):
    selected = {}
    seen = set()
    for raw in raws:
        available = raw["windows"]
        for item in available:
            ident = (item["provider"], item["market_key"], item["requested_start"], item["requested_end"])
            if ident in seen:
                continue
            seen.add(ident)
            selected.setdefault(item["provider"], []).append(item)
        for item in raw["unavailable"]:
            ident = (item["provider"], item["market_key"], item["requested_start"], item["requested_end"])
            if ident in seen or item["status"] == "skipped_after_upstream_block":
                continue
            seen.add(ident)
            selected.setdefault(item["provider"], []).append(item)
    rows = []
    # Prefer the collected window with the most valid points when the same contract's requested windows overlap.
    for provider, items in selected.items():
        venue = "kalshi" if provider.startswith("kalshi") else "polymarket"
        for item in items:
            verified = item.get("provider_verified_bucket_points")
            stored = item.get("stored_points")
            rows.append({"provider": SOURCE_LABELS.get(provider, provider), "venue": venue, "market_key": item["market_key"],
                         "title": item.get("title"), "url": link(item.get("url") or item.get("source_documentation")),
                         "status": item["status"], "requested_minutes": item.get("expected_minute_slots"),
                         "verified_minutes": verified, "other_points": stored - verified if stored is not None else None,
                         "first": item.get("earliest_stored"), "last": item.get("latest_stored"),
                         "missing_minutes": item.get("missing_minute_slots"),
                         "basis": ", ".join(sorted(item.get("basis_counts") or {}))})
    unique = {venue: set() for venue in ("polymarket", "kalshi")}
    for path in sorted(archive.glob("prediction/*/*/*.jsonl.gz")):
        with gzip.open(path, "rt", encoding="utf-8") as file:
            for line in file:
                row = json.loads(line)
                data = row["data"]
                venue = data.get("market_source")
                if row["kind"] == "odds" and venue in unique and data.get("resolution_seconds") == 60:
                    stamp = datetime.fromisoformat(row["observed_at"])
                    if stamp.tzinfo is None or stamp.second or stamp.microsecond or not data.get("market_key"):
                        raise ValueError(f"{path.name} contains an invalid minute identity")
                    unique[venue].add((data["market_key"], stamp.astimezone(timezone.utc), data["outcome"]))
    venues = [{"venue": venue, "verified_minutes": len(points), "markets": len({point[0] for point in points})}
              for venue, points in unique.items()]
    return {"windows": rows, "venues": venues,
            "totals": {"verified_minutes": sum(row["verified_minutes"] for row in venues)},
            "limitations": [
                "Звітуємо про вибрані контракти та проміжки. Порожні або нерегулярні хвилини не заповнюються.",
                "Картки рахують унікальні інтервали за контрактом і результатом. Вікна в таблиці можуть перетинатися.",
                "Polymarket CLOB дозволяє запитувати хвилинну деталізацію. Рядкам без підтвердженої ширини бакета у цьому звіті не присвоюється крок 60 секунд.",
            ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ipo", required=True, type=Path)
    parser.add_argument("--filings", required=True, type=Path)
    parser.add_argument("--minute", required=True, type=Path, action="append")
    parser.add_argument("--minute-archive", required=True, type=Path)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    payload = {"schema": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
               "ipo": ipos(read(args.ipo)), "filings": filings(read(args.filings)),
               "minute": minute([read(path) for path in args.minute], args.minute_archive), "models": read(args.models)}
    if not payload["ipo"]["totals"]["issuers"] or not payload["filings"]["totals"]["statements"]:
        raise ValueError("Publication requires an observed IPO and statement cohort")
    if not payload["models"].get("settlement", {}).get("scored_count"):
        raise ValueError("Publication requires a fresh settlement holdout evaluation")
    args.output.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
