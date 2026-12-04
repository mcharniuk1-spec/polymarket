import io
import unittest
import zipfile
from datetime import datetime, timezone
from unittest.mock import patch
from xml.sax.saxutils import escape

from sports_edge import research_commodity_history as history
from sports_edge import research_sources as sources


BASE = 'https://thedocs.worldbank.org/en/doc/official-provider-id/related'
MONTHLY = f'{BASE}/CMO-Historical-Data-Monthly.xlsx'
ANNUAL = f'{BASE}/CMO-Historical-Data-Annual.xlsx'
INDEX = f'<a href="{MONTHLY}">Monthly</a><a href="{ANNUAL}">Annual</a>'.encode()


def worksheet(rows):
    body = []
    for number, columns in sorted(rows.items()):
        cells = []
        for column, value in columns.items():
            tag = f'<v>{value}</v>' if isinstance(value, (int, float)) else f'<is><t>{escape(value)}</t></is>'
            data_type = 'n' if isinstance(value, (int, float)) else 'inlineStr'
            cells.append(f'<c r="{column}{number}" t="{data_type}">{tag}</c>')
        body.append(f'<row r="{number}">{"".join(cells)}</row>')
    return f'<worksheet><sheetData>{"".join(body)}</sheetData></worksheet>'


def workbook(tabs):
    content = io.BytesIO()
    workbook_entries = []
    relationships = []
    with zipfile.ZipFile(content, 'w') as archive:
        for index, (name, state, rows) in enumerate(tabs, start=1):
            path = f'worksheets/sheet{index}.xml'
            workbook_entries.append(f'<sheet name="{name}" state="{state}" r:id="rId{index}"/>')
            relationships.append(f'<Relationship Id="rId{index}" Target="{path}"/>')
            archive.writestr(f'xl/{path}', worksheet(rows))
        archive.writestr('xl/workbook.xml', '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                         f'<sheets>{"".join(workbook_entries)}</sheets></workbook>')
        archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships>{"".join(relationships)}</Relationships>')
    return content.getvalue()


def price_sheet(frequency, revision, observations):
    units_row = 6 if frequency == 'monthly' else 8
    return {4: {'A': revision}, units_row - 1: {'B': 'Crude oil, Brent', 'C': 'Coal **'},
            units_row: {'B': '($/bbl)', 'C': '($/mt)'}, **observations}


def index_sheet(revision, period, deflator=False):
    definition = {'B': 'World Bank Commodity Price Index', 'C': 'Energy', 'Q': 'Precious Metals'}
    values = {'A': period, 'B': 130.4, 'C': 105.3, 'Q': 105.1}
    if deflator:
        definition['R'] = 'Deflator MUV Index'
        values['R'] = 116.1
    return {4: {'A': revision}, 6: definition, 10: values}


class CommodityHistoryTests(unittest.TestCase):
    def test_selects_unique_official_workbooks(self):
        unrelated = b'<a href="https://third-party.example/CMO-Historical-Data-Annual.xlsx">External archive</a>'
        self.assertEqual(history._release_urls(INDEX + unrelated + INDEX), {'Monthly': MONTHLY, 'Annual': ANNUAL})
        with self.assertRaisesRegex(sources.SourceError, 'ambiguous or missing'):
            history._release_urls(INDEX + INDEX.replace(b'official-provider-id', b'another-provider-id'))

    @patch.object(sources, '_get')
    @patch.object(sources, '_now', return_value=datetime(2026, 12, 4, tzinfo=timezone.utc))
    def test_preserves_tabs_and_periods_and_omits_missing(self, clock, fetch):
        monthly_date = 'Updated on December 02, 2026'
        annual_date = 'Updated on September 02, 2026'
        monthly = workbook([
            ('Mismatch Details', 'hidden', {1: {'A': 'Spoof observation'}}),
            ('Monthly Prices', 'visible', price_sheet('monthly', monthly_date, {
                7: {'A': '2026M10', 'B': 125}, 8: {'A': '2026M11', 'B': 95.3, 'C': '…'},
                9: {'A': '2026M12', 'B': 999, 'C': 999},
            })),
            ('Monthly Indices', 'visible', index_sheet(monthly_date, '2026M11')),
        ])
        annual = workbook([
            ('Annual Prices (Nominal)', 'visible', price_sheet('annual', annual_date, {9: {'A': '2025', 'B': 69}})),
            ('Annual Indices (Nominal)', 'visible', index_sheet(annual_date, '2025')),
            ('Annual Prices (Real)', 'visible', price_sheet('annual', annual_date, {9: {'A': '2025', 'B': 59.5, 'C': 93.4}})),
            ('Annual Indices (Real)', 'visible', index_sheet(annual_date, '2025', deflator=True)),
        ])
        payloads = {history.PUBLICATION: INDEX, MONTHLY: monthly, ANNUAL: annual}
        fetch.side_effect = payloads.__getitem__
        rows = list(history.collect_commodity_history(limit=100, lookback_days=400))
        by_key = {(row['key'], row['observed_at']): row['data'] for row in rows}
        self.assertEqual(len(by_key), len(rows))
        brent = by_key['WB-PINK:monthly:nominal:price:crude-oil-brent', '2026-11-30']
        self.assertEqual((brent['unit'], brent['value'], brent['url']), ('USD/bbl', 95.3, MONTHLY))
        self.assertEqual(brent['publisher_revision_date'], '2026-12-02')
        self.assertNotIn('available_at', brent)
        self.assertEqual(len(brent['workbook_sha256']), 64)
        real_coal = by_key['WB-PINK:annual:real_2010:price:coal', '2025-12-31']
        self.assertEqual(real_coal['provider_unit'], '$/mt')
        self.assertEqual(real_coal['unit'], '2010 USD/mt')
        self.assertTrue(real_coal['methodology_break_marked'])
        self.assertEqual(real_coal['publisher_revision_date'], '2026-09-02')
        self.assertIn(('WB-PINK:annual:real_2010:deflator:deflator-muv-index', '2025-12-31'), by_key)
        self.assertFalse(any(row['observed_at'] == '2026-12-31' or row['data']['value'] == 999 for row in rows))
        self.assertNotIn(('WB-PINK:monthly:nominal:price:coal', '2026-11-30'), by_key)
        self.assertEqual({row['data']['frequency'] for row in history.collect_commodity_history(limit=2, lookback_days=400)},
                         {'annual', 'monthly'})
        self.assertTrue(all(row['data']['period'] == '2026-11' for row in
                            history.collect_commodity_history(limit=100, lookback_days=7)))

    def test_rejects_missing_or_hidden_published_tabs(self):
        for tabs, error in (([], 'Missing published'),
                            ([('Monthly Prices', 'hidden', {})], 'hidden or duplicated')):
            with self.subTest(tabs=tabs), self.assertRaisesRegex(sources.SourceError, error):
                history._load_tabs(workbook(tabs), 'Monthly')

    def test_rejects_future_revision_and_duplicate_period(self):
        future = price_sheet('monthly', 'Updated on December 05, 2026', {})
        today = datetime(2026, 12, 4).date()
        with self.assertRaisesRegex(sources.SourceError, 'in the future'):
            list(history._tab_records(future, 'Monthly Prices', ('monthly', 'nominal', 6), MONTHLY, 'hash', today, today))
        duplicate = price_sheet('monthly', 'Updated on December 02, 2026', {
            7: {'A': '2026M11', 'B': 95.3}, 8: {'A': '2026M11', 'B': 95.3},
        })
        with self.assertRaisesRegex(sources.SourceError, 'Duplicate Pink Sheet period'):
            list(history._tab_records(duplicate, 'Monthly Prices', ('monthly', 'nominal', 6), MONTHLY, 'hash', today, today))

    def test_deflator_duplicate_is_checked_against_index_worksheet(self):
        annual_date = 'Updated on September 02, 2026'
        prices = price_sheet('annual', annual_date, {9: {'A': '2025', 'B': 59.5, 'D': '116.1'}})
        prices[7]['D'] = 'MUV Index'
        prices[8]['D'] = '(2010=100)'
        indices = index_sheet(annual_date, '2025', deflator=True)
        indices[10]['R'] = '116.1'
        sheets = {'Annual Prices (Real)': prices, 'Annual Indices (Real)': indices}
        history._cross_check_deflator(sheets)
        prices[9]['D'] = '117.0'
        with self.assertRaisesRegex(sources.SourceError, 'deflator differs'):
            history._cross_check_deflator(sheets)
