from __future__ import annotations

import gzip
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from sports_edge import research_minute_history as history


START = 1_798_000_020
assert START % 60 == 0
END = START + 600
POLY = history.Market("polymarket", "47", "Will inflation cool?", "macroeconomics",
                      "https://polymarket.com/event/inflation", "53210")
KALSHI = history.Market("kalshi", "KXCPI-TEST-T1.0", "Will inflation cool?", "macroeconomics",
                        "https://kalshi.com/markets/kxcpi/test")


def candle(stamp, bid="0.35", ask="0.39", trade=None):
    return {"end_period_ts": stamp, "yes_bid": {"close_dollars": bid}, "yes_ask": {"close_dollars": ask},
            "price": {"close_dollars": trade, "previous_dollars": "0.91"}}


def prices(stamp, price=.4, width=60):
    return {"timestamp": stamp, "price": price, "resolution_seconds": width}


class MinuteHistoryTests(unittest.TestCase):
    def test_dashboard_contracts_require_selected_yes_token(self):
        def row(key, **overrides):
            return {**{"key": key, "source": "polymarket", "category": "macroeconomics", "quote_status": "current",
                       "title": "Will inflation cool?", "outcome": "Yes", "asset_id": POLY.token}, **overrides}
        payload = {"prediction": {"markets": [row("45", outcome="No"), row("46", quote_status="stale"),
                                                     row("47"), row("47"), row("48", category="sports")]}}
        rows = history._dashboard_markets(payload, "polymarket", 3)
        self.assertEqual([(row.key, row.token) for row in rows], [("47", POLY.token)])
        self.assertEqual(history._dashboard_markets({"prediction": {}}, "kalshi", 3), [])

    def test_data_v2_retains_exact_second_and_checks_bucket_and_missing_slots(self):
        query = history.Window("polymarket-data", POLY, START, END)
        rows = [prices(START), prices(START + 60), prices(START + 180, width=1800),
                prices(START + 240, price=1, width=0), prices(START + 302), prices(END)]
        points, discarded = history._observations(query, rows)
        self.assertEqual([point.stamp for point in points], [START, START + 60, START + 302])
        self.assertEqual(discarded, {"different_or_unknown_bucket": 1, "settlement_marker": 1, "outside_requested_window": 1})
        audit = history._window_summary(query, points, 6, 1, False, discarded, points)
        self.assertEqual((audit["expected_minute_slots"], audit["observed_minute_slots"], audit["missing_minute_slots"]), (10, 3, 7))
        self.assertEqual((audit["adjacent_60s_pairs"], audit["gaps_over_60s"], audit["max_gap_seconds"]), (1, 1, 242))
        self.assertEqual(audit["provider_verified_bucket_points"], 3)
        normalized = list(history._quote_rows(query, points, points, END + 60))
        late = normalized[-1]["data"]
        self.assertEqual(late["previous_observed_gap_seconds"], 242)
        self.assertEqual(late["available_at"], history._iso(START + 362))
        self.assertFalse(late["observed_adjacent_minute"])

    def test_clob_fidelity_is_a_request_not_a_verified_bucket(self):
        query = history.Window("polymarket-clob", POLY, START, END)
        observed, _ = history._observations(query, [{"t": START + 27, "p": .35}, {"t": START + 87, "p": .36}])
        self.assertEqual([point.stamp for point in observed], [START + 27, START + 87])
        normalized = list(history._quote_rows(query, observed, observed, END + 60))
        self.assertIsNone(normalized[0]["data"]["resolution_seconds"])
        self.assertIsNone(normalized[0]["data"]["available_at"])
        self.assertEqual(normalized[0]["data"]["requested_resolution_seconds"], 60)
        self.assertTrue(normalized[1]["data"]["observed_adjacent_minute"])

    def test_kalshi_current_disables_synthetic_candle_and_preserves_quote_basis(self):
        query = history.Window("kalshi-current", KALSHI, START, END)
        calls = []
        def read(url, data):
            calls.append((url, data))
            return {"markets": [{"market_ticker": KALSHI.key, "candlesticks": [
                candle(START), candle(START + 60), candle(START + 121),
                candle(START + 180, None, None), candle(START + 240, ".51", ".40", ".41"),
            ]}]}
        raw, continued, pages = history._kalshi_rows(read, query)
        self.assertFalse(continued)
        self.assertEqual(pages, 1)
        self.assertEqual(calls, [(history.KALSHI_CURRENT, {"start_ts": START, "end_ts": END, "period_interval": 1,
                                                          "market_tickers": KALSHI.key, "include_latest_before_start": "false"})])
        points, rejected = history._observations(query, raw)
        self.assertEqual([point.basis for point in points], ["yes_bid_ask_close_midpoint", "trade_candle_close"])
        self.assertAlmostEqual(points[0].probability, .37)
        self.assertEqual(points[1].probability, .41)
        self.assertEqual(rejected, {"outside_requested_window": 1, "off_minute_candle_boundary": 1, "no_two_sided_or_trade_close": 1})

    def test_archive_uses_exact_ticker_and_discards_conflicting_duplicate_prices(self):
        query = history.Window("kalshi-archive", KALSHI, START, END)
        def read(url, data):
            self.assertTrue(url.endswith(f"/historical/markets/{KALSHI.key}/candlesticks"))
            self.assertEqual(data["period_interval"], 1)
            return {"ticker": KALSHI.key, "candlesticks": [candle(START + 60), candle(START + 60, ".13", ".19"), candle(END)]}
        raw, _, _ = history._kalshi_rows(read, query)
        points, rejected = history._observations(query, raw)
        self.assertEqual([point.stamp for point in points], [END])
        self.assertEqual(rejected, {"ambiguous_timestamp": 1})

    def test_archive_catalog_samples_the_highest_volume_contract_in_each_scope(self):
        def read(url, data):
            self.assertTrue(url.endswith("/historical/markets"))
            series = data["series_ticker"]
            return {"markets": [
                {"ticker": f"{series}-LOW", "title": "Low volume", "event_ticker": f"{series}-EVENT",
                 "open_time": history._iso(START), "close_time": history._iso(END),
                 "settlement_ts": history._iso(END + 60), "volume_fp": "50"},
                {"ticker": f"{series}-HIGH", "title": "High volume", "event_ticker": f"{series}-EVENT",
                 "open_time": history._iso(START), "close_time": history._iso(END),
                 "settlement_ts": history._iso(END + 60), "volume_fp": "1000"},
            ]}
        markets = history._kalshi_markets(read, 3, archive=True)
        self.assertEqual([(row.key, row.category) for row in markets], [
            ("KXGOVTSHUTDOWN-HIGH", "politics"), ("KXCPI-HIGH", "macroeconomics"), ("KXINX-HIGH", "stocks_trade"),
        ])

    def test_blocked_upstream_is_not_retried_and_successful_lane_writes_gzip(self):
        dashboard = {"prediction": {"markets": [
            {"key": market.key, "source": market.venue, "category": market.category, "url": market.url,
             "title": market.title, "outcome": "Yes", "asset_id": market.token, "quote_status": "current"}
            for market in (POLY, history.Market("polymarket", "48", "Second contract?", "politics", "", "888"), KALSHI)
        ]}}
        calls = []
        def read(url, data=None):
            calls.append(url)
            if url == history.SNAPSHOT:
                return dashboard
            if url == history.POLY_DATA:
                raise history.PublicReadError(403, "upstream_http")
            return {"markets": [{"market_ticker": KALSHI.key, "candlesticks": [candle(END - 60), candle(END)]}]}
        rows, summary = history.collect_minutes(providers=("polymarket-data", "kalshi-current"), markets_per_provider=2,
                                                window_minutes=10, limit=20, now=END + 60, reader=read)
        self.assertEqual(calls.count(history.POLY_DATA), 1)
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["quote_rows"], 2)
        self.assertEqual([failure["http_status"] for failure in summary["unavailable"]], [403, None])
        self.assertEqual(summary["unavailable"][1]["status"], "skipped_after_upstream_block")
        source, records = next(iter(rows.items()))
        with TemporaryDirectory() as folder:
            result = history._write_archive(Path(folder), source, records, END + 60)
            with gzip.open(result["file"], "rt", encoding="utf-8") as file:
                found = [json.loads(line) for line in file]
        self.assertEqual({row["domain"] for row in found}, {"prediction"})
        self.assertEqual({row["source"] for row in found}, {"kalshi-minute-current"})
        self.assertEqual([row["kind"] for row in found], ["odds", "odds", "history_coverage"])
