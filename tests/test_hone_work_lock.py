import json
import subprocess
from pathlib import Path

WORK = Path(__file__).resolve().parents[1] / "tools/hone/lib/work.mjs"

SCRIPT = r"""
import { spawnSync } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
const [work, repo, scenario] = process.argv.slice(1);
const { acquireWorkLock } = await import(pathToFileURL(work));
mkdirSync(join(repo, 'quality', 'packets'), { recursive: true });
const dir = join(repo, 'quality', '.locks');
mkdirSync(dir, { recursive: true });
const path = join(dir, 'packet.lock');
const dead = spawnSync(process.execPath, ['-e', '0']);
if (dead.status !== 0) throw new Error('dead pid fixture failed');
const set = (pid, nonce) => writeFileSync(path, JSON.stringify({ pid, nonce }));
const logs = [];
const log = message => logs.push(message);
let lock, contender;
if (scenario === 'release') {
  lock = acquireWorkLock(repo, 'packet', log);
  set(dead.pid, 'replacement');
  lock.release();
} else {
  set(scenario === 'live' ? process.pid : dead.pid, 'fixture');
  lock = acquireWorkLock(repo, 'packet', log, {
    afterObserveStale() {
      if (scenario === 'changed') set(process.pid, 'replacement');
      if (scenario === 'competing') contender = acquireWorkLock(repo, 'packet', log);
    },
  });
}
const holder = JSON.parse(readFileSync(path, 'utf8'));
console.log(JSON.stringify({ ok: lock.ok, brokeStale: lock.brokeStale ?? false,
  reason: lock.reason ?? '', contender: contender?.ok,
  isCurrent: holder.pid === process.pid, holder, logs }));
"""


def run_fixture(tmp_path, scenario):
    result = subprocess.run(
        ["node", "--input-type=module", "-e", SCRIPT, str(WORK), str(tmp_path), scenario],
        capture_output=True, text=True, check=True, timeout=15,
    )
    return json.loads(result.stdout.splitlines()[-1])


def test_stale_holder_is_logged_and_recovered(tmp_path):
    result = run_fixture(tmp_path, "stale")
    assert result["ok"] and result["brokeStale"] and result["isCurrent"]
    assert any("breaking STALE lock" in it for it in result["logs"])


def test_replacing_holder_between_observation_and_removal_stays(tmp_path):
    result = run_fixture(tmp_path, "changed")
    assert not result["ok"] and result["isCurrent"]
    assert result["holder"]["nonce"] == "replacement"


def test_live_holder_is_refused(tmp_path):
    result = run_fixture(tmp_path, "live")
    assert not result["ok"] and result["isCurrent"] and "LOCKED" in result["reason"]


def test_release_leaves_another_holders_file_alone(tmp_path):
    result = run_fixture(tmp_path, "release")
    assert result["ok"] and not result["isCurrent"]
    assert result["holder"]["nonce"] == "replacement"


def test_recovery_is_fenced_against_another_cooperating_run(tmp_path):
    result = run_fixture(tmp_path, "competing")
    assert result["ok"] and result["brokeStale"]
    assert result["contender"] is False
