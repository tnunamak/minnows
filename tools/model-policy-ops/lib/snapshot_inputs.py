"""Unpushed work as a dot input: `route` puts a working tree on a throwaway branch, `close` removes it.

The dot builds on pushed code. Work that exists only in a local tree never reaches it, so route calls `dot-snapshot`
(dotfiles `ai/fleet/util/dot-snapshot`, which scans for secrets and refuses protected branches) and records the branch
in the launch facts. The branch is deleted when the job is decided: at once when route does not choose the dot, else at `close`.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path


def tool():
    """The dot-snapshot command: MODEL_POLICY_DOT_SNAPSHOT, else dot-snapshot on PATH; None when neither exists."""
    return os.environ.get('MODEL_POLICY_DOT_SNAPSHOT') or shutil.which('dot-snapshot')


def is_unpushed(repo):
    """True when the tree has changes, or commits that no upstream has. None when `repo` is not a git work tree."""
    def git(*args):
        return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    if git('rev-parse', '--is-inside-work-tree').stdout.strip() != 'true':
        return None
    if git('status', '--porcelain').stdout.strip():
        return True
    ahead = git('rev-list', '--count', '@{upstream}..HEAD')
    return ahead.returncode != 0 or int(ahead.stdout.strip() or 0) > 0


def push(repo, decision_id):
    """The snapshot ({repo, base_sha, branch}) of `repo`, or None when the tool is missing or refuses."""
    exe = tool()
    if not exe:
        return None
    r = subprocess.run([exe, 'push', '--decision-id', decision_id, '--repo', str(repo)], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    try:
        snapshot = json.loads(r.stdout)
    except ValueError:
        return None
    return snapshot if str(snapshot.get('branch', '')).startswith('dalan/snap/') else None


def delete(decision_id):
    """Remove the branch; failures are left for `dot-snapshot cleanup`, which deletes any older than three days."""
    exe = tool()
    if exe:
        subprocess.run([exe, 'delete', '--decision-id', decision_id], capture_output=True, text=True)


def as_recorded(facts, recorded):
    """The launch facts of a repeated call without --inputs, with what `resolve` found out the first time.

    The answer belongs to the first call: the tree may have changed since, and asking git again could push a second branch."""
    found = {key: recorded[key] for key in ('inputs', 'snapshot') if key in (recorded or {})}
    return (facts or {'schema_version': 1}) | found if found else facts


def resolve(args, decision_id, facts, dest_entries, eligible):
    """The launch facts with `inputs` filled from git state when the caller gave none.

    Level with its remote: inputs github. Unpushed and the dot may take it: snapshot, then github plus a `snapshot` fact.
    Unpushed otherwise (or the snapshot is refused): local. Not a git tree: unchanged."""
    if args.inputs is not None:
        return facts
    repo = Path(args.work_dir or os.environ.get('MODEL_POLICY_WORK_DIR') or os.getcwd())
    unpushed = is_unpushed(repo)
    if unpushed is None:
        return facts
    facts = dict(facts or {'schema_version': 1})
    if not unpushed:
        return facts | {'inputs': 'github'}
    may_take = (args.record and not args.now and not args.sensitive and not args.urgent and eligible and dest_entries)
    snapshot = push(repo, decision_id) if may_take else None
    if snapshot is None:
        return facts | {'inputs': 'local'}
    return facts | {'inputs': 'github', 'snapshot': snapshot}
