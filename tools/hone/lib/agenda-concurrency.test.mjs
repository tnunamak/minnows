// Offline cross-process regression for agenda admission.
import assert from 'node:assert/strict';
import { execSync, spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { readAgendaArtifacts } from './agenda-consume.mjs';
import { stringifyYaml } from './yaml.mjs';

function seedInventory(root) {
  const inv = join(root, 'quality', 'inventory');
  mkdirSync(inv, { recursive: true });
  writeFileSync(join(inv, 'meta.json'), JSON.stringify({
    repo_sha: 'fixtureinventorysha0000000000000000000000', owned_dirs: ['srva'], cog_threshold: 5,
    counts: { flagged_fns: 2, flagged_files: 1, total_excess_mass: 30 },
  }));
  writeFileSync(join(inv, 'tier-mass.json'), JSON.stringify({
    generated_from: { repo_sha: 'fixtureinventorysha0000000000000000000000' },
    universe_tier_count: { T0: 1, 'T1-seam': 1 },
    universe_tier_mass: { T0: 5, 'T1-seam': 25 },
    by_subsystem: [{ subsystem: 'srva', files: 1, fns: 2, mass: 30, tiers: { T0: 5 } }],
    by_file: [{ file: 'srva/a.mjs', churn: 12, fns: 2, mass: 30, tiers: { T0: 5, 'T1-seam': 25 }, attention: 360 }],
    top_candidates: [{ file: 'srva/a.mjs', fn: 'bigFn', line: 10, cc: 40, excess: 35, churn: 12, attention: 420, tier: 'T1-seam', is_callback: false, dominant_file_tier: 'T1-seam' }],
    universe: [
      { file: 'srva/a.mjs', line: 10, cc: 40, excess: 35, fn: 'bigFn', is_anon: false, is_callback: false, tier: 'T1-seam' },
      { file: 'srva/a.mjs', line: 90, cc: 7, excess: 2, fn: 'smallFn', is_anon: false, is_callback: false, tier: 'T0' },
    ],
  }));
  writeFileSync(join(inv, 'hotspots.json'), JSON.stringify({
    generated_from: { repo_sha: 'fixtureinventorysha0000000000000000000000' }, files: [{ file: 'srva/a.mjs', loc: 120, churn: 12, cog: 40, coupling: 3, score: 99, nogo: false }],
  }));
  writeFileSync(join(inv, 'callback-smells.json'), JSON.stringify({
    generated_from: { repo_sha: 'fixtureinventorysha0000000000000000000000' }, by_class: { T1b: 1 }, mass_by_class: { T1b: 9 }, by_kind: { iterator: 1 }, b_flagged: 0,
    callbacks: [{ file: 'srva/a.mjs', parent_fn: 'bigFn', callback_anchor: '.map', callback_kind: 'iterator', cc: 9, excess: 4, captured_vars: ['x'], captured_mutable_vars: [], recommended_class: 'T1b', why: 'captures x' }],
  }));
  writeFileSync(join(inv, 'test-signals.json'), JSON.stringify({
    generated_from: { repo_sha: 'fixtureinventorysha0000000000000000000000', test_files: 2 },
    skips: { total: 4, pattern: 'static', files: [{ file: 'test/slow.test.mjs', skips: 3 }, { file: 'test/old.test.mjs', skips: 1 }] },
    zero_by_name: { by_name_only: true, note: 'weak', files: [{ file: 'srva/dark.mjs', exports: 5, unreferenced: ['darkOne', 'darkTwo'], by_name_only: true }] },
  }));
}

function seedDoctrine(root) {
  const p = join(root, 'DOCTRINE-fixture.md');
  writeFileSync(p, ['# fixture doctrine', '', 'Budget direction: B 40-50% · A2 30-40% · T1 10-15% · T0 5-10%.',
    'Named target: storage unification (the dual-backend braid).', 'Named target: prevention ratchet.'].join('\n'));
  return p;
}

function newAgendaRepo(name, { profileAgenda = null } = {}) {
  const root = mkdtempSync(join(tmpdir(), `hone-ag-${name}-`));
  execSync('git init -q && git -c user.email=t@t -c user.name=t commit -q --allow-empty -m fixture', { cwd: root });
  mkdirSync(join(root, 'quality', 'packets'), { recursive: true });
  seedInventory(root);
  const doctrine = seedDoctrine(root);
  const profile = { version: 1, agenda: { doctrine_path: doctrine, ...(profileAgenda ?? {}) } };
  writeFileSync(join(root, 'quality', 'hone.yaml'), stringifyYaml(profile));
  return { root, doctrine };
}

const MODEL_AGENDA = {
  items: [
    { id: 'good-sensor', what: 'Decomplect bigFn in srva/a.mjs', why_now: 'top attention hairball', evidence: [{ type: 'sensor', citation: 'srva/a.mjs:cc[bigFn]=40' }, { type: 'sensor', citation: 'srva:mass=30' }], workflow_class: 'A2', packet_ids: ['rr-aa'], acceptance_criteria: ['cc strictly down'], est_cost: { usd: 5, basis: 'ledger actuals $0.5/landed' }, predicted_gain: 'high' },
    { id: 'bad-sensor', what: 'Refactor the phantom mass', why_now: 'claims a mass the sensors never measured', evidence: [{ type: 'sensor', citation: 'srva/a.mjs:mass=999' }], workflow_class: 'T1b', acceptance_criteria: ['n/a'], est_cost: { usd: 3, basis: 'actuals' } },
    { id: 'storage-unification-step', what: 'Storage unification campaign step (B proposal)', why_now: 'doctrine-named target', evidence: [{ type: 'corpus', citation: 'DOCTRINE fixture — named target: storage unification' }], workflow_class: 'B', campaign_id: 'storage-unification', acceptance_criteria: ['proposal packet ratified by owner'], est_cost: { usd: 8, basis: 'actuals' } },
  ],
  campaigns: [{ id: 'storage-unification', named_target: 'storage unification', why: 'dual-backend braid', acceptance_criteria: ['one storage seam, backends behind it'] }],
  not_chosen: [{ id: 'low-mass-tidy', what: 'small T0 tidy', reason: 'below the leverage bar this batch' }],
  deltas_from_prior: ['(no prior agenda)'],
  human_decisions_needed: ['ratify the storage unification proposal'],
};


const childScript = `
  import { appendFileSync } from 'node:fs';
  import { once } from 'node:events';
  const [root, doctrine, text, requester] = process.argv.slice(1);
  const { executeAgenda } = await import(${JSON.stringify(new URL('./agenda.mjs', import.meta.url).href)});
  try {
    const result = await executeAgenda({
      repoRoot: root, gitRoot: root, doctrinePath: doctrine,
      repoSha: 'fixtureinventorysha0000000000000000000000', publicationId: 'same',
    }, {
      async exec() {
        appendFileSync(root + '/calls', requester + '\\n');
        if (requester === 'A') {
          process.stdout.write('provider-ready\\n');
          await once(process.stdin, 'data');
          process.stdin.pause();
        }
        return { text, meta: {} };
      },
      log() {},
    });
    process.stdout.write(JSON.stringify({ id: result.agenda.agenda_id, summary: result.summary }) + '\\n');
  } catch (error) {
    process.stderr.write(String(error.message) + '\\n');
    process.exitCode = 1;
  }
`;

test('same publication ID invokes the provider once and then replays the receipt', { timeout: 20000 }, async () => {
  const { root, doctrine } = newAgendaRepo('same-id');
  const children = [];
  try {
    mkdirSync(join(root, 'quality', 'agendas'));
    writeFileSync(join(root, 'quality', 'agendas', 'not-chosen.json'), JSON.stringify({
      version: 1, entries: { 'low-mass-tidy': { age_count: 1 } },
    }));
    const text = '\x60\x60\x60json\n' + JSON.stringify(MODEL_AGENDA) + '\n\x60\x60\x60';
    const start = (requester) => {
      const child = spawn(process.execPath, ['--input-type=module', '-e', childScript, root, doctrine, text, requester]);
      let stdout = '';
      let stderr = '';
      let providerReady;
      const ready = new Promise(resolve => { providerReady = resolve; });
      child.stdout.setEncoding('utf8').on('data', chunk => {
        stdout += chunk;
        if (stdout.includes('provider-ready\n')) providerReady(true);
      });
      child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
      const done = new Promise((resolve, reject) => {
        child.on('error', reject);
        child.on('close', code => resolve({ code, stdout, stderr }));
      });
      children.push({ child, done });
      return { child, done, ready };
    };
    const calls = () => readFileSync(join(root, 'calls'), 'utf8').trim().split('\n');
    const a = start('A');
    assert.equal(await Promise.race([a.ready, a.done.then(result => result.stderr)]), true);
    const b = await start('B').done;
    assert.deepEqual(calls(), ['A'], 'the contender must not call the provider');
    assert.equal(b.code, 1);
    assert.match(b.stderr, /agenda-same is busy/);
    const whileBusy = readAgendaArtifacts(root);
    assert.equal(whileBusy.agenda, null);
    assert.equal(whileBusy.ledger.length, 0);
    assert.equal(whileBusy.notChosen['low-mass-tidy']?.age_count, 1);

    a.child.stdin.end('release');
    const first = await a.done;
    assert.equal(first.code, 0, first.stderr);
    const saved = readAgendaArtifacts(root);
    assert.equal(saved.agenda?.agenda_id, 'agenda-same');
    assert.equal(saved.ledger.length, MODEL_AGENDA.items.length);
    assert.equal(saved.notChosen['low-mass-tidy']?.age_count, 2);

    const replay = await start('retry B').done;
    assert.equal(replay.code, 0, replay.stderr);
    const response = JSON.parse(replay.stdout);
    assert.equal(response.id, saved.agenda.agenda_id);
    assert.match(response.summary, /already published/);
    assert.deepEqual(calls(), ['A']);
    const after = readAgendaArtifacts(root);
    assert.deepEqual(after.agenda, saved.agenda);
    assert.deepEqual(after.ledger, saved.ledger);
    assert.deepEqual(after.notChosen, saved.notChosen);
  } finally {
    for (const { child } of children) {
      child.stdin.destroy();
      if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
    }
    await Promise.allSettled(children.map(({ done }) => done));
    rmSync(root, { recursive: true, force: true });
  }
});
