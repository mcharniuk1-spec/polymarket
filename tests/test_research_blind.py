import json
import unittest
from datetime import datetime, timedelta, timezone

from sports_edge.research_blind import BASELINE, NEWS_MODEL, blind_forecasts


NOW = datetime(2026, 12, 6, 13, tzinfo=timezone.utc)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
TITLE = 'Will London parliament election certify?'


def training(index, cutoff, *, outcome=None, probability=.60, event=None, known=None):
    day = cutoff + DAY
    data = {'market_source': 'kalshi', 'market_key': f'contract-{index}', 'event_key': event or f'event-{index}',
            'category': 'politics', 'title': TITLE, 'cutoff_at': cutoff.isoformat(), 'cutoff_anchor': 'scheduled_close',
            'resolved_at': day.isoformat(), 'scheduled_close_at': day.isoformat(),
            'available_at': (cutoff - HOUR).isoformat(), 'provenance': 'venue history fixture',
            'probability': probability, 'resolved_yes': (index % 2 == 0) if outcome is None else outcome}
    if known is not None:
        data['label_available_at'] = known.isoformat()
    return {'domain': 'prediction', 'kind': 'training_example', 'source': 'kalshi-training', 'key': f'evidence-{index}',
            'observed_at': (cutoff - 2*HOUR).isoformat(), 'data': data}


def live(key='open', **updates):
    return {'source': 'polymarket', 'key': key, 'category': 'politics', 'market_status': 'active', 'title': TITLE,
            'quote_at': NOW.isoformat(), 'close_at': (NOW + DAY).isoformat(), 'probability': .90, **updates}


def headline(index, cutoff, site, title=None, published=None, available=None, **extra):
    published = published or cutoff - 2*HOUR
    available = available or cutoff - HOUR
    return {'domain': 'news', 'kind': 'article', 'source': site, 'key': f'{site}-{index}', 'observed_at': published.isoformat(),
            'data': {'title': title or f'London parliament election certification from {site}',
                     'url': f'https://{site}.test/{index}', 'publisher': site, 'published_at': published.isoformat(),
                     'available_at': available.isoformat(), 'availability_basis': 'archived_snapshot', **extra}}


