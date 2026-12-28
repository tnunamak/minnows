// biome.mjs — the shared biome cognitive-complexity front-end for all collectors.
//
// The four PDPP instruments each wrote an identical one-rule biome config and ran the same
// lint; hone runs it ONCE per inventory and shares the flagged universe. maxAllowedComplexity=1
// so EVERY function is reported with its real score; consumers filter cc > profile cog_threshold.
import { execFileSync } from 'node:child_process';
import { writeFileSync, readFileSync, existsSync, readdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { isAbsolute, join, relative, resolve, sep } from 'node:path';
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

/** Parse the measurement shared by inventory and per-file complexity recon. */
export function parseBiomeReport(raw, cwd, repoRoot) {
  let report;
  try { report = JSON.parse(raw); }
  catch { throw new Error('biome produced unparseable JSON'); }
  if (!report || !Array.isArray(report.diagnostics)) throw new Error('biome report requires a diagnostics array');
  if (report.summary?.errors > 0) throw new Error('biome analysis reported errors');
  const sources = new Map(), root = realpathSync(repoRoot), out = [];
  for (const d of report.diagnostics) {
    if (!d || typeof d !== 'object' || Array.isArray(d)) throw new Error('biome report contains a malformed diagnostic');
    if (d.severity === 'error' || d.severity === 'fatal') throw new Error('biome analysis reported an error diagnostic');
    const message = typeof d.message === 'string' ? d.message : typeof d.description === 'string' ? d.description : '';
    const m = message.match(/complexity of (\d+)/);
    if (!m) {
      if (d.category === 'lint/complexity/noExcessiveCognitiveComplexity') throw new Error('biome complexity diagnostic has no score');
      continue;
    }
    const path = d.location?.path?.file || d.location?.path;
    if (typeof path !== 'string' || !path) throw new Error('biome complexity diagnostic has no source path');
    const absFile = resolve(cwd, path), real = realpathSync(absFile), rel = relative(root, real);
    if (isAbsolute(rel) || rel === '..' || rel.startsWith('..' + sep)) throw new Error('biome diagnostic is outside the target repository');
    if (!sources.has(real)) sources.set(real, readFileSync(real, 'utf8'));
    const source = sources.get(real);
    let line = d.location?.start?.line, col = d.location?.start?.column;
    if (Number.isInteger(line) && line > 0 && Number.isInteger(col) && col >= 0) {
      // Biome 2.6 reports Unicode scalar columns; JS and TypeScript index UTF-16.
      const text = source.split('\n')[line - 1];
      if (text === undefined || col > [...text].length + 1) throw new Error('biome diagnostic source position is out of range');
      col = [...text].slice(0, Math.max(0, col - 1)).join('').length + 1;
    } else if (Number.isInteger(d.location?.span?.[0])) {
      const offset = d.location.span[0], bytes = Buffer.from(source);
      if (offset < 0 || offset > bytes.length) throw new Error('biome diagnostic byte span is out of range');
      const prefix = new TextDecoder('utf-8', {fatal:true}).decode(bytes.subarray(0, offset));
      const lines = prefix.split('\n'); line = lines.length; col = lines.at(-1).length + 1;
    } else throw new Error('biome complexity diagnostic has no source position');
    out.push({absFile, line, col, cc: Number(m[1])});
  }
  return out;
}

/** Run Biome's single rule over owned dirs and return all measured functions. */
export function biomeFlaggedUniverse(ctx, ownedDirs) {
  if (!ownedDirs.length) return [];
  const {text, cwd} = runBiome(ctx, ownedDirs.map(dir => join(ctx.repoRoot, dir)));
  return parseBiomeReport(text, cwd, ctx.repoRoot);
}
