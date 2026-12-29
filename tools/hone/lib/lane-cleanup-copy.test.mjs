import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as lane from './lane.mjs';

test('blocked land wording distinguishes failed cleanup', () => {
  const copy = lane.cleanupCopy;
  assert.equal(typeof copy, 'function');
  for (const kind of ['certified', 'single', 'batch']) {
    const failed = copy(kind, 'fixture', false);
    assert.match(failed.lesson, /manual cleanup required/);
    assert.match(failed.remaining, /cleanup not confirmed/);
    assert.doesNotMatch(failed.lesson + failed.remaining, /reset|changes reverted|this one reverted/);
    const restored = copy(kind, 'fixture', true);
    assert.match(restored.remaining, /reverted/);
    assert.match(restored.lesson, /reset/);
  }
});

test('catalog note matches existing 0.4.1 registered rows; historical models retained', () => {
  const root = new URL('../../../data/decision-model-catalog/', import.meta.url);
  const doc = JSON.parse(readFileSync(new URL('performance/jev-decision-index-0-3-headline-2026-10-06.json', root)));
  const metrics = JSON.parse(readFileSync(new URL('metrics.json', root)));
  const updated = doc.scores.filter(r => r.snapshot_id.includes('0.4.1'));
  const historical = doc.scores.filter(r => r.snapshot_id.includes('0.3-'));
  const registry = new Map(metrics.metrics.map(r => [r.id, r.suite_version]));
  assert.equal(updated.length, 902);
  assert.equal(new Set(updated.map(r => r.model)).size, 60);
  assert.ok(updated.every(r => r.metric_id.startsWith('di04-') && registry.get(r.metric_id) === '0.4.1 (release-v4)'));
  assert.equal(new Set(historical.map(r => r.model)).size, 52);
  assert.ok(historical.every(r => r.metric_id.startsWith('di03-')));
  assert.match(doc.notes, /metric_id keys use di04-/);
  assert.doesNotMatch(doc.notes, /registry needs a follow-up pass/);
});

test('verdict confidence accepts JSON numbers and null', () => {
  const parse = confidence => lane.parseVerdictInput(JSON.stringify({
    verdict: 'PASS', reasoning: 'Fixture', judge: { provider: 'fixture' }, confidence,
  }));
  for (const value of [false, true, '', '0.9']) {
    assert.ok(parse(value).errors.some(error => /confidence/.test(error)), JSON.stringify(value));
  }
  for (const value of [0, 0.9, 1, null]) {
    assert.equal(parse(value).verdict.confidence, value);
  }
});
