import io
import json
import zipfile
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch

from sports_edge import research_sources as sources


NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


class ResearchSourceTests(TestCase):
    def setUp(self):
        self.clock = patch.object(sources, "_now", return_value=NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_registered_source_domains_are_complete(self):
        names = sources.available_sources()
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual({sources.source_domain(name) for name in names}, {"quantitative", "news", "prediction"})
        self.assertEqual({details[2] for details in sources._config()["feeds"].values()},
                         {"North America", "South America", "Europe", "Asia", "Africa", "Oceania", "Global"})

    @patch.object(sources, "_get")
    def test_rss_skips_invalid_url_missing_and_future_dates(self, get):
        get.return_value = b'''<rss><channel>
          <item><title>Quarterly rate &amp; outlook</title><link>https://example.test/a</link>
          <description>&lt;b&gt;Bank release&lt;/b&gt;</description><pubDate>Fri, 04 Dec 2026 10:00:00 GMT</pubDate></item>
          <item><title>No date</title><link>https://example.test/b</link></item>
          <item><title>Future</title><link>https://example.test/c</link><pubDate>Fri, 04 Dec 2026 20:00:00 GMT</pubDate></item>
          <item><title>Bad URL</title><link>javascript:void(0)</link><pubDate>Fri, 04 Dec 2026 11:00:00 GMT</pubDate></item>
        </channel></rss>'''
        rows = list(sources.collect("news-bbc", limit=10, lookback_days=1))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["data"]["title"], "Quarterly rate & outlook")
        self.assertEqual(rows[0]["data"]["summary"], "Bank release")
        self.assertEqual(rows[0]["observed_at"], "2026-12-04T10:00:00+00:00")

    @patch.object(sources, "_get")
    def test_publisher_index_fallback_keeps_source_identity_and_qualifies_time(self, get):
        get.side_effect = [sources.SourceError("Upstream HTTP 403"), b"""<rss><channel>
          <item><title>Bank release</title><link>https://news.google.com/rss/articles/one</link>
          <description>Unused excerpt</description><source url="https://www.cbc.ca">CBC</source>
          <pubDate>Fri, 04 Dec 2026 10:00:00 GMT</pubDate></item>
          <item><title>Wrong publisher</title><link>https://news.google.com/rss/articles/two</link>
          <source url="https://notcbc.ca">Different publisher</source>
          <pubDate>Fri, 04 Dec 2026 11:00:00 GMT</pubDate></item></channel></rss>"""]
        row, = sources.collect("news-cbc", limit=10, lookback_days=1)
        self.assertEqual(row["data"]["publisher"], "CBC")
        self.assertEqual(row["data"]["summary"], "")
        self.assertEqual(row["data"]["time_basis"], "secondary_index")
        self.assertIs(row["data"]["published_at_verified"], False)
        self.assertIn("site%3Acbc.ca", get.call_args.args[0])

    @patch.object(sources, "_json")
    def test_cursor_walk_uses_correct_query_and_detects_cycles(self, fetch):
        fetch.side_effect = [
            {"markets": [1], "next_cursor": "opaque"},
            {"markets": [2], "next_cursor": "opaque"},
        ]
        rows = sources._page_items("https://example.test", {}, "markets", "next_cursor", "after_cursor", 5)
        self.assertEqual(next(rows), 1)
        self.assertEqual(next(rows), 2)
        with self.assertRaisesRegex(sources.SourceError, "repeated"):
            next(rows)
        self.assertEqual(fetch.call_args.args[1]["after_cursor"], "opaque")

    @patch.object(sources, "_gamma_markets")
    def test_gamma_preserves_outcome_token_mapping_and_null_missing_prices(self, discover):
        discover.return_value = iter([
            ("macroeconomics", "71", {"id": "71", "question": "Rate decision?", "outcomes": '["No", "Yes"]',
             "outcomePrices": '["0.32", null]', "clobTokenIds": '["101", "102"]', "slug": "decision"})
        ])
        market, odds = list(sources.collect("polymarket", limit=40, lookback_days=1))
        self.assertIsNone(market["data"]["probability"])
        self.assertEqual(odds["data"]["outcome"], "No")
        self.assertEqual(odds["data"]["token_id"], "101")
        self.assertEqual(odds["data"]["probability"], 0.32)
        self.assertEqual(odds["data"]["market_key"], "71")

    @patch.object(sources, "_page_items")
    def test_gamma_uses_documented_keyset_filters(self, pages):
        pages.return_value = iter([{"id": 71, "question": "Rate decision?"}])
        with patch.object(sources, "_config", return_value={"gamma_tags": {"politics": ["politics"]}}):
            rows = list(sources._gamma_markets(1))
        self.assertEqual(len(rows), 1)
        self.assertEqual(pages.call_args.args[1], {"closed": "false", "limit": 50, "tag_id": 2})
        self.assertEqual(pages.call_args.args[4], "after_cursor")

    @patch.object(sources, "_page_items")
    def test_gamma_uses_event_keyset_after_validation_error_and_excludes_sports(self, pages):
        pages.side_effect = [sources.SourceError("Gamma: HTTP 422"), iter([
            {"slug": "election", "markets": [{"id": 71, "question": "Rate decision?"},
                                             {"id": 72, "question": "Match?", "gameStartTime": "2026-12-05"}]}
        ])]
        with patch.object(sources, "_config", return_value={"gamma_tags": {"politics": ["politics"]}}):
            rows = list(sources._gamma_markets(5))
        self.assertEqual([key for _, key, _ in rows], ["71"])
        self.assertEqual(rows[0][2]["events"], [{"slug": "election"}])

    @patch.object(sources, "_json")
    @patch.object(sources, "_gamma_markets")
    def test_polymarket_v2_history_does_not_count_settlement_payout_as_odds(self, discover, fetch):
        discover.return_value = iter([("politics", "71", {"question": "Rate decision?", "outcomes": ["Yes"],
                                                          "positionIds": ["102"]})])
        stamp = int(NOW.timestamp()) - 60
        fetch.return_value = {"data": [{"timestamp": stamp, "price": 0.51, "resolution_seconds": 10800},
                                       {"timestamp": stamp + 1, "price": 1, "resolution_seconds": 0}], "pagination": {}}
        row, = sources.collect("polymarket-history", limit=10, lookback_days=7)
        self.assertEqual(fetch.call_args.args[0], "https://data-api.polymarket.com/v2/prices-history")
        self.assertEqual(fetch.call_args.args[1]["token_id"], "102")
        self.assertEqual(row["data"]["probability"], 0.51)
        self.assertEqual(row["data"]["resolution_seconds"], 10800)

    @patch.object(sources, "_get")
    def test_fred_mixes_series_and_excludes_invalid_missing_observations(self, get):
        conf = {"fred": {"DGS10": ["Treasury", "North America", "Rates", "percent", "daily"],
                         "DCOILWTICO": ["Oil", "Global", "Energy", "USD/barrel", "daily"]}}
        get.return_value = b"observation_date,DGS10,DCOILWTICO\n2026-11-18,4,50\n2026-12-02,4,50\n2026-12-03,.,55\n2026-12-04,4.1,nan\n"
        with patch.object(sources, "_config", return_value=conf):
            rows = list(sources.collect("fred", limit=2, lookback_days=4))
        self.assertEqual([(row["key"], row["observed_at"], row["data"]["value"]) for row in rows], [
            ("DGS10", "2026-12-04", 4.1), ("DCOILWTICO", "2026-12-03", 55.0)])

    @patch.object(sources, "_json")
    def test_twse_daily_data_uses_gregorian_session_date(self, fetch):
        fetch.return_value = [{"Date": "1151203", "Code": "2330", "Name": "Issuer", "OpeningPrice": "1,400.0",
                              "HighestPrice": "1,410.0", "LowestPrice": "1,400.0", "ClosingPrice": "1,405.0", "TradeVolume": "22"}]
        [row] = sources.collect("twse-bars", limit=1, lookback_days=1)
        self.assertEqual(row["observed_at"], "2026-12-03")
        self.assertEqual(row["key"], "XTAI:2330")
        self.assertEqual(row["data"]["close"], 1405.0)
        self.assertEqual(row["data"]["currency"], "TWD")
        json.dumps(row, allow_nan=False)

    @patch.object(sources, "_json")
    def test_kalshi_settlement_is_not_an_odds_snapshot(self, fetch):
        def response(url, params):
            if url.endswith("/series"):
                return {"series": [{"ticker": "DEMO"}]}
            self.assertEqual(params["status"], "settled")
            self.assertIn("min_settled_ts", params)
            return {"markets": [{"ticker": "DEMO-1", "title": "Contract", "result": "no",
                                 "settlement_ts": "2026-12-03T11:00:00Z", "last_price_dollars": "0.01"}], "cursor": ""}
        fetch.side_effect = response
        [row] = sources.collect("kalshi-resolved", limit=1, lookback_days=7)
        self.assertEqual(row["kind"], "resolution")
        self.assertEqual(row["observed_at"], "2026-12-03T11:00:00+00:00")
        self.assertEqual(row["data"]["resolved_at"], row["observed_at"])
        self.assertEqual(row["data"]["resolved_outcome"], "No")
        self.assertEqual(row["data"]["market_source"], "kalshi")
        self.assertNotIn("probability", row["data"])

    def test_xlsx_preserves_leading_zero_in_inline_ticker_and_sparse_columns(self):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr("xl/worksheets/sheet1.xml", '''<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
                <sheetData><row><c r="A2" t="inlineStr"><is><t>00001</t></is></c><c r="Q2" t="s"><v>0</v></c></row></sheetData>
              </worksheet>''')
            archive.writestr("xl/sharedStrings.xml", '''<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
               <si><t>HKD</t></si></sst>''')
        self.assertEqual(list(sources._xlsx_first_sheet(content.getvalue())), [{"A": "00001", "Q": "HKD"}])
