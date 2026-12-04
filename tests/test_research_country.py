import io
import unittest
import zipfile
from datetime import date
from unittest.mock import patch

from sports_edge import research_country as country
from sports_edge import research_sources as sources


def row(place, indicator, stamp, value, provider=country.WDI_SOURCE, frequency="annual", **extra):
    period = stamp[:4] if frequency == "annual" else stamp[:7] if frequency == "monthly" else stamp
    return sources._row("quantitative", provider, "series", f"{place}:{indicator}", stamp, country=place,
                        country_name={"UKR": "Ukraine", "POL": "Poland", "ROU": "Romania", "USA": "United States"}.get(place, place),
                        indicator_id=indicator, period=period, frequency=frequency, value=value,
                        region="Europe & Central Asia", vintage="2026-11-18", url="https://example.test/series", **extra)


class CountryEvidenceTests(unittest.TestCase):
    def test_ukraine_first_with_exact_year_peers_and_legacy_source_fallback(self):
        metric = "NY.GDP.MKTP.KD.ZG"
        rows = [row("USA", metric, "2025-12-31", 2.0), row("UKR", metric, "2025-01-01", 2.1, "world-bank"),
                row("UKR", metric, "2025-12-31", 2.2), row("UKR", metric, "2024-12-31", 3.2),
                row("UKR", metric, "2026-01-01", 9.9, "world-bank"), row("POL", metric, "2025-12-31", 3.5),
                row("ROU", metric, "2024-12-31", 2.5), row("UKR", "SI.POV.GINI", "2020-01-01", 25.6, "world-bank")]
        results = country.country_report(rows, date(2026, 12, 4))
        ukraine = results["countries"][0]
        self.assertEqual(ukraine["code"], "UKR")
        metrics = {m["id"]: m for m in ukraine["indicators"]}
        self.assertEqual(metrics[metric]["latest"]["value"], 2.2)
        self.assertEqual(metrics[metric]["prior"]["value"], 3.2)
        self.assertEqual(metrics[metric]["latest"]["time_precision"], "year")
        self.assertEqual(metrics["SI.POV.GINI"]["latest"]["date"], "2020-12-31")
        peer = next(cohort for cohort in results["cohorts"] if cohort["id"] == "regional-peers")["comparisons"][0]
        self.assertEqual([p["country"] for p in peer["peers"]], ["POL"])
        self.assertEqual(peer["period"], "2025")
        self.assertEqual(peer["peer_median"], 3.5)

    def test_different_ukrainian_rate_bases_are_not_substituted(self):
        results = country.country_report([
            row("UKR", "POLICY.RATE", "2026-12-04", 16.5, country.NBU_POLICY, "daily"),
            row("UKR", "POLICY.RATE", "2026-11-30", 16.5, country.NBU_POLICY, "daily"),
            row("UKR", "NBU.UAH.LOANS.NFC", "2026-10-31", 16.6254, country.NBU_BANKS, "monthly"),
            row("UKR", "NBU.UAH.DEPOSITS.NFC", "2026-10-31", 10.5808, country.NBU_BANKS, "monthly"),
            row("POL", "POLICY.RATE", "2026-11-30", 4.25, country.BIS_SOURCE, "monthly"),
            row("ROU", "POLICY.RATE", "2026-10-31", 5.5, country.BIS_SOURCE, "monthly"),
        ], date(2026, 12, 4))
        ukraine = results["countries"][0]
        self.assertEqual({m["basis"] for m in ukraine["indicators"]}, {"central_bank_policy", "commercial_lending", "commercial_deposit"})
        self.assertEqual(ukraine["risk"]["credit"][0]["status"], "unavailable")
        comparison = results["cohorts"][0]["comparisons"][0]
        self.assertEqual((comparison["period"], comparison["peer_count"]), ("2026-11", 1))
        self.assertEqual(comparison["reference_value"], 16.5)

    def test_fair_collection_prioritizes_ukraine_without_one_indicator_monopoly(self):
        a, b = "NY.GDP.MKTP.CD", "FR.INR.LEND"
        countries = ("USA", "UKR", "POL", "JPN", "AUS", "BRA", "ZAF")
        panel = {metric: {code: [row(code, metric, "2025-12-31", 2), row(code, metric, "2024-12-31", 1)] for code in countries}
                 for metric in (a, b)}
        result = list(country._fair_world_bank((a, b), panel, 10))
        identities = [(r["data"]["country"], r["data"]["indicator_id"]) for r in result]
        self.assertEqual(identities[:2], [("UKR", a), ("UKR", b)])
        self.assertEqual({code for code, _ in identities}, set(countries))
        self.assertEqual({metric for code, metric in identities if code != "UKR"}, {a, b})

    @patch.object(sources, "_get")
    def test_world_bank_sparse_series_keeps_latest_stale_value_and_drops_aggregates(self, get):
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as archive:
            archive.writestr("API_SI.POV.GINI_data.csv", '"Data Source","World Development Indicators",\n'
                '"Last Updated Date","2026-11-18",\n"Country Name","Country Code","Indicator Name","Indicator Code","2020","2021"\n'
                '"Ukraine","UKR","Gini","SI.POV.GINI","25.6",""\n"World","WLD","Gini","SI.POV.GINI","40",""\n')
            archive.writestr("Metadata_Country_data.csv", "Country Code,Region,IncomeGroup\nUKR,Europe & Central Asia,Upper middle income\nWLD,,\n")
            archive.writestr("Metadata_Indicator_data.csv", "INDICATOR_CODE,INDICATOR_NAME\nSI.POV.GINI,Gini index\n")
        get.return_value = blob.getvalue()
        rows = country._world_bank_indicator("SI.POV.GINI", date(2024, 1, 1), date(2026, 12, 4))
        self.assertEqual(set(rows), {"UKR"})
        [entry] = rows["UKR"]
        self.assertTrue(entry["data"]["outside_requested_window"])
        self.assertEqual(entry["data"]["vintage"], "2026-11-18")
        self.assertEqual(entry["observed_at"], "2020-12-31")

    @patch.object(sources, "_json")
    def test_nbu_api_filters_overnight_rate_and_chunks_calendar_years(self, fetched):
        fetched.side_effect = [[{"id_api": "KEY_PolicyRate", "freq": "D", "dt": "20260101", "value": 15.5},
                                {"id_api": "KEY_RateOvernightLoans", "freq": "D", "dt": "20260101", "value": 30}],
                               [{"id_api": "KEY_PolicyRate", "freq": "D", "dt": "20251231", "value": 15.5}]]
        rows = list(country._collect_nbu_policy(2, date(2025, 12, 31), date(2026, 1, 1)))
        self.assertEqual([r["observed_at"] for r in rows], ["2026-01-01", "2025-12-31"])
        self.assertEqual({r["data"]["value"] for r in rows}, {15.5})
        self.assertEqual(fetched.call_count, 2)

    def test_long_view_keeps_latest_prior_and_oldest_while_detail_is_selectable(self):
        rows = [row("JPN", "NY.GDP.MKTP.CD", f"{year}-12-31", year) for year in range(1960, 2026)]
        results = country.country_report(rows, date(2026, 12, 4), country_code="jpn")
        [metric] = results["countries"][0]["indicators"]
        self.assertEqual(metric["history_count"], 66)
        self.assertEqual(len(metric["history"]), 66)
        self.assertEqual([metric["history"][i]["period"] for i in [0, -2, -1]], ["1960", "2024", "2025"])
        self.assertEqual(country.country_report(rows, date(2026, 12, 4), country_code="NONE")["status"], "no_data")

    def test_major_economies_rank_with_one_reference_year(self):
        codes = [f"A{chr(65 + index // 26)}{chr(65 + index % 26)}" for index in range(31)]
        gdp = "NY.GDP.MKTP.CD"
        records = [row(code, gdp, f"{year}-12-31", index + 1) for index, code in enumerate(codes)
                   for year in range(2016, 2026)]
        records.extend([row("ZZZ", gdp, "2024-12-31", 1_000), row("EMU", gdp, "2025-12-31", 1_000)])
        report = country.country_report(records, date(2026, 12, 4))
        economies = report["major_economies"]
        self.assertEqual((economies["year"], len(economies["rows"])), (2025, 30))
        self.assertEqual([item["code"] for item in economies["rows"]], list(reversed(codes[1:])))
        self.assertTrue(all(item["annual_10_years"] == 1 for item in economies["rows"]))

    @patch.object(sources, "_get")
    @patch.object(sources, "_json")
    def test_bis_euro_area_is_counted_as_a_policy_regime(self, metadata, observations):
        metadata.return_value = [{"pages": 1}, [{"iso2Code": "US", "id": "USA", "name": "United States",
                                                    "region": {"value": "North America"}, "incomeLevel": {"value": "High income"}}]]
        observations.return_value = (b"FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\nM,XM,2026-11,2.5\n"
                                     b"M,US,2026-11,3.625\nM,XM,2026-12,9.5\n")
        rows = list(country._collect_bis_policy(10, date(2026, 11, 1), date(2026, 12, 4)))
        self.assertEqual({r["data"]["country"] for r in rows}, {"EMU", "USA"})
        euro = next(r for r in rows if r["data"]["country"] == "EMU")
        self.assertEqual((euro["observed_at"], euro["data"]["value"]), ("2026-11-30", 2.5))
        self.assertIn("M.XM?", euro["data"]["url"])
        figures = country.country_report(rows, date(2026, 12, 4))["coverage"]
        self.assertEqual((figures["countries"], figures["currency_areas"]), (1, 1))
