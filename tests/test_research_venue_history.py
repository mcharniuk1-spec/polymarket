from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sports_edge import research_venue_history as history


NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
CONDITION = "0x" + "a" * 64
TX = "0x" + "b" * 64
MARKET = history.Market(
    "polymarket", "41", "macroeconomics", "Will the policy rate fall?",
    "https://polymarket.com/event/example", "event-41", NOW - timedelta(days=100),
    NOW - timedelta(hours=5), scheduled_close=NOW - timedelta(hours=6), condition=CONDITION, token="981448", yes_index=1,
)


def point(time, price=.35, width=1800):
    return {"timestamp": int(time.timestamp()), "price": price, "resolution_seconds": width}


def settlement(**kwargs):
    return {"condition_id": CONDITION, "status": "RESOLVED", "resolved_at": (NOW - timedelta(hours=2)).isoformat(),
            "payouts": [0, 1], "transaction_hash": TX, "resolution_source": "provider_evidence", **kwargs}


class Reader:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def get(self, url, params=None):
        self.calls.append((url, dict(params or {})))
        return next(self.replies)


class VenueArchiveTests(unittest.TestCase):
    def test_gamma_resolved_binaries_are_scoped_and_yes_index_is_explicit(self):
        item = {
            "closed": True, "id": "41", "conditionId": CONDITION, "question": MARKET.title,
            "outcomes": '["No","Yes"]', "clobTokenIds": '["11","22"]',
            "tags": None, "events": [{"slug": "event-scope", "id": 13}],
            "closedTime": "2026-12-03T08:00:00Z", "endDate": "2026-12-04T08:00:00Z",
        }
        candidate = history._gamma_candidate(item, "macroeconomics")
        self.assertEqual(candidate.token, "22")
        self.assertEqual(candidate.event_key, "13")
        self.assertEqual(candidate.yes_index, 1)
        self.assertNotEqual(candidate.closed, candidate.scheduled_close)
        self.assertIsNone(history._gamma_candidate({**item, "tags": [{"slug": "sports"}]}, "politics"))
        self.assertIsNone(history._gamma_candidate({**item, "outcomes": '["No","No"]'}, "politics"))

    def test_prices_preserve_original_times_and_reject_synthetic_settlement_marker(self):
        end = NOW - timedelta(hours=5)
        start = end - timedelta(days=8)
        valid = end - timedelta(hours=10)
        reader = Reader([
            {"data": [point(valid, .25, 3600), point(start - timedelta(hours=1))],
             "pagination": {"next_cursor": "continue", "has_more": True}},
            {"data": [point(end - timedelta(hours=2), 1, 0), point(valid, .24, 1800),
                      point(end + timedelta(hours=1))], "pagination": {"has_more": False}},
        ])
        prices, metadata = history._polymarket_prices(reader, MARKET, start, end)
        self.assertEqual(len(prices), 1)
        self.assertEqual(prices[0].time, valid)
        self.assertEqual(prices[0].available, valid + timedelta(minutes=30))
        self.assertEqual(prices[0].probability, .24)
        self.assertEqual(prices[0].resolution_seconds, 1800)
        self.assertEqual(metadata["excluded_settlement_points"], 1)
        self.assertEqual(reader.calls[1][1]["cursor"], "continue")
        self.assertNotIn("bucket_seconds", reader.calls[0][1])
        self.assertEqual(metadata["request_mode"], "explicit_window")

    def test_exact_oracle_evidence_is_required_and_binary_labels_respect_yes_index(self):
        resolved = history._polymarket_settlement(settlement(), MARKET, NOW)
        self.assertEqual(resolved[1], "Yes")
        for raw in [{**settlement(), "payouts": [.5, .5]},
                    {**settlement(), "condition_id": "0x" + "c" * 64},
                    {**settlement(), "transaction_hash": None}, {**settlement(), "resolved_at": None}]:
            self.assertIsNone(history._polymarket_settlement(raw, MARKET, NOW))

    def test_only_fresh_observable_prices_can_be_used_at_retrospective_cutoff(self):
        result = history._polymarket_settlement(settlement(), MARKET, NOW)
        cutoff = result[0] - timedelta(hours=24)
        observations = [
            history._polymarket_point(point(cutoff - timedelta(hours=7), .9, 60)),
            history._polymarket_point(point(cutoff - timedelta(hours=2), .4, 2700)),
            history._polymarket_point(point(cutoff - timedelta(minutes=1), .99, 3600)),
            history._polymarket_point(point(cutoff, .98, 60)),
        ]
        rows = list(history._model_rows(history.POLYMARKET_SOURCE, MARKET, result, observations))
        sample = next(row for row in rows if row["kind"] == "training_example")
        self.assertEqual(sample["data"]["horizon_hours"], 24)
        self.assertEqual(sample["data"]["probability"], .4)
        self.assertEqual(sample["data"]["cutoff_anchor"], "realized_settlement")
        self.assertEqual(rows[0]["data"]["resolved_at"], result[0].isoformat())

    def test_polymarket_cutoff_requires_prior_scheduled_close_boundary(self):
        result = history._polymarket_settlement(settlement(), MARKET, NOW)
        cutoff = result[0] - timedelta(hours=24)
        prices = [history._polymarket_point(point(cutoff - timedelta(hours=1)))]
        for scheduled in (None, cutoff - timedelta(seconds=1)):
            unsafe = replace(MARKET, scheduled_close=scheduled)
            rows = list(history._model_rows(history.POLYMARKET_SOURCE, unsafe, result, prices))
            self.assertEqual([row["kind"] for row in rows], ["resolution"])

    def test_kalshi_hourly_quote_uses_observed_candle_end_and_rejects_late_close(self):
        contract = history.Market("kalshi", "KXCPI-TEST", "macroeconomics", "Inflation", "https://kalshi.com/markets/kxcpi/test",
                                  "KXCPI", NOW - timedelta(days=4), NOW - timedelta(hours=2), settled=NOW - timedelta(hours=1))
        first = NOW - timedelta(hours=5)
        reader = Reader([{"candlesticks": [
            {"end_period_ts": int(first.timestamp()), "yes_bid": {"close": ".41"}, "yes_ask": {"close": ".43"}},
            {"end_period_ts": int(NOW.timestamp()), "yes_bid": {"close": ".4"}, "yes_ask": {"close": ".5"}},
        ]}])
        prices, metadata = history._kalshi_prices(reader, contract, NOW - timedelta(days=7), NOW)
        self.assertEqual(len(prices), 1)
        self.assertEqual(prices[0].available, first + timedelta(minutes=1))
        self.assertAlmostEqual(prices[0].probability, .42)
        self.assertEqual(metadata["end"], contract.closed)
        self.assertTrue(reader.calls[0][0].endswith("/historical/markets/KXCPI-TEST/candlesticks"))

    def test_bounded_collection_reports_fetched_and_retained_ranges_without_fill(self):
        result = settlement()
        prices = [point(NOW - timedelta(days=day), .35, 10800) for day in (80, 40, 30, 25, 20)]
        reader = Reader([{"data": [result]}, {"data": prices}, {"data": []}])
        with patch.object(history, "PublicReader", return_value=reader), patch.object(history, "_polymarket_catalog", return_value=[MARKET]), patch.object(history.api, "_now", return_value=NOW):
            rows = list(history.collect_venue_history(history.POLYMARKET_SOURCE, limit=4, lookback_days=100))
        self.assertEqual(len(rows), 4)
        self.assertEqual({row["kind"] for row in rows}, {"odds", "resolution", "history_coverage"})
        coverage = next(row["data"] for row in rows if row["kind"] == "history_coverage")
        self.assertEqual((coverage["fetched_points"], coverage["stored_points"]), (5, 2))
        self.assertEqual(coverage["earliest"], coverage["earliest_stored"])
        self.assertEqual(coverage["latest"], coverage["latest_stored"])
        self.assertEqual(coverage["resolution_counts"], {10800: 5})
        self.assertEqual(reader.calls[2][1]["as_of"], int((NOW - timedelta(hours=26, minutes=1)).timestamp()))

    def test_public_page_refuses_incomplete_continuation_metadata(self):
        start = NOW - timedelta(days=60)
        reader = Reader([{"data": [], "pagination": {"has_more": True}}])
        with self.assertRaisesRegex(history.api.SourceError, "missing continuation cursor"):
            history._polymarket_prices(reader, MARKET, start, NOW)
