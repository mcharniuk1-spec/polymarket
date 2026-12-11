from datetime import datetime, timedelta, timezone
from unittest import TestCase

from sports_edge.research_replay_correlations import correlation_report

START = datetime(2026, 9, 1, 16, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def point(source, key, time, value, *, available=None, seen=None, unit="index", **metadata):
    return {"source": source, "key": key, "observed_at": time.isoformat() if isinstance(time, datetime) else time,
            "first_seen_at": available, "last_seen_at": seen,
            "data": {"name": key, "frequency": "daily", "unit": unit, "value": value, **metadata}}


class ReplayCorrelationTests(TestCase):
    def test_latest_revision_is_descriptive_and_unavailable_rows_are_excluded(self):
        rows = []
        now = START + 65 * DAY
        stock, rate = 100.0, 3.0
        for i in range(60):
            change = 0.1 if i % 2 else -0.07
            stock *= 1 + change / 100
            rate += change
            session = (START + i * DAY).date().isoformat()
            rows.extend([point("fred", "SP500", session, stock, available=now - DAY),
                         point("fred", "DGS10", session, rate, available=now - DAY, unit="percent")])
        rows.append(point("fred", "DGS10", (START + 60 * DAY).date().isoformat(), 95,
                          available=now - DAY, seen=now + DAY, unit="percent"))
        rows.append(point("fred", "VIXCLS", START, 20, available=None))
        rows.append(point("keyless-us-equity", "PRIV", START, 10, available=now))
        rows.append(point("other-private-source", "WITHHELD", START, 10, available=now,
                          distribution="private_internal_only"))
        data = correlation_report(rows, now)
        self.assertEqual(data["status"], "ready")
        latest = {row["key"]: row for row in data["daily"]["latest"]}
        self.assertEqual(data["daily"]["series_seen"], 3)
        self.assertEqual(data["daily"]["series_usable"], 2)
        self.assertEqual(data["daily"]["excluded"]["internal_source"], 1)
        self.assertEqual(data["daily"]["excluded"]["restricted_distribution"], 1)
        self.assertEqual(data["daily"]["excluded"]["unverified_availability"], 1)
        self.assertEqual(data["daily"]["excluded"]["not_available_at_cutoff"], 1)
        self.assertAlmostEqual(latest["DGS10"]["change"], 0.1)
        self.assertEqual(latest["DGS10"]["change_unit"], "percentage points")
        row = data["correlations"][0]
        self.assertEqual(row["n"], 59)
        self.assertAlmostEqual(row["pearson_r"], 1.0)
        self.assertLessEqual(row["ci_95"][0], row["pearson_r"])
        self.assertGreaterEqual(row["ci_95"][1], row["pearson_r"])
        self.assertEqual(row["rolling"][-1]["n"], 30)
        lead = row["lagged"]["left_leads_right"]
        self.assertEqual(lead["point_in_time"]["n"], 0)
        self.assertEqual(lead["retrospective_date_alignment"]["n"], 58)
        self.assertEqual(lead["retrospective_date_alignment"]["validation"]["status"], "evaluated")
        self.assertEqual(correlation_report(reversed(rows), now), data)

    def test_timed_cross_market_direction_scores_only_available_signal(self):
        rows = []
        earlier, later = 100.0, 100.0
        previous = 0.015
        for i in range(70):
            signal = 0.015 if i % 3 == 0 else -0.02
            earlier *= 1 + signal
            later *= 1 + previous
            date = START + i * DAY
            rows.append(point("market-a", "ALPHA", date - timedelta(hours=4), earlier,
                              available=date - timedelta(hours=3)))
            rows.append(point("market-b", "BETA", date, later, available=date + timedelta(minutes=5)))
            previous = signal
        row = correlation_report(rows, START + 70 * DAY)["correlations"][0]
        forward = row["lagged"]["left_leads_right"]["point_in_time"]
        reverse = row["lagged"]["right_leads_left"]["point_in_time"]
        self.assertEqual((forward["n"], reverse["n"]), (68, 0))
        self.assertAlmostEqual(forward["pearson_r"], 1.0)
        self.assertEqual(forward["validation"]["status"], "evaluated")
        self.assertEqual(forward["validation"]["accuracy"], 1.0)
        self.assertLess(forward["validation"]["baseline_accuracy"], 1.0)

    def test_aligns_common_intervals_and_omits_suspension_gaps_and_marked_bars(self):
        rows = []
        for i in range(40):
            date = START + i * DAY
            if 17 <= i <= 23:
                continue
            rows.append({**point("exchange-a", "ALPHA", date, 100 + i * i, available=date,
                                 previous_price_comparable=i != 10, close=100 + i * i), "kind": "bar"})
            if i != 12:
                rows.append(point("exchange-b", "BETA", date, 100 + 2 * i, available=date))
        row = correlation_report(rows, START + 41 * DAY)["correlations"][0]
        self.assertEqual(row["n"], 29)
        self.assertEqual(row["lagged"]["left_leads_right"]["retrospective_date_alignment"]["n"], 26)
