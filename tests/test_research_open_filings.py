import unittest
from datetime import date

from sports_edge import research_open_filings as filings
from sports_edge.research_store import normalize


class IssuerFilingEvidenceTests(unittest.TestCase):
    def test_ir_extracts_the_annual_gaap_column(self):
        labels = {
            "Total revenue": ("90,007", "76,441", "331,839", "281,724"),
            "Operating income": ("40,603", "34,323", "155,237", "128,528"),
            "Net income": ("35,766", "27,233", "133,749", "101,832"),
            "Diluted": ("4.81", "3.65", "17.95", "13.64"),
        }
        rows = "".join("<tr>" + "".join(f"<td>{value}</td>" for value in (key, *values)) + "</tr>"
                       for key, values in labels.items())
        html = ("<table><tr><th>Three Months Ended June 30</th><th>Twelve Months Ended June 30</th></tr>"
                "<tr><td>2026</td><td>2025</td></tr>" + rows + "</table>")
        self.assertEqual(filings._us_table(html, "MSFT", 2026), {
            "revenue": 331_839_000_000, "operating_income": 155_237_000_000,
            "net_income": 133_749_000_000, "eps": 17.95,
        })

    def test_twse_cumulative_source_scales_values_without_future_availability(self):
        item = {"年度": "115", "季別": "3", "出表日期": "1151205", "公司代號": "2330",
                "公司名稱": "台積電", "營業收入": "3898726974.00", "本期淨利（淨損）": "2042923054.00",
                "基本每股盈餘（元）": "78.75"}
        start, today = date(2026, 1, 1), date(2026, 12, 5)
        self.assertEqual(list(filings._twse_rows([item], start, date(2026, 12, 4))), [])
        row, = filings._twse_rows([item], start, today)
        normalized = normalize(row, "quantitative", filings.SOURCE)
        data = normalized["data"]
        self.assertEqual((data["period_kind"], data["period_start"], data["period_end"]),
                         ("year_to_date", "2026-01-01", "2026-09-30"))
        self.assertEqual(data["revenue"], 3_898_726_974_000)
        self.assertEqual(data["basic_eps"], 78.75)
        self.assertNotIn("eps", data)
        self.assertIsNone(data["filed_at"])

    def test_esef_uses_undimensioned_fact_for_exact_annual_duration(self):
        period = "2025-01-01T00:00:00/2026-01-01T00:00:00"
        def fact(tag, value, *, unit="iso4217:EUR", **dimensions):
            return {"value": value, "dimensions": {"concept": f"ifrs-full:{tag}", "entity": "example",
                                                    "unit": unit, "period": period, **dimensions}}
        document = {"facts": {
            "a": fact("Revenue", "145739000"),
            "b": fact("ProfitLoss", "22370000"),
            "c": fact("DilutedEarningsLossPerShare", "0.13", unit="iso4217:EUR/xbrli:shares"),
            "d": fact("Revenue", "99999999", **{"example:SectorAxis": "example:Sector"}),
        }}
        first, currency, facts = filings._esef_facts(document, date(2025, 12, 31))
        self.assertEqual((first, currency), (date(2025, 1, 1), "EUR"))
        self.assertEqual(facts, {"revenue": 145739000, "net_income": 22370000, "eps": 0.13})
        self.assertIsNone(filings._esef_facts(document, date(2024, 12, 31)))
        document["facts"]["conflict"] = fact("Revenue", "2")
        self.assertIsNone(filings._esef_facts(document, date(2025, 12, 31)))

    def test_companies_house_parses_tag_scale_and_sign(self):
        data = b"""<!DOCTYPE html><html xmlns:x="urn:xbrl" xmlns:ix="urn:ix">
        <x:context id="fy"><x:period><x:startDate>2025-01-01</x:startDate>
        <x:endDate>2025-12-31</x:endDate></x:period></x:context>
        <x:unit id="gbp"><x:measure>iso4217:GBP</x:measure></x:unit>
        <ix:nonNumeric name="uk:EntityCurrentLegalOrRegisteredName">Example Ltd</ix:nonNumeric>
        <ix:nonFraction name="uk:TurnoverRevenue" contextRef="fy" unitRef="gbp" scale="3">5,000</ix:nonFraction>
        <ix:nonFraction name="uk:ProfitLossForPeriod" contextRef="fy" unitRef="gbp" sign="-">1000</ix:nonFraction>
        </html>"""
        issuer, start, currency, values = filings._uk_xbrl(data, "12345678", date(2025, 12, 31))
        self.assertEqual((issuer, start, currency), ("Example Ltd", date(2025, 1, 1), "GBP"))
        self.assertEqual(values, {"revenue": 5_000_000, "net_income": -1000})
        self.assertIsNone(filings._uk_xbrl(data, "12345678", date(2024, 12, 31)))


if __name__ == "__main__":
    unittest.main()
