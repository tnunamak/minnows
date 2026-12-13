import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { agendaCurrentPath, agendaGenerationPath, agendaJsonPath, readAgendaArtifacts } from './agenda-consume.mjs';

function fixture(t) {
  const repo = mkdtempSync(join(tmpdir(), 'hone-agenda-consume-'));
  t.after(() => rmSync(repo, { recursive: true, force: true }));
  const pointer = agendaCurrentPath(repo);
  mkdirSync(dirname(pointer), { recursive: true });
  const legacy = { items: [{ id: 'legacy' }] };
  writeFileSync(agendaJsonPath(repo), JSON.stringify(legacy));
  return { repo, pointer, legacy };
}

for (const kind of ['file', 'directory']) {
  test(`a current pointer that is a ${kind} reads legacy artifacts and reports the bad pointer once`, t => {
    const { repo, pointer, legacy } = fixture(t);
    if (kind === 'file') writeFileSync(pointer, 'not a symlink');
    else mkdirSync(pointer);

    const notes = [];
    assert.equal(agendaGenerationPath(repo, notes), null);
    assert.equal(notes.length, 1);
    assert.ok(notes[0].includes(pointer));
    assert.match(notes[0], /symlink/i);

    const artifacts = readAgendaArtifacts(repo);
    assert.deepEqual(artifacts.agenda, legacy);
    assert.deepEqual(artifacts.errors, notes);
  });
}

test('a missing current pointer silently keeps the legacy read', t => {
  const { repo, legacy } = fixture(t);
  const notes = [];
  assert.equal(agendaGenerationPath(repo, notes), null);
  assert.deepEqual(notes, []);
  const artifacts = readAgendaArtifacts(repo);
  assert.deepEqual(artifacts.agenda, legacy);
  assert.deepEqual(artifacts.errors, []);
});

test('a filesystem error other than ENOENT or EINVAL still propagates', t => {
  const { repo, pointer } = fixture(t);
  rmSync(dirname(pointer), { recursive: true });
  writeFileSync(dirname(pointer), 'not a directory');
  const notes = [];
  assert.throws(() => agendaGenerationPath(repo, notes), { code: 'ENOTDIR' });
  assert.throws(() => readAgendaArtifacts(repo), { code: 'ENOTDIR' });
  assert.deepEqual(notes, []);
});

test('a valid relative current symlink still selects its generation', t => {
  const { repo, pointer } = fixture(t);
  const generation = join(dirname(pointer), 'gen-1');
  mkdirSync(generation);
  const agenda = { items: [{ id: 'published' }] };
  writeFileSync(join(generation, 'AGENDA.json'), JSON.stringify(agenda));
  symlinkSync('gen-1', pointer, 'dir');

  assert.equal(agendaGenerationPath(repo), generation);
  const artifacts = readAgendaArtifacts(repo);
  assert.deepEqual(artifacts.agenda, agenda);
  assert.deepEqual(artifacts.errors, []);
});
