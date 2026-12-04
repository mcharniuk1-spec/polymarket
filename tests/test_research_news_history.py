import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from sports_edge import research_news_history as history
from sports_edge import research_sources as sources


def archive_day(month, day, entries):
    return f'''<div class="current-events-main vevent" id="2026_{month}_{day}">
      <div class="current-events-content description">{entries}</div></div>'''


def article(title, url, publisher="Publisher"):
    return f'<li>{title} <a class="external text" href="{url}">({publisher})</a></li>'


class NewsHistoryTests(unittest.TestCase):
    def test_curated_rows_preserve_day_publisher_provenance_and_exclude_future(self):
        page = '<script>{"wgRevisionId":123}</script>'
        page += archive_day("December", 4, '''<p><b>Business and economy</b></p><ul><li>Rates
            <ul>''' + article('A <a href="/wiki/Company">company</a> announces revenue',
                              'https://news.example/2026/12/4/results?utm_source=archive&amp;edition=us#table')
            + article('Repeat', 'https://news.example/2026/12/4/results?edition=us')
            + article('Later source', 'https://news.example/story-2026-12-05/')
            + '''</ul></li></ul><p><b>Sports</b></p><ul>'''
            + article('Sports result', 'https://news.example/sports') + '</ul>')
        page += archive_day("December", 5, '<p>Politics and elections</p><ul>'
                            + article('Future archive day', 'https://news.example/tomorrow') + '</ul>')
        rows = list(history._month_rows(page, 2026, 12, date(2026, 12, 1), date(2026, 12, 4),
                                        'https://en.wikipedia.org/wiki/Test'))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row['domain'], row['source'], row['kind']), ('news', history.SOURCE, 'article'))
        self.assertEqual(row['observed_at'], '2026-12-04')
        self.assertEqual(row['data']['publisher'], 'Publisher')
        self.assertEqual(row['data']['title'], 'A company announces revenue')
        self.assertEqual(row['data']['url'], 'https://news.example/2026/12/4/results?edition=us')
        self.assertEqual(row['data']['archive_revision_url'], 'https://en.wikipedia.org/w/index.php?oldid=123')
        self.assertEqual(row['data']['archive_license'], 'CC BY-SA 4.0')
        self.assertEqual(row['data']['time_precision'], 'day')
        self.assertIsNone(row['data']['published_at'])
        self.assertNotIn('available_at', row['data'])

    @patch.object(sources, '_get')
    def test_replay_deduplicates_between_months_and_obeys_lookback(self, fetch):
        entries = '<p>Politics and elections</p><ul>' + article('A result', 'https://example.test/results') + '</ul>'
        current = archive_day('December', 1, entries)
        previous = archive_day('November', 30, entries)
        fetch.side_effect = [current.encode(), previous.encode()]
        clock = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        rows = list(history.collect_history(history.SOURCE, 20, 3, clock))
        self.assertEqual([row['observed_at'] for row in rows], ['2026-12-01'])
        self.assertEqual(fetch.call_count, 2)

    @patch.object(sources, '_get')
    def test_registry_routes_archive_and_date_boundary_uses_sofia(self, fetch):
        entries = '<p>Politics and elections</p><ul>' + article('A result', 'https://example.test/results') + '</ul>'
        fetch.return_value = (archive_day('December', 3, entries) + archive_day('December', 4, entries)).encode()
        clock = datetime(2026, 12, 3, 22, 30, tzinfo=timezone.utc)
        self.assertIn(history.SOURCE, sources.available_sources())
        self.assertEqual(sources.source_domain(history.SOURCE), 'news')
        with patch.object(sources, '_now', return_value=clock):
            rows = list(sources.collect(history.SOURCE, limit=1, lookback_days=1))
        self.assertEqual([row['observed_at'] for row in rows], ['2026-12-04'])
        fetch.assert_called_once()

    @patch.object(sources, '_get')
    def test_atom_update_does_not_invent_publication_time(self, fetch):
        fetch.return_value = b'''<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>Press release correction</title><link href="https://example.test/story"/>
          <updated>2026-12-03T11:00:00Z</updated></entry>
        </feed>'''
        clock = datetime(2026, 12, 4, tzinfo=timezone.utc)
        with patch.object(sources, '_now', return_value=clock):
            [row] = sources.collect('news-bbc', limit=1, lookback_days=2)
        self.assertEqual(row['observed_at'], '2026-12-03T11:00:00+00:00')
        self.assertEqual(row['data']['time_basis'], 'feed_update')
        self.assertIsNone(row['data']['published_at'])

    @patch.dict('os.environ', {'RESEARCH_NEWS_HISTORY_MONTH': '2026-01'})
    @patch.object(sources, '_get')
    def test_one_month_replay_has_same_source_identity(self, fetch):
        entries = '<p>Politics and elections</p><ul>' + article('A result', 'https://example.test/results') + '</ul>'
        fetch.return_value = archive_day('January', 1, entries).encode()
        clock = datetime(2026, 12, 4, tzinfo=timezone.utc)
        [row] = history.collect_history(history.SOURCE, 20, 365, clock)
        self.assertEqual(row['source'], history.SOURCE)
        self.assertEqual(row['observed_at'], '2026-01-01')
        fetch.assert_called_once_with(history.ARCHIVE_ROOT + '/January_2026')
