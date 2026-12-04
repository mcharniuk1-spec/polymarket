"""Issuer financial statements, historical prices and assumption-based valuations."""

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from . import research_fundamentals as filings


SEC_SOURCE = "sec-company-history"
ISSUER_SOURCE = "issuer-company-statements"
SOURCES = (ISSUER_SOURCE, SEC_SOURCE)
AI_FOCUS = {
    "AMZN": "Cloud and AI infrastructure", "GOOGL": "Cloud and AI infrastructure",
    "MSFT": "Cloud and AI infrastructure", "META": "AI infrastructure and advertising",
    "ORCL": "Cloud and AI infrastructure", "NVDA": "AI accelerators and networking",
    "AVGO": "Custom accelerators and networking", "AMD": "AI accelerators",
}
METRICS = {
    **filings.TAGS,
    "cost_of_revenue": ("CostOfRevenue", "CostOfGoodsAndServicesSold"),
    "gross_profit": ("GrossProfit",),
    "rd_expense": ("ResearchAndDevelopmentExpense",),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivities"),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    "cash": ("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"),
    "debt": ("LongTermDebtAndFinanceLeaseObligations", "LongTermDebt"),
    "debt_current": ("LongTermDebtAndFinanceLeaseObligationsCurrent", "LongTermDebtCurrent"),
    "debt_noncurrent": ("LongTermDebtAndFinanceLeaseObligationsNoncurrent", "LongTermDebtNoncurrent"),
    "short_term_borrowings": ("ShortTermBorrowings",),
    "liabilities": ("Liabilities",),
    "assets": ("Assets",),
    "interest_expense": ("InterestExpense", "InterestExpenseDebt"),
    "operating_leases": ("OperatingLeaseLiability",),
}
BALANCE = {
    "assets", "equity", "shares", "cash", "debt", "debt_current", "debt_noncurrent",
    "short_term_borrowings", "liabilities", "operating_leases",
}
QUARTERLY = {"10-Q", "10-Q/A"}
SOURCE_FILE = Path(__file__).resolve().parent.parent / "config/issuer-company-statements.json"


def _ratio(numerator, denominator, scale=1):
    return scale * numerator / denominator if numerator is not None and denominator is not None and denominator > 0 else None


def _sum_if_known(*parts):
    return sum(parts) if all(part is not None for part in parts) else None


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _row(source, record):
    printed = {**record, "currency": record.get("currency", "USD")}
    for label in ("capex", "interest_expense"):
        if (value := filings.number(printed.get(label))) is not None:
            printed[label] = abs(value)
    identity = f'{printed["symbol"]}:{printed["filing_url"].rsplit("/", 1)[-1]}:{printed["period_end"]}:{printed["period_kind"]}'
    return {"domain": "quantitative", "source": source, "kind": "fundamentals", "key": identity,
            "observed_at": printed["filed_at"], "data": printed}


