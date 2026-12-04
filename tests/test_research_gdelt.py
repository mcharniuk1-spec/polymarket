from __future__ import annotations

import io
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zipfile import ZipFile

from sports_edge import research_gdelt as gdelt


NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
WINDOW = datetime(2026, 12, 3, 12, 30, tzinfo=timezone.utc)


def line(window, url, title, *, theme="", publisher="publisher.com"):
    timestamp = window.strftime("%Y%m%d%H%M%S")
    fields = [""] * 27
    fields[:5] = [timestamp + "-0", timestamp, "1", publisher, url]
    fields[8] = theme
    fields[26] = f"<PAGE_TITLE>{title}</PAGE_TITLE>"
    return "\t".join(fields)


def packaged(window, lines, *, name=None):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr(name or f"{window:%Y%m%d%H%M%S}.gkg.csv", "\n".join(lines))
    return output.getvalue()


class GdeltArchiveTests(unittest.TestCase):
    def test_real_format_fields_and_archive_clock(self):
        archive = packaged(WINDOW, [
            line(WINDOW, "https://publisher.com/rates?utm_campaign=weekly&e=1#headline", "Central Bank says cr&#xE9;dit rates rose"),
            line(WINDOW, "https://publisher.com/policy", "Nouvelle proposition de loi", theme="USPEC_POLICY1,6"),
            line(WINDOW, "https://127.0.0.1/news", "Inflation grows after summer"),
            line(WINDOW, "https://127.1/news", "Inflation grows after summer"),
            line(WINDOW, "https://user@publisher.com/rates", "Inflation grows after summer"),
            line(WINDOW, "https://publisher.com:8000/rates", "Inflation grows after summer"),
            line(WINDOW, "https://publisher.com/weather", "The music festival opens on Saturday"),
            line(WINDOW - timedelta(minutes=15), "https://publisher.com/old", "Another inflation announcement"),
        ])
        rows = gdelt._articles(archive, WINDOW)
        self.assertEqual(len(rows), 2)
        article = rows[0]
        self.assertEqual(article["domain"], "news")
        self.assertEqual(article["source"], gdelt.SOURCE)
        self.assertEqual(article["kind"], "article")
        self.assertEqual(article["observed_at"], WINDOW.isoformat())
        self.assertEqual(article["data"]["title"], "Central Bank says crédit rates rose")
        self.assertEqual(article["data"]["url"], "https://publisher.com/rates?e=1")
        self.assertEqual(article["data"]["availability_basis"], "archived_snapshot")
        self.assertEqual(article["data"]["available_at"], (WINDOW + timedelta(hours=1)).isoformat())
        self.assertNotIn("published_at", article["data"])
        self.assertIn("20261203123000.gkg.csv.zip", article["data"]["archive_url"])
        self.assertEqual(rows[1]["data"]["category"], "Politics and policy")

    def test_windows_span_bounded_utc_lookback(self):
        windows = gdelt._sample_windows(NOW, 500, 140)
        self.assertEqual(len(windows), gdelt.MAX_ARCHIVES)
        self.assertEqual(windows, sorted(set(windows)))
        self.assertEqual(windows[-1].date(), (NOW - timedelta(days=1)).date())
        self.assertGreaterEqual(windows[0], NOW - timedelta(days=gdelt.MAX_DAYS, hours=12))
        self.assertTrue(all(window.minute == 30 and window + gdelt.RELEASE_ALLOWANCE <= NOW for window in windows))
        self.assertGreater(len({window.hour for window in windows}), 1)

    def test_deduplicates_between_windows_and_respects_limit(self):
        first, second = WINDOW - timedelta(days=1), WINDOW
        payloads = [packaged(window, [
            line(window, "https://publisher.com/shared", "Central bank outlook stabilizes"),
            line(window, f"https://publisher.com/{window.day}", "Inflation revisions become visible"),
        ]) for window in [first, second]]
        with patch.object(gdelt, "_sample_windows", return_value=[first, second]), patch.object(gdelt.sources, "_get", side_effect=payloads):
            rows = list(gdelt.collect_gdelt(limit=2, lookback_days=10))
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row["key"] for row in rows}), 2)
        self.assertEqual(rows[0]["observed_at"], first.isoformat())
        self.assertEqual(rows[1]["observed_at"], second.isoformat())

    def test_invalid_archive_or_unavailable_bounded_sample(self):
        with self.assertRaisesRegex(gdelt.sources.SourceError, "unexpected archive"):
            gdelt._articles(packaged(WINDOW, [], name="unexpected.gkg.csv"), WINDOW)
        with patch.object(gdelt, "_sample_windows", return_value=[WINDOW]), patch.object(gdelt.sources, "_get", side_effect=gdelt.sources.SourceError("HTTP 404")):
            with self.assertRaisesRegex(gdelt.sources.SourceError, "no requested archives"):
                list(gdelt.collect_gdelt(limit=5, lookback_days=10))
