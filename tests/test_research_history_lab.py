from datetime import datetime, timedelta, timezone
from unittest import TestCase

from sports_edge.research_history_lab import minute_validation


class MinuteValidationTests(TestCase):
    def row(self, market, minute, value, seconds=60):
        start = datetime(2026, 12, 5, tzinfo=timezone.utc)
        return {"kind": "odds", "observed_at": (start + timedelta(minutes=minute)).isoformat(),
                "data": {"market_source": "kalshi", "market_key": market, "outcome": "Yes",
                         "available_at": (start + timedelta(minutes=minute+1)).isoformat(),
                         "resolution_seconds": seconds, "price_basis": "close", "probability": value}}

    def test_requires_consecutive_exact_buckets_and_preserves_no_trade_gap(self):
        rows = [self.row("a", minute, 0.4) for minute in (0, 1, 3, 5)]
        rows += [self.row("a", 2, 0.5, None), self.row("a", 4, 0.5, 180)]
        result = minute_validation(rows)
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["unverified_frequency_rows"], {"kalshi": 2})

    def test_holds_out_later_blocks_and_excludes_conflicting_duplicates(self):
        rows = [self.row(market, minute, 0.3 + minute / 2000)
                for market in ("a", "b") for minute in range(160)]
        rows += [self.row("a", 79, 0.8)]
        training, = minute_validation(rows)["rows"]
        self.assertEqual(training["status"], "evaluated")
        self.assertEqual(training["train_markets"], 2)
        self.assertLess(training["model_mae_pp"], training["baseline_mae_pp"])
        self.assertLess(training["train_count"] + training["holdout_count"], 316)