def companyfacts_rows(document, symbol: str, *, start: date, today: date):
    cik, name, sector = filings.FOCUS[symbol]
    grouped = {}
    entities = document.get("facts", {})
    for metric, labels in METRICS.items():
        units = ("USD/shares", "USD-per-shares") if metric == "eps" else ("shares",) if metric == "shares" else ("USD",)
        for taxonomy in ("us-gaap", "ifrs-full", "dei"):
            for label in labels:
                facts = entities.get(taxonomy, {}).get(label, {}).get("units", {})
                for unit in units:
                    for sample in facts.get(unit, ()):
                        form, accession = sample.get("form"), sample.get("accn") or ""
                        period, filed = _day(sample.get("end")), _day(sample.get("filed"))
                        if (form not in filings.FORMS | QUARTERLY or not period or not filed
                                or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
                                or not start <= filed <= today or not 0 <= (filed - period).days <= 180):
                            continue
                        value = filings.number(sample.get("val"))
                        if value is None:
                            continue
                        annual = form in filings.FORMS and sample.get("fp") == "FY"
                        quarter = form in QUARTERLY and sample.get("fp") in {"Q1", "Q2", "Q3"}
                        if not (annual or quarter):
                            continue
                        if metric not in BALANCE:
                            beginning = _day(sample.get("start"))
                            if beginning is None:
                                continue
                            duration = (period - beginning).days
                            # Quarterly cash statements often report a YTD figure. Keep only matching-duration flows.
                            if not (annual and 330 <= duration <= 400 or quarter and 70 <= duration <= 115):
                                continue
                        record = grouped.setdefault((accession, period), {
                            "symbol": symbol, "company": name, "sector": sector, "period_end": period.isoformat(),
                            "filed_at": filed.isoformat(), "form": form, "period_kind": "annual" if annual else "quarter",
                            "filing_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm",
                            "source_table": "EDGAR CompanyFacts consolidated USD and share facts", "tags": {},
                        })
                        if metric not in record:
                            record[metric] = value
                            record["tags"][metric] = f"{taxonomy}:{label}"
    for record in grouped.values():
        if "revenue" in record and ("eps" in record or "operating_cash_flow" in record):
            yield _row(SEC_SOURCE, record)


def collect_company(source, *, limit, lookback_days):
    today = datetime.now(timezone.utc).date()
    cutoff = today - timedelta(days=lookback_days)
    if source == ISSUER_SOURCE:
        records = json.loads(SOURCE_FILE.read_text(encoding="utf-8"))
        if any(not isinstance(record, dict) or record.get("symbol") not in filings.FOCUS
               or record.get("period_kind") not in {"quarter", "annual"}
               or any(isinstance(value, str) and len(value) > 1024 for value in record.values()) for record in records):
            raise ValueError("Invalid issuer statement metadata")
        dates = [record for record in records if cutoff <= date.fromisoformat(record["filed_at"]) <= today]
        for record in sorted(dates, key=lambda row: row["filed_at"], reverse=True)[:limit]:
            name, sector = filings.FOCUS[record["symbol"]][1:]
            yield _row(source, {**record, "company": name, "sector": sector})
        return
    if source != SEC_SOURCE:
        raise ValueError("Unknown company statement source")
    agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if not agent or not ("@" in agent or "https://" in agent):
        raise ValueError("SEC_USER_AGENT requires the project name and a public contact")
    symbols = dict.fromkeys([*AI_FOCUS, *filings.FOCUS])
    from itertools import islice
    for symbol in islice(symbols, limit):
        yield from companyfacts_rows(filings._companyfacts(filings.FOCUS[symbol][0], agent), symbol, start=cutoff, today=today)
        time.sleep(0.25)


def _financials(data):
    record = {field: filings.number(data.get(field)) for field in (
        *METRICS, "commitments", "lease_commitments", "finance_leases", "company_capex", "segment_revenue",
        "customer_financing_advances", "issuer_reported_fcf",
    )}
    for name in ("period_kind", "filed_at", "period_end", "filing_url", "form", "source_table", "commitments_basis",
                 "segment_name", "capital_spending_basis", "debt_basis", "prior_period_basis"):
        record[name] = data.get(name)
    if not record["period_kind"]:
        record["period_kind"] = "annual" if data.get("form") in filings.FORMS else "quarter"
    if record["debt"] is None:
        record["debt"] = _sum_if_known(record["debt_current"], record["debt_noncurrent"])
    if record["debt"] is not None and record["short_term_borrowings"] is not None and not data.get("debt_basis"):
        record["debt"] += record["short_term_borrowings"]
    if record["debt"] is not None and not record["debt_basis"]:
        record["debt_basis"] = "Reported financial borrowings. Scope can include finance leases under EDGAR tags."
    if record["gross_profit"] is None and record["revenue"] is not None and record["cost_of_revenue"] is not None:
        record["gross_profit"] = record["revenue"] - record["cost_of_revenue"]
    cash, capex = record["operating_cash_flow"], record["capex"]
    record["free_cash_flow"] = cash - capex if cash is not None and capex is not None else None
    return record


