import csv
import io
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from sports_edge import research_listing_history as history
from sports_edge import research_sources as sources


SESSION = date(2026, 12, 4)


def taiwan_report(*data, session='20261204'):
    return {'stat': 'OK', 'date': session, 'tables': [{'fields': list(history.TWSE_COLUMNS), 'data': list(data)}]}


def taiwan_quote(symbol, name, volume='2,005', comparison='<span>X</span>'):
    return [symbol, name, volume, '16', '300,750', '150.00', '155.00', '145.00', '152.00', comparison]


def bse_quote(**overrides):
    row = dict.fromkeys(history.BSE_COLUMNS, '')
    row.update(TradDt='2026-12-04', BizDt='2026-12-04', Sgmt='CM', Src='BSE', FinInstrmTp='STK',
               FinInstrmId='500001', ISIN='INE000A01012', TckrSymb='SAMPLE', SctySrs='A', FinInstrmNm='Sample Company',
               OpnPric='150', HghPric='151', LwPric='149', ClsPric='153', LastPric='150', PrvsClsgPric='148',
               TtlTradgVol='2000', TtlTrfVal='300000', TtlNbOfTxsExctd='20', SsnId='F1')
    row.update(overrides)
    return row


def bse_report(*rows):
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output, fieldnames=history.BSE_COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode()


class ListingHistoryTests(unittest.TestCase):
    @patch.object(sources, '_json')
    def test_taiwan_retains_cash_company_and_session_provenance(self, fetch):
        fetch.return_value = taiwan_report(taiwan_quote('2330', '台積電'), taiwan_quote('0050', 'ETF'),
                                           taiwan_quote('9105', 'Depositary Receipt-DR'),
                                           taiwan_quote('2454', 'No trades', volume='0'))
        [row] = history._twse_day(SESSION, set())
        self.assertEqual(row['key'], 'XTAI:2330')
        self.assertEqual(row['observed_at'], '2026-12-04')
        data = row['data']
        self.assertEqual((data['currency'], data['open'], data['close'], data['volume']), ('TWD', 150, 152, 2005))
        self.assertEqual(data['name'], '台積電')
        self.assertFalse(data['previous_price_comparable'])
        self.assertEqual(data['price_basis'], 'raw_unadjusted')
        self.assertEqual(data['membership_basis'], 'observed_in_session_report')
        self.assertNotIn('available_at', data)
        self.assertIn('date=20261204', data['url'])
        fetch.assert_called_once_with(history.TWSE_REPORT, {'date': '20261204', 'type': 'ALLBUT0999', 'response': 'json'})

    @patch.object(sources, '_json')
    def test_taiwan_rejects_mismatched_date(self, fetch):
        fetch.return_value = taiwan_report(taiwan_quote('2330', 'Sample'), session='20261203')
        with self.assertRaisesRegex(sources.SourceError, 'did not identify requested session'):
            list(history._twse_day(SESSION, set()))
        fetch.return_value = {'stat': 'No data!'}
        self.assertEqual(list(history._twse_day(SESSION, set())), [])

    @patch.object(sources, '_get')
    def test_bse_retains_cash_stock_official_close_even_outside_trade_range(self, fetch):
        fetch.return_value = bse_report(bse_quote(), bse_quote(FinInstrmId='500002', SctySrs='E'),
                                        bse_quote(FinInstrmId='500003', TckrSymb='SAMPLE#'),
                                        bse_quote(FinInstrmId='500004', FinInstrmTp='BND'))
        [row] = history._bse_day(SESSION, set())
        self.assertEqual(row['key'], 'XBOM:500001')
        self.assertEqual(row['observed_at'], SESSION.isoformat())
        data = row['data']
        self.assertEqual((data['currency'], data['symbol'], data['close']), ('INR', 'SAMPLE', 153))
        self.assertEqual(data['isin'], 'INE000A01012')
        self.assertTrue(data['official_close_outside_trade_range'])
        self.assertNotIn('available_at', data)
        self.assertIn('20261204_F_0000.CSV', data['url'])
        self.assertEqual(list(history._bse_day(SESSION, {'500001'})), [row])
        self.assertEqual(list(history._bse_day(SESSION, {'500002'})), [])

    @patch.object(sources, '_get')
    def test_bse_rejects_other_dates_and_unidentified_html(self, fetch):
        fetch.return_value = bse_report(bse_quote(TradDt='2026-12-03'))
        with self.assertRaisesRegex(sources.SourceError, 'did not identify requested session'):
            list(history._bse_day(SESSION, set()))
        fetch.return_value = b'<!doctype html><html data-critters-container><title>LIVE Stock/Share Market</title></html>'
        self.assertEqual(list(history._bse_day(SESSION, set())), [])
        fetch.return_value = b'<!doctype html><html>Sign in</html>'
        with self.assertRaisesRegex(sources.SourceError, 'official UDiFF'):
            list(history._bse_day(SESSION, set()))

    def test_conflicting_duplicates_are_rejected(self):
        exact = {'key': 'XTAI:2330', 'data': {'trade_value': 100}}
        differing = {'key': 'XTAI:2330', 'data': {'trade_value': 101}}
        self.assertEqual(history._unique([exact, exact], SESSION), [exact])
        with self.assertRaisesRegex(sources.SourceError, 'conflicting row'):
            history._unique([exact, differing], SESSION)

    @patch.dict('os.environ', {'RESEARCH_LISTING_HISTORY_END': '2026-12-06', 'RESEARCH_LISTING_HISTORY_SYMBOLS': '2330'})
    @patch.object(sources, '_now', return_value=datetime(2026, 12, 6, 18, tzinfo=timezone.utc))
    @patch.object(history, '_twse_day')
    def test_venue_cutoff_weekends_and_row_limit(self, collect, clock):
        collect.return_value = [{'key': 'XTAI:2330', 'data': {'trade_value': 100}}]
        [row] = history.collect_listing_history(history.TWSE_SOURCE, limit=1, lookback_days=4)
        collect.assert_called_once_with(SESSION, {'2330'})
        self.assertEqual(row['key'], 'XTAI:2330')
        with patch.dict('os.environ', {'RESEARCH_LISTING_HISTORY_END': '2026-12-07'}):
            with self.assertRaisesRegex(ValueError, 'completed venue date'):
                list(history.collect_listing_history(history.TWSE_SOURCE, limit=1, lookback_days=4))
