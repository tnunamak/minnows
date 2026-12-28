"""`route` returns a destination's own T3 target (router contract item 2): golden output, relaunch chains, catalog checks.

The destination here is configured like a local ACP worker pool: instance `pool`, driver `acpRegistry`, model `pool`.
"""
import json
import os
import subprocess
import sys

import pytest

from test_route import NOW, REPO, world  # noqa: F401  (fixture)
from test_route_destinations import capacity, config, entry, failing, nonnull_targets, ran, route, simulate

TARGET = {'providerInstanceId': 'pool', 'driverKind': 'acpRegistry', 'model': 'pool'}
TOKEN = '[pool-decision:<root_decision_id>]'
FLAGS = ('--purpose', 'review', '--inputs', 'github')
PARENT = ('--parent-model', 'pm', '--parent-provider-instance', 'pp', '--parent-thread', 'pt')


def pool_entry(tmp, **extra):
    row = entry(capacity(tmp, 'cap'), name='pool') | {'vendor': 'codex', 'target': dict(TARGET), 'brief_token': TOKEN,
                                                      'max_chain_failures': 2}
    return row | extra


def add_catalog_row(world, **extra):
    world.catalog['data']['providers'].append({'instanceId': 'pool', 'driver': 'acpRegistry', 'enabled': True, 'status': 'ready',
                                               'models': [{'id': 'pool'}, {'id': 'default'}]} | extra)


@pytest.fixture
def pool(world, tmp_path):
    add_catalog_row(world)
    world.cfg = config(tmp_path, pool_entry(tmp_path))
    return world


def record(world, decision_id, *extra):
    return route(world, world.cfg, *FLAGS, *extra, record=decision_id)


def test_golden_destination_target(pool):
    out = route(pool, pool.cfg, *FLAGS)
    assert out['destination'] == 'pool' and out['target'] == TARGET and out['launch_ready'] is True
    assert out['dispatch'] == {'clientRequestId': 'probe', 'mode': 'async', 'brief_first_line': '[pool-decision:probe]',
                               'root_decision_id': 'probe'}
    assert out['routing']['destination']['target_state'] == 'in_catalog'
    assert out['destination_offer']['name'] == 'pool', 'the hand-submit offer stays until the caller no longer needs it'
    assert nonnull_targets(out) == ['/target'], 'the model fallback stays cleared; only the destination target is set'
    assert 'options' not in out['target'], 'effort is null: the target carries no options'


def test_recorded_receipt_replays_with_the_same_target_and_dispatch(pool):
    first = record(pool, 'd1')
    again = record(pool, 'd1')
    assert again['replayed'] is True and again['target'] == first['target'] == TARGET
    assert again['dispatch'] == first['dispatch'] and first['dispatch']['brief_first_line'] == '[pool-decision:d1]'


def test_a_relaunch_keeps_the_root_token_and_two_failures_in_a_chain_pick_a_model(pool):
    record(pool, 'd1')
    second = record(pool, 'd2', '--relaunch-of', 'd1', '--why', 'unavailable', '--reason', 'pool child cancelled by a restart')
    assert second['target'] == TARGET
    assert second['dispatch'] == {'clientRequestId': 'd2', 'mode': 'async', 'brief_first_line': '[pool-decision:d1]', 'root_decision_id': 'd1'}
    third = record(pool, 'd3', '--relaunch-of', 'd2', '--why', 'infra', '--reason', 'pool child failed again')
    assert third.get('destination') is None and 'dispatch' not in third
    assert third['target'] and third['target']['providerInstanceId'] != 'pool', 'a model target'
    block = third['routing']['destination']
    assert block['chosen'] == 'model' and block['fallback']['reasons'] == ['chain_failures']
    assert block['fallback']['chain_failures'] == {'pool': 2}
    assert block['considered'] == [{'name': 'pool', 'state': 'declined_by_chain', 'chain_failures': 2}]


