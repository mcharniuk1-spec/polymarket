import json
import unittest
from datetime import datetime, timedelta, timezone

from sports_edge.research_learning import _headline_overlap, _headline_query, _terms, learning_payload


AS_OF = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def row(kind, key, observed, *, source="kalshi-training", domain="prediction", **values):
    return {"domain": domain, "kind": kind, "source": source, "key": key, "observed_at": observed.isoformat(), "data": values}


def training_sample(index, cutoff, *, group=None, actual=None, probability=0.2, scheduled=False):
    return row("training_example", str(index), cutoff - HOUR, market_source="kalshi", event_key=group or f"event-{index}",
               market_key=f"k{index}", title="Will London parliament election certify?", category="politics",
               probability=probability, resolved_yes=index % 4 != 0, resolved_at=(actual or cutoff + DAY).isoformat(),
               cutoff_at=cutoff.isoformat(), available_at=(cutoff - HOUR / 2).isoformat(),
               cutoff_anchor="scheduled_close" if scheduled else "realized_settlement",
               scheduled_close_at=(cutoff + DAY).isoformat(), provenance="official observed quote fixture")


def live_market(venue="kalshi", close=AS_OF + DAY, probability=0.2):
    return row("market", "active", AS_OF, source=venue, category="politics", status="active", event_key="active-event",
               predicted_close=close.isoformat(), probability=probability, title="Will London parliament election certify?",
               url="https://example.com/active")


