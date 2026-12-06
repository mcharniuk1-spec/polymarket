import json
import unittest
from datetime import datetime, timedelta, timezone

from sports_edge.research_replay_book import allocate_replay_slot


NOW = datetime(2026, 12, 6, 14, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def candidate(key, **overrides):
    row = {'source': 'kalshi', 'key': key, 'title': f'An economic market {key}', 'event_key': key, 'category': 'macroeconomics',
           'quote_at': NOW.isoformat(), 'close_at': (NOW + 20*HOUR).isoformat(), 'url': 'https://kalshi.com/markets/economics',
           'yes_ask': .49, 'no_ask': .53, 'probability': .5}
    row.update(overrides)
    return row


def official(key, outcome, available, resolved=None, url='https://kalshi.com/markets/economics'):
    return {'source': 'kalshi', 'key': key, 'outcome': outcome, 'resolved_at': (resolved or NOW + HOUR).isoformat(),
            'available_at': available.isoformat(), 'evidence_url': url}


class ReplayBookTests(unittest.TestCase):
    def test_exact_cents_and_half_coverage_with_nonpositive_edges_labeled(self):
        rows = [candidate(f'test{i:03}') for i in range(700)]
        state, report = allocate_replay_slot(None, rows, [], as_of=NOW)
        cov = report['coverage']
        self.assertEqual((cov['analyzed'], cov['required'], cov['placed'], cov['rate']), (700, 350, 350, .5))
        self.assertEqual(cov['nonpositive_edge_placements'], 350)
        self.assertTrue(all(row['nonpositive_edge'] and row['coverage_experiment_only'] for row in state['positions']))
        self.assertTrue(all(row['stake_cents'] == 25 for row in state['positions']))
        self.assertEqual(state['cash_cents'], 1_250)
        self.assertEqual(report['portfolio']['reserved_cash_cents'], 1_000)
        self.assertEqual(report['portfolio']['cost_equity_cents'], 10_000)
        self.assertIsNone(report['performance']['settled_roi'])
        json.dumps(report, allow_nan=False)

    def test_group_caps_and_earliest_horizon_ranking(self):
        rows = [candidate(f'late{i:02}', close_at=(NOW+90*HOUR).isoformat(), risk_groups=['related']) for i in range(24)]
        rows += [candidate(f'busy{i:02}', close_at=(NOW+10*HOUR).isoformat(), risk_groups=['related']) for i in range(24)]
        _, report = allocate_replay_slot(None, rows, [], as_of=NOW, target=1)
        self.assertEqual(report['coverage']['placed'], 20)
        self.assertEqual(report['coverage']['shortfall'], 28)
        self.assertEqual(report['coverage']['reason_counts']['event_or_correlation_cap'], 28)
        self.assertEqual(report['by_horizon']['2_to_7d']['placed_this_slot'], 0)
        self.assertEqual(report['by_horizon']['through_24h']['placed_this_slot'], 20)
        self.assertEqual(sum(row['stake_cents'] for row in report['placements']), 500)

    def test_capture_is_point_in_time_and_only_official_available_results_settle(self):
        entries = [candidate('yes', probability=.8), candidate('no', yes_ask=.75, no_ask=.29, probability=.15), candidate('void')]
        state, _ = allocate_replay_slot(None, entries, [], as_of=NOW, target=1)
        self.assertEqual(next(row['side'] for row in state['positions'] if row['key']=='no'), 'no')
        result = [official('yes', 'yes', NOW+3*HOUR), official('no', 'yes', NOW+3*HOUR), official('void', 'void', NOW+3*HOUR)]
        waiting, report = allocate_replay_slot(state, [], result, as_of=NOW+2*HOUR)
        self.assertEqual(report['performance']['settled'], 0)
        self.assertEqual(waiting['cash_cents'], 9_925)
        updated, report = allocate_replay_slot(waiting, [], result, as_of=NOW+4*HOUR)
        self.assertEqual({row['key']: row['status'] for row in report['settlements']}, {'yes': 'won', 'no': 'lost', 'void': 'void'})
        self.assertEqual((report['performance']['settled_payout_cents'], report['performance']['settled_stake_cents']), (75, 75))
        self.assertEqual(report['performance']['settled_roi'], 0)
        self.assertEqual(updated['cash_cents'], 10_000)
        self.assertEqual(report['portfolio']['open_cost_cents'], 0)
        again, next_report = allocate_replay_slot(updated, entries, result, as_of=NOW+5*HOUR)
        self.assertFalse(next_report['placements'])
        self.assertEqual(again['cash_cents'], updated['cash_cents'])

    def test_bids_and_same_side_midpoints_are_distinct_open_marks(self):
        start, _ = allocate_replay_slot(None, [candidate(key) for key in ('better','worse','flat','none')], [], as_of=NOW, target=1)
        next_hour = NOW + HOUR
        quotes = [candidate('better', quote_at=next_hour.isoformat(), yes_bid=.60, yes_midpoint=.70),
                  candidate('worse', quote_at=next_hour.isoformat(), yes_midpoint=.40),
                  candidate('flat', quote_at=next_hour.isoformat(), yes_bid=.50),
                  candidate('none', quote_at=next_hour.isoformat(), no_midpoint=.99)]
        state, report = allocate_replay_slot(start, quotes, [], as_of=next_hour, target=0)
        portfolio = report['portfolio']
        self.assertEqual(portfolio['mark_status_counts'], {'better': 1, 'worse': 1, 'flat': 1, 'unmarked': 1})
        self.assertEqual((portfolio['direct_bid_marks'], portfolio['indicative_midpoint_marks'], portfolio['direct_bid_coverage']), (2,1,.5))
        self.assertEqual(portfolio['open_cost_cents'], 100)
        self.assertEqual(portfolio['marked_open_value_cents'], 100)
        self.assertEqual(next(row['mark_price'] for row in state['positions'] if row['key']=='better'), .60)
        self.assertTrue(all(row['mark_at'] == next_hour.isoformat() for row in state['positions'] if row['mark_status'] != 'unmarked'))

    def test_future_quotes_cannot_change_target_and_bad_resolution_cannot_close_a_position(self):
        state, report = allocate_replay_slot(None, [candidate('now'), candidate('later', quote_available_at=(NOW+HOUR).isoformat())], [], as_of=NOW)
        self.assertEqual(report['coverage']['analyzed'], 1)
        self.assertEqual(report['coverage']['excluded_counts'], {'future_observation':1})
        results = [official('now', 'yes', NOW+HOUR, resolved=NOW-HOUR), official('now','yes',NOW+2*HOUR, url='https://reporter.test/story')]
        _, report = allocate_replay_slot(state, [], results, as_of=NOW+3*HOUR)
        self.assertEqual(report['performance']['settled'], 0)
        finished, report = allocate_replay_slot(None, [candidate('now')], [official('now','yes',NOW-HOUR, resolved=NOW-2*HOUR)], as_of=NOW)
        self.assertEqual(report['coverage']['reason_counts'], {'official_outcome_already_known':1})
        self.assertFalse(finished['positions'])

    def test_same_slot_retry_is_idempotent(self):
        state, _ = allocate_replay_slot(None, [candidate('only')], [], as_of=NOW)
        replay, report = allocate_replay_slot(state, [candidate('other')], [], as_of=NOW)
        self.assertEqual(state, replay)
        self.assertTrue(report['slot_replayed'])
        self.assertFalse(report['placements'])
        with self.assertRaisesRegex(ValueError, 'chronologically'):
            allocate_replay_slot(state, [], [], as_of=NOW-HOUR)
