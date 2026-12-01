// biome.mjs — the shared biome cognitive-complexity front-end for all collectors.
//
// The four PDPP instruments each wrote an identical one-rule biome config and ran the same
// lint; hone runs it ONCE per inventory and shares the flagged universe. maxAllowedComplexity=1
// so EVERY function is reported with its real score; consumers filter cc > profile cog_threshold.
import { execFileSync } from 'node:child_process';
import { writeFileSync, existsSync, readdirSync, mkdtempSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { isAbsolute, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { HONE_ROOT } from '../lib/profile.mjs';
import { walkSourceFiles } from '../lib/util.mjs';

const require = createRequire(import.meta.url);
const PINNED_BIOME = '@biomejs/biome@2.6.9';
const shellQuote = (value) => "'" + value.replaceAll("'", "'\\''") + "'";

function installedBiome() {
  const supplied = process.env.HONE_BIOME_PATH;
  if (supplied !== undefined) {
    if (!isAbsolute(supplied)) throw new Error('HONE_BIOME_PATH must be an absolute executable path');
    return supplied;
  }
  try { return require.resolve('@biomejs/biome/bin/biome'); }
  catch (error) { if (error.code !== 'MODULE_NOT_FOUND') throw error; }
}

/** Run both collectors with the same rule and tool-selection boundary. */
export function runBiome(ctx, paths) {
  const scratch = mkdtempSync(join(tmpdir(), 'hone-biome-'));
  try {
    const cfg = join(scratch, 'biome.json');
    writeFileSync(cfg, JSON.stringify({
      linter: { rules: { complexity: { noExcessiveCognitiveComplexity: { level: 'warn', options: { maxAllowedComplexity: 1 } } } } },
    }));
    const args = ['lint', `--config-path=${cfg}`, '--only=complexity/noExcessiveCognitiveComplexity',
      '--max-diagnostics=none', '--reporter=json', ...paths];
    const override = ctx.profile.commands?.biome;
    if (override && process.env.HONE_TRUST_REPO_BIOME === '1') {
      return { text: ctx.sh(`${override} ${args.map(shellQuote).join(' ')} 2>/dev/null`), cwd: ctx.repoRoot };
    }

    // Resolve and launch from Hone's installation. The analyzed paths are data arguments.
    const biome = installedBiome();
    const options = { cwd: HONE_ROOT, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, stdio: ['ignore', 'pipe', 'ignore'] };
    const text = biome ? execFileSync(biome, args, options) :
      execFileSync('npm', ['exec', '--yes', '--ignore-scripts', '--', PINNED_BIOME, ...args], options);
    return { text, cwd: HONE_ROOT };
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

const AUTO_EXCLUDED_DIRS = new Set([
  'node_modules', 'dist', 'build', 'out', 'coverage', 'vendor', 'tmp', 'fixtures', 'test', 'tests', '__tests__',
]);

/**
 * The dirs to analyze: profile analysis.owned_dirs, or (when empty) auto-detected top-level
 * dirs of the repo that contain at least one JS/TS source file.
 */
export function resolveOwnedDirs(ctx) {
  const conf = (ctx.profile.analysis?.owned_dirs || []).filter((d) => existsSync(join(ctx.repoRoot, d)));
  if (conf.length) return conf;
  if ((ctx.profile.analysis?.owned_dirs || []).length) return []; // configured dirs all missing → honest empty
  const dirs = [];
  for (const e of readdirSync(ctx.repoRoot, { withFileTypes: true })) {
    if (!e.isDirectory() || e.name.startsWith('.') || AUTO_EXCLUDED_DIRS.has(e.name)) continue;
    if (walkSourceFiles(join(ctx.repoRoot, e.name)).length) dirs.push(e.name);
  }
  return dirs.sort();
}

/**
 * Run biome's noExcessiveCognitiveComplexity over the owned dirs, JSON reporter, and return
 * raw diagnostics as [{ absFile, line, col, cc }] (unfiltered — every function's real score).
 */
export function biomeFlaggedUniverse(ctx, ownedDirs) {
  if (!ownedDirs.length) return [];
  const { text: raw, cwd } = runBiome(ctx, ownedDirs.map((dir) => join(ctx.repoRoot, dir)));
  let diags = [];
  try { diags = JSON.parse(raw).diagnostics || []; }
  catch {
    throw new Error(
      `biome produced unparseable output while analyzing ${ctx.repoRoot}. ` +
      `First 200 chars: ${raw.slice(0, 200)}`,
    );
  }
  const out = [];
  for (const d of diags) {
    const m = (d.message || '').match(/complexity of (\d+)/);
    if (!m) continue;
    const p = d.location?.path?.file || d.location?.path;
    const line = d.location?.start?.line, col = d.location?.start?.column;
    if (!p || !line) continue;
    // Resolve relative paths against the directory where Biome actually ran.
    const absFile = resolve(cwd, String(p));
    out.push({ absFile, line, col, cc: Number(m[1]) });
  }
  return out;
}
