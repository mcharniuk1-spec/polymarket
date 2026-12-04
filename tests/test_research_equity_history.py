import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from sports_edge import research_equity_history as history
from sports_edge import research_sources as sources


FIELDS = ['Date', 'Trade Volume', 'Trade Value', 'Opening Price', 'Highest Price', 'Lowest Price',
          'Closing Price', 'Change', 'Transaction', 'Mark']


def report(*data):
    return {'stat': 'OK', 'title': '2026/12 2330 TSMC Daily Trading', 'fields': FIELDS, 'data': list(data),
            'total': len(data)}


def sample(day, change='+5.0', mark=''):
    return [day, '25,137,280', '58,085,426,165', '2,300.00', '2,330.00', '2,280.00', '2,315.00', change, '62,542', mark]


class EquityHistoryTests(unittest.TestCase):
    @patch.object(sources, '_json')
    def test_selects_venue_session_dates_and_preserves_unadjusted_prices(self, fetch):
        fetch.return_value = report(sample('2026/12/02'), sample('2026/12/03', 'X0.00', '**'), sample('2026/12/04'))
        [row] = history._report_rows('2330', date(2026, 12, 3), date(2026, 12, 3))
        fetch.assert_called_once_with(history.REPORT, {'date': '20261201', 'stockNo': '2330', 'response': 'json'})
        self.assertEqual(row['key'], 'XTAI:2330')
        self.assertEqual(row['observed_at'], '2026-12-03')
        self.assertEqual((row['data']['open'], row['data']['high'], row['data']['low'], row['data']['close']),
                         (2300.0, 2330.0, 2280.0, 2315.0))
        self.assertEqual(row['data']['volume'], 25137280)
        self.assertEqual(row['data']['currency'], 'TWD')
        self.assertEqual(row['data']['sector'], 'Semiconductors')
        self.assertEqual(row['data']['price_basis'], 'raw_unadjusted')
        self.assertEqual(row['data']['corporate_action_marker'], '**')
        self.assertFalse(row['data']['previous_price_comparable'])
        self.assertNotIn('available_at', row['data'])

    @patch.object(sources, '_json')
    def test_rejects_mislabeled_report_and_duplicate_session(self, fetch):
        fetch.return_value = {**report(sample('2026/12/03')), 'title': '2026/12 2454 wrong company'}
        with self.assertRaisesRegex(sources.SourceError, 'invalid monthly report'):
            list(history._report_rows('2330', date(2026, 12, 1), date(2026, 12, 4)))
        fetch.return_value = report(sample('2026/12/03'), sample('2026/12/03'))
        with self.assertRaisesRegex(sources.SourceError, 'duplicate trading date'):
            list(history._report_rows('2330', date(2026, 12, 1), date(2026, 12, 4)))

    @patch.dict('os.environ', {'RESEARCH_TWSE_HISTORY_SYMBOLS': '2330', 'RESEARCH_TWSE_HISTORY_MONTH': '2026-12'})
    @patch.object(sources, '_json')
    @patch.object(sources, '_now')
    def test_current_date_is_taiwan_local_and_limit_still_applies(self, clock, fetch):
        clock.return_value = datetime(2026, 12, 3, 18, tzinfo=timezone.utc)
        fetch.return_value = report(sample('2026/12/04'), sample('2026/12/05'))
        [row] = history.collect_equity_history(limit=1, lookback_days=1)
        self.assertEqual(row['observed_at'], '2026-12-04')
        self.assertEqual(row['data']['venue_timezone'], 'Asia/Taipei')
        fetch.assert_called_once()

    def test_month_windows_cross_year_without_fetching_future_dates(self):
        self.assertEqual(list(history._month_windows(date(2026, 1, 3), 5)), [
            (date(2026, 1, 1), date(2026, 1, 3)), (date(2025, 12, 30), date(2025, 12, 31)),
        ])
