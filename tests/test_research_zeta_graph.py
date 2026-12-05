import json
import unittest
from datetime import datetime, timezone

from sports_edge.research_zeta_graph import MIN_ALIGNED_DAYS, build_zeta_graph


AS_OF = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
QUOTE = "2026-12-05T11:00:00+00:00"


def market(source="polymarket", key="77", **data):
    return {"source": source, "key": key, "title": "Will Microsoft report in the United States?",
            "category": "stocks_trade", "observed_at": QUOTE, "quote_status": "current",
            "url": f"https://{source}.example/markets/{key}", "latest_probability": .4, **data}


class EvidenceGraphTests(unittest.TestCase):
    def test_graph_builds_public_calculations_and_qualified_source_links(self):
        headline = {"url": "https://official.example/filing?token=redacted", "title": "Microsoft reports",
                    "available_at": "2026-12-05T10:00:00+00:00", "availability_basis": "archived_snapshot"}
        after = {"url": "https://official.example/later", "title": "Later news",
                 "available_at": "2026-12-05T11:05:00+00:00", "availability_basis": "archived_snapshot"}
        draft = {"url": "https://official.example/context", "title": "Mention only", "published_at": "2026-12-04"}
        qualified = {"market_key": "77", "market_source": "polymarket", "asset_key": "DGS2",
                     "asset_source": "fred", "asset": "2-year Treasury", "sample_size": MIN_ALIGNED_DAYS,
                     "correlation": .37, "slope": -.18, "lag_days": 2}
        snapshot = {
            "prediction": {"markets": [market(volume_24h=3000, liquidity=2000, news=[headline],
                                               factors=[{"type": "news", "value": 1, "model_weight": 0}]),
                                       market("kalshi", liquidity=80)], "relationships": [qualified]},
            "briefing": {"company": {"companies": [{"symbol": "MSFT", "name": "Microsoft", "country": "USA",
                                                    "latest": {"filing_url": "https://www.microsoft.com/statement",
                                                               "filed_at": "2026-11-03"}}]},
                         "political_events": [{"country": "USA", "title": "Congress certifies the result",
                                                "person": "Named Official", "operation": "certification",
                                                "verification": "official_record", "time_precision": "day",
                                                "date_start": "2025-01-06", "date_end": "2025-01-06",
                                                "url": "https://www.congress.gov/official"}]},
        }
        decisions = [{**market(), "quote_at": QUOTE, "status": "approved", "action": "paper_enter",
                      "side_probability": .53, "entry_price": .41, "venue_quote": .4, "net_edge": .12,
                      "evidence": [headline, after, draft], "reasoning": "never expose this",
                      "review": {"chain_of_thought": "never expose this"}}]
        result = build_zeta_graph(snapshot, decisions, as_of=AS_OF)
        nodes = {node["id"]: node for node in result["nodes"]}
        self.assertNotEqual(nodes["market:polymarket:77"]["id"], nodes["market:kalshi:77"]["id"])
        self.assertEqual(nodes["market:polymarket:77"]["metrics"]["market_weight_basis"], "volume_24h")
        self.assertEqual(nodes["market:kalshi:77"]["metrics"]["market_weight_basis"], "liquidity")
        factors = {row["name"]: row for row in nodes["decision:polymarket:77"]["metrics"]["factors"]}
        self.assertAlmostEqual(factors["raw_edge"]["value"], .13)
        self.assertEqual(factors["net_edge"]["formula"], "side_probability - entry_price")
        self.assertEqual(factors["news"]["reported_weight"], 0)
        by_relation = {link["relation"]: link for link in result["links"]}
        self.assertIn("reviews_market", by_relation)
        self.assertIn("mentions_entity", by_relation)
        self.assertIn("records_named_person", by_relation)
        association = by_relation["has_observed_co_movement"]
        self.assertEqual((association["attributes"]["lag_days"], association["attributes"]["sample_size"]),
                         (2, MIN_ALIGNED_DAYS))
        self.assertEqual(association["attributes"]["status"], "exploratory")
        self.assertTrue(by_relation["cites_dated_evidence"]["attributes"]["availability_verified_at_quote"])
        self.assertFalse(by_relation["lists_evidence_reference"]["attributes"]["availability_verified_at_quote"])
        serialized = json.dumps(result)
        self.assertNotIn("redacted", serialized)
        self.assertNotIn("Later news", serialized)
        self.assertNotIn("never expose this", serialized)

    def test_limits_keep_architecture_and_valid_edges_even_with_many_markets(self):
        rows = [market("kalshi" if idx % 2 else "polymarket", str(idx), volume_24h=idx,
                       news=[{"url": f"https://example.net/{idx}/{j}", "title": "І" * 800}
                             for j in range(10)]) for idx in range(700)]
        result = build_zeta_graph({"prediction": {"markets": rows}}, as_of=AS_OF)
        self.assertEqual(result, build_zeta_graph({"prediction": {"markets": list(reversed(rows))}}, as_of=AS_OF))
        self.assertLess(len(json.dumps(result, separators=(",", ":"), allow_nan=False).encode()), 350_000)
        self.assertEqual(result["summary"]["sampled_markets"], 28)
        self.assertEqual(result["summary"]["node_counts"]["architecture"], 6)
        self.assertEqual(result["summary"]["relation_counts"]["feeds_workflow_step"], 5)
        ids = {row["id"] for row in result["nodes"]}
        self.assertTrue(all(link["source"] in ids and link["target"] in ids for link in result["links"]))

    def test_ambiguous_names_and_private_sources_do_not_gain_edges(self):
        source = market(news=[{"url": "https://private.example/raw", "title": "Private series",
                                "source": "keyless-us-equity"}], entities=["Shared Name"])
        snapshot = {"prediction": {"markets": [source]}, "briefing": {
            "company": {"companies": [{"symbol": "SHARED", "name": "Shared Name"}]}},
            "news": {"people": [{"person": "Shared Name"}]}}
        data = build_zeta_graph(snapshot, as_of=AS_OF)
        self.assertNotIn("mentions_entity", data["summary"]["relation_counts"])
        self.assertNotIn("private.example", json.dumps(data))


if __name__ == "__main__":
    unittest.main()