def test_resolve_relaunch_checks_the_root_request_id_for_dispatch(pool, tmp_path):
    cfg = config(tmp_path, pool_entry(tmp_path, request_id_pattern=r'root-[a-z]+'))
    common = ['resolve', 'review.audit', *pool.args(), '--destinations', cfg, *FLAGS, *PARENT]
    first, root = pool.cli(*common, '--record', '--decision-id', 'root-accepted')
    assert first.returncode == 0, first.stderr
    second, child = pool.cli(*common, '--record', '--decision-id', 'child-relaunch', '--relaunch-of', 'root-accepted',
                             '--why', 'infra', '--reason', 'retry after runtime failure')
    assert second.returncode == 0, second.stderr
    assert root['target'] == TARGET
    assert child['target'] == TARGET
    assert child['dispatch']['root_decision_id'] == 'root-accepted'
    assert child['dispatch']['brief_first_line'] == '[pool-decision:root-accepted]'


def test_resolve_relaunch_does_not_reoffer_a_chain_declined_destination(pool, tmp_path):
    cfg = config(tmp_path, pool_entry(tmp_path, max_chain_failures=1))
    common = ['resolve', 'review.audit', *pool.args(), '--destinations', cfg, *FLAGS, *PARENT]
    first, root = pool.cli(*common, '--record', '--decision-id', 'root-chain')
    assert first.returncode == 0, first.stderr
    missing_catalog = tmp_path / 'missing-catalog.json'
    second, child = pool.cli(*common, '--available', missing_catalog, '--record', '--decision-id', 'child-chain',
                            '--relaunch-of', 'root-chain', '--why', 'infra', '--reason', 'retry after runtime failure')
    assert second.returncode == 0, second.stderr
    assert 'destination_alternative' not in child
    assert 'destination' not in child


def test_a_model_relaunch_in_the_chain_does_not_count_as_a_destination_failure(pool):
    record(pool, 'd1')
    model = record(pool, 'm2', '--relaunch-of', 'd1', '--why', 'unavailable', '--reason', 'skip once', '--skip-destination', 'unavailable')
    assert model.get('destination') is None
    out = record(pool, 'd3', '--relaunch-of', 'm2', '--why', 'infra', '--reason', 'model child failed')
    assert out['target'] == TARGET and out['dispatch']['root_decision_id'] == 'd1', 'one destination failure so far'


@pytest.mark.parametrize('row', [{'enabled': False}, {'canRunChildTask': False}, {'status': 'error'}, {'driver': 'codex'},
                                 {'models': [{'id': 'default'}]}, {'models': [{'id': 'pool', 'canRunChildTask': False}]}])
def test_a_target_the_catalog_does_not_list_stays_a_hand_submit_offer(world, tmp_path, row):
    add_catalog_row(world, **row)
    out = route(world, config(tmp_path, pool_entry(tmp_path)), *FLAGS)
    assert out['destination'] == 'pool' and out['target'] is None and out['launch_ready'] is False and 'dispatch' not in out
    assert out['routing']['destination']['target_state'] == 'not_in_catalog' and out['destination_offer']['name'] == 'pool'


def test_a_root_id_the_destination_cannot_use_keeps_the_hand_submit_offer(world, tmp_path):
    add_catalog_row(world)
    cfg = config(tmp_path, pool_entry(tmp_path, request_id_pattern=r'[-\w]{8,120}'))
    out = route(world, cfg, *FLAGS, record='a.b:c')
    assert out['target'] is None and 'dispatch' not in out and out['launch_ready'] is False
    assert out['routing']['destination']['target_state'] == 'decision_id_not_accepted'
    ok = route(world, cfg, *FLAGS, record='dec-0001')
    assert ok['target'] == TARGET and ok['dispatch']['brief_first_line'] == '[pool-decision:dec-0001]'


def test_a_destination_without_a_target_is_unchanged(world, tmp_path):
    add_catalog_row(world)
    out = route(world, config(tmp_path, entry(capacity(tmp_path, 'cap'), name='pool')), *FLAGS)
    assert out['target'] is None and 'dispatch' not in out and 'target_state' not in out['routing']['destination']


