import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';

const source = readFileSync(new URL('./work.mjs', import.meta.url), 'utf8');
const packetLock = source.slice(source.indexOf('function pidAlive('),
  source.indexOf('// ---------------------------------------------------------------- shared engine spine'));
const waitArray = new Int32Array(new SharedArrayBuffer(4));

function writeModule(root) {
  const path = join(root, 'lock.mjs');
  writeFileSync(path, [
    "import { closeSync, existsSync, fstatSync, linkSync, mkdirSync, openSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';",
    "import { randomUUID } from 'node:crypto';",
    "import { join } from 'node:path';",
    'const ensureSelfIgnoredDir = dir => mkdirSync(dir, { recursive: true });',
    packetLock,
  ].join('\n'));
  return path;
}

function waitFor(file) {
  const stop = Date.now() + 5000;
  while (!existsSync(file)) {
    if (Date.now() > stop) throw Error('child did not write ' + file);
    Atomics.wait(waitArray, 0, 0, 5);
  }
}

async function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'hone-lock-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, 'quality', 'packets'), { recursive: true });
  mkdirSync(join(root, 'quality', '.locks'));
  const path = join(root, 'quality', '.locks', 'packet.lock');
  const module = writeModule(root);
  const childFile = join(root, 'child.mjs');
  writeFileSync(childFile, [
    "import { existsSync, writeFileSync } from 'node:fs';",
    "import { acquireWorkLock } from './lock.mjs';",
    'const [root, result, barrier] = process.argv.slice(2);',
    'const wait = new Int32Array(new SharedArrayBuffer(4));',
    'if (barrier) while (!existsSync(barrier)) Atomics.wait(wait, 0, 0, 5);',
    "const held = acquireWorkLock(root, 'packet');",
    "writeFileSync(result + '.tmp', JSON.stringify({ ok: held.ok, pid: process.pid }));",
    "const { renameSync } = await import('node:fs');",
    "renameSync(result + '.tmp', result);",
    'setTimeout(() => {}, 15000);',
  ].join('\n'));
  return {
    root, path, childFile,
    ...await import(pathToFileURL(module)),
  };
}

const dead = () => JSON.stringify({ pid: 2147483647, started: 'fixture' });
const who = file => JSON.parse(readFileSync(file, 'utf8'));
function start(f, result, barrier) {
  return spawn(process.execPath, [f.childFile, f.root, result, ...(barrier ? [barrier] : [])], { stdio: 'ignore' });
}

test('a dead-holder lock can be replaced once', async t => {
  const f = await fixture(t);
  writeFileSync(f.path, dead());
  const a = f.acquireWorkLock(f.root, 'packet');
  assert.equal(a.ok, true);
  assert.equal(a.brokeStale, true);
  assert.equal(who(f.path).pid, process.pid);
  assert.equal(f.acquireWorkLock(f.root, 'packet').ok, false);
  a.release();
  assert.equal(existsSync(f.path), false);
});

test('a live holder is refused and unchanged', async t => {
  const f = await fixture(t);
  const lock = JSON.stringify({ pid: process.pid, started: 'fixture' });
  writeFileSync(f.path, lock);
  assert.equal(f.acquireWorkLock(f.root, 'packet').ok, false);
  assert.equal(readFileSync(f.path, 'utf8'), lock);
});

test('a previously unparseable lock can be taken over', async t => {
  const f = await fixture(t);
  writeFileSync(f.path, 'not json');
  const a = f.acquireWorkLock(f.root, 'packet');
  assert.equal(a.ok, true);
  assert.equal(a.brokeStale, true);
  a.release();
});

test('a stale observer never deletes a live replacement or lets a third contender take the gap', async t => {
  const f = await fixture(t);
  writeFileSync(f.path, dead());
  const ready = join(f.root, 'winner');
  let child, third, thirdRan = false;
  try {
    const b = f.acquireWorkLock(f.root, 'packet', undefined, {
      afterRead() {
        child = start(f, ready);
        waitFor(ready);
        assert.equal(who(ready).ok, true);
        assert.equal(who(f.path).pid, child.pid);
      },
      afterMove() {
        thirdRan = true;
        const result = join(f.root, 'third');
        third = start(f, result);
        waitFor(result);
        assert.equal(who(result).ok, false);
      },
    });
    assert.equal(b.ok, false);
    assert.equal(thirdRan, true);
    assert.equal(who(f.path).pid, child.pid);
  } finally {
    child?.kill();
    third?.kill();
  }
});

test('twenty two-process races each have one winner', async t => {
  const f = await fixture(t);
  for (let i = 0; i < 20; i++) {
    writeFileSync(f.path, dead());
    const outputs = [0, 1].map(n => join(f.root, 'out-' + i + '-' + n));
    const go = join(f.root, 'go-' + i);
    const children = outputs.map(out => start(f, out, go));
    try {
      writeFileSync(go, 'go');
      outputs.forEach(waitFor);
      const winners = outputs.map(who).filter(r => r.ok);
      assert.equal(winners.length, 1, 'race ' + i);
      assert.equal(who(f.path).pid, winners[0].pid);
    } finally {
      children.forEach(p => p.kill());
    }
  }
});
