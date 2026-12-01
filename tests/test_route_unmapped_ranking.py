"""Route around an unclassified account without weakening billing authorization."""
import pytest
import test_route


OP = 'implement.quota-tight'
UNMAPPED = 'claude-api'


@pytest.mark.parametrize('mapped, allow, subscription, expected', [
    (False, True, True, 'subscription'),
    (False, False, True, 'subscription'),
    (False, True, False, None),
    (True, True, True, UNMAPPED),
])
def test_unclassified_accounts_cannot_win_ranking(tmp_path, mapped, allow, subscription, expected):
    world = test_route.World(tmp_path)
    if not mapped:
        world.accounts['accounts'].pop(UNMAPPED)
    if not subscription:
        world.catalog['data']['providers'][:] = [
            provider for provider in world.catalog['data']['providers']
            if provider['instanceId'] == UNMAPPED
        ]
    # Make the competing account win whenever it is actually eligible.
    world.add_directive('prefer-claude', 'prefer', 'account=claude-api', f'op={OP}')
    if allow:
        world.add_directive('allow-claude', 'allow-metered', 'account=claude-api', f'op={OP}')

    decision = world.route(OP)
    if expected is None:
        assert decision['target'] is None
        assert decision['waiting']['state'] == 'billing_unclassified'
        assert decision['launch_ready'] is False
    elif expected == 'subscription':
        # Any classified subscription account may win; the unclassified one must not.
        assert decision['target'] is not None
        chosen = decision['target']['providerInstanceId']
        assert chosen != UNMAPPED
        assert world.accounts['accounts'][chosen]['billing'] == 'subscription'
    else:
        assert decision['target'] is not None
        assert decision['target']['providerInstanceId'] == expected