class BlindForecastTests(unittest.TestCase):
    def test_entire_open_cohort_receives_an_uninformative_forecast_without_training(self):
        rows = [live('one'), live('two', category='macroeconomics'), live('closed', market_status='closed'), live('sport', category='sports')]
        result = blind_forecasts([], rows, as_of=NOW)
        self.assertEqual(result['forecast_count'], 2)
        self.assertEqual(result['holdout']['scored_count'], 0)
        for forecast in result['forecasts']:
            self.assertEqual((forecast['status'], forecast['probability'], forecast['model']), ('uninformative_prior', .5, BASELINE))
            self.assertFalse(forecast['paper_eligible'])
            self.assertFalse(forecast['uses_venue_price'])
        json.dumps(result, allow_nan=False)

    def test_prior_uses_known_outcomes_and_excludes_shared_event_and_own_contract(self):
        first = NOW - 12*DAY
        rows = [training(0, first, event='shared', outcome=True), training(1, first + DAY, outcome=False),
                training(2, first + 2*DAY, known=NOW + HOUR, outcome=True),
                training(3, first + 3*DAY, outcome=True, event='shared')]
        rows[0]['data']['cross_venue_event_key'] = 'shared'
        rows[3]['data']['cross_venue_event_key'] = 'shared'
        targets = [live('known', cross_venue_event_key='shared'), live('contract-0', source='kalshi', event_key='missing-alias'), live('separate')]
        result = blind_forecasts(rows, targets, as_of=NOW)
        forecasts = {row['key']: row for row in result['forecasts']}
        self.assertEqual((forecasts['known']['prior_sample_count'], forecasts['known']['prior_event_count']), (1, 1))
        self.assertEqual(forecasts['known']['probability'], 5/11)
        self.assertEqual(forecasts['contract-0']['probability'], 5/11)
        self.assertEqual((forecasts['separate']['prior_sample_count'], forecasts['separate']['prior_event_count']), (3, 2))
        self.assertEqual(forecasts['separate']['probability'], .5)

    def test_price_changes_cannot_change_training_or_blind_probability(self):
        first = NOW - 250*DAY
        rows = [training(index, first + DAY*index, event='spans' if index in {5, 120} else None) for index in range(132)]
        altered = [{**row, 'data': {**row['data'], 'probability': None}} for row in reversed(rows)]
        primary = blind_forecasts(rows, [live()], as_of=NOW)
        removed = blind_forecasts(altered, [live(probability=.02)], as_of=NOW)
        self.assertEqual(primary['forecasts'], removed['forecasts'])
        self.assertEqual(primary['holdout']['model'], removed['holdout']['model'])
        holdout = primary['holdout']
        self.assertEqual((holdout['train_count'], holdout['purged_count'], holdout['holdout_count']), (97, 2, 33))
        self.assertEqual(holdout['venue_common']['scored_count'], 33)
        self.assertEqual(removed['holdout']['venue_common']['scored_count'], 0)
        self.assertEqual(holdout['uninformative']['brier_score'], .25)

    def test_a_verified_official_resolution_can_form_a_prior_without_any_quote(self):
        observed = NOW - 3*DAY
        row = {'domain': 'prediction', 'kind': 'resolution', 'source': 'kalshi-resolved', 'key': 'published',
               'observed_at': observed.isoformat(), 'data': {'resolved_outcome': 'Yes', 'resolved_at': observed.isoformat(),
               'trade_close_at': (observed - HOUR).isoformat(), 'open_at': (observed - 2*DAY).isoformat(),
               'event_ticker': 'official-event', 'market_source': 'kalshi', 'category': 'politics', 'title': TITLE}}
        result = blind_forecasts([row], [live()], as_of=NOW)
        self.assertEqual(result['forecasts'][0]['probability'], 6/11)
        self.assertEqual(result['holdout']['venue_common']['scored_count'], 0)
        delayed = {**row, 'first_seen_at': (NOW + HOUR).isoformat()}
        self.assertEqual(blind_forecasts([delayed], [live()], as_of=NOW)['forecasts'][0]['probability'], .5)

    def test_news_ablation_scores_same_matched_holdout_and_never_uses_future_or_repeated_publishers(self):
        rows = []
        first = NOW - 600*DAY
        for index in range(132):
            cutoff = first + 4*DAY*index
            rows.append(training(index, cutoff))
            for site in ('ap', 'beacon', 'chronicle')[:3 if index % 2 == 0 else 2]:
                rows.append(headline(index, cutoff, site))
        rows.extend([headline('current', NOW, site) for site in ('ap', 'beacon', 'chronicle')])
        rows.extend([headline('future', NOW, 'late', available=NOW + HOUR),
                     headline('duplicate', NOW, 'another', title='London parliament election certification from ap')])
        result = blind_forecasts(rows, [live(), live('later', close_at=(NOW+2*DAY).isoformat())], as_of=NOW)
        news = result['news_ablation']
        self.assertEqual((news['matched_holdout_contracts'], news['scored_count']), (33, 33))
        self.assertEqual(news['venue_common']['scored_count'], news['scored_count'])
        self.assertEqual(news['status'], 'holdout_improvement')
        self.assertLess(news['with_news']['brier_score'], news['prior_only']['brier_score'])
        forecasts = {row['key']: row for row in result['forecasts']}
        self.assertEqual(forecasts['open']['model'], NEWS_MODEL)
        self.assertGreater(forecasts['open']['probability'], forecasts['open']['prior_probability'])
        self.assertFalse(forecasts['open']['paper_eligible'])
        self.assertNotEqual(forecasts['later']['model'], NEWS_MODEL)
        self.assertEqual(forecasts['open']['matched_source_count'], 3)
        self.assertNotIn('https://late.test/future', {item['url'] for item in forecasts['open']['evidence']})

    def test_unmatched_and_unverified_headlines_do_not_create_an_ablation(self):
        start = NOW - 570*DAY
        rows = [training(index, start + 4*DAY*index) for index in range(132)]
        rows.extend([headline('unrelated', NOW, 'source', title='Gulf crude inventories rose'),
                     headline('unknown', NOW, 'unknown', availability_basis='archived_original_publication', published_at_verified=False),
                     headline('venue-derived', NOW, 'reporter', title='Polymarket odds for London parliament election certification'),
                     headline('betting-odds', NOW, 'bet-provider', title='London parliament election certification betting odds')])
        result = blind_forecasts(rows, [live()], as_of=NOW)
        self.assertEqual(result['news_ablation']['status'], 'insufficient_matched_labels')
        self.assertEqual(result['news_ablation']['scored_count'], 0)
        self.assertEqual(result['forecasts'][0]['evidence'], [])

    def test_the_latest_observed_closed_market_overrides_a_previous_open_quote(self):
        def raw(data, observe):
            return {'domain': 'prediction', 'kind': 'market', 'source': 'kalshi', 'key': 'old',
                    'observed_at': observe.isoformat(), 'data': data}
        rows = [raw({'status': 'open', 'category': 'politics'}, NOW-HOUR),
                raw({'status': 'settled'}, NOW)]
        self.assertEqual(blind_forecasts(rows, as_of=NOW)['forecasts'], [])

    def test_archived_schedule_is_a_proxy_without_pre_cutoff_publication(self):
        resolved = NOW - 3*DAY
        close = resolved - HOUR
        row = {'domain': 'prediction', 'kind': 'resolution', 'source': 'kalshi-resolved', 'key': 'published',
               'observed_at': resolved.isoformat(), 'data': {'resolved_outcome': 'Yes', 'resolved_at': resolved.isoformat(),
               'scheduled_close_at': close.isoformat(), 'trade_close_at': close.isoformat(),
               'open_at': (resolved-2*DAY).isoformat(), 'event_ticker': 'official-event', 'market_source': 'kalshi',
               'category': 'politics', 'title': TITLE}}
        proxy = blind_forecasts([row], as_of=NOW)['holdout']
        self.assertEqual(proxy['anchor_counts'], {'retrospective_schedule_proxy': 1})
        row['data']['scheduled_close_available_at'] = (resolved-2*DAY).isoformat()
        known = blind_forecasts([row], as_of=NOW)['holdout']
        self.assertEqual(known['anchor_counts'], {'scheduled_close': 1})

    def test_a_giant_event_cannot_collapse_the_distinct_event_holdout(self):
        start = NOW - 200*DAY
        rows = [training(index, start + index*DAY, event='giant' if index == 5 else None, outcome=index % 4 != 0)
                for index in range(100)]
        rows.extend(training(index, start + 110*DAY, event='giant', outcome=False) for index in range(100, 600))
        result = blind_forecasts(rows, as_of=NOW)['holdout']
        self.assertEqual((result['cohort_events'], result['holdout_event_target'], result['holdout_events']), (100, 25, 25))
        self.assertEqual(result['holdout_count'], 524)
        self.assertEqual((result['purged_by_event'], result['purged_label_unavailable']), (1, 1))
        self.assertEqual(result['event_weighted']['events'], 25)
        self.assertEqual(result['event_weighted']['venue_common']['events'], 25)
        self.assertNotEqual(result['model']['brier_score'], result['event_weighted']['model']['brier_score'])
        self.assertLess(result['event_weighted']['model']['brier_score'], result['model']['brier_score'])
        self.assertEqual(result['primary_metric_basis'], 'equal_event_weight')
        self.assertFalse(result['model_qualified_for_paper'])
