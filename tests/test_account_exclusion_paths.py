"""Account exclusion (an active `avoid` directive that matches on `account`) holds on every launch path.

`route` already removes an excluded pair. Resolve, escalation, a hand override and the replay of a stored decision
must refuse it too, with a typed refusal that names the directive. A directive that matches only provider or model
is a preference: an override may pass it, with judgment. Live state is never read; every test runs on a temp dir.
"""
import copy
import json

import pytest

import sys

from test_route import REPO, World, codes

LAUNCH = ('--parent-model', 'pm', '--parent-provider-instance', 'pp', '--parent-thread', 'pt')


@pytest.fixture
def world(tmp_path):
    world = World(tmp_path)
    providers = world.catalog['data']['providers']
    odl = copy.deepcopy(next(p for p in providers if p['instanceId'] == 'claude-alt'))
    odl['instanceId'] = 'claude-odl'
    providers.append(odl)
    world.accounts['accounts']['claude-odl'] = dict(world.accounts['accounts']['claude-alt'])
    return world


def recorded(world, command, op, decision_id, *extra):
    result, out = world.cli(command, op, *world.args(), '--decision-id', decision_id, '--record', *LAUNCH, *extra)
    assert result.returncode == 0, result.stderr
    return out


def rows(world):
    return [json.loads(line) for line in world.receipts.read_text().splitlines()]


def avoid(world, name, *match):
    world.add_directive(name, 'avoid', *match, until='2026-10-12T00:00:00Z')


def test_new_launch_skips_an_excluded_account_for_a_legitimate_alternative(world):
    first = world.route('review.audit')['routing']['chosen']['instance']
    avoid(world, 'no-first', f'account={first}')
    out = world.route('review.audit')
    assert out['routing']['chosen']['instance'] != first and out['launch_ready'] is True


def test_relaunch_skips_the_excluded_account_of_the_original(world):
    original = recorded(world, 'route', 'implement.quota-tight', 'orig', '--proof-class', 'judged')
    account = original['target']['providerInstanceId']
    avoid(world, 'no-original', f'account={account}')
    out = recorded(world, 'route', 'implement.quota-tight', 'again', '--proof-class', 'judged',
                   '--relaunch-of', 'orig', '--why', 'unavailable', '--reason', 'account unavailable')
    assert out['relaunch']['from'] == 'orig'
    assert out['launch_ready'] is True and out['target']['providerInstanceId'] != account


def test_resolve_onto_an_excluded_account_is_refused_with_the_directive(world):
    avoid(world, 'no-odl', 'account=claude-odl')
    out = recorded(world, 'resolve', 'implement.standard', 'r1', '--account-hint', 'claude-odl')
    assert out['refusal']['code'] == 'account_excluded' and out['refusal']['directive_ids'] == ['no-odl']
    assert 'directive end no-odl' in out['refusal']['fix']
    assert out['target'] is None and out['launch_ready'] is False
    assert next(r for r in rows(world) if r['decision_id'] == 'r1')['refusal']['directive_ids'] == ['no-odl']
    ok = recorded(world, 'resolve', 'implement.standard', 'r2', '--account-hint', 'claude-alt')
    assert 'refusal' not in ok and ok['launch_ready'] is True


def test_escalation_onto_an_excluded_account_is_refused(world):
    recorded(world, 'resolve', 'implement.standard', 'one')
    avoid(world, 'no-odl', 'account=claude-odl')
    out = recorded(world, 'resolve', 'implement.accuracy-first', 'up', '--escalate-from', 'one', '--why', 'oracle_failed',
                   '--reason', 'oracle failed', '--handoff-boundary', 'fresh child', '--account-hint', 'claude-odl')
    assert out['escalation']['from'] == 'one'
    assert out['refusal']['code'] == 'account_excluded' and out['target'] is None


def test_override_into_an_excluded_account_is_refused_but_an_exhausted_one_is_judged(world):
    avoid(world, 'no-odl', 'account=claude-odl')
    out = world.route('implement.quota-tight', '--override', 'account=claude-odl', '--reason', 'owner', record='ov')
    assert out['refusal']['code'] == 'account_excluded' and out['refusal']['directive_ids'] == ['no-odl']
    assert out['target'] is None and out['launch_ready'] is False
    out = world.route('implement.quota-tight', '--override', 'account=claude-alt', '--reason', 'owner')
    assert 'refusal' not in out and 'final_quota_exhausted' in codes(out)


def test_a_model_only_avoid_is_a_preference_an_override_may_pass(world):
    avoid(world, 'not-opus', 'model=claude-opus-5-5')
    out = world.route('implement.quota-tight', '--override', 'provider=claude', '--override', 'model=claude-opus-5-5',
                      '--override', 'effort=high', '--override', 'account=claudeAgent', '--reason', 'owner')
    assert 'refusal' not in out and out['target']['providerInstanceId'] == 'claudeAgent'
    assert 'final_avoided' in codes(out) and out['routing']['judgment_required'] is True


