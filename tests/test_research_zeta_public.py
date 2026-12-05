import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from sports_edge import research_zeta_public as public
from sports_edge import research_sources as sources


NOW = datetime(2026, 12, 5, 17, tzinfo=timezone.utc)
SYNTHETIC_ADDRESS = '0x' + 'a' * 40


class ZetaPublicCoverageTests(unittest.TestCase):
    @patch.object(public, '_poly')
    def test_only_named_leaderboard_rows_and_public_projections_are_returned(self, poly):
        def response(endpoint, query):
            if endpoint == 'leaderboard':
                return {'data': [{'rank': 1, 'user_name': 'SampleHandle', 'user_id': SYNTHETIC_ADDRESS, 'pnl': 5,
                                  'volume': 10, 'verified': True, 'image': f'https://somewhere.test/{SYNTHETIC_ADDRESS}'},
                                 {'rank': 2, 'user_name': SYNTHETIC_ADDRESS, 'user_id': SYNTHETIC_ADDRESS}],
                        'pagination': {'next_cursor': None}}
            if endpoint == 'value':
                return {'data': {'proxy_wallet': SYNTHETIC_ADDRESS, 'value': '19.50', 'cash': '500.00'}}
            return {'data': [{'type': 'TRADE', 'timestamp': int(NOW.timestamp()) - 120, 'title': 'A public market',
                              'side': 'BUY', 'outcome': 'Yes', 'event_slug': 'a-public-market',
                              'proxy_wallet': SYNTHETIC_ADDRESS, 'transaction_hash': SYNTHETIC_ADDRESS}]}
        poly.side_effect = response
        coverage = public._traders(NOW)
        [trader] = coverage['rows']
        self.assertEqual((coverage['count'], coverage['activity_count'], coverage['position_value_count']), (1, 1, 1))
        self.assertEqual(trader['handle'], 'SampleHandle')
        self.assertEqual((trader['public_position_value'], trader['position_value_unit']), (19.5, 'USDC'))
        self.assertNotIn('cash', trader)
        self.assertNotIn(SYNTHETIC_ADDRESS, json.dumps(coverage))

    @patch.object(sources, '_house')
    def test_filers_dedupe_and_label_the_original_public_filing(self, filings):
        def entry(day, name):
            return {'data': {'person': name, 'district': 'NY07', 'published_at': day,
                             'url': 'https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/2026/123.pdf'}}
        filings.return_value = [entry('2026-12-03', 'Test Name'), entry('2026-11-20', 'test name'), entry('2026-11-09', 'Other Name')]
        result = public._filers(NOW)
        self.assertEqual((result['count'], result['inspected_filing_index_entries']), (2, 3))
        self.assertEqual(result['rows'][0]['filed_at'], '2026-12-03')
        self.assertEqual(result['rows'][0]['coverage_basis'], 'official_filing_index')

    @patch.object(public, '_get', return_value=b'data')
    @patch.object(public.gdelt, '_articles')
    def test_headlines_preserve_capture_clock_and_safe_citations(self, archive, fetch):
        first = {'data': {'title': 'Policy and rates', 'url': 'https://economy.test/today', 'publisher': 'economy.test',
                          'category': 'Macroeconomics'}, 'observed_at': '2026-12-05T16:00:00+00:00'}
        archive.return_value = [first, first, {**first, 'data': {**first['data'], 'url': f'https://economy.test/{SYNTHETIC_ADDRESS}'}}]
        [headline] = public._fresh_headlines(NOW)['rows']
        self.assertEqual(headline['seen_at'], first['observed_at'])
        self.assertNotIn('published_at', headline)
        self.assertIn('20261205160000.gkg.csv.zip', headline['source_url'])

    @patch.object(public, '_get', side_effect=public.PublicCoverageError('connection_unavailable'))
    def test_unavailable_leaderboard_preserves_its_status_and_provenance(self, fetch):
        result = public._traders(NOW)
        self.assertEqual((result['status'], result['count'], result['error']), ('unavailable', 0, 'connection_unavailable'))
        self.assertEqual(result['source_url'], public.POLY_BOARD)
        fetch.assert_called_once()
