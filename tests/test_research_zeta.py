import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from sports_edge.research_zeta import _refresh_portfolio_report, _validate_prior, _write, run


NOW = datetime(2026, 12, 5, 14, tzinfo=timezone.utc)


def observation(domain, source, kind, key, time, **data):
    return {"domain": domain, "source": source, "kind": kind, "key": key,
            "observed_at": time, "data": data}


class ZetaIntegrationTests(TestCase):
    def test_reconciles_legacy_snapshot_without_inventing_missed_slots_or_trades(self):
        slots = [
            {"slot_id": "2026-12-05T14:00:00+00:00", "as_of": "2026-12-05T14:22:00+00:00",
             "reviewed": 10, "opened": 0, "settled": 0},
            {"slot_id": "2026-12-05T11:00:00+00:00", "as_of": "2026-12-05T11:22:00+00:00",
             "reviewed": 10, "opened": 0, "settled": 0},
        ]
        prior = {"ledger": [], "slots": slots}
        report = {"schema": 1, "paper_only": True, **slots[0], "slots": slots,
                  "policy": {"starting_bankroll": 100}, "decisions": [{"key": "kept"}]}
        old_prior = json.dumps(prior, sort_keys=True)
        _refresh_portfolio_report(report, prior)
        self.assertEqual(json.dumps(prior, sort_keys=True), old_prior)
        self.assertEqual(report["decisions"], [{"key": "kept"}])
        self.assertEqual(report["cadence"]["expected_slots"], 4)
        self.assertEqual(report["cadence"]["published_slots"], 2)
        self.assertEqual(report["cadence"]["missing_slot_ids"],
                         ["2026-12-05T12:00:00+00:00", "2026-12-05T13:00:00+00:00"])
        self.assertEqual([x["cash"] for x in report["portfolio"]["history"]], [100, 100])
        self.assertIsNone(report["performance"]["win_rate"])
        self.assertEqual(report["portfolio"]["cash"], 100)
        with self.assertRaisesRegex(ValueError, "different slots"):
            _refresh_portfolio_report(report, {**prior, "slots": slots[1:]})

    def test_slot_uses_quote_and_news_clocks_without_inventing_calibration(self):
        quote_time = "2026-12-05T13:55:00+00:00"
        market = observation("prediction", "polymarket", "market", "p1", quote_time,
                             title="Will the ECB lower the deposit rate?", category="macroeconomics",
                             url="https://polymarket.com/event/ecb-rate", rules="ECB official deposit rate release",
                             status="active", accepting_orders=True, complement_verified=True,
                             outcomes=[{"outcome": "Yes"}, {"outcome": "No"}], probability=0.36, best_bid=0.34,
                             best_ask=0.38, liquidity=100, predicted_close="2026-12-06T14:00:00+00:00")
        news = observation("news", "news-ecb", "article", "a1", "2026-12-05T13:00:00+00:00",
                           title="ECB to lower deposit rate after policy meeting", url="https://www.ecb.europa.eu/news",
                           publisher="ECB", published_at="2026-12-05T13:00:00+00:00")
        news["first_seen_at"] = "2026-12-05T13:57:00+00:00"
        source_stats = [{"name": "polymarket", "markets": 1, "articles": 0, "status": "ready"}]
        state = _validate_prior(b"")
        snapshot, updated = run(state, now=NOW, fresh_input=lambda _: ([market, news], source_stats),
                                database_input=lambda: ([], {}, [], []), public_input=lambda _: {})
        self.assertEqual(snapshot["coverage"]["analyzed"], 1)
        self.assertEqual(snapshot["coverage"]["approved"], 0)
        self.assertEqual(snapshot["forecast_coverage"]["forecasted"], 1)
        self.assertEqual(snapshot["decisions"][0]["independent_forecast"]["probability"], 0.5)
        self.assertEqual(snapshot["decisions"][0]["venue_reference"]["probability"], 0.36)
        self.assertEqual(snapshot["benchmarks"]["independent"]["prospective"]["scored_count"], 0)
        self.assertEqual(snapshot["portfolio"]["cash"], 100)
        self.assertEqual(snapshot["audit"]["news"]["matched_articles"], 1)
        self.assertNotIn("evidence", snapshot["decisions"][0])
        self.assertEqual(len(snapshot["decisions"][0]["news"]), 1)
        self.assertEqual(updated["quotes"][0]["quote"], 0.36)
        self.assertEqual(updated["ledger"], [])
        with TemporaryDirectory() as output:
            path = Path(output) / "zeta.json"
            _write(path, snapshot)
            self.assertTrue(json.loads(path.read_text())["paper_only"])
        with self.assertRaisesRegex(ValueError, "already been published"):
            run(updated, now=NOW)