def test_replay_refuses_a_stored_decision_whose_account_is_now_excluded(world):
    stored = recorded(world, 'route', 'implement.quota-tight', 'keep', '--proof-class', 'judged')
    account = stored['target']['providerInstanceId']
    again = recorded(world, 'route', 'implement.quota-tight', 'keep', '--proof-class', 'judged')
    assert again == stored | {'replayed': True}
    avoid(world, 'no-stored', f'account={account}')
    stale = recorded(world, 'route', 'implement.quota-tight', 'keep', '--proof-class', 'judged')
    assert stale['refusal']['code'] == 'decision_stale' and stale['refusal']['directive_ids'] == ['no-stored']
    assert stale['stale_of'] == 'keep' and stale['target'] is None
    assert next(r for r in rows(world) if r['decision_id'] == 'keep') == stored, 'the committed decision is unchanged'
    assert recorded(world, 'route', 'implement.quota-tight', 'keep', '--proof-class', 'judged')['decision_id'] == 'keep.stale'


def test_audit_joins_a_refused_decision_to_the_launch_that_happened(world):
    avoid(world, 'no-odl', 'account=claude-odl')
    recorded(world, 'resolve', 'implement.standard', 'denied', '--account-hint', 'claude-odl')
    recorded(world, 'resolve', 'implement.standard', 'instead', '--account-hint', 'claude-alt',
             '--relaunch-of', 'denied', '--why', 'config', '--reason', 'account excluded')
    sys.path.insert(0, str(REPO / "tools/model-policy-ops/lib"))
    import delegation_audit
    report = delegation_audit.audit([], [r for r in rows(world)])
    refusals = report['refusals']
    assert [r['decision_id'] for r in refusals] == ['denied']
    assert refusals[0]['code'] == 'account_excluded' and refusals[0]['replaced_by'] == ['instead']
    assert 'denied' not in report['unmatched_receipts']


def test_a_refused_escalation_does_not_use_up_the_escalation_slot(world):
    recorded(world, 'resolve', 'implement.standard', 'one')
    avoid(world, 'no-odl', 'account=claude-odl')
    up = ('--escalate-from', 'one', '--why', 'oracle_failed', '--reason', 'oracle failed', '--handoff-boundary', 'fresh child')
    assert recorded(world, 'resolve', 'implement.accuracy-first', 'up1', *up, '--account-hint', 'claude-odl')['refusal']['code'] == 'account_excluded'
    ok = recorded(world, 'resolve', 'implement.accuracy-first', 'up2', *up, '--account-hint', 'claude-alt')
    assert 'refusal' not in ok and ok['launch_ready'] is True and ok['escalation']['from'] == 'one'


def test_a_stale_row_carries_no_escalation_or_relaunch_link(world):
    recorded(world, 'resolve', 'implement.standard', 'one')
    up = recorded(world, 'resolve', 'implement.accuracy-first', 'up', '--escalate-from', 'one', '--why', 'oracle_failed',
                  '--reason', 'oracle failed', '--handoff-boundary', 'fresh child', '--account-hint', 'claude-alt')
    recorded(world, 'resolve', 'implement.standard', 'src')
    recorded(world, 'resolve', 'implement.standard', 'rl', '--account-hint', 'claude-alt', '--relaunch-of', 'src', '--why', 'config', '--reason', 'moved')
    avoid(world, 'no-alt', 'account=claude-alt')
    result, stale = world.cli('resolve', 'implement.accuracy-first', *world.args(), '--decision-id', 'up', '--record', *LAUNCH,
                              '--escalate-from', 'one', '--why', 'oracle_failed', '--reason', 'oracle failed',
                              '--handoff-boundary', 'fresh child', '--account-hint', 'claude-alt')
    assert result.returncode == 0, result.stderr
    assert stale['decision_id'] == 'up.stale' and stale['refusal']['code'] == 'decision_stale' and up['escalation']
    assert 'escalation' not in stale and 'relaunch' not in stale
    result, stale = world.cli('resolve', 'implement.standard', *world.args(), '--decision-id', 'rl', '--record', *LAUNCH,
                              '--account-hint', 'claude-alt', '--relaunch-of', 'src', '--why', 'config', '--reason', 'moved')
    assert stale['decision_id'] == 'rl.stale' and 'relaunch' not in stale
    sys.path.insert(0, str(REPO / 'tools/model-policy-ops/lib'))
    import delegation_audit
    report = delegation_audit.audit([], rows(world))
    assert all('.stale' not in d for r in report.get('refusals', []) for d in r['replaced_by'])
