import json
import unittest
from datetime import datetime, timedelta, timezone

from sports_edge.research_strategy import _paper_clocks, _simulate, strategy_report
from sports_edge.research_learning import _training_examples


AS_OF = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def sample(index, cutoff, *, group=None, result=None, tradable=True, hours=24):
    resolved = cutoff + timedelta(hours=hours)
    observed = cutoff - HOUR
    return {"domain": "prediction", "source": "kalshi-training-history", "kind": "training_example", "key": str(index),
            "observed_at": observed.isoformat(), "data": {"market_source": "kalshi", "market_key": str(index),
               "event_key": group or f"event-{index}", "title": "Will the Federal Reserve lower interest rates?", "category": "macroeconomics",
               "probability": 0.2, "resolved_yes": result if result is not None else index % 4 != 0,
               "resolved_at": resolved.isoformat(), "cutoff_at": cutoff.isoformat(), "available_at": (cutoff - HOUR / 2).isoformat(),
               "provenance": "fixture source", "tradable_at_cutoff": tradable, "url": f"https://example.com/market/{index}"}}


def market(key, stamp, *, status="open", spread=0.04, close=None, source="polymarket"):
    return {"domain": "prediction", "source": source, "kind": "market", "key": key, "observed_at": stamp.isoformat(),
            "data": {"title": f"Will the Federal Reserve lower interest rates in {key}?", "status": status,
                "category": "macroeconomics", "outcome": "Yes", "url": f"https://example.com/market/{key}",
                "probability": 0.45, "best_bid": 0.43, "best_ask": 0.43 + spread,
                "predicted_close": (close or (AS_OF + DAY)).isoformat()}}