def _dated_bars(rows, today):
    prices = defaultdict(dict)
    for row in rows:
        data = row.get("data") or {}
        if row.get("kind") != "bar":
            continue
        currency = data.get("currency") or data.get("unit")
        source = row["source"]
        twse = source == "twse-equity-history" and currency == "TWD"
        key = str(row["key"] if twse else data.get("symbol") or row["key"]).upper()
        if not (twse and re.fullmatch(r"XTAI:\d{4}", key) or currency == "USD" and key in filings.FOCUS):
            continue
        day = _day(row.get("observed_at"))
        close = filings.number(data.get("close", data.get("value")))
        if day and day <= today and close is not None and close > 0 and not data.get("is_partial"):
            adjusted = filings.number(data.get("adjusted_close"))
            prices[key][day] = {"date": day.isoformat(), "value": close, "adjusted_close": adjusted, "currency": currency,
                                "name": data.get("name"), "sector": data.get("sector"), "url": data.get("url"),
                                "source": source, "price_basis": data.get("price_basis")}
    return prices


def _trend(bars, current, days):
    compare = [bar for day, bar in bars.items() if day <= current - timedelta(days=days)]
    if not compare:
        return None
    before = max(compare, key=lambda bar: bar["date"])
    if (current - timedelta(days=days) - date.fromisoformat(before["date"])).days > 10:
        return None
    recent = bars[current]
    if recent["source"] != before["source"] or not recent["adjusted_close"] or not before["adjusted_close"]:
        return None
    return (_ratio(recent["adjusted_close"], before["adjusted_close"]) - 1) * 100


def _scenarios(annual, growth, price, multiple):
    eps = annual.get("eps")
    if eps is None or eps <= 0:
        return []
    base_growth = min(20.0, max(-20.0, growth)) if growth is not None else 3.0
    scenarios = []
    for name, shift, reprice in (("Pressure", -10, 0.8), ("Base", 0, 1.0), ("Expansion", 10, 1.2)):
        assumption = base_growth + shift
        estimated = eps * (1 + assumption / 100) * multiple * reprice
        scenarios.append({"name": name, "growth_pct": assumption, "target_multiple": multiple * reprice,
                          "value": estimated, "return_pct": (_ratio(estimated, price) - 1) * 100 if price else None})
    return scenarios


def _cash_flow_value(annual, growth, risk_free):
    cash = annual.get("free_cash_flow")
    shares = annual.get("shares")
    if risk_free is None or cash is None or cash <= 0 or shares is None or shares <= 0:
        return None
    discount = max(risk_free + 5.5, 6)
    terminal_growth = 2.0
    forecast_growth = max(-10, min(12, growth if growth is not None else 3))
    rate, grow, terminal = discount / 100, forecast_growth / 100, terminal_growth / 100
    amounts = [cash * (1 + grow) ** year for year in range(1, 6)]
    terminal_value = amounts[-1] * (1 + terminal) / (rate - terminal)
    present = sum(value / (1 + rate) ** year for year, value in enumerate(amounts, 1))
    return {"value": (present + terminal_value / (1 + rate) ** 5) / shares,
            "discount_pct": discount, "growth_pct": forecast_growth, "terminal_growth_pct": terminal_growth,
            "method": "Five-year operating cash less capex as a levered equity-cash-flow proxy, with illustrative Treasury plus 550 bp cost of equity."}


def _risk_free(rows, today):
    candidates = [(row["observed_at"], value) for row in rows if row.get("source") == "fred" and row.get("key") == "DGS10"
                  and (day := _day(row.get("observed_at"))) and today - timedelta(days=14) <= day <= today
                  and (value := filings.number(row["data"].get("value"))) is not None]
    return max(candidates)[1] if candidates else None