def test_simulation_never_returns_the_destination_target(pool):
    out = simulate(pool, pool.cfg, *FLAGS)
    assert out['target'] is None and 'dispatch' not in out and out['simulated_target'] != TARGET
    assert out['routing']['destination']['considered'] == [{'name': 'pool', 'state': 'not_probed_in_simulation'}]


@pytest.mark.parametrize('change, message', [
    ({'target': dict(TARGET, options={'effort': 'high'})}, 'target must be'),
    ({'target': {'model': 'pool'}}, 'target must be'),
    ({'brief_token': '[pool-decision]'}, 'brief_token must be'),
    ({'brief_token': '<root_decision_id><root_decision_id>'}, 'brief_token must be'),
    ({'max_chain_failures': 0}, 'max_chain_failures must be'),
    ({'max_chain_failures': True}, 'max_chain_failures must be'),
    ({'request_id_pattern': '('}, 'request_id_pattern must be'),
])
def test_target_fields_are_validated(world, tmp_path, change, message):
    assert message in failing(world, config(tmp_path, pool_entry(tmp_path, **change)), *FLAGS)


def test_target_needs_its_token_and_limit(world, tmp_path):
    row = pool_entry(tmp_path)
    del row['brief_token']
    assert 'brief_token must be' in failing(world, config(tmp_path, row), *FLAGS)


def test_a_destination_target_on_an_unverified_funded_account_is_withheld(pool):
    pool.accounts['accounts']['pool'] = {'billing': 'metered', 'quota_provider': None, 'quota_source': None, 'funding': {'verified_until': None}}
    pool.add_directive('pool-metered-ok', 'allow-metered', 'account=pool', 'op=review.audit')
    out = route(pool, pool.cfg, *FLAGS)
    assert out['target'] is None and out['launch_ready'] is False and 'dispatch' not in out
    assert out['waiting']['state'] == 'funding_unverified' and nonnull_targets(out) == []
    pool.accounts['accounts']['pool']['funding']['verified_until'] = '2099-01-01T00:00:00Z'
    assert route(pool, pool.cfg, *FLAGS)['target'] == TARGET


@pytest.mark.parametrize('case', ['not_in_catalog', 'decision_id_not_accepted'])
def test_an_unverified_funded_destination_gets_no_hand_submit_offer_either(world, tmp_path, case):
    add_catalog_row(world, **({'enabled': False} if case == 'not_in_catalog' else {}))
    world.accounts['accounts']['pool'] = {'billing': 'metered', 'quota_provider': None, 'quota_source': None, 'funding': {'verified_until': None}}
    world.add_directive('pool-metered-ok', 'allow-metered', 'account=pool', 'op=review.audit')
    row = pool_entry(tmp_path, **({'request_id_pattern': r'[-\w]{8,120}'} if case != 'not_in_catalog' else {}))
    out = route(world, config(tmp_path, row), *FLAGS, record='a.b:c' if case != 'not_in_catalog' else None)
    assert out['target'] is None and out['launch_ready'] is False and out['waiting']['state'] == 'funding_unverified'

    def keys(value):
        if isinstance(value, dict):
            return set(value) | set().union(*map(keys, value.values()), set())
        return set().union(*map(keys, value), set()) if isinstance(value, list) else set()
    assert not keys(out) & {'submit', 'how_to', 'dispatch'}


# ---- resolve names a destination that would also fit (advisory) -------------------------------------------------------


def resolve(world, *extra, cfg=None, op='review.audit'):
    flags = ['--destinations', cfg or world.cfg, '--purpose', 'review', '--decision-id', 'res-alt-0001']
    result, out = world.cli('resolve', op, *world.args(), *flags, *extra)
    assert result.returncode == 0, result.stderr
    return out


def named_model(world):
    """The caller names provider, model and effort itself."""
    return ('--override', 'provider=codex', '--override', 'model=gpt-6-luna', '--override', 'effort=medium', '--reason', 'named by the caller')