class ResearchLearningTest(unittest.TestCase):
    def test_trains_on_prior_events_purges_groups_and_compares_identical_holdout(self):
        start = AS_OF - 200 * DAY
        rows = [training_sample(index, start + index * DAY, group="spanning-event" if index in {5, 120} else None) for index in range(132)]
        rows.extend([live_market(), live_market("polymarket"), live_market("other", AS_OF + 4 * DAY)])
        payload = learning_payload(rows, AS_OF)["prediction"]
        validation = payload["validation"]
        self.assertEqual(payload["status"], "trained")
        self.assertEqual(validation["holdout_count"], 33)
        self.assertEqual(validation["purged_count"], 2)
        self.assertEqual(validation["train_count"], 97)
        self.assertEqual(validation["scored_count"], 33)
        self.assertLess(validation["model"]["brier_score"], validation["venue"]["brier_score"])
        self.assertLess(validation["model"]["log_loss"], validation["venue"]["log_loss"])
        self.assertEqual(sum(bucket["count"] for bucket in payload["calibration"]), 33)
        [category] = validation["by_category"]
        self.assertEqual(category["category"], "politics")
        self.assertEqual(category["scored_count"], 33)
        self.assertEqual(category["status"], "sample_threshold_met")
        forecast = {forecast["market_source"]: forecast for forecast in payload["forecasts"]}
        self.assertEqual(forecast["kalshi"]["status"], "experimental_scheduled_close_proxy")
        self.assertGreater(forecast["kalshi"]["model_probability"], 0.2)
        self.assertEqual(forecast["kalshi"]["probability"], 0.2)
        self.assertIsNone(forecast["polymarket"]["model_probability"])
        self.assertEqual(forecast["kalshi"]["market_title"], "Will London parliament election certify?")
        self.assertEqual(forecast["kalshi"]["market_url"], "https://example.com/active")
        self.assertEqual(learning_payload(reversed(rows), AS_OF), learning_payload(rows, AS_OF))

    def test_missing_availability_ambiguous_contract_and_one_class_do_not_qualify(self):
        start = AS_OF - 60 * DAY
        rows = [training_sample(index, start + index * DAY) for index in range(40)]
        rows[0]["data"].pop("available_at")
        rows[1]["data"]["available_at"] = (start + 2 * DAY).isoformat()
        rows[2]["data"].pop("event_key")
        duplicate = {**rows[3], "data": {**rows[3]["data"], "resolved_yes": not rows[3]["data"]["resolved_yes"]}}
        rows.extend([duplicate, live_market()])
        payload = learning_payload(rows, AS_OF)["prediction"]
        self.assertEqual(payload["training"]["rejected"], {"invalid_or_unavailable": 3, "conflicting_contracts": 1, "duplicate_rows": 0})
        self.assertEqual(payload["training"]["examples"], 36)
        self.assertEqual(payload["validation"]["scored_count"], 0)
        self.assertIsNone(payload["validation"]["model"]["brier_score"])
        [fallback] = payload["forecasts"]
        self.assertEqual(fallback["model"], "venue_quote")
        self.assertEqual(fallback["probability"], 0.2)
        self.assertIsNone(fallback["model_probability"])

    def test_scheduled_horizon_and_timed_news_addon_with_identical_denominators(self):
        start = AS_OF - 600 * DAY
        rows = []
        for index in range(132):
            cutoff = start + 4 * index * DAY
            rows.append(training_sample(index, cutoff, scheduled=True))
            rows.append(row("article", str(index), cutoff - 2 * HOUR, domain="news", source="publisher", title="Another domestic energy announcement",
                            url=f"https://example.com/context/{index}", available_at=(cutoff - HOUR).isoformat()))
            if index % 4 != 0:
                rows.append(row("article", "positive" + str(index), cutoff - 2 * HOUR, domain="news", source="publisher",
                                title="London parliament election certification advances", url=f"https://example.com/match/{index}", available_at=(cutoff - HOUR).isoformat()))
        rows.extend([
            live_market(),
            row("article", "earlier", AS_OF - 2 * HOUR, domain="news", source="publisher", title="London parliament election certification advances",
                url="https://example.com/earlier", available_at=(AS_OF - HOUR).isoformat()),
            row("article", "later", AS_OF - 2 * HOUR, domain="news", source="publisher", title="London parliament election certification rejected",
                url="https://example.com/later", available_at=(AS_OF + HOUR).isoformat()),
            row("article", "dated-archive", AS_OF - 2 * HOUR, domain="news", source="archive", title="London parliament election certification rejected",
                url="https://example.com/archive-event-date", time_basis="archive_event_date", time_precision="day",
                available_at=(AS_OF - HOUR).isoformat(), availability_basis="archived_snapshot"),
        ])
        result = learning_payload(rows, AS_OF)["prediction"]
        addon = result["news_addon"]
        self.assertEqual(addon["holdout_count"], 33)
        self.assertEqual(addon["scored_count"], 33)
        self.assertEqual(addon["status"], "holdout_improvement")
        self.assertLess(addon["model"]["brier_score"], addon["price_only"]["brier_score"])
        self.assertLess(addon["model"]["log_loss"], addon["price_only"]["log_loss"])
        self.assertEqual(addon["matched_holdout_contracts"], 25)
        self.assertEqual(len(addon["matched_holdout_examples"]), 8)
        example = addon["matched_holdout_examples"][0]
        self.assertTrue(example["included_in_scored_holdout"])
        self.assertEqual(example["evidence"][0]["matched_terms"], ["election", "london", "parliament"])
        self.assertLess(example["evidence"][0]["available_at"], example["cutoff_at"])
        [forecast] = result["forecasts"]
        self.assertEqual(forecast["status"], "model_probability")
        self.assertEqual(forecast["model"], "venue_logit_news_count_v2")
        self.assertEqual(forecast["probability"], forecast["model_probability"])
        self.assertEqual([article["url"] for article in forecast["evidence"]], ["https://example.com/earlier"])

    def test_headline_must_match_action_alongside_person(self):
        query = _headline_query("Will Jensen Huang testify in front of Congress before December 2026?")
        self.assertFalse(_headline_overlap(query, _terms("With Jensen Huang's Reinstatement, Economic Literacy Prevails")))
        self.assertEqual(_headline_overlap(query, _terms("Congress requests Jensen Huang testimony")),
                         {"congress", "jensen", "huang", "testify"})

    def test_archived_capture_can_match_without_claiming_publication_time(self):
        archived = row("article", "capture", AS_OF - 2 * HOUR, domain="news", source="archival-feed",
                       title="London parliament election story", url="https://example.com/archive-capture",
                       available_at=(AS_OF - HOUR).isoformat(), availability_basis="archived_snapshot")
        archived["first_seen_at"] = AS_OF.isoformat()
        prediction = learning_payload([live_market(), archived], AS_OF)["prediction"]
        [match] = prediction["forecasts"][0]["evidence"]
        self.assertIsNone(match["published_at"])
        self.assertEqual(match["observed_at"], (AS_OF - 2 * HOUR).isoformat())
        self.assertEqual(match["available_at"], (AS_OF - HOUR).isoformat())
        self.assertEqual(prediction["news_addon"]["archived_snapshot_count"], 1)

    def test_company_and_sector_walk_forward_use_past_completed_sessions(self):
        rows = []
        periods = 110
        base = AS_OF - (periods - 1) * DAY
        for symbol in ("AAA", "BBB", "CCC"):
            close = 100.0
            for index in range(periods):
                close *= 1 + (0.03 if index % 2 else -0.02)
                corporate_action = index == 90
                if corporate_action:
                    close *= 100
                rows.append(row("bar", symbol, base + index * DAY, domain="quantitative", source="approved-benchmark",
                                symbol=symbol, close=close, region="Asia", sector="Materials",
                                corporate_action_marker="**" if corporate_action else None, previous_price_comparable=not corporate_action))
            rows.append(row("bar", symbol, AS_OF + DAY, domain="quantitative", source="approved-benchmark", symbol=symbol,
                            close=99999, region="Asia", sector="Materials"))
        payload = learning_payload(rows, AS_OF)["quantitative"]
        self.assertEqual(payload["status"], "evaluated")
        self.assertEqual(len(payload["forecasts"]), 4)
        self.assertLess(payload["validation"]["model_mae"], payload["validation"]["baseline_mae"])
        [sector] = [forecast for forecast in payload["forecasts"] if forecast["kind"] == "sector_cohort"]
        self.assertEqual(sector["members_count"], 3)
        self.assertEqual(sector["last_observed_at"], AS_OF.date().isoformat())
        self.assertLess(sector["baseline_mae"], 3.1)
        self.assertAlmostEqual(sector["next_return_pct"], -2.0, delta=0.15)
        json.dumps(payload, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
