import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { biomeFlaggedUniverse } from './biome.mjs';
import { HONE_ROOT } from '../lib/profile.mjs';

function fixture(t) {
  const scratch = mkdtempSync(join(tmpdir(), 'hone-biome-test-'));
  t.after(() => rmSync(scratch, { recursive: true, force: true }));
  const repoRoot = join(scratch, "target's repo");
  mkdirSync(join(repoRoot, 'src'), { recursive: true });
  const source = join(repoRoot, 'src', 'a.js');
  writeFileSync(source, 'function work() {}\n');
  const diagnostic = (file) => ({
    diagnostics: [{ message: 'complexity of 9', location: { path: file, start: { line: 1, column: 1 } } }],
  });
  const biome = join(scratch, 'trusted-biome');
  writeFileSync(biome,
    `#!${process.execPath}\nprocess.stdout.write(${JSON.stringify(JSON.stringify(diagnostic(source)))});\n`,
    { mode: 0o700 });
  const env = (key, value) => {
    const original = process.env[key];
    t.after(() => {
      if (original === undefined) delete process.env[key];
      else process.env[key] = original;
    });
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  };
  env('HONE_BIOME_PATH', biome);
  return { scratch, repoRoot, source, diagnostic, env };
}

test('default analyzer runs a caller-selected executable outside the target shell', (t) => {
  const { repoRoot, source, env } = fixture(t);
  env('HONE_TRUST_REPO_BIOME', undefined);
  const sh = () => assert.fail('default analyzer reached target command resolution');
  for (const profile of [{}, { commands: { biome: 'node ./project-biome.mjs' } }]) {
    assert.deepEqual(biomeFlaggedUniverse({ repoRoot, profile, sh }, []), []);
    assert.deepEqual(biomeFlaggedUniverse({ repoRoot, profile, sh }, ['src']),
      [{ absFile: source, line: 1, col: 1, cc: 9 }]);
  }
});

test('caller opt-in honors an explicit repository Biome command', (t) => {
  const { repoRoot, source, diagnostic, env } = fixture(t);
  env('HONE_TRUST_REPO_BIOME', '1');
  const sh = (command) => {
    assert.match(command, /^node \.\/project-biome\.mjs 'lint' /);
    return JSON.stringify(diagnostic('src/a.js'));
  };
  const profile = { commands: { biome: 'node ./project-biome.mjs' } };
  assert.deepEqual(biomeFlaggedUniverse({ repoRoot, profile, sh }, ['src']), [{ absFile: source, line: 1, col: 1, cc: 9 }]);
});

test('pinned fallback resolves from Hone and receives target paths as arguments', (t) => {
  const require = createRequire(import.meta.url);
  try {
    require.resolve('@biomejs/biome/bin/biome');
    t.skip('a trusted installation takes precedence over the fallback');
    return;
  } catch (error) {
    if (error.code !== 'MODULE_NOT_FOUND') throw error;
  }

  const { scratch, repoRoot, source, diagnostic, env } = fixture(t);
  delete process.env.HONE_BIOME_PATH; // fixture teardown restores the original value
  env('HONE_TRUST_REPO_BIOME', undefined);
  const npm = join(scratch, 'bin', 'npm');
  mkdirSync(dirname(npm));
  const capture = join(scratch, 'invocation.json');
  writeFileSync(npm, `#!${process.execPath}
const fs = require('node:fs');
fs.writeFileSync(${JSON.stringify(capture)}, JSON.stringify({ cwd: process.cwd(), args: process.argv.slice(2) }));
process.stdout.write(${JSON.stringify(JSON.stringify(diagnostic(source)))});
`, { mode: 0o700 });
  env('PATH', `${dirname(npm)}:${process.env.PATH}`);

  assert.deepEqual(biomeFlaggedUniverse({ repoRoot, profile: {} }, ['src']),
    [{ absFile: source, line: 1, col: 1, cc: 9 }]);
  const { cwd, args } = JSON.parse(readFileSync(capture, 'utf8'));
  assert.equal(cwd, HONE_ROOT);
  assert.deepEqual(args.slice(0, 6), ['exec', '--yes', '--ignore-scripts', '--', '@biomejs/biome@2.6.9', 'lint']);
  assert.equal(args.at(-1), join(repoRoot, 'src'));
});

test('a report that cannot be read is not an empty inventory', (t) => {
  const { repoRoot, env } = fixture(t); env('HONE_TRUST_REPO_BIOME', '1');
  const profile = { commands: { biome: 'fixture-biome' } };
  for (const raw of ['not json', '{}', '{"diagnostics":{}}', '{"diagnostics":[{"message":"complexity of 9"}]}']) {
    assert.throws(() => biomeFlaggedUniverse({ repoRoot, profile, sh: () => raw }, ['src']), /Biome gave/);
  }
  assert.deepEqual(biomeFlaggedUniverse({ repoRoot, profile, sh: () => '{"diagnostics":[]}' }, ['src']), []);
});

test('a file that Biome cannot read is named and does not hide the others', (t) => {
  const { repoRoot, source, diagnostic, env } = fixture(t); env('HONE_TRUST_REPO_BIOME', '1');
  const said = t.mock.method(console, 'error', () => {});
  const report = diagnostic(source);
  report.summary = { errors: 1 };
  report.diagnostics.unshift({ severity: 'error', category: 'internalError/fs', message: 'not UTF-8', location: { path: 'src/latin1.js' } });
  const found = biomeFlaggedUniverse({ repoRoot, profile: { commands: { biome: 'fixture-biome' } }, sh: () => JSON.stringify(report) }, ['src']);
  assert.deepEqual(found.map((f) => f.cc), [9]);
  assert.match(said.mock.calls[0].arguments[0], /src\/latin1\.js/);
});

test('a column behind an emoji reaches the same name in JavaScript, whatever the line ends', (t) => {
  const { repoRoot, source, env } = fixture(t); env('HONE_TRUST_REPO_BIOME', '1');
  for (const end of ['\n', '\r\n', '\r']) {
    const text = 'const emoji = "🐟"; function work(x) {}';
    writeFileSync(source, `// first${end}${text}${end}`);
    const before = text.slice(0, text.indexOf('work'));
    const report = { diagnostics: [{ severity: 'warning', message: 'complexity of 3', location: { path: source, start: { line: 2, column: [...before].length + 1 } } }] };
    assert.deepEqual(biomeFlaggedUniverse({ repoRoot, profile: { commands: { biome: 'fixture-biome' } }, sh: () => JSON.stringify(report) }, ['src']),
      [{ absFile: source, line: 2, col: before.length + 1, cc: 3 }]);
  }
});