def test_resolve_prefers_the_destination_instead_of_the_model(pool):
    out = resolve(pool, '--inputs', 'github')
    assert out['destination'] == 'pool' and out['target'] == TARGET and out['launch_ready'] is True
    assert out['dispatch']['brief_first_line'] == '[pool-decision:res-alt-0001]'
    assert out['dispatch']['clientRequestId'] == 'res-alt-0001' and out['dispatch']['mode'] == 'async'
    assert out['model_alternative']['requires_skip_destination'] is True
    assert out['selection']['target'] is None
    assert out['reason'].startswith('pool: free,')
    absent = resolve(pool, '--inputs', 'github', cfg=pool.tmp / 'absent.json')
    assert 'destination_alternative' not in absent and absent['target'] != TARGET


def test_resolve_unknown_inputs_keeps_model_without_probing(pool):
    out = resolve(pool)
    assert out["target"] and out["target"] != TARGET
    assert "destination_offer" not in out and "destination_alternative" not in out
    assert out["resolve_destination"]["fallback"] == {
        "destination": "pool", "reasons": ["destination_inputs_unknown"], "source": "facts"}
    compact = compact_resolve(pool)
    assert compact["destination"] == "model" and "--inputs github" in compact["reason"]
    assert not ran(pool.tmp, "cap")


def test_resolve_unaccepted_request_id_names_lineage_not_catalog(pool, tmp_path):
    cfg = config(tmp_path, pool_entry(tmp_path, request_id_pattern=r"worker-[a-z]+"))
    out = resolve(pool, "--inputs", "github", cfg=cfg)
    assert out["target"] != TARGET and "dispatch" not in out
    assert out["resolve_destination"]["fallback"]["reasons"] == ["decision_id_not_accepted"]
    assert out["resolve_destination"]["fallback"]["source"] == "lineage"


def test_eligible_resolve_skip_is_recorded_without_reason_note(pool):
    out = resolve(pool, '--inputs', 'github', '--skip-destination', 'interactive')
    assert out['target'] and out['target'] != TARGET
    assert out['request']['skip_destination'] == ['interactive']
    assert out['resolve_destination']['parent_skip'] == {'reasons': ['interactive'], 'note': None}
    assert out['resolve_destination']['fallback']['reasons'] == ['interactive']


def test_resolve_local_inputs_decline_and_unlisted_skips_are_refused(pool):
    out = resolve(pool, '--inputs', 'local')
    assert out['target'] != TARGET
    assert out['resolve_destination']['fallback']['reasons'] == ['local-inputs']
    for why in ('other', 'use-another-worker'):
        result, _ = pool.cli('resolve', 'review.audit', *pool.args(), '--destinations', pool.cfg,
                             '--purpose', 'review', '--inputs', 'github', '--skip-destination', why)
        assert result.returncode != 0 and 'unavailable' in result.stderr
    missing, _ = pool.cli('resolve', 'review.audit', *pool.args(), '--destinations', pool.cfg,
                          '--purpose', 'review', '--inputs', 'github', '--skip-destination')
    assert missing.returncode != 0 and '--skip-destination' in missing.stderr


def test_resolve_shows_capacity_from_the_chosen_probe(pool, tmp_path):
    probe = 'import json; print(json.dumps(dict(available=True, free_lanes=3, lane_capacity=8)))'
    cfg = config(tmp_path, pool_entry(tmp_path, capacity_command=[sys.executable, '-c', probe]), name='lane-counts.json')
    out = resolve(pool, '--inputs', 'github', cfg=cfg)
    assert out['reason'] == 'pool: free, 3 of 8 lanes open today'


def test_resolve_alternative_is_declined_by_launch_facts(pool):
    assert 'destination_alternative' not in resolve(pool, '--inputs', 'local')
    assert 'destination_alternative' not in resolve(pool, '--inputs', 'github', '--urgent')
    assert 'destination_alternative' not in resolve(pool, '--inputs', 'github', '--sensitive')


