"""`route` puts unpushed work on a throwaway branch so the dot can build on it, and removes the branch when the job is decided.

The snapshot command is a fake script that logs each call; dot-snapshot has its own tests in dotfiles.
"""
import json
import subprocess

import pytest

from test_route import world  # noqa: F401  (fixture)
from test_route_destinations import build_entry, capacity, config

OPERATION = 'implement.oracle-bounded'


def git(repo, *args):
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True,
                   env={'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t', 'PATH': '/usr/bin:/bin'})


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A clone that is level with its remote, plus a fake dot-snapshot that logs its calls."""
    bare, repo = tmp_path / 'remote.git', tmp_path / 'work'
    subprocess.run(['git', 'init', '-q', '--bare', str(bare)], check=True)
    subprocess.run(['git', 'clone', '-q', str(bare), str(repo)], check=True, capture_output=True)
    (repo / 'a.txt').write_text('a\n')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', 'base')
    git(repo, 'push', '-q', 'origin', 'HEAD')
    git(repo, 'branch', '-q', '--set-upstream-to=origin/' + subprocess.run(['git', '-C', str(repo), 'branch', '--show-current'], capture_output=True, text=True).stdout.strip())
    log = tmp_path / 'snap.log'
    tool = tmp_path / 'snap.sh'
    tool.write_text('#!/bin/sh\necho "$@" >> "%s"\n'
                    'if [ "$1" = push ]; then echo \'{"repo":"tnunamak/proj","base_sha":"abc123","branch":"dalan/snap/\'"$3"\'"}\'; fi\n' % log)
    tool.chmod(0o755)
    monkeypatch.setenv('MODEL_POLICY_DOT_SNAPSHOT', str(tool))
    return repo, log


def calls(log):
    return log.read_text().splitlines() if log.exists() else []


def build(world, tmp_path, repo, record='snaptest-0001'):
    cfg = config(tmp_path, build_entry(tmp_path))
    return world.route(OPERATION, '--destinations', cfg, '--purpose', 'execution', '--proof-class', 'oracle', '--work-dir', repo, record=record)


def test_unpushed_work_routes_to_the_dot_on_a_snapshot_branch(world, tmp_path, work):
    repo, log = work
    (repo / 'new.txt').write_text('unpushed\n')
    out = build(world, tmp_path, repo)
    assert out['destination'] == 'dot'
    snapshot = out['launch_facts']['snapshot']
    assert snapshot['branch'].startswith('dalan/snap/') and snapshot['base_sha'] == 'abc123'
    assert out['launch_facts']['inputs'] == 'github'
    assert any(c.startswith('push --decision-id snaptest-0001') for c in calls(log))


def test_work_level_with_its_remote_needs_no_snapshot(world, tmp_path, work):
    repo, log = work
    out = build(world, tmp_path, repo)
    assert out['destination'] == 'dot' and 'snapshot' not in out['launch_facts'] and calls(log) == []


def test_a_job_that_does_not_go_to_the_dot_leaves_no_branch(world, tmp_path, work):
    repo, log = work
    (repo / 'new.txt').write_text('unpushed\n')
    world.route(OPERATION, '--destinations', config(tmp_path, build_entry(tmp_path)), '--purpose', 'execution', '--proof-class', 'oracle',
                '--work-dir', repo, '--sensitive', record='snaptest-0002')
    assert calls(log) == []


def test_close_deletes_the_snapshot_branch(world, tmp_path, work):
    repo, log = work
    (repo / 'new.txt').write_text('unpushed\n')
    build(world, tmp_path, repo)
    result, _ = world.cli('close', 'snaptest-0001', '--receipts', world.receipts, '--close-id', 'close-0001', '--outcome', 'accepted',
                          '--judged-by', 'parent', '--check', 'none')
    assert result.returncode == 0, result.stderr
    assert 'delete --decision-id snaptest-0001' in calls(log)


def test_a_repeated_launch_gets_its_first_answer_though_the_tree_moved_on(world, tmp_path, work):
    repo, log = work
    (repo / 'new.txt').write_text('unpushed\n')
    first = build(world, tmp_path, repo)
    for change in (None, 'more.txt'):
        if change:
            (repo / change).write_text('later\n')
        again = build(world, tmp_path, repo)
        assert again['replayed'] is True
        assert again['launch_facts'] == first['launch_facts'] and again['destination'] == first['destination']
    assert len([c for c in calls(log) if c.startswith('push')]) == 1
    result, _ = world.cli('route', OPERATION, *world.args(), '--record', '--decision-id', 'snaptest-0001', '--parent-model', 'pm',
                          '--parent-provider-instance', 'pp', '--parent-thread', 'pt', '--destinations', config(tmp_path, build_entry(tmp_path)),
                          '--purpose', 'execution', '--proof-class', 'oracle', '--work-dir', repo, '--inputs', 'local')
    assert result.returncode != 0 and 'changed inputs' in result.stderr
