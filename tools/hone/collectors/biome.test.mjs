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

test('malformed and unsuccessful reports are not an empty inventory', (t) => {
  const { repoRoot, env } = fixture(t); env('HONE_TRUST_REPO_BIOME', '1');
  const profile = {commands:{biome:'fixture-biome'}};
  for (const raw of ['not json', '{}', '{"diagnostics":{}}', '{"diagnostics":[null]}',
    '{"summary":{"errors":1},"diagnostics":[]}', '{"diagnostics":[{"severity":"error","message":"parse error"}]}',
    '{"diagnostics":[{"message":"complexity of 9"}]}']) {
    assert.throws(() => biomeFlaggedUniverse({repoRoot,profile,sh:()=>raw},['src']), /biome/i);
  }
  assert.deepEqual(biomeFlaggedUniverse({repoRoot,profile,sh:()=>'{"diagnostics":[]}'},['src']),[]);
});

test('scalar columns in current reports and legacy UTF-8 spans reach the same JS token', (t) => {
  const { repoRoot, source, env } = fixture(t); env('HONE_TRUST_REPO_BIOME', '1');
  const profile = {commands:{biome:'fixture-biome'}};
  const src = 'const emoji = "🐟"; function work(x) {}\n'; writeFileSync(source,src);
  const prefix = src.slice(0,src.indexOf('work'));
  for (const location of [{path:source,start:{line:1,column:[...prefix].length+1}},
    {path:source,span:[Buffer.byteLength(prefix),Buffer.byteLength(prefix)+4]}]) {
    const report = {diagnostics:[{severity:'warning',message:'complexity of 3',location}]};
    assert.deepEqual(biomeFlaggedUniverse({repoRoot,profile,sh:()=>JSON.stringify(report)},['src']),
      [{absFile:source,line:1,col:prefix.length+1,cc:3}]);
  }
});