def test_resolve_alternative_is_declined_by_a_skip_for_an_op_that_keeps_its_model(pool, tmp_path):
    cfg = config(tmp_path, pool_entry(tmp_path, purposes=['exploration']), name='execution.json')
    flags = ['resolve', 'fanout.dollar-tight', *pool.args(), '--destinations', cfg, '--purpose', 'exploration', '--inputs', 'github',
             '--decision-id', 'res-alt-0001']
    result, out = pool.cli(*flags)
    assert result.returncode == 0, result.stderr
    assert out['destination_alternative']['name'] == 'pool'
    result, out = pool.cli(*flags, '--skip-destination', 'interactive', '--reason', 'needs answers here')
    assert result.returncode == 0, result.stderr
    assert 'destination_alternative' not in out


def test_resolve_alternative_needs_the_op_in_scope(pool, tmp_path):
    cfg = config(tmp_path, pool_entry(tmp_path, op_scope={'review': ['review.other']}), name='scoped.json')
    out = resolve(pool, '--inputs', 'github', cfg=cfg)
    assert 'destination_alternative' not in out
    assert out['destination_skip']['destinations'][0]['not_eligible'] == 'op_not_in_scope'


def test_resolve_alternative_without_the_target_in_the_catalog_has_no_target(world, tmp_path):
    world.cfg = config(tmp_path, pool_entry(tmp_path))
    out = resolve(world, '--inputs', 'github')
    assert out['target'] != TARGET
    assert out['resolve_destination']['fallback']['source'] == 'catalog'
    assert 'destination_offer' not in out


def compact_resolve(world, *extra):
    """The default one-line output, without the harness's --json."""
    world.write()
    flags = ['resolve', 'review.audit', *map(str, world.args()), '--destinations', str(world.cfg), '--purpose', 'review',
             '--decision-id', 'res-alt-0001', *map(str, extra)]
    result = subprocess.run([sys.executable, str(REPO / 'tests/pinned_clock_cli.py'), *flags], capture_output=True, text=True,
                            env=dict(os.environ, XDG_CONFIG_HOME=str(world.tmp / 'xdg'), PINNED_NOW=NOW))
    assert result.returncode == 0, result.stderr
    assert result.stdout.count('\n') == 1
    return json.loads(result.stdout)


def test_a_named_model_resolve_uses_free_destination_unless_skipped(pool):
    full = resolve(pool, '--inputs', 'github', *named_model(pool))
    assert full['target'] == TARGET and full['launch_ready'] is True
    assert full['model_alternative']['arm']['model'] == 'gpt-6-luna'
    compact = compact_resolve(pool, '--inputs', 'github', *named_model(pool))
    assert compact['target'] == full['target']
    assert compact['reason'] == full['reason']
    assert compact['reason'].startswith('pool: free,')
    assert 'alternative' not in compact_resolve(pool, '--inputs', 'local', *named_model(pool))


def test_a_named_model_resolve_with_no_catalog_still_offers_the_destination_command(pool):
    """Callers that name their model often pass no --available; the target is then offered unchecked, not withheld."""
    pool.write()
    args = [str(a) for a in pool.args()]
    i = args.index('--available')
    del args[i:i + 2]
    flags = ['--destinations', str(pool.cfg), '--purpose', 'review', '--decision-id', 'res-alt-0001', '--inputs', 'github', *map(str, named_model(pool))]
    result, out = pool.cli('resolve', 'review.audit', *args, *flags)
    assert result.returncode == 0, result.stderr
    alt = out['destination_alternative']
    assert alt['target'] == TARGET and alt['catalog'] == 'unchecked'
    # Without a catalog resolve emits no model target (as before); the explicit resolution itself is unchanged.
    assert out['destination_skip']['reason'] == 'explicit_resolution' and out['selection']['arm']['model'] == 'gpt-6-luna'
    result, unknown = pool.cli('resolve', 'review.audit', *args, *(flag for flag in flags if flag not in ('--inputs', 'github')))
    assert result.returncode == 0, result.stderr
    assert 'destination_alternative' not in unknown
