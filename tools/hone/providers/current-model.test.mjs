import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { requireKnownCodexModel } from './provider.mjs';

test('every active Codex model of the registry can be named, and nothing unknown', () => {
  const { models } = JSON.parse(readFileSync(new URL('../models.json', import.meta.url)));
  const codex = Object.values(models).filter((m) => m.provider === 'codex' && m.status === 'active').map((m) => m.id);
  assert.ok(codex.some((id) => !id.startsWith('gpt-5.6')), 'the registry holds a model newer than GPT-5.6');
  for (const model of codex) assert.equal(requireKnownCodexModel(model), model);
  for (const model of ['gpt-6-sol', '--help', '', 'claude-opus-5-6']) assert.throws(() => requireKnownCodexModel(model), /does not know/);
});
