import json
import unittest
from datetime import datetime, timedelta, timezone

from sports_edge.research_zeta_portfolio import evaluate_portfolio


NOW = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def ago(hours):
    return (NOW - timedelta(hours=hours)).isoformat()


def candidate(key='demo', **updates):
    row = {
        'source': 'kalshi', 'key': key, 'title': f'Policy market {key}', 'url': 'https://kalshi.com/markets/demo',
        'category': 'macroeconomics', 'event_key': key, 'risk_groups': [], 'active': True,
        'quote_at': ago(.25), 'close_at': ago(-72), 'rules_verified': True,
        'yes_bid': .38, 'yes_ask': .41, 'no_bid': .57, 'no_ask': .61, 'liquidity': 10000,
        'review': {'status': 'validated', 'reviewed_at': ago(1), 'probability': .59, 'confidence': .80,
                   'evidence_ids': ['E1', 'E2'], 'independent_source_count': 2,
                   'evidence': [
                       {'id': 'E1', 'url': 'https://publisher-one.test/report', 'published_at': ago(2)},
                       {'id': 'E2', 'url': 'https://publisher-two.test/report', 'published_at': ago(3)},
                   ]},
    }
    row.update(updates)
    return row


class ZetaPortfolioTests(unittest.TestCase):
    def test_selects_positive_virtual_edge_and_keeps_all_in_scope_denominator(self):
        weak = candidate('negative', yes_bid=.50, yes_ask=.52, no_bid=.48, no_ask=.50)
        weak['review']['probability'] = .51
        old = candidate('old', quote_at=ago(9))
        out = evaluate_portfolio([candidate(), weak, old, candidate(category='sports'), candidate()], as_of=NOW)
        self.assertEqual(out['coverage']['analyzed'], 3)
        self.assertEqual((out['coverage']['approved'], out['coverage']['eligible']), (1, 1))
        self.assertEqual(out['coverage']['approved_rate'], 1 / 3)
        self.assertEqual(out['coverage']['target_status'], 'unmet')
        self.assertEqual(out['coverage']['approval_shortfall'], 1)
        self.assertEqual(out['coverage']['excluded_counts'], {'category_out_of_scope': 1, 'duplicate_contract_snapshot': 1})
        by_key = {row['key']: row for row in out['decisions']}
        self.assertIn('insufficient_net_edge', by_key['negative']['reason_codes'])
        self.assertIn('quote_not_fresh', by_key['old']['reason_codes'])
        [entry] = out['new_positions']
        self.assertEqual((entry['side'], entry['stake'], entry['entry_price']), ('Yes', .50, .42))
        self.assertLess(entry['entry_price'], entry['limit_price'])
        self.assertGreater(entry['expected_pnl'], 0)
        self.assertEqual((out['portfolio']['cash'], out['portfolio']['open_exposure'], out['portfolio']['marked_equity']),
                         (99.5, .5, 100))
        self.assertTrue(out['paper_only'])
        json.dumps(out, allow_nan=False)

    def test_explicit_closed_stale_review_and_future_dated_evidence_are_rejected(self):
        bad = candidate(active=False, market_status='active', close_at=ago(-1), quote_available_at=ago(-1), rules_verified=False)
        bad['review']['evidence'][0]['available_at'] = ago(-4)
        bad['review']['reviewed_at'] = ago(13)
        [decision] = evaluate_portfolio([bad], as_of=NOW)['decisions']
        self.assertEqual(decision['status'], 'rejected')
        self.assertTrue({'market_open_not_verified', 'maturity_outside_window', 'quote_not_fresh', 'review_not_fresh',
                         'independent_evidence_insufficient', 'rules_not_verified'} <= set(decision['reason_codes']))

    def test_no_side_requires_venue_quote_or_reviewed_complement(self):
        row = candidate(yes_bid=.65, yes_ask=.68, no_bid=None, no_ask=None)
        row['review']['probability'] = .5
        out = evaluate_portfolio([row], as_of=NOW)
        self.assertFalse(out['new_positions'])
        [entry] = evaluate_portfolio([{**row, 'complement_quote_supported': True}], as_of=NOW)['new_positions']
        self.assertEqual((entry['side'], entry['venue_quote'], entry['entry_price']), ('No', .35, .36))

    def test_high_edge_still_requires_a_narrow_spread_and_liquidity(self):
        wide = candidate('wide', yes_bid=.20, yes_ask=.42)
        shallow = candidate('shallow', liquidity=5)
        result = evaluate_portfolio([wide, shallow], as_of=NOW)
        reasons = {row['key']: row['reason_codes'] for row in result['decisions']}
        self.assertIn('spread_too_wide', reasons['wide'])
        self.assertIn('liquidity_insufficient', reasons['shallow'])
        self.assertEqual(len(result['new_positions']), 0)

    def test_shared_event_and_correlation_caps_are_applied_to_ranked_candidates(self):
        rows = [candidate(letter, risk_groups=['shared driver']) for letter in 'abcde']
        rows[1]['event_key'] = 'a'
        rows[0]['review']['probability'] = .72
        result = evaluate_portfolio(reversed(rows), as_of=NOW)
        self.assertEqual([row['key'] for row in result['new_positions']], ['a', 'c', 'd'])
        reasons = {row['key']: row['reason_codes'] for row in result['decisions']}
        self.assertIn('event_cap', reasons['b'])
        self.assertIn('correlation_group_cap', reasons['e'])
        self.assertEqual(result['coverage']['eligible'], 5)
        self.assertEqual(result['coverage']['approved'], 3)

    def test_slot_replay_preserves_approval_without_opening_more_positions(self):
        rows = [candidate()]
        one = evaluate_portfolio(rows, as_of=NOW, slot_id='test-slot')
        repeat = evaluate_portfolio(rows, one['new_positions'], as_of=NOW + timedelta(minutes=15), slot_id='test-slot')
        self.assertEqual(repeat['status'], 'already_processed')
        self.assertEqual(repeat['new_positions'], [])
        self.assertEqual(repeat['coverage']['approved'], 1)
        self.assertEqual(repeat['decisions'][0]['position_id'], one['new_positions'][0]['position_id'])
        zero_replay = evaluate_portfolio(rows, as_of=NOW, slot_id='previously-empty', processed_slots=['previously-empty'])
        self.assertEqual(zero_replay['new_positions'], [])
        self.assertIn('slot_already_processed', zero_replay['decisions'][0]['reason_codes'])

    def test_official_outcome_settles_once_with_cash_release(self):
        one = evaluate_portfolio([candidate()], as_of=NOW, slot_id='opening')
        ledger = one['new_positions']
        resolution = {'source': 'kalshi', 'key': 'demo', 'outcome': 'Yes', 'resolved_at': ago(-9),
                      'evidence_url': 'https://kalshi.com/markets/demo'}
        ahead = evaluate_portfolio([], ledger, as_of=NOW + timedelta(hours=8), resolutions=[resolution])
        self.assertEqual(ahead['settlements'], [])
        both = evaluate_portfolio([], ledger, as_of=NOW + timedelta(hours=10), resolutions=[
            resolution, {**resolution, 'outcome': 'No'},
        ])
        self.assertEqual(both['settlements'], [])
        finished = evaluate_portfolio([], ledger, as_of=NOW + timedelta(hours=10), resolutions=[resolution])
        [settled] = finished['settlements']
        self.assertEqual(settled['status'], 'won')
        self.assertEqual(settled['payout'], 1.190476)
        self.assertEqual(finished['performance']['win_rate_denominator'], 1)
        self.assertEqual(finished['performance']['win_rate'], 1)
        self.assertEqual(finished['portfolio']['cash'], 100.690476)
        again = evaluate_portfolio([], [*ledger, settled], as_of=NOW + timedelta(hours=11), resolutions=[resolution])
        self.assertEqual(again['settlements'], [])
        self.assertEqual(again['portfolio']['cash'], finished['portfolio']['cash'])

    def test_daily_stake_cap_and_maturity_concentration(self):
        rows = [candidate(str(i), category=('macroeconomics', 'politics', 'stocks_trade')[i % 3],
                          close_at=ago(-48 - 7 * 24 * (i % 3))) for i in range(25)]
        run = evaluate_portfolio(rows, as_of=NOW)
        self.assertEqual(len(run['new_positions']), 20)
        self.assertEqual(run['portfolio']['daily_staked'], 10)
        self.assertEqual(run['coverage']['reason_counts']['daily_stake_cap'], 5)
        maturities = [candidate(str(i), category=('macroeconomics', 'politics', 'stocks_trade')[i % 3]) for i in range(18)]
        run = evaluate_portfolio(maturities, as_of=NOW)
        self.assertEqual(len(run['new_positions']), 16)
        self.assertEqual(run['coverage']['reason_counts']['maturity_week_cap'], 2)

    def test_no_denominator_and_conflicting_duplicate_snapshots_are_explicit(self):
        empty = evaluate_portfolio([None, {}], as_of=NOW)
        self.assertEqual(empty['coverage']['target_status'], 'no_denominator')
        self.assertIsNone(empty['coverage']['approved_rate'])
        self.assertEqual(empty['coverage']['excluded_counts'], {'market_identity_missing': 2})
        rows = [candidate(), candidate(yes_bid=.40)]
        one = evaluate_portfolio(rows, as_of=NOW)
        two = evaluate_portfolio(reversed(rows), as_of=NOW)
        self.assertEqual(one, two)
        self.assertIn('conflicting_candidate_snapshot', one['decisions'][0]['reason_codes'])

    def test_empty_and_open_portfolios_keep_realized_return_undefined(self):
        empty = evaluate_portfolio([], as_of=NOW)
        opened = evaluate_portfolio([candidate()], as_of=NOW)
        for result, total_positions, available in ((empty, 0, 90), (opened, 1, 89.5)):
            with self.subTest(total_positions=total_positions):
                performance = result['performance']
                self.assertEqual(performance['total_positions'], total_positions)
                self.assertEqual(performance['total_staked'], total_positions * .50)
                self.assertEqual(performance['settled_stake'], 0)
                self.assertEqual(performance['settled_payout'], 0)
                self.assertIsNone(performance['settled_roi'])
                portfolio = result['portfolio']
                self.assertEqual(portfolio['reserved_cash'], 10)
                self.assertEqual(portfolio['available_cash'], available)
                self.assertEqual(portfolio['cash'], portfolio['reserved_cash'] + portfolio['available_cash'])
                self.assertEqual(len(result['ledger']), total_positions)

    def test_settled_return_reconciles_wins_losses_voids_and_open_stakes(self):
        first = evaluate_portfolio([candidate(key) for key in ('wins', 'loses', 'voids', 'open')], as_of=NOW)
        source = 'https://kalshi.com/markets/demo'
        resolutions = [{'source': 'kalshi', 'key': key, 'outcome': outcome, 'resolved_at': ago(-9), 'evidence_url': source}
                       for key, outcome in (('wins', 'Yes'), ('loses', 'No'), ('voids', 'Void'))]
        finished = evaluate_portfolio([], first['ledger'], as_of=NOW + timedelta(hours=10), resolutions=resolutions)
        performance, portfolio = finished['performance'], finished['portfolio']
        self.assertEqual((performance['settled'], performance['wins'], performance['losses'], performance['voids']), (3, 1, 1, 1))
        self.assertEqual(performance['win_rate'], .5)
        self.assertEqual((performance['total_positions'], performance['total_staked'], performance['settled_stake']), (4, 2, 1.5))
        self.assertEqual((performance['settled_payout'], performance['realized_pnl'], performance['settled_roi']), (1.690476, .190476, .126984))
        self.assertEqual((portfolio['cash'], portfolio['open_exposure'], portfolio['marked_equity']), (99.690476, .5, 100.190476))
        win = next(row for row in finished['ledger'] if row['status'] == 'won')
        restored = [{**row, 'realized_pnl': 9} if row is win else row for row in finished['ledger']]
        replay = evaluate_portfolio([], restored, as_of=NOW + timedelta(hours=11), resolutions=resolutions)
        self.assertEqual(replay['performance'], performance)
        self.assertEqual(next(row['realized_pnl'] for row in replay['ledger'] if row['status'] == 'won'), .690476)
        with self.assertRaisesRegex(ValueError, 'payout conflicts'):
            evaluate_portfolio([], [{**win, 'payout': 9}], as_of=NOW + timedelta(hours=11))

    def test_confidence_gate_only_has_a_reason_when_a_validated_review_exists(self):
        missing = candidate('missing')
        missing['review'].update(status='venue_baseline', confidence=None)
        weak = candidate('weak')
        weak['review']['confidence'] = .3
        holdout = candidate('holdout')
        holdout['review']['confidence'] = 'holdout_qualified'
        report = evaluate_portfolio([missing, weak, holdout], as_of=NOW)
        decisions = {row['key']: row for row in report['decisions']}
        self.assertIn('validated_review_missing', decisions['missing']['reason_codes'])
        self.assertNotIn('review_confidence_insufficient', decisions['missing']['reason_codes'])
        self.assertEqual(decisions['weak']['reason_codes'], ['review_confidence_insufficient'])
        self.assertEqual(decisions['holdout']['status'], 'approved')
        self.assertEqual(decisions['holdout']['confidence_label'], 'holdout_qualified')
