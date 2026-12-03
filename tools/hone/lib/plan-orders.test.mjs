import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const hone = fileURLToPath(new URL('../hone', import.meta.url));

test('plan-orders self-test removes fixtures on exit', (t) => {
  const scratch = mkdtempSync(join(tmpdir(), 'plan-orders-test-'));
  t.after(() => rmSync(scratch, { recursive: true, force: true }));
  const result = spawnSync(process.execPath, [hone, 'plan-orders', '--self-test'], {
    encoding: 'utf8',
    env: { ...process.env, TMPDIR: scratch },
    // Inspect cleanup even when an assertion fails in the self-test.
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  assert.deepEqual(readdirSync(scratch), []);
  assert.equal(result.status, 0, result.stderr + result.stdout);
  assert.match(result.stdout, /0 failed/);
});
