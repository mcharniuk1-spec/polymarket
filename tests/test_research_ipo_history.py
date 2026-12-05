import json
import unittest
from datetime import date, datetime, timezone
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from sports_edge import research_ipo_history as history
from sports_edge import research_sources as sources


TAIWAN = next(ipo for ipo in history.COHORT if ipo.symbol == '7786')
CVC = next(ipo for ipo in history.COHORT if ipo.symbol == 'CVC')
FIELDS = ['Date', 'Trade Volume', 'Trade Value', 'Opening Price', 'Highest Price', 'Lowest Price',
          'Closing Price', 'Change', 'Transaction', 'Mark']


def bar(day, close='180.00'):
    return [day, '20,000', '344,000', '165.00', '190.00', '157.50', close, '+3.00', '12', '']


def report(*bars):
    return {'stat': 'OK', 'title': '2025/11 7786 Daily Trading', 'fields': FIELDS, 'data': list(bars), 'total': len(bars)}


def roster(price=168):
    return {'stat': 'OK', 'fields': ['Code', 'Listing Date', 'Underwriting price'],
            'data': [['7786', '2025/11/18', price]]}


class IPOHistoryTests(unittest.TestCase):
    def test_listing_and_open_have_separate_evidence_kinds_and_same_security(self):
        listing = history._listing(CVC)
        [opening] = history._documentary_prices(CVC)
        self.assertEqual(opening['key'], 'XAMS:CVC')
        self.assertEqual(opening['key'], listing['key'])
        self.assertEqual(listing['kind'], 'listing_event')
        self.assertEqual(listing['data']['offering_price'], 14)
        self.assertEqual(listing['data']['isin'], 'JE00BRX98089')
        self.assertEqual(listing['data']['debut_session_basis'], 'when_issued')
        self.assertEqual(opening['kind'], 'ipo_trade_open')
        self.assertEqual(opening['data']['value'], 17.34)
        self.assertNotIn('available_at', opening['data'])

    @patch.object(sources, '_json')
    def test_live_roster_must_match_reviewed_listing_and_underwriting_price(self, fetch):
        fetch.return_value = roster()
        history._validate_tw_roster([TAIWAN])
        fetch.assert_called_once_with(history.TW_ROSTER, {'response': 'json'})
        fetch.return_value = roster(169)
        with self.assertRaisesRegex(sources.SourceError, 'conflicts'):
            history._validate_tw_roster([TAIWAN])

    @patch.object(sources, '_json')
    def test_bar_window_uses_listing_day_and_reports_official_range(self, fetch):
        fetch.return_value = report(bar('2025/11/17'), bar('2025/11/18', '192.00'), bar('2025/11/20'))
        [row] = history._tw_bars(TAIWAN, date(2025, 11, 1), date(2025, 11, 19))
        self.assertEqual(row['observed_at'], '2025-11-18')
        self.assertEqual(row['key'], 'XTAI:7786')
        self.assertTrue(row['data']['official_close_outside_trade_range'])
        self.assertEqual((row['data']['volume'], row['data']['currency'], row['data']['price_basis']), (20_000, 'TWD', 'raw_unadjusted'))
        self.assertNotIn('offering_price', row['data'])
        fetch.return_value = report(bar('2025/11/18'), bar('2025/11/18'))
        with self.assertRaisesRegex(sources.SourceError, 'Duplicate'):
            list(history._tw_bars(TAIWAN, date(2025, 11, 1), date(2025, 11, 30)))

    @patch.object(sources, '_now', return_value=datetime(2025, 11, 19, 4, tzinfo=timezone.utc))
    @patch.object(sources, '_json')
    def test_collection_clamps_to_completed_venue_days(self, fetch, now):
        fetch.side_effect = [roster(), report(bar('2025/11/18'), bar('2025/11/19'))]
        listing, observation = history.collect_ipo_history(limit=10, lookback_days=2)
        self.assertEqual(listing['data']['offering_basis'], 'exchange_reported_underwriting_price')
        self.assertEqual(observation['observed_at'], '2025-11-18')

    @patch.object(sources, '_json')
    def test_summary_has_coverage_without_redistributing_trading_prices(self, fetch):
        fetch.return_value = report(bar('2025/11/18'))
        [daily] = history._tw_bars(TAIWAN, date(2025, 11, 1), date(2025, 11, 30))
        result = history.ipo_summary([history._listing(TAIWAN), history._listing(CVC), daily, *history._documentary_prices(CVC)])
        self.assertEqual(result['totals']['issuers_with_bars'], 1)
        asia, europe = result['rows']
        self.assertEqual((asia['bar_count'], asia['first_bar'], asia['last_bar']), (1, '2025-11-18', '2025-11-18'))
        self.assertEqual(europe['coverage'], 'debut_document_only')
        self.assertIn('systematic retrieval', europe['gap'])
        self.assertEqual(set(europe['debut_evidence'][0]), {'kind', 'url', 'publisher'})
        self.assertNotIn('open', asia)
        self.assertNotIn('close', asia)
        self.assertNotIn('volume', asia)

    def test_preview_catalog_requires_exact_security_and_consolidated_debut(self):
        ipo = next(ipo for ipo in history.US_PREVIEW_COHORT if ipo.symbol == 'FIG')
        catalog = {'ticker': ipo.symbol, 'dataset': 'stocks/us', 'currency': 'USD',
                   'reference': {'listing': {'mic': 'XNYS'}, 'identifiers': {'isin': ipo.isin}},
                   'bars': {'timeframes': [{'feed': 'iex', 'first': '2017-05-15T13:36:32Z'},
                                            {'feed': 'consolidated', 'first': '2025-07-31T17:58:00Z'}]}}
        history._validate_us_catalog(ipo, catalog)
        catalog['reference']['identifiers']['isin'] = 'US0000000000'
        with self.assertRaisesRegex(sources.SourceError, 'identity differs'):
            history._validate_us_catalog(ipo, catalog)

    def test_preview_uses_venue_midnight_separately_from_observation_day(self):
        ipo = next(ipo for ipo in history.US_PREVIEW_COHORT if ipo.symbol == 'CRCL')
        source = {'symbol': ipo.symbol, 'symbol_id': 3, 'timestamp': '2025-06-05T04:00:00Z', 'is_gap': False,
                  'open': 69.0, 'high': 103.75, 'low': 64, 'close': 83.22, 'volume': 46109325.0}
        payload = json.dumps(source).encode()
        [row] = history._us_bars(ipo, payload)
        self.assertEqual((row['observed_at'], row['source'], row['data']['distribution']),
                         ('2025-06-05', history.US_PREVIEW_SOURCE, 'internal_use_only'))
        self.assertNotIn('available_at', row['data'])
        with self.assertRaisesRegex(sources.SourceError, 'repeated venue session'):
            list(history._us_bars(ipo, payload + b'\n' + payload))
        source['timestamp'] = '2025-06-04T04:00:00Z'
        with self.assertRaisesRegex(sources.SourceError, 'invalid or repeated venue session'):
            list(history._us_bars(ipo, json.dumps(source).encode()))

    @patch.object(history, 'urlopen')
    def test_preview_rejects_other_feed_and_never_retries_rate_limit(self, open_url):
        response = BytesIO(b'{}')
        response.headers = {'X-Feed': 'iex'}
        open_url.return_value = response
        with self.assertRaisesRegex(sources.SourceError, 'did not confirm'):
            history._get_us_preview(history.US_PREVIEW_API, {})
        open_url.reset_mock()
        open_url.side_effect = HTTPError(history.US_PREVIEW_API, 429, 'rate limited', {'Retry-After': '31'}, None)
        with self.assertRaisesRegex(sources.SourceError, '429'):
            history._get_us_preview(history.US_PREVIEW_API, {})
        self.assertEqual(open_url.call_count, 1)

    def test_extended_window_keeps_first_14_days_as_a_distinct_count(self):
        def observation(day):
            return {'source': history.SOURCE, 'kind': 'bar', 'key': TAIWAN.key, 'observed_at': day,
                    'data': {'session_date': day, 'url': 'https://example.test/taiwan-prices',
                             'publisher': 'TWSE', 'provider_terms_reference': history.TW_TERMS}}

        rows = [history._listing(TAIWAN), observation('2025-11-18'), observation('2025-12-02')]
        [record] = history.ipo_summary(rows, taiwan_requested_through=date(2025, 12, 3))['rows']
        self.assertEqual((record['bar_count'], record['early_bar_count']), (2, 1))
        self.assertEqual(record['requested_window_end'], '2025-12-03')
