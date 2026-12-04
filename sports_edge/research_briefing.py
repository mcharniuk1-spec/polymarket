"""Build source-linked reports from a single published research snapshot."""

from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta
from urllib.parse import quote, urlsplit

from .research_company import company_report
from .research_country import country_report
from .research_insights import _timestamp
from .research_macro import macro_forecasts
from .research_strategy import strategy_report

UKRAINE = re.compile(r"\b(?:ukrain\w*|kyiv|kiev|україн\w*|київ|ндбу|нбу)\b", re.I)


def _link(label, value):
    if not isinstance(value, str):
        return None
    if value.startswith("/research"):
        return {"label": label, "url": value}
    try:
        if urlsplit(value).scheme == "https" and urlsplit(value).hostname:
            return {"label": label, "url": value}
    except ValueError:
        pass
    return None


def _card(title, fact, interpretation, category, *links, connection=None):
    return {"title": title, "fact": fact, "interpretation": interpretation, "category": category,
            "connection": connection, "links": [item for item in links if item]}


def _daily_quantitative(quant):
    result = []
    sectors = [row for row in quant.get("sectors", []) if row["count"] >= 3]
    if sectors:
        top, bottom = sectors[0], sectors[-1]
        fact = f"{top['name']} {top['return_1d_pct']:+.2f}% across {top['count']} listings on {top['as_of'][:10]}."
        if top != bottom:
            fact += f" {bottom['name']} {bottom['return_1d_pct']:+.2f}% across {bottom['count']}."
        result.append(_card("Sector breadth", fact, "Equal-weight moves show how widely the last observed session's performance varied across tracked sectors.",
                            "quantitative", _link("Sector chart", "/research#quantitative")))
    summary = quant.get("summary", [])
    result.extend(_card(label, item, explanation, "quantitative", _link("Market trends", "/research#quantitative"))
                  for label, item, explanation in (
                      ("Daily equity participation", next((text for text in summary if "advanced" in text), None),
                       "The denominator is the set of listed prices available for that completed session."),
                      ("Longer equity trend", next((text for text in summary if "252-session" in text), None),
                       "Compare this one-year window with the latest session before inferring a change in direction."),
                  ) if item)
    curve = {row["maturity"]: row for row in quant.get("yield_curve", [])}
    if "2Y" in curve and "10Y" in curve:
        short, long = curve["2Y"], curve["10Y"]
        gap = (long["yield_pct"] - short["yield_pct"]) * 100
        result.append(_card("United States yield curve", f"2Y {short['yield_pct']:.2f}%, 10Y {long['yield_pct']:.2f}%. Spread {gap:+.0f} bp on {long['observed_at']}.",
                            "The Treasury curve is a sovereign-dollar benchmark. Company borrowing also reflects credit, collateral and tenor.",
                            "quantitative", _link("2-year Treasury", "https://fred.stlouisfed.org/series/DGS2"),
                            _link("10-year Treasury", "https://fred.stlouisfed.org/series/DGS10")))
    return result


def _daily_news(news, as_of):
    eligible = []
    for article in news:
        checked = _timestamp(article.get("available_at") or article.get("published_at"))
        if checked and as_of - timedelta(hours=36) <= checked <= as_of and article.get("url") and article.get("title"):
            if article.get("time_precision") != "day" and article.get("published_at_verified") is not False:
                eligible.append(article)
    result = []
    ukraine = [row for row in eligible if UKRAINE.search(row["title"])]
    if ukraine:
        result.append(_card("Ukraine in the latest headlines", f"{len(ukraine)} headline links mention Ukraine in the recent research sample.",
                            "Read the underlying announcements before linking the news to domestic financing, exports or contract odds.", "ukraine",
                            *(_link(row["title"], row["url"]) for row in ukraine[:4])))
    themes = Counter(theme for row in eligible for theme in row.get("topics", []))
    for theme, count in themes.most_common(3):
        sample = [row for row in eligible if theme in row.get("topics", [])][:3]
        result.append(_card(theme.replace("_", " ").capitalize() + " coverage", f"{count} recent headline links in the published sample.",
                            "Coverage counts are an editorial activity indicator. Use the original release and the event clock to test a price reaction.", "news",
                            *(_link(row["title"], row["url"]) for row in sample)))
    return result


def _daily_prediction(prediction, as_of):
    moved = []
    for market in prediction.get("markets", []):
        seen = _timestamp(market.get("observed_at"))
        move = market.get("change_1d_pp")
        if seen and as_of - timedelta(days=1) <= seen <= as_of and market.get("quote_status") == "current" and isinstance(move, (int, float)):
            moved.append(market)
    results = []
    for market in sorted(moved, key=lambda row: -abs(row["change_1d_pp"]))[:4]:
        title, key = market["title"], str(market["key"])
        source, move = market["source"], market["change_1d_pp"]
        related = market.get("news", [])[:2]
        results.append(_card(title, f"{source.title()} {market.get('outcome') or 'quoted outcome'} price moved {move:+.1f} percentage points. Last quote {market['observed_at'][:16].replace('T', ' ')} UTC.",
                             "Review the contract rules, spread and liquidity alongside the price move. News links identify related context.",
                             "prediction", _link("Open contract chart", f"/research#prediction/{quote(key, safe='')}"),
                             _link(source.title(), market.get("url")), *(_link(row["title"], row["url"]) for row in related)))
    return results


