// biome.mjs — the shared biome cognitive-complexity front-end for all collectors.
//
// The four PDPP instruments each wrote an identical one-rule biome config and ran the same
// lint; hone runs it ONCE per inventory and shares the flagged universe. maxAllowedComplexity=1
// so EVERY function is reported with its real score; consumers filter cc > profile cog_threshold.
import { execFileSync } from 'node:child_process';
import { writeFileSync, readFileSync, existsSync, readdirSync, mkdtempSync, rmSync } from 'node:fs';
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
 * Read a Biome report: every measured function as { absFile, line, col, cc }. A report that cannot be
 * read stops the run, so it never looks like "nothing found". A file that Biome could not read is
 * named on stderr and left out.
 */
export function parseBiomeReport(raw, cwd) {
  let report;
  try { report = JSON.parse(raw); }
  catch { throw new Error('Biome gave no readable JSON report'); }
  if (!Array.isArray(report?.diagnostics)) throw new Error('Biome gave a report without a list of diagnostics');
  const sources = new Map(), out = [];
  for (const d of report.diagnostics) {
    const path = d?.location?.path?.file || d?.location?.path;
    const cc = /complexity of (\d+)/.exec(d?.message || '')?.[1];
    if (!cc) {
      if (d?.severity === 'error' || d?.severity === 'fatal') {
        console.error(`hone: Biome could not read ${typeof path === 'string' ? path : 'a file'}; it is left out`);
      }
      continue;
    }
    const { line, column } = d.location?.start || {};
    if (typeof path !== 'string' || !(line > 0) || !(column >= 0)) throw new Error('Biome gave a complexity without its place in the source');
    const absFile = resolve(cwd, path);
    if (!sources.has(absFile)) sources.set(absFile, readFileSync(absFile, 'utf8').split(/\r\n|\n|\r/));
    // Biome counts an emoji as one column, JavaScript and TypeScript as two.
    const before = [...(sources.get(absFile)[line - 1] || '')].slice(0, Math.max(0, column - 1)).join('');
    out.push({ absFile, line, col: before.length + 1, cc: Number(cc) });
  }
  return out;
}

/** Run Biome's single rule over owned dirs and return all measured functions. */
export function biomeFlaggedUniverse(ctx, ownedDirs) {
  if (!ownedDirs.length) return [];
  const {text, cwd} = runBiome(ctx, ownedDirs.map(dir => join(ctx.repoRoot, dir)));
  return parseBiomeReport(text, cwd);
}