class ResearchStrategyTest(unittest.TestCase):
    def test_final_outcomes_do_not_change_model_or_threshold_selection(self):
        start = AS_OF - 200 * DAY
        rows = [sample(index, start + index * DAY, group="spanning" if index in {5, 120} else None) for index in range(140)]
        before = strategy_report(rows, AS_OF)
        changed = [{**row, "data": {**row["data"], "resolved_yes": not row["data"]["resolved_yes"]}} if index >= 105 else row
                   for index, row in enumerate(rows)]
        after = strategy_report(changed, AS_OF)
        self.assertEqual(before["selection"], after["selection"])
        self.assertEqual(before["paper"]["diagnostics"]["selection_candidates"], after["paper"]["diagnostics"]["selection_candidates"])
        self.assertGreaterEqual(before["selection"]["purged_count"], 3)
        [report] = before["evaluation"]["by_venue"]
        self.assertEqual(report["final_count"], 35)
        self.assertEqual(report["model"]["n"], report["venue"]["n"])
        self.assertEqual(report["default_forecast"], "venue_quote")
        self.assertNotEqual(before["paper"]["metrics"]["net_pnl"], after["paper"]["metrics"]["net_pnl"])
        self.assertEqual(before["paper"]["status"], "simulated_holdout")

    def test_hypothetical_fill_requires_verified_window_and_locks_stake_until_settlement(self):
        first = AS_OF - 6 * DAY
        rows = [sample(1, first, result=True), sample(2, first + HOUR, result=False), sample(3, first + 2 * HOUR, tradable=False)]
        samples, _ = _training_examples(rows, AS_OF)
        output = _simulate([(example, 0.75) for example in samples], _paper_clocks(rows), 0.04)
        self.assertEqual(output["positions"], 2)
        self.assertEqual(output["skips"], {"unknown_trade_window": 1})
        self.assertAlmostEqual(output["ledger"][0]["entry_price"], 0.21)
        self.assertEqual([trade["stake"] for trade in output["ledger"]], [1.0, 1.0])
        self.assertAlmostEqual(output["ledger"][0]["payout"], 1 / 0.21)
        self.assertEqual(output["ledger"][1]["payout"], 0.0)
        self.assertAlmostEqual(output["roi_pct"], (1 / 0.21 - 2) / 2 * 100)
        self.assertGreater(output["max_drawdown_pct"], 0)
        self.assertLess(output["ledger"][1]["entry_at"], output["ledger"][0]["settled_at"])

    def test_unmatched_alternate_horizons_and_no_active_fill_without_window(self):
        start = AS_OF - 220 * DAY
        rows = [sample(index, start + index * DAY, tradable=False) for index in range(140)]
        rows += [sample(164, AS_OF - 10 * DAY, hours=6), sample(168, AS_OF - 20 * DAY, hours=168)]
        output = strategy_report(rows, AS_OF)
        horizons = {item["horizon_hours"]: item for item in output["horizons"]}
        self.assertEqual(horizons[24]["examples"], 140)
        self.assertEqual(horizons[6]["status"], "insufficient_matched_sample")
        self.assertEqual(horizons[168]["examples"], 1)
        self.assertEqual(output["paper"]["status"], "no_qualified_policy")
        self.assertFalse(output["paper"]["ledger"])
        self.assertEqual(output["paper"]["diagnostics"]["selection_candidates"][0]["skips"]["unknown_trade_window"], 34)

    def test_paired_horizon_scores_hold_the_contract_set_and_settlement_fixed(self):
        start = AS_OF - 200 * DAY
        records = []
        for index in range(32):
            daily_cutoff = start + index * DAY
            daily = sample(index, daily_cutoff)
            shorter = sample(index, daily_cutoff + 18 * HOUR, hours=6)
            shorter["data"]["probability"] = 0.8 if shorter["data"]["resolved_yes"] else 0.2
            records.extend((daily, shorter))
        records.append(sample(999, start, hours=6))
        output = strategy_report(records, AS_OF)
        six_hours = next(row for row in output["horizons"] if row["horizon_hours"] == 6)
        self.assertEqual(six_hours["examples"], 33)
        self.assertEqual(six_hours["matched_count"], 32)
        self.assertEqual(six_hours["status"], "venue_comparison")
        self.assertLess(six_hours["venue"]["brier_score"], six_hours["paired_daily_venue"]["brier_score"])

    def test_watchlist_rejects_stale_unquoted_expired_closed_and_future_inputs(self):
        current = market("current", AS_OF - HOUR)
        stale = market("stale", AS_OF - 7 * HOUR)
        narrow = market("narrow", AS_OF - HOUR, spread=0.025)
        wide = market("wide", AS_OF, spread=0.30)
        expired = market("expired", AS_OF - HOUR, close=AS_OF - HOUR)
        future = market("future", AS_OF + HOUR)
        late_capture = {**market("late-capture", AS_OF - HOUR), "first_seen_at": (AS_OF + HOUR).isoformat()}
        closed = market("closed", AS_OF, status="closed")
        article = {"domain": "news", "kind": "article", "source": "publisher", "key": "later", "observed_at": (AS_OF - HOUR).isoformat(),
                   "data": {"title": "Federal Reserve lowers interest rates", "url": "https://example.com/later",
                            "available_at": (AS_OF + HOUR).isoformat()}}
        output = strategy_report([current, stale, narrow, wide, expired, future, late_capture, closed, article], AS_OF)
        self.assertEqual([item["key"] for item in output["watchlist"]], ["narrow", "current"])
        self.assertEqual([item["rank"] for item in output["watchlist"]], [1, 2])
        self.assertFalse(any(item["evidence"] for item in output["watchlist"]))
        json.dumps(output, allow_nan=False)

    def test_factor_screen_only_uses_known_training_values(self):
        start = AS_OF - 200 * DAY
        rows = [sample(index, start + index * DAY) for index in range(160)]
        def factor(index, late):
            day = start + index * DAY
            return {"domain": "quantitative", "source": "published-rate", "kind": "series", "key": "RATES", "observed_at": day.isoformat(),
                    "data": {"name": "Effective federal funds rate", "unit": "percent", "frequency": "daily",
                             "value": 4 + (index % 3) * .1, "available_at": (day + (30 * DAY if late else HOUR)).isoformat()}}
        verified = strategy_report(rows + [factor(index, False) for index in range(90)], AS_OF)
        self.assertEqual(verified["factors"]["status"], "exploratory")
        result = strategy_report(rows + [factor(index, True) for index in range(90)], AS_OF)
        self.assertEqual(result["factors"]["status"], "insufficient_point_in_time_overlap")
        self.assertFalse(result["factors"]["rows"])


if __name__ == "__main__":
    unittest.main()
