import unittest
from datetime import date, datetime, timezone

from sports_edge.research_company import ISSUER_SOURCE, collect_company, company_report, companyfacts_rows

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)
LINK = "https://example.net/company"


class CompanyResearchTests(unittest.TestCase):
    def test_prepared_issuer_metadata_preserves_strings_and_source_links(self):
        rows = list(collect_company(ISSUER_SOURCE, limit=40, lookback_days=2500))
        self.assertGreaterEqual(len(rows), 14)
        for row in rows:
            self.assertTrue(row["data"]["filing_url"].startswith("https://"))
            for value in row["data"].values():
                if isinstance(value, str):
                    self.assertLessEqual(len(value), 1024)

    def test_companyfacts_separates_quarter_from_year_to_date_and_future_filing(self):
        quarter = {"form": "10-Q", "fp": "Q3", "accn": "0000789019-26-123456", "filed": "2026-11-03",
                   "start": "2026-07-01", "end": "2026-09-30"}
        facts = lambda *values: {"units": {"USD": values}}
        publication = {"facts": {"us-gaap": {
            "RevenueFromContractWithCustomerExcludingAssessedTax": facts({**quarter, "val": 100}),
            "NetCashProvidedByUsedInOperatingActivities": facts({**quarter, "val": 34}, {**quarter, "start": "2026-01-01", "val": 220}),
            "PaymentsToAcquirePropertyPlantAndEquipment": facts({**quarter, "start": "2026-01-01", "val": 205}),
            "InterestExpense": facts({**quarter, "filed": "2026-12-05", "val": 9}),
        }}}
        record, = companyfacts_rows(publication, "MSFT", start=date(2026, 1, 1), today=NOW.date())
        self.assertEqual(record["data"]["period_kind"], "quarter")
        self.assertEqual(record["data"]["operating_cash_flow"], 34)
        self.assertNotIn("capex", record["data"])
        self.assertNotIn("interest_expense", record["data"])

    def test_report_values_use_annual_eps_and_verified_latest_statement(self):
        def filing(end, published, **facts):
            return {"kind": "fundamentals", "source": "issuer", "key": end, "observed_at": published,
                    "data": {"symbol": "MSFT", "period_end": end, "filed_at": published, "filing_url": LINK, **facts}}

        price = {"source": "prices", "kind": "bar", "key": "MSFT", "observed_at": "2026-12-03",
                 "data": {"symbol": "MSFT", "currency": "USD", "close": 60, "url": LINK}}
        rows = [filing("2025-09-30", "2025-11-03", period_kind="quarter", revenue=80),
                filing("2026-06-30", "2026-07-31", period_kind="annual", eps=4, shares=5, operating_cash_flow=40, capex=25),
                filing("2026-09-30", "2026-11-03", period_kind="quarter", eps=2, revenue=100,
                       debt_current=10, debt_noncurrent=40, cash=20, operating_cash_flow=30, capex=40),
                filing("2026-10-31", "2026-12-05", period_kind="quarter", eps=600, revenue=1000),
                {"source": "fred", "kind": "series", "key": "DGS10", "observed_at": "2026-12-03", "data": {"value": 4}},
                price]
        company, = company_report(rows, NOW)["companies"]
        self.assertEqual(company["latest"]["period_end"], "2026-09-30")
        self.assertEqual(company["ratios"]["pe"], 15)
        self.assertEqual(company["ratios"]["revenue_growth_pct"], 25)
        self.assertEqual(company["ratios"]["net_debt"], 30)
        self.assertEqual(company["latest"]["free_cash_flow"], -10)
        self.assertAlmostEqual(company["debt_stress"]["incremental_annual_interest"], 0.25)
        self.assertGreater(company["cash_flow_valuation"]["value"], 0)
        self.assertEqual(company["cash_flow_valuation"]["discount_pct"], 9.5)


if __name__ == "__main__":
    unittest.main()
