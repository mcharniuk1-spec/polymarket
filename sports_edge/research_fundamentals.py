"""Point-in-time annual filing facts and transparent equity valuation scenarios."""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from urllib.request import Request, urlopen


SOURCE = "sec-fundamentals"
ISSUER_SOURCE = "issuer-annual-statements"
FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
FOCUS = {
    "AAPL": (320193, "Apple", "Technology"),
    "MSFT": (789019, "Microsoft", "Technology"),
    "NVDA": (1045810, "NVIDIA", "Technology"),
    "AMZN": (1018724, "Amazon", "Consumer discretionary"),
    "GOOGL": (1652044, "Alphabet", "Communication services"),
    "META": (1326801, "Meta Platforms", "Communication services"),
    "TSLA": (1318605, "Tesla", "Consumer discretionary"),
    "JPM": (19617, "JPMorgan Chase", "Financials"),
    "XOM": (34088, "Exxon Mobil", "Energy"),
    "WMT": (104169, "Walmart", "Consumer staples"),
    "AMD": (2488, "Advanced Micro Devices", "Technology"),
    "AVGO": (1730168, "Broadcom", "Technology"),
    "ORCL": (1341439, "Oracle", "Technology"),
    "INTC": (50863, "Intel", "Technology"),
    "NFLX": (1065280, "Netflix", "Communication services"),
    "LLY": (59478, "Eli Lilly", "Health care"),
}
ALIASES = {"GOOGL": ("Google", "Alphabet Inc"), "AMZN": ("Amazon.com",), "JPM": ("JPMorgan",),
           "META": ("Meta Platforms", "Facebook"), "AAPL": ("Apple Inc", "iPhone"),
           "NVDA": ("Nvidia",), "XOM": ("ExxonMobil",)}
TAGS = {
    "eps": ("EarningsPerShareDiluted", "DilutedEarningsLossPerShare"),
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet", "Revenue"),
    "operating_income": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "equity": ("StockholdersEquity", "EquityAttributableToOwnersOfParent"),
    "shares": ("CommonStockSharesOutstanding", "EntityCommonStockSharesOutstanding"),
}
CURVE = {"DGS1MO": "1M", "DGS3MO": "3M", "DGS6MO": "6M", "DGS1": "1Y", "DGS2": "2Y", "DGS3": "3Y",
         "DGS5": "5Y", "DGS7": "7Y", "DGS10": "10Y", "DGS20": "20Y", "DGS30": "30Y"}


def number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def mention_counts(rows) -> Counter:
    counts = Counter()
    patterns = {
        symbol: (re.compile(rf"(?<!\w)(?:\$?{re.escape(symbol)})(?!\w)"),
                 re.compile(r"(?<!\w)(?:" + "|".join(re.escape(term) for term in (name, *ALIASES.get(symbol, ())) ) + r")(?!\w)", re.I))
        for symbol, (_, name, _) in FOCUS.items()
    }
    for row in rows:
        if row["kind"] not in {"article", "market"}:
            continue
        data = row["data"]
        text = f"{data.get('title') or data.get('question') or ''} {data.get('summary') or ''}"
        counts.update(symbol for symbol, pair in patterns.items() if any(pattern.search(text) for pattern in pair))
    return counts


def _companyfacts(cik: int, agent: str) -> dict:
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
    request = Request(url, headers={"User-Agent": agent, "Accept": "application/json"})
    with urlopen(request, timeout=16) as response:
        return json.load(response)


def annual_facts(document: dict, symbol: str, *, start: date, today: date):
    cik, name, sector = FOCUS[symbol]
    facts = document.get("facts", {})
    by_filing = {}
    for metric, tags in TAGS.items():
        for taxonomy in ("us-gaap", "ifrs-full", "dei"):
            for tag in tags:
                units = facts.get(taxonomy, {}).get(tag, {}).get("units", {})
                if metric == "eps":
                    values = [*units.get("USD/shares", []), *units.get("USD-per-shares", [])]
                else:
                    values = units.get("shares" if metric == "shares" else "USD", [])
                for item in values:
                    if item.get("form") not in FORMS or item.get("fp") != "FY":
                        continue
                    value = number(item.get("val"))
                    accession = item.get("accn", "")
                    if value is None or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
                        continue
                    try:
                        end, filed = date.fromisoformat(item["end"]), date.fromisoformat(item["filed"])
                        annual = metric in {"equity", "shares"} or 330 <= (end - date.fromisoformat(item["start"])).days <= 400
                    except (KeyError, TypeError, ValueError):
                        continue
                    # Comparative years in a later filing do not become that filing's fiscal year.
                    if not annual or not (start <= filed <= today) or not 0 <= (filed - end).days <= 200:
                        continue
                    fields = by_filing.setdefault((accession, end), {
                        "symbol": symbol, "company": name, "sector": sector, "currency": "USD",
                        "form": item["form"], "filed_at": filed.isoformat(), "fiscal_year": end.year,
                        "period_end": end.isoformat(),
                        "filing_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm",
                        "tags": {},
                    })
                    if metric not in fields:
                        fields[metric], fields["tags"][metric] = value, f"{taxonomy}:{tag}"
    for (accession, end), fields in sorted(by_filing.items(), key=lambda entry: (entry[0][1], entry[1]["filed_at"])):
        if any(metric in fields for metric in ("eps", "revenue", "net_income", "equity")):
            yield {"domain": "quantitative", "source": SOURCE, "kind": "fundamentals",
                   "key": f"{symbol}:{accession}:{end}", "observed_at": fields["filed_at"], "data": fields}