def company_report(rows, as_of, news=()):
    periods = defaultdict(dict)
    today = as_of.date()
    prices = _dated_bars(rows, today)
    risk_free = _risk_free(rows, today)
    for row in rows:
        data = row.get("data") or {}
        symbol, filed, end = data.get("symbol"), _day(data.get("filed_at")), _day(data.get("period_end"))
        if row.get("kind") != "fundamentals" or symbol not in filings.FOCUS or not filed or not end or not end <= filed <= today:
            continue
        result = _financials(data)
        key = result["period_kind"], end
        old = periods[symbol].get(key)
        merit = (sum(result[m] is not None for m in METRICS), result["filed_at"])
        if old is None or merit > (sum(old[m] is not None for m in METRICS), old["filed_at"]):
            periods[symbol][key] = result
    groups = []
    for symbol in sorted(set(periods) | set(prices), key=lambda code: (code not in AI_FOCUS, code)):
        history = sorted(periods[symbol].values(), key=lambda p: p["period_end"], reverse=True)
        latest = history[0] if history else {}
        annual = next((p for p in history if p["period_kind"] == "annual"), {})
        compare = next((p for p in history[1:] if p["period_kind"] == latest.get("period_kind")
                        and 320 <= (_day(latest["period_end"]) - _day(p["period_end"])).days <= 410), {})
        last = max(prices[symbol], default=None)
        price = {**prices[symbol][last], "as_of": last.isoformat(),
                 "history": list(sorted(prices[symbol].values(), key=lambda p: p["date"]))[-260:]} if last else {}
        valid_price = bool(last and (today - last).days <= 10 and annual and _day(annual["filed_at"]) < last
                           and (last - _day(annual["period_end"])).days <= 550)
        pe = _ratio(price.get("value"), annual.get("eps")) if valid_price else None
        name, sector = (filings.FOCUS[symbol][1:] if symbol in filings.FOCUS
                        else (price.get("name") or symbol, price.get("sector")))
        names = (name, *filings.ALIASES.get(symbol, ()))
        pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(term) for term in names) + r")(?!\w)", re.I)
        articles = [{"label": a["title"], "url": a["url"], "date": a.get("published_at")}
                    for a in news if a.get("url") and a.get("title") and pattern.search(a["title"])][:4]
        revenue_ratio = _ratio(latest.get("revenue"), compare.get("revenue"))
        gross_margin = _ratio(latest.get("gross_profit"), latest.get("revenue"), 100)
        debt, cash = latest.get("debt"), latest.get("cash")
        fcf_per_share = _ratio(annual.get("free_cash_flow"), annual.get("shares"))
        groups.append({
            "symbol": symbol, "name": name, "sector": sector, "currency": price.get("currency") or "USD",
            "focus": AI_FOCUS.get(symbol, "Issuer watchlist"),
            "latest": latest, "annual": annual, "history": history[:20], "price": price, "news": articles,
            "ratios": {"revenue_growth_pct": (revenue_ratio - 1) * 100 if revenue_ratio is not None else None,
                       "gross_margin_pct": gross_margin, "capex_to_revenue_pct": _ratio(latest.get("capex"), latest.get("revenue"), 100),
                       "operating_margin_pct": _ratio(latest.get("operating_income"), latest.get("revenue"), 100),
                       "net_debt": debt - cash if debt is not None and cash is not None else None,
                       "interest_coverage": _ratio(latest.get("operating_income"), latest.get("interest_expense")),
                       "pe": pe, "fcf_yield_pct": _ratio(fcf_per_share, price.get("value"), 100) if valid_price else None,
                       "adjusted_return_30d_pct": _trend(prices[symbol], last, 30) if last else None,
                       "adjusted_return_365d_pct": _trend(prices[symbol], last, 365) if last else None},
            "debt_stress": {"rate_shock_pp": 2, "assumed_repricing_share_pct": 25,
                            "incremental_annual_interest": debt * 0.005 if debt is not None else None},
            "price_status": "matched" if valid_price else "unavailable_or_stale",
        })
    for company in groups:
        peers = [p["ratios"]["pe"] for p in groups if p is not company and p["sector"] == company["sector"]
                 and p["ratios"]["pe"] is not None and 3 <= p["ratios"]["pe"] <= 60]
        company["valuation_basis"] = "same-sector observed P/E median" if len(peers) >= 3 else "illustrative 15× annual EPS"
        growth = company["ratios"]["revenue_growth_pct"]
        company["scenarios"] = _scenarios(company["annual"], growth,
                                          company["price"].get("value") if company["price_status"] == "matched" else None,
                                          median(peers) if len(peers) >= 3 else 15)
        company["cash_flow_valuation"] = _cash_flow_value(company["annual"], growth, risk_free)
    return {
        "status": "ready" if groups else "insufficient_data",
        "method": "GAAP or issuer filings by period. FCF is operating cash less reported cash purchases. "
                  "Annual EPS anchors three sensitivity scenarios. No model performance is asserted for those scenarios. "
                  "Debt stress assumes 25% of reported borrowing reprices by 200 basis points over a year.",
        "coverage": {"company_count": len(groups), "filing_count": sum(map(len, periods.values())),
                     "price_count": sum(bool(item["price"]) for item in groups),
                     "markets": sorted({item["currency"] for item in groups if item["price"]}),
                     "current_valuation_count": sum(item["price_status"] == "matched" for item in groups)},
        "companies": groups,
    }


