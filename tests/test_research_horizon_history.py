import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sports_edge import research_horizon_history as history
from sports_edge.research_learning import _training_examples
from sports_edge.research_sources import SourceError


SETTLED = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
MARKET = {"event_ticker": "EVENT", "series_ticker": "SERIES", "resolved_outcome": "Yes",
          "open_at": "2026-11-25T10:00:00Z", "trade_close_at": "2026-12-04T11:30:00Z",
          "occurrence_at": "2026-12-04T11:00:00Z", "title": "Test contract", "category": "macroeconomics",
          "url": "https://kalshi.com/markets/series/event"}


def candle(at, bid="0.20", ask="0.24", trade=None):
    return {"end_period_ts": int(at.timestamp()), "yes_bid": {"close_dollars": bid},
            "yes_ask": {"close_dollars": ask}, "price": {"close_dollars": trade}}


class HorizonHistoryTests(unittest.TestCase):
    def test_six_hour_history_excludes_stale_and_not_yet_available_candles(self):
        cutoff = SETTLED - timedelta(hours=6)
        rates = [candle(cutoff - timedelta(hours=2), "0.60", "0.64"), candle(cutoff, "0.91", "0.93"),
                 candle(cutoff - timedelta(hours=1))]
        row = history.horizon_example("A", MARKET, SETTLED, rates, 6)
        self.assertEqual(row["key"], "A:6h")
        self.assertEqual(row["data"]["cutoff_at"], cutoff.isoformat())
        self.assertEqual(row["data"]["available_at"], (cutoff - timedelta(minutes=59)).isoformat())
        self.assertAlmostEqual(row["data"]["probability"], 0.22)
        self.assertEqual(row["data"]["resolved_at"], SETTLED.isoformat())
        self.assertEqual(row["data"]["horizon_hours"], 6)
        self.assertFalse(_training_examples([row], SETTLED + timedelta(days=1))[0])

    def test_one_week_price_requires_open_contract_and_pre_occurrence_cutoff(self):
        cutoff = SETTLED - timedelta(hours=168)
        rates = [candle(cutoff - timedelta(hours=1), None, None, "0.30")]
        opened_too_late = {**MARKET, "open_at": (cutoff + timedelta(seconds=1)).isoformat()}
        known_too_soon = {**MARKET, "occurrence_at": cutoff.isoformat()}
        for invalid in (opened_too_late, known_too_soon, {**MARKET, "resolved_outcome": ""}):
            self.assertIsNone(history.horizon_example("A", invalid, SETTLED, rates, 168))
        row = history.horizon_example("A", MARKET, SETTLED, rates, 168)
        self.assertEqual(row["key"], "A:168h")
        self.assertEqual(row["data"]["price_basis"], "hourly_trade_close")
        self.assertEqual(row["data"]["probability"], 0.30)
        self.assertNotIn("tradable_at_cutoff", row["data"])

    @patch.object(history.time, "sleep")
    @patch.object(history, "_json")
    def test_archived_fallback_produces_each_exact_horizon_for_same_contract(self, query, _sleep):
        def response(url, params):
            self.assertEqual(params["period_interval"], 60)
            if "/historical/" not in url:
                raise SourceError("live endpoint HTTP 404")
            at = datetime.fromtimestamp(params["end_ts"], timezone.utc) - timedelta(hours=1)
            return {"candlesticks": [candle(at)]}
        query.side_effect = response
        rows = list(history.examples_from_candidates([("A", MARKET, SETTLED)], limit=2))
        self.assertEqual({row["key"] for row in rows}, {"A:6h", "A:168h"})
        self.assertEqual(query.call_count, 4)
