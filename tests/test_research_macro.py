import calendar
import unittest
from datetime import date

from sports_edge import research_country as country
from sports_edge import research_macro as macro
from sports_edge.research_sources import _row


def metric(code, indicator, stamp, value, frequency, source=None):
    period = stamp[:4] if frequency == "annual" else stamp[:7] if frequency == "monthly" else stamp
    source = source or country.WDI_SOURCE
    return _row("quantitative", source, "series", f"{code}:{indicator}", stamp, country=code,
                country_name="Ukraine" if code == "UKR" else "United States", indicator_id=indicator,
                period=period, frequency=frequency, value=value, url="https://example.test/series", vintage="latest revision")


class MacroForecastTests(unittest.TestCase):
    def test_selection_does_not_change_with_final_outcomes(self):
        period_values = [0.0, 10.0] * 6
        history = [{"period": str(2000 + i), "value": value} for i, value in enumerate(period_values)]
        first = macro._evaluate(history, "annual")
        for point in history[-4:]:
            point["value"] += 100
        changed = macro._evaluate(history, "annual")
        self.assertEqual(first["model"], macro.SHRINKAGE)
        self.assertEqual(first["model"], changed["model"])
        self.assertEqual(first["selection_count"], 3)
        self.assertEqual(first["holdout_count"], 4)
        self.assertNotEqual(first["model_mae"], changed["model_mae"])
        self.assertAlmostEqual(first["upper"] - first["forecast"], changed["upper"] - changed["forecast"])

    def test_annual_forecast_uses_only_consecutive_completed_reference_years(self):
        indicator = "NY.GDP.MKTP.KD.ZG"
        rows = [metric("UKR", indicator, f"{year}-12-31", year, "annual") for year in range(2000, 2027) if year != 2021]
        [result] = macro.macro_forecasts(rows, date(2026, 12, 4))["rows"]
        self.assertEqual(result["last_period"], "2025")
        self.assertEqual(result["next_period"], "2026")
        self.assertEqual((result["status"], result["sample_count"]), ("insufficient_sample", 4))
        self.assertIsNone(result["forecast"])

    def test_nbu_daily_uses_month_end_and_excludes_current_month(self):
        rows = []
        for year in (2024, 2025, 2026):
            for month in range(1, 13):
                end = calendar.monthrange(year, month)[1]
                rows.append(metric("UKR", "POLICY.RATE", f"{year}-{month:02d}-{end:02d}", 10 + month, "daily", country.NBU_POLICY))
        rows.append(metric("UKR", "POLICY.RATE", "2026-12-04", 99, "daily", country.NBU_POLICY))
        [result] = macro.macro_forecasts(rows, date(2026, 12, 4))["rows"]
        self.assertEqual(result["sample_count"], 35)
        self.assertEqual(result["last_period"], "2026-11")
        self.assertEqual(result["last_value"], 21)
        self.assertEqual(result["next_period"], "2026-12")
        self.assertEqual(result["status"], "evaluated")

    def test_stale_reference_does_not_present_an_old_period_as_a_forecast(self):
        rows = [metric("USA", "FP.CPI.TOTL.ZG", f"{year}-12-31", year, "annual") for year in range(2000, 2024)]
        [result] = macro.macro_forecasts(rows, date(2026, 12, 4))["rows"]
        self.assertEqual(result["status"], "stale_reference")
        self.assertEqual(result["next_period"], "2024")
        self.assertIsNone(result["forecast"])
