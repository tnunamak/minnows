"""Offline regressions for the capacity probe's I/O and cleanup boundaries."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def destinations(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / 'tools/model-policy-ops/lib'))
    import destinations
    return destinations


def test_post_spawn_read_error_reports_unavailable_and_reaps(destinations, monkeypatch):
    process = Mock(pid=123, returncode=-9)
    kill_group = Mock()
    monkeypatch.setattr(destinations.subprocess, 'Popen', lambda *_args, **_kwargs: process)
    monkeypatch.setattr(destinations.os, 'killpg', kill_group)
    monkeypatch.setattr(destinations, 'read_limited', Mock(side_effect=OSError('fixture pipe read failed')))

    assert destinations.probe({'capacity_command': ['/fixture/probe'], 'timeout_seconds': 1}) == {
        'available': False, 'reason': 'capacity_probe_error: os_error'}
    kill_group.assert_called_once()
    process.stdout.close.assert_called_once_with()
    process.wait.assert_called_once_with(timeout=destinations.KILL_GRACE)


def test_cleanup_releases_pipe_and_waits_even_if_both_kills_fail(destinations, monkeypatch):
    process = Mock(pid=123)
    process.kill.side_effect = PermissionError('fixture cannot kill process')
    monkeypatch.setattr(destinations.os, 'killpg', Mock(side_effect=PermissionError('fixture cannot kill group')))

    with pytest.raises(PermissionError, match='fixture cannot kill process') as error:
        destinations.stop(process)
    assert 'fixture cannot kill group' in str(error.value.__context__)
    process.stdout.close.assert_called_once_with()
    process.wait.assert_called_once_with(timeout=destinations.KILL_GRACE)


@pytest.mark.parametrize('invalid', [True, False, 1.0, 2.0])
def test_schema_version_requires_json_integer(destinations, tmp_path, invalid):
    path = tmp_path / 'destinations.json'
    path.write_text(json.dumps({'schema_version': invalid, 'destinations': []}))
    with pytest.raises(ValueError, match='schema_version 1 or 2'):
        destinations.read_destinations(path)
    for version in (1, 2):
        path.write_text(json.dumps({'schema_version': version, 'destinations': []}))
        entries, metadata = destinations.read_destinations(path)
        assert entries == [] and metadata['state'] == 'loaded'
