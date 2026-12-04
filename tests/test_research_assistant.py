import unittest
from datetime import datetime, timedelta, timezone

from sports_edge.research_assistant import accepted_reviews, evidence
from sports_edge.research_training_history import example


class ResearchAssistantTests(unittest.TestCase):
    def test_require_two_distinct_verified_headlines_and_bound_proposal(self):
        card = {'ref': 'M1', 'venue_probability': 0.4, 'evidence_refs': ['N1', 'N2']}
        packet = {'markets': [card], 'articles': {'N1': {'title': 'First'}, 'N2': {'title': 'Second'}}}
        response = {'reviews': [{'market_ref': 'M1', 'direction': 'supports', 'conclusion': 'Evidence',
                                 'proposed_probability': 0.8, 'evidence_refs': ['N1', 'N1', 'N2', 'invented']}]}
        item, = accepted_reviews(response, packet)
        self.assertIsNone(item['proposed_probability'])
        self.assertEqual(len(item['articles']), 2)
        response['reviews'][0]['evidence_refs'] = ['N1', 'N1', 'invented']
        self.assertEqual(accepted_reviews(response, packet), [])

    def test_automated_evidence_rejects_newer_headline_and_non_https_link(self):
        news = [{'title': 'Earlier', 'url': 'https://example.net/one', 'published_at': '2026-12-01T10:00:00Z'},
                {'title': 'Later', 'url': 'https://example.net/two', 'published_at': '2026-12-03T10:00:00Z'},
                {'title': 'Insecure', 'url': 'http://example.net/three', 'published_at': '2026-12-01T10:00:00Z'}]
        state = {'generated_at': '2026-12-02T00:00:00Z', 'prediction': {'markets': [
            {'key': 'K', 'source': 'kalshi', 'title': 'Fed interest policy', 'url': 'https://example.net/market',
             'quote_status': 'current', 'news': news}]}}
        self.assertEqual(evidence(state, automated=True)['markets'], [])
        self.assertEqual(len(evidence(state)['markets'][0]['evidence_refs']), 1)

    def test_automated_review_requires_recent_available_headlines(self):
        news = [
            {'title': 'Fed interest policy committee archive', 'url': 'https://example.net/day', 'published_at': '2026-12-01T00:00:00Z',
             'time_precision': 'day', 'time_basis': 'archive_event_date'},
            {'title': 'Fed interest policy latest announcement', 'url': 'https://example.net/old', 'published_at': '2026-11-01T10:00:00Z'},
            {'title': 'Fed interest policy council meets', 'url': 'https://example.net/new', 'published_at': '2026-12-01T10:00:00Z'},
        ]
        snapshot = {'generated_at': '2026-12-04T00:00:00Z', 'prediction': {'markets': [
            {'key': 'K', 'source': 'kalshi', 'title': 'Fed interest policy', 'url': 'https://example.net/market',
             'quote_status': 'current', 'news': news}]}}
        self.assertEqual(evidence(snapshot, automated=True)['markets'], [])
        news.append({'title': 'Fed interest policy faces bank criticism', 'url': 'https://example.org/archive',
                     'published_at_verified': False, 'available_at': '2026-12-02T10:00:00Z',
                     'availability_basis': 'archived_snapshot'})
        self.assertEqual(len(evidence(snapshot, automated=True)['articles']), 2)

    def test_automated_review_rejects_generic_and_syndicated_matches(self):
        news = [
            {'title': 'Trump demands more money from Congress Nov 15', 'url': 'https://example.net/unrelated'},
            {'title': 'Suez Canal transit calls rise despite poor weather', 'url': 'https://example.net/suez'},
            {'title': 'Suez Canal transit calls rise despite poor weather', 'url': 'https://example.org/suez'},
        ]
        for article in news:
            article['published_at'] = '2026-11-15T10:00:00Z'
        snapshot = {'generated_at': '2026-11-16T00:00:00Z', 'prediction': {'markets': [
            {'key': 'K', 'source': 'kalshi', 'title': 'Will there be more than 260 transit calls through the Suez Canal from Nov 9 to Nov 15?',
             'url': 'https://example.net/market', 'quote_status': 'current', 'news': news}]}}
        self.assertEqual(evidence(snapshot, automated=True)['markets'], [])

    def test_pre_settlement_candle_ignores_later_and_exact_cutoff_bucket(self):
        resolved = datetime(2026, 12, 4, tzinfo=timezone.utc)
        cutoff = resolved - timedelta(days=1)
        def candle(ts, price):
            return {'end_period_ts': int(ts.timestamp()), 'price': {'close_dollars': str(price)}}
        row = example('K', {'event_ticker': 'EVENT', 'resolved_outcome': 'Yes'}, resolved, [
            candle(cutoff - timedelta(hours=2), 0.43), candle(cutoff, 0.8), candle(cutoff + timedelta(minutes=5), 1),
        ])
        self.assertEqual(row['data']['probability'], 0.43)
        self.assertLess(datetime.fromisoformat(row['data']['available_at']), cutoff)


if __name__ == '__main__':
    unittest.main()
