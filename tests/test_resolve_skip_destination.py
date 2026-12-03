"""Exercise explicit resolve skips through the actual CLI and pinned routing fixtures."""
import json

import pytest

from test_route_destinations import OP, capacity, config, entry, ran, route
from test_route import world  # noqa: F401  (pytest fixture)


@pytest.mark.parametrize('op,purpose', [(OP, 'review'), ('implement.standard', 'execution')])
def test_resolve_other_requires_and_records_reason_without_probing(world, tmp_path, op, purpose):
    cfg = config(tmp_path, entry(capacity(tmp_path, 'cap'), purposes=[purpose]))
    flags = ('--destinations', cfg, '--purpose', purpose, '--skip-destination', 'other',
             '--skip-destination', 'other')
    for reason in ((), ('--reason', '   ')):
        result, _ = world.cli('resolve', op, *world.args(), *flags, *reason)
        assert result.returncode == 1, result.stdout
        assert '--skip-destination requires --reason' in result.stderr
    result, out = world.cli('resolve', op, *world.args(), *flags, '--reason', 'operator needs it here')
    assert result.returncode == 0, result.stderr
    assert out['request']['skip_destination'] == ['other']
    assert out['request']['reason'] == 'operator needs it here'
    assert out['destination_skip']['destinations'] == [{'name': 'worker', 'listed_for_purpose': True}]
    assert 'destination' not in out
    assert not ran(tmp_path, 'cap')


def test_plain_eligible_resolve_has_no_skip_key_and_keeps_routing_metadata(world, tmp_path):
    cfg = config(tmp_path, entry(capacity(tmp_path, 'cap')))
    result, out = world.cli('resolve', OP, *world.args(), '--destinations', cfg, '--purpose', 'review')
    assert result.returncode == 0, result.stderr
    assert 'skip_destination' not in out['request']
    assert 'destinations_sha256' in out['request']
    assert 'resolve_destination' in out


def test_route_explicit_skip_remains_parent_decline(world, tmp_path):
    cfg = config(tmp_path, entry(capacity(tmp_path, 'cap')))
    out = route(world, cfg, '--purpose', 'review', '--skip-destination', 'other', '--reason', 'operator decision')
    assert out['request']['skip_destination'] == ['other']
    assert out['routing']['destination']['fallback']['source'] == 'parent'
    assert not ran(tmp_path, 'cap')


def test_resolve_replays_fresh_and_legacy_empty_skip_receipts_without_rewriting(world, tmp_path):
    cfg = config(tmp_path, entry(capacity(tmp_path, 'cap')))
    flags = ('--destinations', cfg, '--purpose', 'review', '--record', '--decision-id', 'resolve-replay',
             '--parent-model', 'pm', '--parent-provider-instance', 'pp', '--parent-thread', 'pt')
    result, first = world.cli('resolve', OP, *world.args(), *flags)
    assert result.returncode == 0, result.stderr
    assert 'skip_destination' not in first['request']
    original = world.receipts.read_bytes()
    result, again = world.cli('resolve', OP, *world.args(), *flags)
    assert result.returncode == 0, result.stderr
    assert again['replayed'] is True
    assert world.receipts.read_bytes() == original
    legacy = json.loads(original.splitlines()[0])
    legacy['request']['skip_destination'] = []
    world.receipts.write_text(json.dumps(legacy) + '\n')
    old_spelling = world.receipts.read_bytes()
    result, again = world.cli('resolve', OP, *world.args(), *flags)
    assert result.returncode == 0, result.stderr
    assert again['replayed'] is True and again['request']['skip_destination'] == []
    assert world.receipts.read_bytes() == old_spelling
    result, _ = world.cli('resolve', OP, *world.args(), *flags,
                          '--skip-destination', 'other', '--reason', 'changed intent')
    assert result.returncode != 0
    assert world.receipts.read_bytes() == old_spelling
    assert not ran(tmp_path, 'cap')
