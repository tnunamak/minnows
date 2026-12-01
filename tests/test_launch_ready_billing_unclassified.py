"""Unknown account billing must keep a routed target advisory only."""
import copy
import json
import sys
from pathlib import Path

import pytest
import test_route

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/model-policy-ops/lib'))
import policy_decisions

ACCOUNT_FIXTURE = Path(__file__).resolve().parent / 'fixtures/model-policy-ops/accounts-billing.json'


def receipt(account, billing):
    return {
        'launch_ready': True,
        'launch_readiness_basis': 'catalog and effort surface only; auth and quota not attested',
        'target': {'providerInstanceId': account},
        'routing': {
            'final': {'account': account, 'billing': billing},
            'judgment_reasons': [],
            'judgment_required': False,
        },
    }


EMPTY_CONTEXT = {'available': {'data': {'providers': []}}, 'directives': []}


def test_account_without_billing_is_not_launch_ready():
    account = 'unclassified-account'
    decision = policy_decisions.withhold_unfunded(receipt(account, 'unmapped'), {}, None,
                                                   {'providerInstanceId': account}, EMPTY_CONTEXT, 'test')

    assert decision['launch_ready'] is False
    assert decision['launch_readiness_basis'] == f'billing not classified for account {account}; advisory only'
    assert decision['target'] is None
    assert decision['waiting']['state'] == 'billing_unclassified'
    assert any(reason['code'] == 'billing_unclassified' for reason in decision['routing']['judgment_reasons'])


@pytest.mark.parametrize('entry', [{}, {'billing': 'unknown'}])
def test_account_entry_without_a_classified_value_is_not_launch_ready(entry):
    account = 'unclassified-account'
    decision = policy_decisions.withhold_unfunded(receipt(account, 'unmapped'), {account: entry}, None,
                                                   {'providerInstanceId': account}, EMPTY_CONTEXT, 'test')

    assert decision['launch_ready'] is False
    assert decision['waiting']['state'] == 'billing_unclassified'


@pytest.mark.parametrize('billing', ['free', 'subscription'])
def test_classified_billing_remains_launch_ready(billing):
    account = 'classified-account'
    decision = policy_decisions.withhold_unfunded(receipt(account, billing), {account: {'billing': billing}}, None,
                                                   {'providerInstanceId': account}, EMPTY_CONTEXT, 'test')

    assert decision['launch_ready'] is True
    assert decision['target']['providerInstanceId'] == account


def test_declared_free_tuple_remains_launch_ready():
    account = 'declared-free-account'
    decision = policy_decisions.withhold_unfunded(receipt(account, 'free'), {}, None,
                                                   {'providerInstanceId': account}, EMPTY_CONTEXT, 'test')

    assert decision['launch_ready'] is True
    assert decision['target']['providerInstanceId'] == account


def test_metered_override_without_allow_directive_is_advisory(tmp_path):
    world = test_route.World(tmp_path)

    decision = world.route('implement.quota-tight', '--override', 'account=claude-api', '--reason', 'Test the metered gate')

    assert decision['launch_ready'] is False
    assert decision['target'] is None
    assert decision['waiting']['state'] == 'metered_without_directive'


def test_metered_override_with_allow_directive_is_launch_ready(tmp_path):
    world = test_route.World(tmp_path)
    world.add_directive('metered-ok', 'allow-metered', 'account=claude-api', 'op=implement.quota-tight')

    decision = world.route('implement.quota-tight', '--override', 'account=claude-api', '--reason', 'Test the authorization')

    assert decision['launch_ready'] is True
    assert decision['target']['providerInstanceId'] == 'claude-api'