def with_private_prices(report, raw_rows, as_of):
    """Overlay the owner's private equity history in the loopback dashboard only."""
    from .research_learning import _quantitative_forecasts

    today = as_of.date()
    rows = list(raw_rows)
    prices = _dated_bars(rows, today)
    validation = _quantitative_forecasts(rows, as_of)
    validation["basis"] = "Raw session prices for this internal sample. No dividend or split-adjusted return claim."
    companies = []
    for company in report.get("companies", []):
        bars = prices.get(company["symbol"])
        if not bars:
            companies.append(company)
            continue
        last = max(bars)
        if company.get("price", {}).get("as_of", "") > last.isoformat():
            companies.append(company)
            continue
        annual = company["annual"]
        valid = bool((today - last).days <= 10 and annual and _day(annual["filed_at"]) < last
                     and (last - _day(annual["period_end"])).days <= 550)
        latest = bars[last]
        cash_per_share = _ratio(annual.get("free_cash_flow"), annual.get("shares"))
        price = {**latest, "as_of": last.isoformat(), "history_count": len(bars),
                 "history": list(sorted(bars.values(), key=lambda p: p["date"]))[-520:]}
        scenarios = [{**case, "return_pct": (_ratio(case["value"], latest["value"]) - 1) * 100 if valid else None}
                     for case in company.get("scenarios", [])]
        ratios = {**company["ratios"],
                  "pe": _ratio(latest["value"], annual.get("eps")) if valid else None,
                  "fcf_yield_pct": _ratio(cash_per_share, latest["value"], 100) if valid else None,
                  "adjusted_return_30d_pct": _trend(bars, last, 30),
                  "adjusted_return_365d_pct": _trend(bars, last, 365)}
        companies.append({**company, "price": price, "scenarios": scenarios, "ratios": ratios,
                          "price_status": "matched" if valid else "unavailable_or_stale"})
    return {**report, "companies": companies, "private_price_validation": validation,
            "coverage": {**report.get("coverage", {}), "private_price_observations": sum(map(len, prices.values())),
                         "price_count": sum(bool(row.get("price")) for row in companies),
                         "current_valuation_count": sum(row["price_status"] == "matched" for row in companies)}}
