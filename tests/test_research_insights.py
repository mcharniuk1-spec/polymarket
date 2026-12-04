import math
import unittest
from datetime import date, datetime, timedelta, timezone

from sports_edge.research_insights import build_insights


def row(domain, kind, key, observed_at, *, source="test", **data):
    return {"domain": domain, "kind": kind, "source": source, "key": key, "observed_at": observed_at, "data": data}


def bar(key, day, value, **metadata):
    return row("quantitative", "bar", key, day, series_key=key, close=value, **metadata)


class ResearchInsightsTest(unittest.TestCase):
    def test_daily_breadth_excludes_stale_closes_and_ignores_low_frequency_series(self):
        rows = [
            bar("A", "2026-12-02", 100, sector="Technology", region="Asia"),
            bar("A", "2026-12-03", 110, sector="Technology", region="Asia"),
            bar("B", "2026-12-02", 50, sector="Technology", region="North America"),
            bar("B", "2026-12-03", 47.5, sector="Technology", region="North America"),
            bar("C", "2026-11-30", 20, sector="Other", region="Europe"),
            bar("C", "2026-12-01", 40, sector="Other", region="Europe"),
            row("quantitative", "series", "GDP", "2025-01-01", frequency="annual", value=4),
            row("quantitative", "series", "GDP", "2026-01-01", frequency="annual", value=5),
        ]
        quant = build_insights(reversed(rows))["quantitative"]
        self.assertEqual(quant["daily_session"], "2026-12-03")
        self.assertEqual([sector["name"] for sector in quant["sectors"]], ["Technology"])
        self.assertAlmostEqual(quant["sectors"][0]["return_1d_pct"], 2.5)
        self.assertEqual(quant["sectors"][0]["advancers"], 1)
        self.assertEqual(quant["sectors"][0]["decliners"], 1)
        self.assertEqual({group["name"] for group in quant["regions"]}, {"Asia", "North America"})
        gdp = next(asset for asset in quant["assets"] if asset["key"] == "GDP")
        self.assertEqual(gdp["observation_count"], 2)
        self.assertIsNone(gdp["return_1d_pct"])
        self.assertIsNone(gdp["sma_20"])

    def test_market_uses_single_outcome_and_relations_use_an_aligned_observed_sample(self):
        rows = [row("prediction", "market", "1", "2026-03-01", source="polymarket", title="Will Brent crude rise?", related_series=["BRENT"])]
        observed, index, probability = date(2026, 1, 1), 100.0, 0.5
        for offset in range(60):
            day = (observed + timedelta(days=offset)).isoformat()
            relative = 0.01 * math.sin(offset)
            index *= 1 + relative
            probability += relative * 0.4
            rows.append(bar("BRENT", day, index, name="Brent crude", asset_class="commodity"))
            rows.append(row("prediction", "odds", "1:YES", day, source="polymarket-history", market_source="polymarket", market_key="1", outcome="Yes", probability=probability))
            rows.append(row("prediction", "odds", "1:NO", day, source="polymarket-history", market_source="polymarket", market_key="1", outcome="No", probability=0.1))
        result = build_insights(rows)["prediction"]
        market = result["markets"][0]
        self.assertEqual(len(market["history"]), 60)
        self.assertAlmostEqual(market["latest_probability"], probability)
        same_day = next(relation for relation in result["relationships"] if relation["lag_days"] == 0)
        self.assertEqual(same_day["sample_size"], 59)
        self.assertAlmostEqual(same_day["correlation"], 1)
        self.assertAlmostEqual(same_day["slope"], 0.4)
        self.assertEqual({relation["lag_days"] for relation in result["relationships"]}, {0, 2, 5})
        self.assertFalse(build_insights(rows[:60])["prediction"]["relationships"])

    def test_articles_keep_provenance_and_use_only_preceding_disclosures_and_quotes(self):
        rows = [
            row("quantitative", "instrument", "TST", "2026-12-01", name="Test Holdings", symbol="TST"),
            row("quantitative", "disclosure", "filed", "2026-12-01", person="Riley Morgan", company="Test Holdings", transaction_type="purchase", url="https://filing.example/filed"),
            row("quantitative", "disclosure", "same-day", "2026-12-02", person="Riley Morgan", company="Test Holdings", transaction_type="sale", url="https://filing.example/ambiguous"),
            row("news", "article", "earlier", "2026-12-02T14:00:00Z", title="Riley Morgan discusses Test Holdings tariffs", url="https://news.example/earlier"),
            row("news", "article", "future", "2026-12-04T14:00:00Z", title="Test Holdings adjusts tariffs", url="https://news.example/future"),
            row("news", "article", "ambiguous-ticker", "2026-12-02T16:00:00Z", title="TST headlines", url="https://news.example/ticker"),
            row("prediction", "market", "m1", "2026-12-03T09:00:00Z", title="Will Test Holdings tariffs change?", probability=0.42),
        ]
        result = build_insights(rows)
        article = next(article for article in result["news"]["articles"] if article["url"].endswith("earlier"))
        ticker = next(article for article in result["news"]["articles"] if article["url"].endswith("ticker"))
        self.assertEqual(article["entities"], ["Riley Morgan", "Test Holdings"])
        self.assertEqual(ticker["entities"], [])
        self.assertEqual([filing["url"] for filing in article["disclosures"]], ["https://filing.example/filed"])
        market = result["prediction"]["markets"][0]
        self.assertEqual([news["url"] for news in market["news"]], ["https://news.example/earlier"])
        self.assertEqual(market["news"][0]["relationship"], "entity and topic co-occurrence")
        self.assertEqual(market["latest_probability"], 0.42)
        self.assertIsNone(market["change_1d_pp"])

    def test_long_term_indicators_require_observations(self):
        start = date(2025, 1, 1)
        rows = [bar("A", (start + timedelta(days=offset)).isoformat(), 100 + offset) for offset in range(253)]
        [asset] = build_insights(rows)["quantitative"]["assets"]
        self.assertEqual(asset["sma_20"], 342.5)
        self.assertEqual(asset["sma_50"], 327.5)
        self.assertEqual(asset["sma_200"], 252.5)
        self.assertEqual(asset["regime"], "uptrend")
        self.assertAlmostEqual(asset["return_252d_pct"], 252.0)
        [young] = build_insights(rows[-19:])["quantitative"]["assets"]
        self.assertIsNone(young["sma_20"])
        self.assertIsNone(young["regime"])
        self.assertIsNone(young["return_252d_pct"])

    def test_adjusted_returns_and_rate_changes_preserve_distinct_units(self):
        rows = [
            row("quantitative", "instrument", "XNAS:A", "2026-12-03", source="listing", name="Test Holdings", symbol="A", exchange="XNAS", sector="Materials", region="North America", currency="USD"),
            bar("A", "2026-12-02", 100, adjusted_close=50, currency="USD"),
            bar("A", "2026-12-03", 55, adjusted_close=55, currency="USD"),
            row("quantitative", "bar", "^GSPC", "2026-12-02", source="benchmark-bars", close=100, sector="Index"),
            row("quantitative", "bar", "^GSPC", "2026-12-03", source="benchmark-bars", close=110, sector="Index"),
            row("quantitative", "series", "T10Y2Y", "2026-12-02", frequency="daily", unit="percentage points", value=-0.3),
            row("quantitative", "series", "T10Y2Y", "2026-12-03", frequency="daily", unit="percentage points", value=-0.2),
        ]
        quant = build_insights(rows)["quantitative"]
        assets = {asset["key"]: asset for asset in quant["assets"]}
        self.assertAlmostEqual(assets["A"]["return_1d_pct"], 10.0)
        self.assertEqual(assets["A"]["latest"], 55.0)
        self.assertEqual(assets["A"]["price_basis"], "adjusted close")
        self.assertAlmostEqual(assets["T10Y2Y"]["change_1d_pp"], 0.1)
        self.assertIsNone(assets["T10Y2Y"]["return_1d_pct"])
        self.assertEqual(assets["^GSPC"]["asset_class"], "index")
        self.assertEqual([sector["name"] for sector in quant["sectors"]], ["Materials"])

    def test_prediction_includes_nonbinary_quotes_and_reports_distribution(self):
        rows = [
            row("prediction", "market", "a", "2026-12-03", source="polymarket", title="Will a majority form?", category="politics", outcomes=[{"outcome": "A", "probability": 0.4}, {"outcome": "B", "probability": 0.3}]),
            row("prediction", "market", "b", "2026-12-03", source="kalshi", title="Will rates rise?", category="macroeconomics", probability=0.25),
            row("prediction", "market", "c", "2026-12-03", source="polymarket", title="When will tariffs change?", category="stocks_trade"),
        ]
        result = build_insights(rows)["prediction"]
        a_quote = next(market for market in result["markets"] if market["key"] == "a")
        self.assertEqual(a_quote["outcome"], "A")
        self.assertEqual(a_quote["latest_probability"], 0.4)
        self.assertEqual(result["fragmentation"]["unquoted"], 1)
        self.assertEqual([bucket["count"] for bucket in result["fragmentation"]["probability_buckets"]], [0, 1, 1, 0, 0])
        self.assertAlmostEqual(result["fragmentation"]["provider_hhi"], 5 / 9)

    def test_live_asset_id_is_for_selected_active_polymarket_outcome_only(self):
        offers = [{"outcome": "No", "token_id": "456"}, {"outcome": "Yes", "token_id": "123"}]
        rows = [
            row("prediction", "market", "active", "2026-12-03", source="polymarket", title="Active", status="active", outcome="Yes", outcomes=offers),
            row("prediction", "market", "inactive", "2026-12-03", source="polymarket", title="Inactive", status="closed", outcome="Yes", outcomes=offers, asset_id="123"),
            row("prediction", "market", "resolved", "2026-12-03", source="polymarket", title="Resolved", status="active", resolved=True, outcome="Yes", outcomes=offers),
            row("prediction", "market", "kalshi", "2026-12-03", source="kalshi", title="Different venue", status="active", outcome="Yes", outcomes=offers),
        ]
        markets = {market["key"]: market for market in build_insights(rows)["prediction"]["markets"]}
        self.assertEqual(markets["active"]["asset_id"], "123")
        self.assertNotIn("asset_id", markets["inactive"])
        self.assertNotIn("asset_id", markets["resolved"])
        self.assertNotIn("asset_id", markets["kalshi"])

    def test_stale_and_expired_contracts_keep_history_and_clear_current_quotes(self):
        offers = [{"outcome": "Yes", "token_id": "123"}]
        rows = [
            row("prediction", "market", "stale", "2026-12-01T10:00:00Z", source="polymarket", title="Stale", status="active", outcome="Yes", probability=0.41, best_bid=0.4, outcomes=offers),
            row("prediction", "market", "expired", "2026-12-03T10:00:00Z", source="polymarket", title="Expired", status="active", outcome="Yes", probability=0.42, predicted_close="2026-12-03T18:00:00Z", outcomes=offers),
            row("prediction", "market", "current", "2026-12-04T09:00:00Z", source="polymarket", title="Current", status="active", outcome="Yes", probability=0.43, predicted_close="2026-12-04", outcomes=offers),
            row("prediction", "odds", "current:Yes", "2026-12-05T09:00:00Z", source="polymarket", market_key="current", outcome="Yes", probability=0.77),
        ]
        result = build_insights(rows, as_of=datetime(2026, 12, 4, 12, tzinfo=timezone.utc))["prediction"]
        markets = {market["key"]: market for market in result["markets"]}
        self.assertEqual(markets["current"]["latest_probability"], 0.43)
        self.assertEqual(markets["current"]["asset_id"], "123")
        self.assertEqual([point["value"] for point in markets["current"]["history"]], [0.43])
        for key, probability in (("stale", 0.41), ("expired", 0.42)):
            market = markets[key]
            self.assertEqual(market["quote_status"], key)
            self.assertIsNone(market["latest_probability"])
            self.assertEqual(market["last_observed_probability"], probability)
            self.assertEqual([point["value"] for point in market["history"]], [probability])
            self.assertNotIn("asset_id", market)
            self.assertNotIn("best_bid", market)

    def test_overlapping_nasdaq_and_index_data_preserves_listing_and_sector(self):
        rows = [
            row("quantitative", "instrument", "XNAS:A", "2026-12-03", source="nasdaq-trader", name="Test Holdings - Common Stock", symbol="A", exchange="XNAS", region="North America", country="US", currency="USD"),
            row("quantitative", "instrument", "A", "2026-12-03", source="sp500-membership", name="Test Holdings", symbol="A", sector="Materials", region="North America", country="US", currency="USD"),
            bar("A", "2026-12-02", 100, currency="USD", sector="Equities"),
            bar("A", "2026-12-03", 110, currency="USD", sector="Equities"),
        ]
        result = build_insights(rows)["quantitative"]
        self.assertEqual([(group["name"], group["count"]) for group in result["sectors"]], [("Materials", 1)])
        self.assertEqual([(group["name"], group["count"]) for group in result["regions"]], [("North America", 1)])
        different_listing = row("quantitative", "instrument", "XNYS:A", "2026-12-03", source="other-listing", name="Another same-symbol company", symbol="A", sector="Technology", exchange="XNYS", region="North America", country="US", currency="USD")
        [ambiguous] = build_insights([*rows, different_listing])["quantitative"]["assets"]
        self.assertEqual(ambiguous["sector"], "Equities")
        self.assertIsNone(ambiguous["region"])

    def test_baseline_requires_eligible_point_in_time_same_contract_quotes(self):
        def resolution(key, settled_at="2026-12-03T12:00:00Z"):
            return row("prediction", "resolution", key, "2026-12-03T12:01:00Z", source="kalshi-resolved", market_source="kalshi", resolved_outcome="Yes", resolved_at=settled_at)

        def quote(key, observed_at, first_seen, probability, *, venue="kalshi", outcome="Yes", revised_at=None):
            return {
                **row("prediction", "odds", key + ":" + outcome, observed_at, source=venue, market_key=key, outcome=outcome, probability=probability),
                "first_seen_at": first_seen,
                "last_seen_at": revised_at,
            }

        rows = [resolution(str(key)) for key in range(31)]
        for key in range(30):
            rows.append(quote(str(key), "2026-12-02T10:00:00Z", "2026-12-02T10:02:00Z", 0.8))
        rows.extend([
            quote("0", "2026-12-02T11:00:00Z", "2026-12-02T11:03:00Z", 0.2, outcome="No"),
            quote("0", "2026-12-02T11:15:00Z", "2026-12-02T11:16:00Z", 0.01, revised_at="2026-12-02T12:01:00Z"),
            quote("0", "2026-12-02T11:30:00Z", "2026-12-02T12:02:00Z", 0.01),
            quote("0", "2026-12-02T11:45:00Z", None, 0.01),
            quote("0", "2026-12-02T12:01:00Z", "2026-12-02T12:02:00Z", 0.01),
            quote("30", "2026-12-02T05:59:00Z", "2026-12-02T06:00:00Z", 0.01),
            quote("30", "2026-12-02T10:00:00Z", "2026-12-02T10:01:00Z", 0.01, venue="polymarket"),
            resolution("uncertain-time", "2026-12-03"),
        ])
        evaluation = build_insights(rows)["prediction"]["baseline_evaluation"]
        self.assertEqual(evaluation["resolved_contracts"], 31)
        self.assertEqual(evaluation["scored_contracts"], 30)
        self.assertEqual(evaluation["missing_eligible_quote"], 1)
        self.assertEqual(evaluation["status"], "sample_threshold_met")
        self.assertAlmostEqual(evaluation["brier_score"], 0.04)
        self.assertAlmostEqual(evaluation["log_loss"], -math.log(0.8))
        [venue] = evaluation["by_venue"]
        self.assertEqual(venue["source"], "kalshi")
        sparse = build_insights([resolution("1"), rows[31 + 1]])["prediction"]["baseline_evaluation"]
        self.assertEqual(sparse["scored_contracts"], 1)
        self.assertEqual(sparse["status"], "insufficient_sample")
        self.assertIsNone(sparse["brier_score"])
        self.assertIsNone(sparse["log_loss"])

    def test_rejects_nonfinite_and_insufficient_values_without_emitting_synthetic_history(self):
        rows = [bar("invalid", "2026-12-03", "NaN"), row("prediction", "market", "m1", "2026-12-01", title="An unknown prediction", probability=2)]
        result = build_insights(rows)
        self.assertEqual(result["quantitative"]["assets"], [])
        [market] = result["prediction"]["markets"]
        self.assertEqual(market["history"], [])
        self.assertIsNone(market["latest_probability"])


if __name__ == "__main__":
    unittest.main()