def destination_world(world, billing):
    """Offer a catalog-listed metered destination from the same pinned route world."""
    provider = copy.deepcopy(next(row for row in world.catalog['data']['providers'] if row['instanceId'] == 'codex'))
    provider['instanceId'] = 'pool'
    world.catalog['data']['providers'].append(provider)
    if billing is not None:
        world.accounts['accounts']['pool'] = {'billing': billing}
    else:
        world.accounts['accounts'].pop('pool')

    destinations = world.tmp / 'destinations.json'
    destinations.write_text(json.dumps({'schema_version': 1, 'destinations': [{
        'name': 'billing-pool',
        'purposes': ['execution'],
        'op_scope': {'execution': ['implement.quota-tight']},
        'capacity_command': ['/usr/bin/printf', '{"available":true,"reason":"ok"}'],
        'timeout_seconds': 5,
        'how_to': str(world.tmp / 'how-to.md'),
        'submit': {'command': 'worker submit'},
        'target': {'providerInstanceId': 'pool', 'driverKind': 'codex', 'model': 'gpt-6.2-sol'},
        'brief_token': '[pool-decision:<root_decision_id>]',
        'max_chain_failures': 1,
    }]}))
    return destinations


def route_to_pool(world, destinations, *extra):
    return world.route('implement.quota-tight', '--purpose', 'execution', '--destinations', destinations, *extra)


def test_metered_destination_without_allow_directive_is_withheld(tmp_path):
    world = test_route.World(tmp_path)
    destinations = destination_world(world, 'metered')

    decision = route_to_pool(world, destinations)

    assert decision['destination'] == 'billing-pool'
    assert decision['launch_ready'] is False
    assert decision['target'] is None
    assert decision['waiting']['state'] == 'metered_without_directive'


def test_metered_destination_uses_its_directive_not_fallback_filters(tmp_path):
    world = test_route.World(tmp_path)
    destinations = destination_world(world, 'metered')
    world.add_directive('pool-metered-ok', 'allow-metered', 'account=pool', 'op=implement.quota-tight')

    decision = route_to_pool(world, destinations, '--override', 'account=claude-api',
                             '--reason', 'Test destination authorization')

    assert decision['destination'] == 'billing-pool'
    assert any(row['filter'] == 'billing_not_subscription'
               for row in decision['routing']['final']['filters_bypassed'])
    assert decision['launch_ready'] is True
    assert decision['target']['providerInstanceId'] == 'pool'


def test_free_destination_is_launch_ready(tmp_path):
    world = test_route.World(tmp_path)
    destinations = destination_world(world, 'free')

    decision = route_to_pool(world, destinations)

    assert decision['destination'] == 'billing-pool'
    assert decision['launch_ready'] is True
    assert decision['target']['providerInstanceId'] == 'pool'


def test_unclassified_destination_is_withheld(tmp_path):
    world = test_route.World(tmp_path)
    destinations = destination_world(world, None)

    decision = route_to_pool(world, destinations)

    assert decision['destination'] == 'billing-pool'
    assert decision['launch_ready'] is False
    assert decision['target'] is None
    assert decision['waiting']['state'] == 'billing_unclassified'


def test_route_target_without_account_entry_is_advisory(tmp_path):
    world = test_route.World(tmp_path)
    world.accounts['accounts'].pop('claude-api')

    decision = world.route('implement.quota-tight', '--override', 'account=claude-api', '--reason', 'Test unknown billing')

    assert decision['launch_ready'] is False
    assert decision['target'] is None
    assert decision['waiting']['state'] == 'billing_unclassified'


def test_example_account_billing_classes_load():
    accounts, metadata = policy_decisions.route_inputs.read_accounts(ACCOUNT_FIXTURE)

    assert metadata['state'] == 'loaded'
    assert {name: entry['billing'] for name, entry in accounts.items()} == {
        'dot': 'free', 'muse': 'free', 'opencode': 'subscription',
        'claude-api-pi': 'metered', 'claude-api-dondo-pi': 'metered',
        'pi': 'metered', 'strata-pi': 'metered',
    }


def test_review_audit_dot_free_account_remains_launch_ready(tmp_path):
    world = test_route.World(tmp_path)
    codex = next(provider for provider in world.catalog['data']['providers'] if provider['instanceId'] == 'codex')
    world.catalog['data']['providers'].append(codex | {'instanceId': 'dot'})
    accounts, _ = policy_decisions.route_inputs.read_accounts(ACCOUNT_FIXTURE)
    world.accounts['accounts'] = {'dot': accounts['dot']}

    decision = world.route('review.audit', '--override', 'account=dot', '--reason', 'Test the free account')

    assert decision['launch_ready'] is True
    assert decision['target']['providerInstanceId'] == 'dot'
