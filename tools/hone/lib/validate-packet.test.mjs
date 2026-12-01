import assert from 'node:assert/strict';
import test from 'node:test';
import { basePacket } from './test-lane.mjs';
import { validatePacket } from './validate-packet.mjs';

test('packet, priority and reset timestamps require complete zoned instants', () => {
  const packetWithTime = (value) => basePacket({
    created: value,
    priority: { score: 1, computed: value, inputs: { mass: 1, churn: 1 } },
    resets: [{ at: value, from_status: 'blocked', reason: 'fixture' }],
  });
  for (const bad of ['2026-11-30T10:42:00not-a-date', '2026-11-30T10:42:00', '2026-13-30T10:42:00Z']) {
    const errors = validatePacket(packetWithTime(bad));
    for (const field of ['created', 'priority.computed', 'resets[0].at']) {
      assert.ok(errors.some((error) => error.startsWith(field + ':')), `${field} accepted ${bad}`);
    }
  }
  for (const good of ['2026-11-30T10:42:00Z', '2026-11-30T10:42:00.123-05:00', '2026-11-30T10:42:00+0000']) {
    assert.deepEqual(validatePacket(packetWithTime(good)), []);
  }
});

test('both packet and rung timeouts are bounded by the runner hard cap', () => {
  const packetWithTimeout = (timeout) => basePacket({
    rung_timeout_s: timeout,
    evidence_required: [{ rung: 'direct-test', command: 'node --test t.js', expect: 'exit 0', timeout_s: timeout }],
  });
  for (const bad of [0, 2701, Number.MAX_SAFE_INTEGER + 1]) {
    const errors = validatePacket(packetWithTimeout(bad));
    assert.ok(errors.some((error) => error.startsWith('rung_timeout_s:')), `packet accepted ${bad}`);
    assert.ok(errors.some((error) => error.startsWith('evidence_required[0].timeout_s:')), `rung accepted ${bad}`);
  }
  for (const good of [1, 2700]) assert.deepEqual(validatePacket(packetWithTimeout(good)), []);
});

test('exit-code evidence must return the test status after restoring', () => {
  const packetWithCommand = (command, expectCheck) => basePacket({
    evidence_required: [{ rung: 'red-then-green', command, expect: 'seeded red',
      ...(expectCheck ? { expect_check: expectCheck } : {}) }],
  });
  for (const command of [
    'node --test t.js; git checkout -- f',
    'node --test t.js; echo $?; git checkout -- f',
    'rc=0; node --test t.js; git checkout -- f; exit $rc',
    'node --test t.js; rc=$?; git checkout -- f; exit $other',
  ]) {
    assert.ok(validatePacket(packetWithCommand(command)).some((error) => /restore masks the test exit code/.test(error)), command);
    const check = { type: 'exit_code', value: 0 };
    assert.ok(validatePacket(packetWithCommand(command, check)).some((error) => /restore masks the test exit code/.test(error)), command);
  }
  for (const command of [
    'rc=0; node --test t.js || rc=1; git checkout -- f; exit "$rc"',
    'node --test t.js; st=$?; git checkout -- f; exit ${st}',
    'node --test t.js; st=$?; git checkout -- f || exit $?; exit $st',
  ]) {
    assert.deepEqual(validatePacket(packetWithCommand(command)), [], command);
  }
  const warnings = [];
  const packet = packetWithCommand('node --test t.js; git checkout -- f', { type: 'failing_test_named', value: 'expected failure' });
  assert.deepEqual(validatePacket(packet, { warn: (warning) => warnings.push(warning) }), []);
  assert.ok(warnings.some((warning) => /restore masks the test exit code/.test(warning)));
});