def collect_fundamentals(*, limit: int, lookback_days: int, records):
    agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if not agent or not ("@" in agent or "https://" in agent):
        raise ValueError("SEC_USER_AGENT requires a project name and an email or public contact URL")
    today = date.today()
    priority = sorted(FOCUS, key=lambda symbol: -records.get(symbol, 0))
    for symbol in priority[:limit]:
        yield from annual_facts(_companyfacts(FOCUS[symbol][0], agent), symbol,
                                start=today - timedelta(days=lookback_days), today=today)
        time.sleep(0.25)


def collect_verified_statements(*, limit: int, lookback_days: int):
    """Replay a small curated set of exact sourced statements, independent of EDGAR fetch availability."""
    path = Path(__file__).resolve().parent.parent / "config/issuer-annual-statements.json"
    records = json.loads(path.read_text(encoding="utf-8"))
    today = date.today()
    cutoff = today - timedelta(days=lookback_days)
    observed = 0
    for data in sorted(records, key=lambda row: row["filed_at"], reverse=True):
        filed = date.fromisoformat(data["filed_at"])
        if not cutoff <= filed <= today:
            continue
        symbol = data["symbol"]
        _, company, sector = FOCUS[symbol]
        yield {"domain": "quantitative", "source": ISSUER_SOURCE, "kind": "fundamentals",
               "key": f"{symbol}:{data['period_end']}", "observed_at": data["filed_at"],
               "data": {**data, "company": company, "sector": sector, "currency": "USD",
                        "fiscal_year": date.fromisoformat(data["period_end"]).year}}
        observed += 1
        if observed >= limit:
            return


def _ratio(top, bottom):
    top, bottom = number(top), number(bottom)
    return round(top / bottom, 4) if top is not None and bottom is not None and bottom > 0 else None


def valuations(rows, today: date) -> list[dict]:
    filings, prices = {}, {}
    counts = mention_counts(rows)
    for row in rows:
        data = row["data"]
        symbol = str(data.get("symbol") or data.get("ticker") or "").upper()
        if symbol not in FOCUS:
            continue
        observed = row["observed_at"][:10]
        if row["kind"] == "fundamentals":
            previous = filings.get(symbol, {})
            # Keep a complete filing together; filing date breaks ties for corrected statements.
            priority = (data.get("period_end", ""), "eps" in data and "revenue" in data, "eps" in data, observed)
            previous_priority = (previous.get("period_end", ""), "eps" in previous and "revenue" in previous,
                                 "eps" in previous, previous.get("filed_at", ""))
            if priority > previous_priority:
                filings[symbol] = data
        if row["kind"] == "bar" and (data.get("currency") or data.get("unit")) == "USD":
            close = number(data.get("close", data.get("value")))
            if close is not None and close > 0 and observed > prices.get(symbol, ("", 0))[0]:
                prices[symbol] = observed, close
    results = []
    for symbol in sorted(set(filings) | set(prices), key=lambda symbol: (-counts[symbol], symbol)):
        filing = filings.get(symbol, {})
        price_as_of, price = prices.get(symbol, (None, None))
        eps, revenue = filing.get("eps"), filing.get("revenue")
        book = _ratio(filing.get("equity"), filing.get("shares"))
        pe = _ratio(price, eps)
        paired = bool(filing and price_as_of and date.fromisoformat(filing["filed_at"]) < date.fromisoformat(price_as_of)
                      <= today and (today - date.fromisoformat(price_as_of)).days <= 10
                      and (today - date.fromisoformat(filing["period_end"])).days <= 550)
        valid = paired and pe is not None
        _, company, sector = FOCUS[symbol]
        results.append({**filing, "symbol": symbol, "company": company, "sector": sector, "currency": "USD",
                        "price": price, "price_as_of": price_as_of, "pe_ratio": pe if valid else None,
                        "book_value_per_share": book, "price_to_book": _ratio(price, book) if paired else None,
                        "operating_margin_pct": _ratio(filing.get("operating_income"), revenue / 100 if revenue else None),
                        "net_margin_pct": _ratio(filing.get("net_income"), revenue / 100 if revenue else None),
                        "mentions": counts[symbol], "valuation_status": "scenario" if valid else "incomplete"})
    for result in results:
        if result["valuation_status"] != "scenario":
            continue
        peers = [peer["pe_ratio"] for peer in results if peer is not result and peer["sector"] == result["sector"]
                 and peer["pe_ratio"] and 3 <= peer["pe_ratio"] <= 60]
        multiple = median(peers) if len(peers) >= 3 else 15.0
        base = result["eps"] * multiple
        price = result["price"]
        relative = "below range" if price < base * 0.8 else "above range" if price > base * 1.2 else "within range"
        result.update(relative_to_range=relative, reference_multiple=round(multiple, 2), reference_basis="sector_peers" if len(peers) >= 3 else "illustrative_15x",
                      peer_count=len(peers), low_value=round(base * 0.8, 2), base_value=round(base, 2),
                      high_value=round(base * 1.2, 2), upside_pct=round((base / result["price"] - 1) * 100, 2))
    return results


def yield_curve(rows) -> list[dict]:
    curves = {}
    for row in rows:
        if row["source"] != "fred" or row["kind"] != "series":
            continue
        data = row["data"]
        series = str(data.get("series_key") or row["key"]).upper().split(":")[-1]
        value = number(data.get("value"))
        if series in CURVE and value is not None:
            curves.setdefault(row["observed_at"][:10], {})[series] = value
    if not curves:
        return []
    stamp = max(curves)
    return [{"maturity": label, "yield_pct": curves[stamp][series], "observed_at": stamp}
            for series, label in CURVE.items() if series in curves[stamp]]