def _credit_insights(country_rows, company):
    results = []
    for code, indicator, title in (
        ("UKR", "POLICY.RATE", "Ukraine's policy rate"),
        ("UKR", "NBU.UAH.LOANS.NFC", "Ukraine's cost of corporate borrowing"),
    ):
        candidates = [row for row in country_rows if row["data"].get("country") in {code, "UA"}
                      and row["data"].get("indicator_id", "").upper() == indicator]
        if not candidates:
            continue
        row = max(candidates, key=lambda item: item["observed_at"])
        data = row["data"]
        rate = data.get("value")
        if isinstance(rate, (int, float)):
            results.append(_card(title, f"{rate:.2f}% on the reference period ending {row['observed_at'][:10]}.",
                                 "Use lending and deposit rates from the same currency and period for a bank spread. The policy rate is a separate benchmark.",
                                 "ukraine", _link(data.get("publisher") or "Official series", data.get("url")),
                                 _link("Ukraine profile", "/research/reports#country-report")))
    banking = {}
    for row in country_rows:
        data = row["data"]
        code = data.get("indicator_id")
        if data.get("country") == "UKR" and code in {"NBU.UAH.LOANS.NFC", "NBU.UAH.DEPOSITS.NFC"}:
            banking.setdefault(row["observed_at"][:7], {})[code] = data
    common_month = max((period for period, values in banking.items() if len(values) == 2), default=None)
    if common_month:
        monthly = banking[common_month]
        credit, deposits = monthly["NBU.UAH.LOANS.NFC"], monthly["NBU.UAH.DEPOSITS.NFC"]
        spread = credit["value"] - deposits["value"]
        results.append(_card("Ukraine corporate bank spread", f"In {common_month}, new UAH corporate loans averaged {credit['value']:.2f}% and new deposits {deposits['value']:.2f}%. Difference {spread:.2f} percentage points.",
                             "The difference describes these reported banking products. The World Bank risk premium instead uses a Treasury-bill reference.",
                             "ukraine", _link("NBU banking statistics", credit.get("url")), _link("World Bank risk premium definition",
                             "https://data.worldbank.org/indicator/FR.INR.RISK?locations=UKR")))
    for company_row in company["companies"]:
        financial = company_row["latest"]
        fcf = financial.get("free_cash_flow")
        if not financial or fcf is None or company_row["symbol"] not in {"MSFT", "AMZN", "ORCL", "GOOGL", "META", "NVDA"}:
            continue
        debt = financial.get("debt")
        fact = f"{financial['period_end']}: operating cash flow ${financial['operating_cash_flow']/1e9:,.2f}bn, " \
               f"cash capital spending ${financial['capex']/1e9:,.2f}bn, residual ${fcf/1e9:,.2f}bn."
        if debt is not None:
            fact += f" Reported borrowing in scope was ${debt/1e9:,.2f}bn."
        if (financing := financial.get("customer_financing_advances")) is not None:
            fact += f" Operating cash flow included ${financing/1e9:,.2f}bn of customer prepayments with a financing component."
        reading = ("Reported cash capital spending exceeded cash from operations in this period. Financing, cash reserves and investment timing determine how the gap is funded."
                   if fcf < 0 else "Reported cash from operations covered the measured cash capital spending in this period.")
        results.append(_card(company_row["name"] + " cash and capital spending", fact, reading, "companies",
                             _link("Issuer financial statements", financial.get("filing_url")), *company_row["news"],
                             connection="Demand growth, contractual lease commitments and refinancing costs can move on different schedules. Company-wide spending includes activities beyond AI."))
    return results


def build_briefing(rows, country_rows, snapshot, as_of):
    news = snapshot.get("news", {}).get("articles", [])
    daily = {
        "quantitative": _daily_quantitative(snapshot.get("quantitative", {})),
        "news": _daily_news(news, as_of),
        "prediction": _daily_prediction(snapshot.get("prediction", {}), as_of),
    }
    country_history = [*country_rows, *(row for row in rows if row["source"] == "world-bank")]
    countries = country_report(country_history, as_of)
    forecasts = macro_forecasts(country_history, as_of, focus=(row["code"] for row in countries["major_economies"]["rows"]))
    companies = company_report(rows, as_of, news)
    strategy = strategy_report(rows, as_of, snapshot.get("learning"))
    insights = [*_credit_insights(country_rows, companies), *daily["quantitative"], *daily["prediction"], *daily["news"]]
    return {"generated_at": as_of.isoformat(), "daily": daily, "country": countries, "company": companies,
            "strategy": strategy, "macro_forecasts": forecasts, "insights": insights}
