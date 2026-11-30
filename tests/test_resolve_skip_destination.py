"""Explicit skip reasons are recorded without probing the available destination."""

def test_resolve_records_explicit_skip(one):
    from test_route_destinations import OP
    result, out = one.cli('resolve', OP, *one.args(), '--destinations', one.cfg,
                          '--purpose', 'review', '--decision-id', 'resolved-skip',
                          '--skip-destination', 'other', '--reason', 'local files')
    assert result.returncode == 0, result.stderr
    assert out['request']['skip_destination'] == ['other']
    assert out['request']['reason'] == 'local files'
    assert out['destination_skip']['destinations'][0]['listed_for_purpose'] is True

def test_skip_without_reason_is_refused(one):
    from test_route_destinations import OP
    result, _ = one.cli('resolve', OP, *one.args(), '--destinations', one.cfg,
                        '--purpose', 'review', '--skip-destination', 'other')
    assert result.returncode != 0
    assert '--reason' in result.stderr

def test_plain_resolve_omits_skip_field(one):
    from test_route_destinations import OP
    result, out = one.cli('resolve', OP, *one.args(), '--destinations', one.cfg,
                          '--purpose', 'review', '--decision-id', 'plain-resolve')
    assert result.returncode == 0, result.stderr
    assert 'skip_destination' not in out['request']

def test_route_still_records_skip(one):
    from test_route_destinations import OP, route
    out = route(one, one.cfg, '--purpose', 'review',
                '--skip-destination', 'other', '--reason', 'local files')
    assert out['request']['skip_destination'] == ['other']
    assert out['request']['reason'] == 'local files'

from test_route_destinations import one, world  # noqa: E402,F401  (shared pytest fixtures)
