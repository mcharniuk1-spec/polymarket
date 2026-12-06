import json
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from sports_edge.research_replay_model import MODEL, PENDING_LIMIT, replay_forecasts

T = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)
H = timedelta(hours=1)


def market(key, now=T, **kwargs):
    return {"source": "kalshi", "key": key, "category": "politics", "event_key": f"event-{key}",
            "quote_at": now.isoformat(), "close_at": (now + H).isoformat(), "quote": 0.4,
            "yes_ask": 0.42, "no_ask": 0.61, "features": {"news_count": 2}, **kwargs}


def result(key, observed=T + H, label="Yes", **kwargs):
    return {"source": "kalshi", "key": key, "outcome": label, "resolved_at": observed.isoformat(),
            "available_at": observed.isoformat(), **kwargs}


class ReplayModelTests(TestCase):
    def test_strict_outcome_availability_and_idempotent_slots(self):
        rows = [market("a")]
        state, forecasts, metrics = replay_forecasts(None, rows, [], as_of=T)
        self.assertEqual(forecasts[0]["probability_source"], "venue_quote")
        self.assertEqual(forecasts[0]["probability"], 0.4)
        self.assertEqual(metrics["status"], "insufficient_sample")
        self.assertEqual(metrics["pending"], 1)
        state, _, metrics = replay_forecasts(state, [], [result("a")], as_of=T + H)
        self.assertEqual(metrics["trained"], 0)
        previous = json.loads(json.dumps(state, allow_nan=False))
        state, current, metrics = replay_forecasts(previous, [market("b", T + 2 * H)], [result("a")], as_of=T + 2 * H)
        self.assertEqual(previous["trained"], 0)
        self.assertEqual(len(previous["pending"]), 1)
        self.assertEqual(metrics["trained"], 1)
        self.assertEqual(metrics["scored_this_slot"], 1)
        self.assertAlmostEqual(metrics["experimental"]["brier_score"], 0.36)
        self.assertAlmostEqual(metrics["venue"]["brier_score"], 0.36)
        self.assertGreater(current[0]["experimental_probability"], 0.4)
        repeated, _, metrics = replay_forecasts(state, [market("c", T + 2 * H)], [result("a")], as_of=T + 2 * H)
        self.assertEqual(repeated, state)
        self.assertTrue(metrics["same_slot"])
        self.assertEqual(metrics["scored_this_slot"], 0)
        with self.assertRaisesRegex(ValueError, "chronological"):
            replay_forecasts(state, [], [], as_of=T + H)

    def test_one_frozen_representative_per_correlated_event(self):
        rows = [market("b", event_key="group"), market("a", event_key="group"),
                market("c", source="polymarket", cross_venue_event_key="common"),
                market("d", cross_venue_event_key="common")]
        state, forecasts, metrics = replay_forecasts(None, rows, [], as_of=T)
        self.assertEqual(len(forecasts), 4)
        self.assertEqual({row["key"] for row in state["pending"]}, {"a", "d"})
        self.assertEqual(metrics["group_suppressed"], 2)
        self.assertEqual(replay_forecasts(None, rows[::-1], [], as_of=T)[0], state)
        outcomes = [result("a"), result("b"), result("c", source="polymarket"), result("d", label=False)]
        state, _, metrics = replay_forecasts(state, [market("e", T + 2 * H, event_key="group")], outcomes,
                                             as_of=T + 2 * H)
        self.assertEqual(metrics["trained"], 2)
        self.assertEqual(metrics["paired_yes"], 1)
        self.assertEqual(metrics["paired_no"], 1)
        self.assertEqual(metrics["pending"], 0)
        self.assertEqual(metrics["group_suppressed"], 1)

    def test_later_quote_cannot_replace_original_and_conflicting_outcomes_wait(self):
        state, _, _ = replay_forecasts(None, [market("a", close_at=(T + 2 * H).isoformat())], [], as_of=T)
        state, _, _ = replay_forecasts(state, [market("a", T + H, quote=0.9)], [], as_of=T + H)
        both = [result("a", T + 2 * H), result("a", T + 2 * H, label="No")]
        state, _, metrics = replay_forecasts(state, [], both, as_of=T + 3 * H)
        self.assertEqual(metrics["conflicting_resolutions"], 1)
        self.assertEqual(metrics["trained"], 0)
        self.assertEqual(metrics["pending"], 1)
        state, _, metrics = replay_forecasts(state, [], [both[0]], as_of=T + 4 * H)
        self.assertAlmostEqual(metrics["venue"]["brier_score"], 0.36)
        self.assertEqual(metrics["trained"], 1)

    def test_missing_stale_and_future_clocks_stay_cautious(self):
        candidates = [market("features", features={"news_count": 5, "quant_short": 0.2, "odds_short": -0.02},
                             features_available_at={"news_count": (T + H).isoformat(), "quant_short": "2026-12-01"}),
                      market("missing", quote=None),
                      market("future", quote_available_at=(T + H).isoformat()),
                      market("stale", quote_at=(T - 3 * H).isoformat()),
                      market("invalid", close_at="2026-12-02")]
        state, forecasts, metrics = replay_forecasts(None, candidates, [], as_of=T)
        by_key = {row["key"]: row for row in forecasts}
        self.assertEqual(set(by_key), {"features", "missing", "future", "stale"})
        self.assertEqual(by_key["features"]["features"], {"odds_short": -0.02})
        for key in ("missing", "future", "stale"):
            self.assertEqual(by_key[key]["probability"], 0.5)
            self.assertEqual(by_key[key]["probability_source"], "neutral_0_5")
        self.assertIsNone(by_key["future"]["yes_ask"])
        self.assertEqual(metrics["pending"], 2)
        absent_clock = result("features", available_at=None)
        label_before_forecast = result("features", T - H, available_at=(T + H).isoformat())
        _, _, metrics = replay_forecasts(state, [], [absent_clock, label_before_forecast, result("missing")], as_of=T + 2 * H)
        self.assertEqual(metrics["scored"], 1)
        self.assertEqual(metrics["trained"], 0)
        self.assertEqual(metrics["comparison"]["n"], 0)

    def test_bounded_pending_preserves_existing_frozen_rows(self):
        self.assertEqual(PENDING_LIMIT, 2_000)
        with patch("sports_edge.research_replay_model.PENDING_LIMIT", 3):
            state, _, _ = replay_forecasts(None, [market("old")], [], as_of=T)
            next_rows = [market(str(key), T + H) for key in range(10)]
            state, forecasts, metrics = replay_forecasts(state, next_rows, [], as_of=T + H)
            self.assertEqual(len(forecasts), 10)
            self.assertEqual(metrics["pending"], 3)
            self.assertEqual(metrics["dropped_pending"], 8)
            self.assertEqual({row["key"] for row in state["pending"]}, {"old", "0", "1"})

    def test_prequential_challenger_only_activates_after_beating_both_losses(self):
        state = None
        prior = []
        for i in range(48):
            as_of = T + 2 * i * H
            sign = 1 if i % 2 == 0 else -1
            candidates = [market(str(i), as_of, quote=0.5, features={"odds_short": 0.1 * sign})]
            state, forecasts, metrics = replay_forecasts(state, candidates, prior, as_of=as_of)
            prior = [result(str(i), as_of + H, label=sign > 0)]
            if i < 30:
                self.assertEqual(forecasts[0]["probability_source"], "venue_quote")
        self.assertEqual(metrics["trained"], 47)
        self.assertEqual(metrics["status"], "challenger_qualified")
        self.assertEqual(forecasts[0]["probability_source"], MODEL)
        self.assertLess(metrics["experimental"]["brier_score"], metrics["venue"]["brier_score"])
        self.assertLess(metrics["experimental"]["log_loss"], metrics["venue"]["log_loss"])
