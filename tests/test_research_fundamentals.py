import unittest
from datetime import date

from sports_edge.research_fundamentals import annual_facts, collect_verified_statements, valuations, yield_curve


class FundamentalsTests(unittest.TestCase):
    def test_selects_filing_vintage_and_pairs_same_currency_as_of_close(self):
        base = {"form": "10-K", "fp": "FY", "accn": "0000320193-26-000001", "filed": "2026-03-01"}
        vintage = {**base, "start": "2025-01-01", "end": "2025-12-31", "val": 5.0}
        comparative = {**base, "start": "2024-01-01", "end": "2024-12-31", "val": 2.0}
        quarter = {**base, "start": "2025-10-01", "end": "2025-12-31", "val": 1.25}
        document = {"facts": {"us-gaap": {"EarningsPerShareDiluted": {
            "units": {"USD/shares": [quarter, comparative, vintage]}}
        }}}
        rows = list(annual_facts(document, "AAPL", start=date(2024, 1, 1), today=date(2026, 3, 5)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["data"]["eps"], 5.0)
        self.assertTrue(rows[0]["data"]["filing_url"].endswith("0000320193-26-000001-index.htm"))

        price = {"kind": "bar", "observed_at": "2026-03-04", "data": {"symbol": "AAPL", "close": 90, "currency": "USD"}}
        foreign = {**price, "observed_at": "2026-03-05", "data": {**price["data"], "close": 230, "currency": "CAD"}}
        headline = {"kind": "article", "observed_at": "2026-03-03", "data": {"title": "Apple reports iPhone sales"}}
        result, = valuations(rows + [price, foreign, headline], date(2026, 3, 5))
        self.assertEqual((result["price"], result["pe_ratio"], result["mentions"]), (90, 18, 1))
        self.assertEqual((result["low_value"], result["base_value"], result["high_value"]), (60, 75, 90))
        self.assertIsNone(valuations(rows + [price], date(2026, 4, 1))[0]["pe_ratio"])
        price["observed_at"] = "2026-02-28"
        self.assertIsNone(valuations(rows + [price], date(2026, 3, 1))[0]["pe_ratio"])

    def test_verified_statements_carry_exact_report_lineage_and_currency(self):
        rows = list(collect_verified_statements(limit=50, lookback_days=36500))
        self.assertEqual(len(rows), len({row["key"] for row in rows}))
        for row in rows:
            data = row["data"]
            self.assertTrue(data["filing_url"].startswith("https://www.sec.gov/Archives/edgar/"))
            self.assertEqual(data["currency"], "USD")
            self.assertLess(data["period_end"], row["observed_at"])
            self.assertTrue(data["source_table"])

    def test_yield_curve_uses_one_observation_date(self):
        def point(key, stamp, value):
            return {"kind": "series", "source": "fred", "key": key, "observed_at": stamp,
                    "data": {"series_key": key, "value": value}}

        curve = yield_curve([point("DGS1", "2026-01-01", 4.1), point("DGS1", "2026-01-02", 4.0),
                             point("DGS10", "2026-01-01", 4.4), point("DGS30", "2026-01-02", 4.5)])
        self.assertEqual([(row["maturity"], row["yield_pct"]) for row in curve], [("1Y", 4.0), ("30Y", 4.5)])
