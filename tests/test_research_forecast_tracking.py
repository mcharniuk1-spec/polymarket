from datetime import datetime, timedelta, timezone
from unittest import TestCase

from sports_edge.research_forecast_tracking import due_forecasts, track_forecasts

T = datetime(2026, 12, 6, 13, tzinfo=timezone.utc)


def market(close, probability, quote=0.4):
    return {"source": "kalshi", "key": "TEST", "category": "politics",
            "close_at": close.isoformat(), "independent_forecast": {"probability": probability, "model": "prior"},
            "venue_reference": {"probability": quote, "observed_at": T.isoformat()}}


class ForecastTrackingTests(TestCase):
    def test_only_first_comparable_forecast_is_retained_and_scored_on_official_outcome(self):
        close = T + timedelta(hours=28)
        rows, first = track_forecasts([], [market(close, 0.6)], [], T)
        self.assertEqual(first["captured"], 1)
        self.assertEqual(first["scored_count"], 0)
        self.assertEqual(due_forecasts(rows, T), [])
        revised, _ = track_forecasts(rows, [market(close, 0.9)], [], T + timedelta(hours=1))
        self.assertEqual(revised, rows)
        self.assertEqual(len(due_forecasts(rows, close)), 1)
        resolution = {"source": "kalshi", "key": "TEST", "outcome": "Yes", "resolved_at": close.isoformat(),
                      "evidence_url": "https://kalshi.com/markets/test"}
        _, too_early = track_forecasts(rows, [], [resolution], T + timedelta(hours=4))
        self.assertEqual(too_early["scored_count"], 0)
        _, final = track_forecasts(rows, [], [resolution], close)
        self.assertEqual(final["scored_count"], 1)
        self.assertAlmostEqual(final["forecast"]["brier_score"], 0.16)
        self.assertAlmostEqual(final["venue"]["brier_score"], 0.36)
        self.assertEqual(final["status"], "insufficient_sample")

    def test_official_outcome_conflict_and_out_of_window_are_not_scored(self):
        close = T + timedelta(hours=22)
        rows, capture = track_forecasts([], [market(close, 0.5)], [], T)
        self.assertEqual(capture["captured"], 0)
        close = T + timedelta(hours=26)
        rows, _ = track_forecasts([], [market(close, 0.5, quote=None)], [], T)
        yes = {"source": "kalshi", "key": "TEST", "outcome": "Yes", "resolved_at": close.isoformat(),
               "evidence_url": "https://kalshi.com/markets/test"}
        _, conflict = track_forecasts(rows, [], [yes, {**yes, "outcome": "No"}], close)
        self.assertEqual(conflict["scored_count"], 0)
        _, final = track_forecasts(rows, [], [yes], close)
        self.assertEqual(final["scored_count"], 1)
        self.assertEqual(final["common_quote_count"], 0)
        self.assertIsNone(final["venue"]["brier_score"])
