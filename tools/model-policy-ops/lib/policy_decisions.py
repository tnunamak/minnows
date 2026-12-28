"""Resolve advisory policy into an explicit target without dispatch."""
import json
import math
import os
import sys
import time
import uuid
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path

import allowance
import normal_free_routes
from runtime_sources import digest, read_source, t3_models_command, providers, provider_instance, driver_family, resolve_arm, quota_context
from decision_receipts import read_receipts, find_receipt, append_receipt, validate_id, replay_receipt, validate_escalation_source
from decision_receipts import receipt_extensions, capture_choice
import outcomes
import calibrate
import directives as directive_store
import route_inputs
import snapshot_inputs
import quota_substitution
import routing
import destinations
import observations as observation_store
import observation_notes
import observe
import pacing
import cost_report
from delegation_audit import read_db, read_export, audit, normalize_since


def add_arguments(parser):
    parser.add_argument('--available', metavar='FILE|auto')
    parser.add_argument('--quota', metavar='FILE|auto')
    parser.add_argument('--account-hint', help='exact T3 provider instance ID')
    parser.add_argument('--quota-provider', help='actual clawmeter provider ID; no inferred mapping')
    parser.add_argument('--quota-source', help='actual clawmeter source ID')
    parser.add_argument('--override', action='append', default=[], metavar='FIELD=VALUE')
    parser.add_argument('--no-op', action='store_true')
    parser.add_argument('--reason')
    parser.add_argument('--decision-id')
    parser.add_argument('--record', action='store_true')
    parser.add_argument('--task-link', metavar='JSON', help='explicit consumer task, workflow, stage and role; top-level metadata')
    parser.add_argument('--choice', metavar='JSON', help='bounded caller choice; a reason authorizes pacing only for the eligible routed model')
    parser.add_argument('--task-result', metavar='JSON', help='close: explicit whole-consumer-result claim at referenced evidence standard')
    parser.add_argument('--receipts', type=Path, default=Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'model-policy/decisions.jsonl')
    parser.add_argument('--parent-model')
    parser.add_argument('--parent-provider-instance')
    parser.add_argument('--parent-thread')
    parser.add_argument('--escalate-from')
    parser.add_argument('--relaunch-of')
    parser.add_argument('--why', choices=['oracle_failed', 'judged_insufficient', 'infra', 'config', 'unavailable'])
    parser.add_argument('--handoff-boundary')
    parser.add_argument('--purpose', choices=outcomes.PURPOSES, help='launch fact, stored outside request')
    parser.add_argument('--proof-class', choices=outcomes.PROOF_CLASSES, help='launch fact: how the result is checked')
    parser.add_argument('--urgent', action='store_true', help='launch fact; absent means unknown')
    parser.add_argument('--irreversible', action='store_true', help='launch fact; absent means unknown')
    parser.add_argument('--critical-path', action='store_true', help='route launch fact: this work must not wait on quota pacing; with forecast bands and no other launchable pair, take the subscription with the least overshoot above its own band. Exhausted, unknown, avoided, unfunded and independence-failing pairs stay excluded')
    parser.add_argument('--inputs', choices=outcomes.INPUTS, help='launch fact: where the task inputs are; absent means unknown')
    parser.add_argument('--work-dir', type=Path, help='route: the work tree whose git state fills --inputs when it is absent; default the current directory')
    parser.add_argument('--data-classification', choices=['public', 'sensitive'], help='free routes require an explicit public declaration')
    parser.add_argument('--allowance-state', type=Path, help='allowance exhaustion state; default allowance-exhaustion.json beside --receipts')
    parser.add_argument('--pool', help='allowance limit|clear: the allowance pool name on --account')
    parser.add_argument('--account', help='allowance limit|clear: the T3 provider instance of the pool')
    parser.add_argument('--message', help='allowance limit: the provider limit message that the failed launch returned; a "resets in N days" phrase sets the reset')
    parser.add_argument('--experimental-route', action='store_true', help='retired: the legacy experimental free route is no longer declared, so this flag only refuses; omit it and use the normal free route')
    parser.add_argument('--input-mode', choices=destinations.INPUT_MODES, help='route: how a typed destination gets local inputs; only caller-text, only with --inputs local')
    parser.add_argument('--sensitive', action='store_true', help='launch fact: the task touches credential or signing code; absent means unknown')
    parser.add_argument('--skip-destination', action='append', default=[], choices=destinations.CLI_SKIP_REASONS, metavar='REASON',
                        help='decline the destination; on eligible resolve use local-inputs|credential|interactive|synchronous|unavailable')
    parser.add_argument('--destinations', type=Path, default=destinations.default_destinations_path(), help='destinations file; default ~/.config/model-policy/destinations.json')
    parser.add_argument('--outcomes', type=Path, help='outcome ledger; default outcomes.jsonl beside --receipts')
    parser.add_argument('--observations', type=Path, help='observation ledger; default observations.jsonl beside --receipts')
    parser.add_argument('--git-window-days', type=int, help='observe: days after a close that git signals are searched; default 14')
    parser.add_argument('--observe-state', type=Path,
                        help='observe: private incremental cursor; default $XDG_STATE_HOME/model-policy/observe-<ledger-key>.json (or ~/.local/state when unset)')
    parser.add_argument('--observe-time-budget-seconds', type=int, default=60, help='observe: total time budget; default 60 seconds')
    parser.add_argument('--close-id')
    parser.add_argument('--followup-id')
    parser.add_argument('--outcome', choices=outcomes.OUTCOMES)
    parser.add_argument('--judged-by', choices=outcomes.JUDGED_BY)
    parser.add_argument('--check', choices=outcomes.CHECKS)
    parser.add_argument('--owner-input', choices=outcomes.OWNER_INPUT)
    parser.add_argument('--repairs', type=int, help='repair rounds counted by the parent; absent means unknown')
    parser.add_argument('--supersedes', metavar='CLOSE_ID')
    parser.add_argument('--evidence', action='append', default=[], metavar='JSON')
    parser.add_argument('--closer-thread', help='optional: thread that closes the decision; audit flags a difference from the parent thread')
    parser.add_argument('--note', help='one line, at most 280 characters; no prompts or secrets (not filtered)')
    parser.add_argument('--finding', choices=outcomes.FINDINGS)
    parser.add_argument('--checked-scope', help='what the follow-up looked at; no prompts or secrets (not filtered)')
    parser.add_argument('--json', action='store_true', help='route/resolve: print the full receipt instead of the one-line summary')
    parser.add_argument('--db', type=Path)
    parser.add_argument('--export', type=Path)
    parser.add_argument('--report-dir', type=Path, help='report: new private output directory, outside source directories')
    parser.add_argument('--since')
    parser.add_argument('--thread')
    parser.add_argument('target', nargs='?', help='directive end: the directive ID')
    parser.add_argument('--maker', metavar='DECISION_ID', help='route: receipt of the maker that this checker must differ from')
    parser.add_argument('--maker-model', metavar='PROVIDER:MODEL', help='route: the maker as a caller claim, for direct or native work')
    parser.add_argument('--independence', choices=routing.INDEPENDENCE_LEVELS, help='route: required checker independence; default is the pack default for review')
    parser.add_argument('--accounts', type=Path, default=route_inputs.default_accounts_path(), help='account map; default ~/.config/model-policy/accounts.json')
    parser.add_argument('--quota-state', type=Path, help='route: quota substitution state; default quota-substitution.json beside --receipts')
    parser.add_argument('--directives', type=Path, help='directives file; default directives.jsonl beside --receipts')
    parser.add_argument('--model-catalog', type=Path, help='model-catalog pack models.json; default from the clone or DATA_PACKS_HOME')
    parser.add_argument('--now', help='RFC 3339 time for directive expiry, the failure lookback and quota staleness. Read-only: route --now is a simulation (no dispatchable target, cannot --record), directive list and calibrate accept it, every other command refuses it')
    parser.add_argument('--id', help='directive add: the directive ID')
    parser.add_argument('--effect', choices=directive_store.EFFECTS)
    parser.add_argument('--match', action='append', default=[], metavar='KEY=VALUE', help='directive add: provider, model, account or op')
    parser.add_argument('--until', help='directive add: RFC 3339 expiry')
    parser.add_argument('--source', choices=directive_store.SOURCES, help='directive add: who instructed it')


def quota_authorized_by(args, params):
    info = getattr(args, 'user_policy_info', None)
    if info and {'quota_substitution', 'quota_bands'} & set(info['keys']):
        return f"user policy overlay {info['path']}"
    return 'pack routing.quota_bands' if params.get('quota_bands') else 'pack routing.quota_substitution'


def normal_free_candidates(args, policy, at):
    """The normal (non-experimental) zero-price routes that this request may route to, as pack-style candidates.

    The caller's assertions gate them: explicit public inputs when the declaration requires them (a route that
    declares `any` needs no assertion), no sensitive flag or classification, and the proof class the declaration names. The declaration gates the rest: operation, effort and current evidence. There is no
    experimental flag and no expiry. The router applies its ordinary filters (catalog, exact effort surface,
    avoid, independence) and the account's cooldown.

    A `qualified_free` item is selected on its qualified evidence. An `unvalidated` item stays a judgment-
    required alternate: it is chosen only by the ordinary ranking or an explicit override with a reason.
    """
    if args.command != 'route' or args.data_classification == 'sensitive' or args.sensitive:
        return []
    found = []
    for route in policy.get('free_routes', []):
        if normal_free_routes.requires_public(route) and args.data_classification != 'public':
            continue
        for item in route.get('operations', []):
            if item['id'] != args.op:
                continue
            for effort in item['efforts']:
                if normal_free_routes.refusal(route, args.op, args.proof_class, effort, at) is not None:
                    continue
                found.append({'arm': {'provider': route['provider'], 'model': route['model'], 'effort': effort},
                              'basis': item['basis'], 'prior': None, 'free_route': route, 'normal_free': True,
                              'requires': {'proof_class': item['proof_classes']},
                              'known_gaps': [f"{item['evidence_basis']}: {item['scope']}; public inputs only."],
                              'evidence_refs': [item['evidence_ref']]})
    return found


LIMIT_LOOKBACK_HOURS = 48


def run_allowance(args, policy, at):
    """`allowance status|limit|clear`: show, record or clear the exhaustion of a declared allowance pool."""
    routes = policy.get('free_routes', [])
    path = args.allowance_state or allowance.default_path(args.receipts)
    if args.op == 'status':
        failures = route_inputs.read_failures(args.db, at, policy.get('routing', {}).get('failure_lookback_minutes') or 0, LIMIT_LOOKBACK_HOURS)
        rows = allowance.sync(path, routes, failures['limit_events'], at, write=False)
        return {'now': at.isoformat(), 'state_path': str(path), 'pools': allowance.status(routes, rows, at)}
    if not args.account or not args.pool:
        raise ValueError(f'allowance {args.op} needs --account and --pool')
    if args.op == 'limit':
        if not args.message:
            raise ValueError('allowance limit needs --message: the limit text that the failed launch returned')
        until = directive_store.parse_time(args.until, '--until') if args.until else None
        key, row = allowance.record(path, routes, account=args.account, pool=args.pool, message=args.message, at=at, until=until)
        return {'pool': key, 'exhausted_until': row['until'], 'state_path': str(path)}
    if args.op == 'clear':
        return {'cleared': allowance.clear(path, routes, account=args.account, pool=args.pool), 'state_path': str(path)}
    raise ValueError('allowance takes status, limit or clear')


def record_cap_from_close(args, policy, close):
    """A close whose `--note` reads as a cap notice exhausts the pool that served the decision.

    The note is the caller's own report of what the arm returned ("Usage Limit Reached ... resets in 6 days"). The
    pool is the declared one for the receipt's target account and model. A replayed close is skipped: its first
    recording already stored the row. The event time is the close's `recorded_at`, so the reset is the provider's
    stated one, counted from the close.
    """
    routes = policy.get('free_routes', [])
    if not args.note or close.get('replayed') or not allowance.pools(routes):
        return
    target = (find_receipt(args.receipts, args.op) or {}).get('target') or {}
    event = {'instance': target.get('providerInstanceId'), 'model': target.get('model'), 'kind': 'message', 'source': 'close_note',
             'at': close['recorded_at'], 'message': args.note}
    path = args.allowance_state or allowance.default_path(args.receipts)
    allowance.sync(path, routes, [event], directive_store.now(), write=True)


def route_choice(args, policy, op, available, available_meta, quota, quota_meta, at, stack):
    """Run the router and add the evidence snapshot and calibration notes. No state commit."""
    params = policy.get('routing', {})
    accounts, accounts_meta = route_inputs.read_accounts(args.accounts)
    records = directive_store.read_directives(args.directives)
    max_days = params.get('directive_max_days')
    failures = route_inputs.read_failures(args.db, at, params.get('failure_lookback_minutes'), LIMIT_LOOKBACK_HOURS)
    model_catalog = route_inputs.read_model_catalog(args.model_catalog or route_inputs.default_model_catalog_path())
    lineage_key = params.get('lineage_key')
    fresh = route_inputs.freshness(policy, providers(available), model_catalog, lineage_key)
    maker = None
    if args.maker or args.maker_model:
        maker = route_inputs.resolve_maker(args.receipts, args.maker, args.maker_model, args.db, available,
                                           route_inputs.known_providers(policy, available, lineage_key))
    line_of = lambda provider, model: route_inputs.line_of(provider, model, model_catalog, lineage_key)
    routes = policy.get('free_routes', [])
    exhausted = allowance.sync(args.allowance_state or allowance.default_path(args.receipts), routes, failures['limit_events'],
                               at, write=not args.now)
    vendors = {(route['provider'], route['model']): route['vendor'] for route in routes if route.get('vendor')}
    ctx = routing.make_context(op, params, available=available, available_meta=available_meta, quota=quota, quota_meta=quota_meta,
                               accounts=accounts, directives=directive_store.active(records, at, max_days), maker=maker,
                               independence=args.independence, proof_class=args.proof_class, line_of=line_of,
                               failures=failures, freshness=fresh, now=at, critical_path=args.critical_path,
                               free_candidates=normal_free_candidates(args, policy, at),
                               exhausted_pools={key: row for key, row in exhausted.items() if allowance.active(exhausted, key, at)},
                               vendor_of=lambda provider, model: vendors.get((provider, model), provider),
                               substitution=routing.substitution_context(params, accounts, quota, quota_meta, at, args.quota_state, write=not args.now,
                                                              authorized_by=quota_authorized_by(args, params), stack=stack))
    block = routing.route(op, params, ctx)
    try:
        outcome_rows = outcomes.read_outcomes(args.outcomes)
    except ValueError:
        outcome_rows = None
    receipts = read_receipts(args.receipts)
    chosen = block['chosen']
    block['directives_rejected'] = directive_store.rejected(records, at, max_days)
    block['inputs'] = {'accounts': accounts_meta, 'directives': {'active': [d['id'] for d in directive_store.active(records, at, max_days)]},
                       'failures': {k: failures[k] for k in ('state', 'reason', 'lookback_minutes', 'unjoined')},
                       'freshness': fresh['state'], 'now': at.isoformat()}
    block['evidence'] = (calibrate.evidence_snapshot(receipts, outcome_rows, op['id'], chosen['arm'], chosen['instance'], failures)
                         if chosen and outcome_rows is not None else {'label': 'descriptive_only', 'state': 'unavailable'})
    block['calibration_notes'] = (calibrate.calibration_notes(receipts, outcome_rows, policy, op, fresh)
                                  if outcome_rows is not None else {'descriptive_only': True, 'state': 'unavailable'})
    return block, accounts, ctx


EXCLUDED_FIX = 'end or narrow the directive first: `model-policy-ops directive end <id> --reason ...`'
EXCLUDED_BASIS = 'the target account is excluded by an active avoid directive; end or narrow the directive, or pick another account'


def account_exclusions(directives, op_id, arm, account):
    """Active avoid directives that exclude this account. A directive that matches only provider and/or model
    (or op) is a preference: an override or a resolve may pass it, with judgment."""
    if not account or not arm:
        return []
    facts = {'provider': arm.get('provider'), 'model': arm.get('model'), 'account': account, 'op': op_id}
    return [d for d in routing.matching(directives, 'avoid', **facts) if 'account' in d['match']]


def refused(value, code, excluded, account):
    """The receipt with every target cleared and a typed `refusal`. The evidence stays, so audit can join it to the launch that happened."""
    ids = [d['id'] for d in excluded]
    fix = EXCLUDED_FIX.replace('<id>', ids[0])
    value = clear_targets(value, refuse_submission=True, basis=EXCLUDED_BASIS)
    return value | {'launch_ready': False, 'launch_readiness_basis': EXCLUDED_BASIS,
                    'refusal': {'code': code, 'account': account, 'directive_ids': ids, 'fix': fix}}


def stale_replay(args, policy, old, at):
    """A stored decision whose account is now excluded: a refusal row, else None. A target that is still eligible replays unchanged."""
    target = old.get('target')
    arm = (old.get('selection') or {}).get('arm')
    if not target or not arm or old.get('destination_offer') or old.get('refusal'):
        return None
    records = directive_store.read_directives(args.directives)
    active = directive_store.active(records, at, policy.get('routing', {}).get('directive_max_days'))
    excluded = account_exclusions(active, (old.get('request') or {}).get('op'), arm, target.get('providerInstanceId'))
    if not excluded:
        return None
    row_id = f"{old['decision_id']}.stale"
    stored = find_receipt(args.receipts, row_id) if args.record else None
    if stored:
        return stored | {'replayed': True}
    row = {k: v for k, v in old.items() if k not in ('replayed', 'choice', 'task_link', 'escalation', 'relaunch')}
    row = refused(row | {'decision_id': row_id, 'recorded_at': datetime.now(timezone.utc).isoformat(),
                         'stale_of': old['decision_id']}, 'decision_stale', excluded, target.get('providerInstanceId'))
    if args.record:
        return append_receipt(args.receipts, row, {})
    return row


def directive_known(args, policy):
    """What a directive may name: the pack, the live catalog and the model catalog (providers, models, ops), and accounts."""
    available, _ = read_source(args.available, t3_models_command(), retry_timeout=True)
    model_catalog = route_inputs.read_model_catalog(args.model_catalog or route_inputs.default_model_catalog_path())
    live_models = set().union(*route_inputs.catalog_models(providers(available)).values()) if providers(available) else set()
    try:
        mapped = set(route_inputs.read_accounts(args.accounts)[0])
    except ValueError:
        mapped = set()
    return {'provider': route_inputs.known_providers(policy, available, policy.get('routing', {}).get('lineage_key')),
            'model': {model for _, model in route_inputs.pack_arms(policy)} | live_models | set(model_catalog),
            'op': {o['id'] for o in policy['operating_points']},
            'account': set(route_inputs.instance_families(available)) | mapped}


def run_calibrate(args, policy, at):
    outcomes.refuse_shared_ledger(args.receipts, args.outcomes)
    since = directive_store.parse_time(args.since, '--since') if args.since else None
    receipts = [r for r in read_receipts(args.receipts) if not since or datetime.fromisoformat(r['recorded_at']) >= since]
    available, available_meta = read_source(args.available, t3_models_command(), retry_timeout=True)
    model_catalog = route_inputs.read_model_catalog(args.model_catalog or route_inputs.default_model_catalog_path())
    return calibrate.report(receipts=receipts, outcome_rows=outcomes.read_outcomes(args.outcomes), policy=policy,
                            observations=observation_store.read_observations(args.observations),
                            records=directive_store.read_directives(args.directives), available_providers=providers(available),
                            model_catalog=model_catalog, db=args.db, since=since, at=at, params=policy.get('routing', {}))


REFUSED_READINESS = 'experimental route refused by its current public-input data policy'
REFUSED_NORMAL_READINESS = 'free route refused by its current public-input data policy'
NORMAL_REPLAY_REFUSAL = 'normal_route_receipt_not_currently_authorized'
EXPERIMENTAL_REPLAY_REFUSAL = 'experimental_route_receipt_not_currently_authorized'
EXPERIMENTAL_UNDECLARED_REFUSAL = 'model_not_declared_for_experimental_route'


def clear_targets(value, *, refuse_submission=False, basis=REFUSED_READINESS):
    """Clear nested targets; a refusal also removes every submission channel."""
    if isinstance(value, dict):
        cleared = {}
        for key, child in value.items():
            if refuse_submission and key in ('dispatch', 'submit', 'how_to', 'simulated_target'):
                continue
            if key == 'target':
                cleared[key] = None
            elif refuse_submission and key == 'launch_ready':
                cleared[key] = False
            elif refuse_submission and key == 'launch_readiness_basis':
                cleared[key] = basis
            else:
                cleared[key] = clear_targets(child, refuse_submission=refuse_submission, basis=basis)
        return cleared
    if isinstance(value, list):
        return [clear_targets(v, refuse_submission=refuse_submission, basis=basis) for v in value]
    return value


WAIT_BASIS = 'no eligible arm has forecast headroom below its band; wait for a fresh reading or a reset, or decide explicitly'
UNFUNDED_BASIS = 'the target account declares funding and its verified_until is missing or past; verify the credit and route again'


def withheld(value, state, basis, code, detail, extra=None):
    """The receipt with every target cleared, `launch_ready` false and a `waiting` state. The evidence stays."""
    route_evidence = value.setdefault('routing', {})
    route_evidence.setdefault('judgment_reasons', []).append({'code': code, 'applies_to': 'routed', 'detail': detail})
    route_evidence['judgment_required'] = True
    value = clear_targets(value, refuse_submission=True)
    return value | {'launch_ready': False, 'launch_readiness_basis': basis,
                    'waiting': {'state': state, 'assertion': 'router_evidence', 'reason': basis} | (extra or {})}


def wait_detail(block, critical_path):
    """What a pacing wait adds to `waiting`: its real semantics and every alternative that was considered first.

    The wait dispatches nothing and no timer retries it. `retry_after` is the earliest reset of an eligible
    subscription account; a fresh reading can change the answer sooner. A caller routes again to find out.
    """
    trace = block['trace']
    destination = block.get('destination') or {}
    detail = {'dispatches': False, 'retry_after': pacing.retry_after(trace),
              'retry': 'route again with fresh facts; this wait neither dispatches nor schedules a retry',
              'alternatives_considered': {
                  'destination': {k: destination[k] for k in ('chosen', 'considered', 'not_eligible', 'fallback', 'not_considered') if k in destination},
                  'prepaid': pacing.prepaid_summary(trace)}}
    if critical_path:
        detail['critical_path'] = {'requested': True, 'satisfied': False,
                                   'why': 'no eligible subscription has a known forecast overshoot (unknown, stale and exhausted accounts have none)'}
    return detail


def observed_room_without_forecast(view, at, prior_hold):
    """Current usable quota is not a forecast. Never erase an observed constraint."""
    if (view.get('state') != 'snapshot' or view.get('source_state') != 'snapshot'
            or view.get('pace_reason') != 'no_forecast_or_expired_window'
            or view.get('forecast_absent') is not True or view.get('runout')
            or view.get('exhausted') or not view.get('windows')
            or (view.get('cache') or {}).get('stale')):
        return False
    if prior_hold:
        reset = quota_substitution.parse_time(prior_hold.get('resets_at'))
        if reset is None or reset > at:
            return False
    for window in view['windows']:
        use = window.get('utilization')
        reset = quota_substitution.parse_time(window.get('resets_at'))
        if (window.get('projected_pct') is not None or window.get('state') == 'stale'
                or isinstance(use, bool) or not isinstance(use, (int, float))
                or not math.isfinite(use) or not 0 <= use < 100 or reset is None or reset <= at):
            return False
    return True


def withhold_without_headroom(value, critical_path=False, *, choice=None, at=None, prior_hold=None):
    """Withhold pacing risk, not genuine forecast absence with fresh observed room.
    An explicit caller reason authorizes the eligible pair, not a different arm or
    bypass of hard filters. Keep all uncertainty and judgment reasons."""
    block = value['routing']
    chosen = block['chosen']
    if not block['params'].get('quota_bands') or block['final']['overridden'] or not chosen:
        return value
    if (block.get('pacing') or {}).get('state') in (pacing.ALTERNATIVE_BEFORE_WAIT, pacing.CRITICAL_EXCEPTION):
        return value
    row = next(t for t in block['trace'] if t['removed_by'] is None and t['candidate'] == chosen['candidate'] and t['instance'] == chosen['instance'])
    held = (((block.get('quota_substitution') or {}).get('active_accounts') or {}).get(chosen['instance']) or {}).get('state') in quota_substitution.ACTIVE_STATES
    if row['billing'] != 'subscription' or (chosen['pace'] == 'on_track' and not held):
        return value
    selected_waiting = ((choice or {}).get('schedule') or {}).get('state') == 'selected_waiting'
    if choice and choice.get('reason') and not selected_waiting:
        block['pacing_authorization'] = {'source': 'caller_choice', 'reason': choice['reason'],
                                         'scope': 'pacing only; selected eligible model; quota uncertainty retained'}
        return value
    view = block['quota'][row['quota']['ref']]
    if not selected_waiting and not held and observed_room_without_forecast(view, at, prior_hold):
        return value
    return withheld(value, 'no_forecast_headroom', WAIT_BASIS, 'wait_no_forecast_headroom',
                    {'instance': chosen['instance'], 'pace': chosen['pace'], 'held_constrained': held},
                    wait_detail(block, critical_path))


def withhold_unclassified(value, account):
    basis = f'billing not classified for account {account}; advisory only'
    return withheld(value, 'billing_unclassified', basis, 'billing_unclassified', {'account': account})


def withhold_unfunded(value, accounts, at, target, context=None, op_id=None):
    """Check funding for the final target, whoever chose it: the router, an override or a destination. A
    destination's proposed target counts even when the catalog does not list it and the caller would submit by hand.
    With a route context it also checks the billing classification and metered authorization; resolve has no route
    context and keeps the funding check only."""
    final = (value.get('routing') or {}).get('final') or {}
    if final.get('billing') == 'free' and not value.get('destination') and final['account'] == (target or {}).get('providerInstanceId'):
        return value  # the exact declared free tuple is not paid credit, whatever the account map says
    entry = accounts.get((target or {}).get('providerInstanceId')) or {}
    if context is not None and entry.get('billing') not in ('free', 'subscription', 'metered'):
        return withhold_unclassified(value, (target or {}).get('providerInstanceId'))
    if context is not None and entry.get('billing') == 'metered':
        account = (target or {}).get('providerInstanceId')
        provider_row = next((row for row in providers(context['available'])
                             if provider_instance(row) == account), None)
        provider = driver_family(provider_row) if provider_row else None
        if provider is None and (target or {}).get('driverKind'):
            provider = driver_family({'driverKind': target['driverKind']})
        authorized = routing.matching(context['directives'], 'allow-metered', provider=provider,
                                      model=(target or {}).get('model'), account=account, op=op_id)
        if not authorized:
            basis = f'metered account {account} needs an active allow-metered directive; advisory only'
            return withheld(value, 'metered_without_directive', basis, 'metered_without_directive', {'account': account})
    if entry.get('billing') != 'metered' or 'funding' not in entry or routing.funded(entry['funding'], at):
        return value
    return withheld(value, 'funding_unverified', UNFUNDED_BASIS, 'wait_funding_unverified',
                    {'account': target['providerInstanceId'], 'verified_until': entry['funding']['verified_until']})


def validate_route_proof(op_id, proof_class):
    """Fresh route task-fit guard; explicit resolve/escalation retains its existing behavior."""
    state = outcomes.op_proof_assessment(op_id, proof_class)['state']
    if state == 'missing_proof':
        raise ValueError(f'{op_id} requires explicit --proof-class oracle|judged|none; none is a declaration, not an omitted flag')
    if state == 'standard_oracle_review_required':
        raise ValueError('implement.standard with --proof-class oracle requires op-fit review: bounded work wholly accepted/rejected '
                         'by a deterministic oracle should use implement.oracle-bounded; if tests do not cover the whole standard, '
                         'declare judged; for deliberate broader/long/security-sensitive oracle work use explicit resolve with '
                         'a --reason explaining op fit')
    if state == 'oracle_bounded_requires_oracle':
        raise ValueError('implement.oracle-bounded requires --proof-class oracle; judged or none does not declare an oracle-bounded task')


def execute(args, policy):
    # Lock order is quota sidecar -> receipts. Keep the quota snapshot stable until
    # acceptance, and release it on every validation error without committing.
    with ExitStack() as stack:
        return execute_locked(args, policy, stack)


def execute_locked(args, policy, stack):
    extensions = receipt_extensions(args)
    if extensions and args.command not in ('resolve', 'route'):
        raise ValueError('--task-link and --choice apply only to resolve or route')
    if getattr(args, 'task_result', None) is not None and args.command != 'close':
        raise ValueError('--task-result applies only to close')
    if args.command == 'report':
        # Independent read-only path: no router, observe execution, or state writes.
        if args.outcomes is None:
            args.outcomes = args.receipts.with_name('outcomes.jsonl')
        if args.observations is None:
            args.observations = args.receipts.with_name('observations.jsonl')
        return cost_report.execute(args)
    if getattr(args, 'report_dir', None) is not None:
        raise ValueError('--report-dir applies to report only')
    if args.now is not None and not args.now.strip():
        raise ValueError('--now must not be empty')
    if args.directives is None:
        args.directives = args.receipts.with_name('directives.jsonl')
    at_monotonic = time.monotonic()   # sample first so a pause around the wall clock can only make the evidence older
    at = directive_store.parse_time(args.now, '--now') if args.now else directive_store.now()
    if args.now and not (args.command in ('route', 'calibrate') or (args.command == 'directive' and args.op == 'list')):
        name = args.command + (f' {args.op}' if args.command == 'directive' else '')
        raise ValueError(f'--now is not allowed for {name}: it is a read-only simulation clock and {name} writes state with the real clock')
    if args.command == 'allowance':
        outcomes.refuse_shared_ledger(args.receipts, args.allowance_state or allowance.default_path(args.receipts), '--allowance-state')
        return run_allowance(args, policy, at)
    if args.allowance_state is not None and args.command not in ('route', 'close'):
        raise ValueError('--allowance-state applies to route, close and allowance only')
    if args.command == 'directive':
        outcomes.refuse_shared_ledger(args.receipts, args.directives, '--directives')
        max_days = policy.get('routing', {}).get('directive_max_days')
        return directive_store.execute(args, at, directive_known(args, policy) if args.op == 'add' else None, max_days)
    if args.outcomes is None:
        args.outcomes = args.receipts.with_name('outcomes.jsonl')
    if args.observations is None:
        args.observations = args.receipts.with_name('observations.jsonl')
    if args.command != 'route' and args.quota_state is not None:
        raise ValueError('--quota-state applies to route only')
    if args.command == 'route':
        args.quota_state = args.quota_state or quota_substitution.default_path(args.receipts)
        lock_path = args.quota_state.with_name(args.quota_state.name + '.lock')
        for other, name in ((args.receipts, '--receipts'), (args.directives, '--directives'), (args.outcomes, '--outcomes'), (args.observations, '--observations')):
            outcomes.refuse_shared_ledger(other, args.quota_state, '--quota-state', first=name)
            outcomes.refuse_shared_ledger(other, lock_path, '--quota-state lock', first=name)
    if args.command in ('audit', 'calibrate', 'observe'):
        outcomes.refuse_shared_ledger(args.receipts, args.observations, '--observations')
        outcomes.refuse_shared_ledger(args.outcomes, args.observations, '--observations', first='--outcomes')
    if args.command == 'observe':
        state_path = args.observe_state or observe.default_observe_state(args.observations)
        call_index_path = observe.call_index_path(state_path)
        state_files = (
            ('state', state_path),
            ('lock', state_path.with_name(state_path.name + '.lock')),
            ('call index', call_index_path),
            ('call index WAL', Path(str(call_index_path) + '-wal')),
            ('call index shared memory', Path(str(call_index_path) + '-shm')),
            ('call index journal', Path(str(call_index_path) + '-journal')),
        )
        ledgers = ((args.receipts, '--receipts'), (args.outcomes, '--outcomes'),
                   (args.observations, '--observations'), (args.directives, '--directives'))
        protected_files = list(ledgers)
        protected_files.append((args.destinations, '--destinations'))
        protected_inputs = [(args.directives, '--directives'), (args.destinations, '--destinations')]
        if args.db is not None:
            db_paths = {Path(args.db), Path(os.path.realpath(args.db))}
            db_files = []
            for db_path in db_paths:
                db_files.append((db_path, '--db'))
                db_files.extend((Path(str(db_path) + suffix), '--db')
                                for suffix in ('-wal', '-shm', '-journal'))
            protected_files.extend(db_files)
            protected_inputs.extend(db_files)
        for protected_path, protected_name in protected_files:
            for artifact, path in state_files:
                try:
                    outcomes.refuse_shared_ledger(protected_path, path, '--observe-state', first=protected_name)
                except ValueError:
                    raise ValueError(f'{protected_name} must not share a file with observe state {artifact}') from None
        for protected_path, protected_name in protected_inputs:
            try:
                outcomes.refuse_shared_ledger(args.observations, protected_path, '--observations', first=protected_name)
            except ValueError:
                raise ValueError(f'{protected_name} must not share a file with --observations') from None
    if args.command == 'calibrate':
        return run_calibrate(args, policy, at)
    if args.command in ('close', 'followup', 'audit', 'observe'):
        outcomes.refuse_shared_ledger(args.receipts, args.outcomes)
    if args.command == 'observe':
        return observe.execute(args)
    if args.command in ('close', 'followup'):
        result = outcomes.execute(args)
        if args.command == 'close':
            record_cap_from_close(args, policy, result)
        return result
    if args.command == 'audit':
        if bool(args.db) == bool(args.export):
            raise ValueError('audit requires exactly one of --db or --export')
        since = normalize_since(args.since)
        rows, out_of_scope = (read_export(args.export), None) if args.export else read_db(args.db, since, args.thread)
        return audit(rows, read_receipts(args.receipts), since, args.thread,
                     time_anchor='delegate_call.startedAt' if args.db else 'export.timestamp',
                     out_of_scope=out_of_scope, outcome_rows=outcomes.read_outcomes(args.outcomes),
                     observations=observation_store.read_observations(args.observations))
    for source_id in (args.escalate_from, args.relaunch_of):
        if source_id is not None:
            validate_id(source_id)
    ops = {o['id']: o for o in policy['operating_points']}
    route = args.command == 'route'
    simulation = route and bool(args.now)
    if simulation and args.record:
        raise ValueError('route --now is a simulation and cannot be recorded: a synthetic clock could revive an expired directive inside a dispatchable receipt (drop --now or drop --record)')
    if route and (args.no_op or args.escalate_from or args.handoff_boundary or args.account_hint or args.quota_provider or args.quota_source):
        raise ValueError('route takes an op ID only: no --no-op, --escalate-from, --handoff-boundary, --account-hint or --quota-provider/--quota-source (the account map names the quota source; use --override account=...)')
    if args.no_op == bool(args.op):
        raise ValueError('resolve requires an op ID or --no-op, exclusively')
    overrides = {}
    for item in args.override:
        key, sep, value = item.partition('=')
        if not sep or key not in ('provider', 'model', 'effort', 'account') or not value.strip() or key in overrides:
            raise ValueError('override requires unique provider/model/effort/account=VALUE')
        overrides[key] = value
    if (overrides or args.no_op or args.escalate_from or args.relaunch_of) and not (args.reason and args.reason.strip()):
        raise ValueError('override, --no-op, escalation and relaunch require --reason')
    if args.account_hint and 'account' in overrides and args.account_hint != overrides['account']:
        raise ValueError('--account-hint conflicts with account override')
    if args.escalate_from and args.relaunch_of:
        raise ValueError('--escalate-from and --relaunch-of are mutually exclusive')
    if args.why and not (args.escalate_from or args.relaunch_of):
        raise ValueError('--why requires --escalate-from or --relaunch-of')
    if args.handoff_boundary and not args.escalate_from:
        raise ValueError('--handoff-boundary requires --escalate-from')
    if args.escalate_from and args.why not in ('oracle_failed', 'judged_insufficient'):
        raise ValueError('quality escalation requires --why oracle_failed or judged_insufficient; use --relaunch-of for unavailability')
    if args.relaunch_of and args.why not in ('infra', 'config', 'unavailable'):
        raise ValueError('relaunch requires --why infra, config or unavailable')
    if args.record and not all((args.decision_id, args.parent_model, args.parent_provider_instance, args.parent_thread)):
        raise ValueError('--record requires --decision-id and explicit --parent-model/--parent-provider-instance/--parent-thread')
    if args.critical_path and not route:
        raise ValueError('--critical-path applies to route only')
    skip = list(dict.fromkeys(args.skip_destination))
    prefer_destination = not route and destinations.resolve_preference(args.purpose, args.op, args.inputs)
    if route and any(item not in destinations.SKIP_REASONS for item in skip):
        raise ValueError('--skip-destination for route must be one of: ' + ', '.join(destinations.SKIP_REASONS))
    if not route and any(item not in destinations.CLI_SKIP_REASONS for item in skip):
        raise ValueError('--skip-destination value unavailable for resolve; must be one of: ' + ', '.join(destinations.CLI_SKIP_REASONS))
    # Existing eligible resolve callers supply a typed decline without a free-text
    # note. New general skips and every route still need an explicit reason.
    needs_skip_note = route or not prefer_destination or any(item not in destinations.RESOLVE_SKIP_REASONS for item in skip)
    if skip and needs_skip_note and not (args.reason and args.reason.strip()):
        suffix = '' if route else '; unavailable without an explicit explanation'
        raise ValueError('--skip-destination requires --reason' + suffix)
    if route:
        dest_entries, dest_meta = destinations.read_destinations(args.destinations)
    else:
        # A malformed/missing destination config cannot authorize a different target.
        try:
            dest_entries, dest_meta = destinations.read_destinations(args.destinations)
        except (ValueError, OSError):
            dest_entries, dest_meta = [], {'state': 'unreadable', 'sha256': None}
    facts = outcomes.launch_facts(args)
    if getattr(args, 'input_mode', None):
        if not route or args.inputs != 'local':
            raise ValueError('--input-mode applies to route with an explicit --inputs local')
        facts = (facts or {'schema_version': 1}) | {'input_mode': args.input_mode}
    decision_id = args.decision_id or str(uuid.uuid4())
    validate_id(decision_id)
    request = {'op': args.op, 'no_op': args.no_op, 'overrides': overrides, 'account': args.account_hint,
               'quota_provider': args.quota_provider, 'quota_source': args.quota_source,
               'reason': args.reason, 'parent': {'model': args.parent_model, 'provider_instance_id': args.parent_provider_instance, 'thread_id': args.parent_thread},
               'escalate_from': args.escalate_from, 'why': args.why, 'handoff_boundary': args.handoff_boundary,
               'relaunch_of': args.relaunch_of}
    if args.experimental_route:
        request['experimental_route'] = True
        request['sensitive'] = args.sensitive
    if args.data_classification is not None:
        request['data_classification'] = args.data_classification
    if route:
        request |= {'route': True, 'maker': args.maker, 'maker_model': args.maker_model, 'independence': args.independence}
        # Added only when a destinations file or a skip exists, so a route without them keeps its old request shape.
        if dest_meta['state'] == 'loaded' or skip:
            request |= {'skip_destination': skip, 'destinations_sha256': dest_meta['sha256']}
    if not route:
        if skip or (prefer_destination and dest_meta['state'] == 'loaded'):
            request['destinations_sha256'] = dest_meta['sha256']
        if skip:
            request['skip_destination'] = skip
    old = None if simulation else find_receipt(args.receipts, decision_id)
    if old:
        replay_request = request
        if prefer_destination and not skip and (old.get('request') or {}).get('skip_destination') == []:
            # Prior preferred resolves stored an empty list, not an explicit skip.
            # Keep exact legacy replay without emitting that key on fresh resolves.
            replay_request = request | {'skip_destination': []}
        if route and args.inputs is None and not args.relaunch_of:
            facts = snapshot_inputs.as_recorded(facts, old.get('launch_facts'))
        replayed = replay_receipt(old, replay_request, facts, extensions)
        stale = stale_replay(args, policy, replayed, at)
        if stale:
            return stale
        proposed = next((entry.get('target') for entry in dest_entries if entry['name'] == replayed.get('destination')), None)
        apply_experimental_route_policy(replayed, policy, datetime.now(timezone.utc), replay=True, destination_target=proposed)
        return destinations.historical_handoff(replayed)
    # Exact historical replay wins. Validate known fresh routes (including simulations)
    # before reading runtime sources, running probes or acquiring writable quota state.
    # Unknown ops retain the existing unknown-op path; resolve/escalation is unchanged.
    if route and args.op in ops:
        validate_route_proof(args.op, args.proof_class)
    relaunch = None
    if args.relaunch_of:
        if args.relaunch_of == decision_id or not find_receipt(args.receipts, args.relaunch_of):
            raise ValueError('relaunch source receipt not found or self-linked')
        relaunch = {'from': args.relaunch_of, 'why': args.why}
    if route and args.inputs is None and not args.relaunch_of:
        eligible = any(destinations.eligibility(e, args.purpose, args.op) is None for e in dest_entries)
        facts = snapshot_inputs.resolve(args, decision_id, facts, dest_entries, eligible)
    available, available_meta = read_source(args.available, t3_models_command(), retry_timeout=True)
    quota_arg = 'auto' if route and policy.get('routing', {}).get('quota_bands') and args.quota is None else args.quota
    quota, quota_meta = read_source(quota_arg, ['clawmeter', '--json'])
    if available_meta['state'] == 'snapshot' and not providers(available):
        available_meta['state'] = 'schema_mismatch'
    request.update({'available': available_meta, 'quota': quota_meta})
    if args.op and args.op not in ops:
        raise ValueError(f'unknown op: {args.op}')
    op = ops.get(args.op)
    arm = dict(op['expands_to']) if op else {}
    arm.update({k: v for k, v in overrides.items() if k != 'account'})
    if not all(arm.get(k) for k in ('provider', 'model', 'effort')):
        raise ValueError('--no-op requires provider/model/effort overrides')
    if not route and arm['effort'] in ('xhigh', 'max') and not (args.reason and args.reason.strip()):
        raise ValueError('xhigh/max require --reason')
    escalation = None
    if args.escalate_from:
        previous = find_receipt(args.receipts, args.escalate_from)
        if not previous:
            raise ValueError('escalation source receipt not found')
        validate_escalation_source(read_receipts(args.receipts), args.escalate_from)
        if not args.why or not (args.handoff_boundary and args.handoff_boundary.strip()):
            raise ValueError('escalation requires --why and --handoff-boundary for a new task boundary')
        links = previous['policy_context'].get('escalate_to', [])
        if not op or op['id'] not in links:
            raise ValueError('select an explicit target op from the source receipt escalate_to links')
        if overrides:
            raise ValueError('linked escalation selects a policy arm; use a separate reasoned override for other targets')
        if {k: arm[k] for k in ('provider', 'model', 'effort')} == {k: previous['selection']['arm'][k] for k in ('provider', 'model', 'effort')}:
            raise ValueError('same-arm quality retry is not escalation')
        escalation = {'from': args.escalate_from, 'to_op': args.op, 'why': args.why,
                      'handoff_boundary': args.handoff_boundary}
    declared_route = normal_free_routes.declared(policy.get('free_routes', []), arm['provider'], arm['model'])
    routing_block = None
    if route:
        routing_block, accounts, ctx = route_choice(args, policy, op, available, available_meta, quota, quota_meta, at, stack)
        routing_block['user_policy'] = getattr(args, 'user_policy_info', None)
        chosen = routing_block['chosen']
        routed = {'arm': chosen['arm'], 'account': chosen['instance']} if chosen else None
        arm = dict(arm, **chosen['arm']) if chosen else arm
        arm.update({k: v for k, v in overrides.items() if k != 'account'})
        # The reason of this op's user overlay entry (validated in user_policy) stands in for --reason on xhigh/max arms.
        reasons = [args.reason, (op or {}).get('reason')]
        if arm['effort'] in ('xhigh', 'max') and not any(isinstance(text, str) and text.strip() for text in reasons):
            raise ValueError('xhigh/max require --reason')
        account = overrides.get('account') or (chosen['instance'] if chosen and arm['provider'] == chosen['arm']['provider'] else None)
        if chosen is None and not overrides:
            selection = {'arm': arm, 'accounts': routing.catalog_instances(available, arm['provider']), 'state': 'no_route_target',
                         'target': None, 'authentication': 'not_attested'}
        else:
            selection = resolve_arm(arm, available, available_meta, account, free_route=normal_free_routes.declared(
                policy.get('free_routes', []), arm['provider'], arm['model']))  # the routed arm may be a qualified free one
        final_instance = selection['target']['providerInstanceId'] if selection['target'] else account
        entry = accounts.get(final_instance) or {}
        quota_info = quota_context(quota, quota_meta, arm, entry.get('quota_provider'), entry.get('quota_source'), at)
        final_arm = {k: arm[k] for k in ('provider', 'model', 'effort')}
        routing.finalize(routing_block, ctx, op, final_arm, final_instance, selection, routed=routed, overridden=bool(overrides))
    else:
        selection = resolve_arm(arm, available, available_meta, overrides.get('account', args.account_hint),
                                free_route=declared_route)
        quota_info = quota_context(quota, quota_meta, arm, args.quota_provider, args.quota_source)
    context = dict(op) if op else {'id': None, 'known_gaps': ['No policy operating point selected'], 'evidence_refs': [], 'escalate_to': []}
    alternatives = []
    for link in context.get('escalate_to', []):
        if link not in ops:
            raise ValueError(f'policy escalation link missing: {link}')
        linked_arm = ops[link]['expands_to']
        alternatives.append({'op': link, 'selection': resolve_arm(linked_arm, available, available_meta),
                             'policy_context': ops[link]})
    return_value = {'schema_version': 1, 'decision_id': decision_id, 'request': request,
                   'recorded_at': datetime.now(timezone.utc).isoformat(), 'parent': request['parent'],
                   'policy_version': policy['policy_version'], 'catalog_ref': policy['catalog_ref'],
                   'policy_path': str(args.policy.resolve()), 'policy_sha256': getattr(args, 'pack_policy_sha256', None) or digest(policy),
                   'effective_policy_sha256': digest(policy), 'policy_generated_at': policy.get('generated_at'),
                   'policy_context': context, 'confidence_semantics': 'ordinal evidence/prior; not probability or optimality',
                   'selection': selection, 'target': selection['target'],
                   'launch_ready': selection['target'] is not None,
                   'launch_readiness_basis': 'catalog and effort surface only; auth and quota not attested',
                   'availability': available_meta, 'quota': quota_info, 'alternatives': alternatives,
                   'reason': args.reason, 'overrides': overrides}
    if routing_block:
        return_value['routing'] = routing_block
    if facts:
        return_value['launch_facts'] = facts
    if escalation:
        return_value['escalation'] = escalation
    if relaunch:
        return_value['relaunch'] = relaunch
    offer = None
    if routing_block and dest_meta['state'] == 'loaded':
        required = routing_block['independence']
        vendors, complete = routing.maker_vendor_coverage(required['maker'])
        independence = {'level': required['required'], 'maker_vendors': vendors, 'maker_complete': complete} if required['required'] else None
        receipt_rows = read_receipts(args.receipts) if args.relaunch_of else []
        family = (next((item.get('task_family') for item in policy.get('operating_points', [])
                        if item.get('id') == args.op), None))
        priority = (policy.get('routing', {}).get('destination_priority_by_task_family', {}).get(family, []))
        routing_block['destination'], offer = destinations.decide(
            destinations.prioritize(dest_entries, priority), purpose=args.purpose, facts=facts, skip=skip, reason=args.reason, request_id=decision_id, simulate=simulation,
            independence=independence, lineage=lambda name: destinations.chain(receipt_rows, args.relaunch_of, name), op=args.op, now=at, at_monotonic=at_monotonic)
    elif routing_block:
        routing_block['destination'] = destinations.not_considered(dest_meta['state'])
    if not route:
        preferred_target = None
        resolve_receipts = read_receipts(args.receipts) if args.relaunch_of else []
        lineage = lambda name: destinations.chain(resolve_receipts, args.relaunch_of, name)
        if prefer_destination and dest_meta['state'] == 'loaded':
            entries = [entry for entry in dest_entries if 'target' in entry and not destinations.is_typed(entry)]
            eligible = [entry for entry in entries if destinations.eligibility(entry, args.purpose, args.op) is None]
            resolve_accounts, _ = route_inputs.read_accounts(args.accounts)
            accepted = [entry for entry in eligible
                        if destinations.dispatch_for(entry, lineage(entry['name'])[0] or decision_id)['root_accepted']]
            dispatchable = [entry for entry in accepted
                            if (resolve_accounts.get(entry['target']['providerInstanceId']) or {}).get('billing') != 'metered' and
                            destinations.catalog_target(available, entry['target'])]
            # Preserve factual and explicit declines even if there is no catalog dispatch.
            if skip or (eligible and all(destinations.fact_reasons(facts, e) for e in eligible)):
                considered = eligible
            else:
                considered = dispatchable if args.inputs == 'github' else []
            block, preferred = destinations.decide(
                considered, purpose=args.purpose, op=args.op, facts=facts, skip=skip, reason=args.reason,
                request_id=decision_id, simulate=False,
                lineage=lineage, now=at, at_monotonic=at_monotonic)
            if not considered and eligible:
                if args.inputs is None:
                    code, source = destinations.INPUTS_UNKNOWN['code'], 'facts'
                elif not accepted:
                    code, source = 'decision_id_not_accepted', 'lineage'
                else:
                    code, source = 'target_not_dispatchable', 'catalog'
                block['fallback'] = {'destination': eligible[0]['name'], 'reasons': [code], 'source': source}
            return_value['resolve_destination'] = block
            if skip:
                block['parent_skip'] = {'reasons': skip, 'note': args.reason}
            if preferred:
                dispatch = preferred.pop('_dispatch')
                model = return_value['selection'].get('arm')
                return_value = clear_targets(return_value)
                return_value['model_alternative'] = {'arm': model, 'requires_skip_destination': True}
                return_value['destination'] = preferred['name']
                return_value['destination_offer'] = preferred
                return_value['target'] = dict(dispatch['target'])
                return_value['launch_ready'] = True
                capacity_reason = destinations.free_capacity_reason(preferred['name'], preferred['capacity'])
                return_value['reason'] = capacity_reason
                return_value['launch_readiness_basis'] = capacity_reason + '; destination is in the live catalog'
                return_value['dispatch'] = {'clientRequestId': decision_id, 'mode': 'async',
                                            'brief_first_line': dispatch['brief_first_line'], 'root_decision_id': dispatch['root_decision_id']}
                preferred_target = dispatch['target']
                return_value = withhold_unfunded(return_value, resolve_accounts, at, preferred_target)
        elif prefer_destination and skip:
            return_value['resolve_destination'] = destinations.not_considered(dest_meta['state']) | {
                'parent_skip': {'reasons': skip, 'note': args.reason}}
        return_value['destination_skip'] = destinations.resolve_skip(dest_entries, dest_meta, args.purpose, args.op)
        alternatives = [entry for entry in dest_entries if not args.relaunch_of or
                        'max_chain_failures' not in entry or lineage(entry['name'])[1] < entry['max_chain_failures']]
        root_decision_id = lineage(dest_entries[0]['name'])[0] if args.relaunch_of and dest_entries else None
        alternative = (destinations.resolve_alternative(alternatives, dest_meta, args.purpose, args.op, facts, decision_id,
                                                         available, available_meta['state'], root_decision_id=root_decision_id)
                       if args.inputs == 'github' and (not prefer_destination or (not skip and available_meta['state'] == 'missing')) else None)
        if alternative:
            return_value['destination_alternative'] = alternative  # advisory: no target, ranking or judgment reads it
    if routing_block:
        # Descriptive only: added once the destination is decided, so no ranking, target or judgment can depend on it.
        rows, state, _ = observation_store.read_observations(args.observations)
        found = observation_notes.notes(
            rows, state, read_receipts(args.receipts), at=at, params=policy.get('routing', {}), purpose=args.purpose,
            destination=(routing_block.get('destination') or {}).get('chosen') if offer else None,
            has_observe_command=any('observe_command' in e for e in dest_entries))
        if found:
            routing_block['calibration_notes'] = routing_block['calibration_notes'] | {'observations': found}
    proposed_destination = preferred_target if not route else None
    if offer:
        # The model pair is only a fallback now: its reasons stay visible and no longer need judgment.
        for reason in routing_block['judgment_reasons']:
            if reason['code'] not in ('review_without_maker', 'independence_without_maker'):
                reason |= {'applies_to': 'model_fallback', 'informational': True}
            else:
                reason['applies_to'] = 'destination'
        if (facts or {}).get('inputs') is None and 'typed' not in offer:
            routing_block['judgment_reasons'].append(destinations.INPUTS_UNKNOWN)
        if destinations.independence_unknown(offer, independence):
            routing_block['judgment_reasons'].append(destinations.INDEPENDENCE_UNKNOWN)
        routing_block['judgment_required'] = routing.judgment_needed(routing_block['judgment_reasons'])
        return_value['destination'] = offer['name']
        return_value['launch_ready'] = False
        return_value['launch_readiness_basis'] = 'destination chosen; no model target to dispatch'
        dispatch = offer.pop('_dispatch', None)
        # Keep the chosen structured proposal until authorization, even if no
        # catalog target can be emitted. It is not the fallback arm's identity.
        proposed_destination = dispatch['target'] if dispatch else None
        return_value['destination_offer'] = offer
        # Assembled in full first, then cleared once: no offer, capacity or submit field can bring a model target back.
        return_value = clear_targets(return_value)
        if dispatch:
            # The destination's own T3 target, only when the live catalog lists it; the model fallback stays cleared.
            found = destinations.catalog_target(available, dispatch['target'])
            state = 'decision_id_not_accepted' if not dispatch['root_accepted'] else 'in_catalog' if found else 'not_in_catalog'
            return_value['routing']['destination']['target_state'] = state
            if state == 'in_catalog':
                return_value['target'] = dict(dispatch['target'])
                return_value['launch_ready'] = True
                return_value['launch_readiness_basis'] = ('destination target listed in the live catalog; dispatch with delegate_task: '
                                                          'clientRequestId = decision_id, mode async, brief_first_line as the first line')
                return_value['dispatch'] = {'clientRequestId': decision_id, 'mode': 'async',
                                            'brief_first_line': dispatch['brief_first_line'], 'root_decision_id': dispatch['root_decision_id']}
            elif state == 'not_in_catalog':
                return_value['launch_readiness_basis'] = 'destination chosen; its target is not in the live catalog; submit by hand'
            else:
                return_value['launch_readiness_basis'] = ('destination chosen; the root decision ID does not match its request_id_pattern; '
                                                          'submit by hand or re-route with a matching decision ID')
    if routing_block and not offer:
        if routing_block['chosen'] is None and available_meta['state'] != 'snapshot':
            return_value = withheld(return_value, 'catalog_unavailable',
                                   'catalog unavailable; supply --available auto or a fresh catalog file and route again',
                                   'wait_catalog_unavailable', available_meta)
        else:
            prior = (((ctx.get('substitution') or {}).get('state') or {}).get('_prior') or {})
            chosen = routing_block['chosen']
            return_value = withhold_without_headroom(
                return_value, args.critical_path, choice=extensions.get('choice'), at=at,
                prior_hold=prior.get(chosen['instance']) if chosen else None)
    if routing_block and (return_value.get('target') or proposed_destination):
        return_value = withhold_unfunded(return_value, accounts, at, return_value.get('target') or proposed_destination,
                                         ctx, args.op)
    elif (routing_block and not offer and available_meta['state'] == 'snapshot'
          and routing_block['chosen'] is None and not routing_block['final']['overridden']):
        unclassified = next((row for row in routing_block['trace']
                             if (row.get('detail') or {}).get('reason') == 'billing_unclassified'), None)
        if unclassified:
            return_value = withhold_unclassified(return_value, unclassified['instance'])
    apply_experimental_route_policy(return_value, policy, at, available=available, destination_target=proposed_destination)
    if 'destination_offer' not in return_value:
        account = (return_value.get('target') or {}).get('providerInstanceId') or overrides.get('account') or args.account_hint
        active = ctx['directives'] if route else directive_store.active(
            directive_store.read_directives(args.directives), at, policy.get('routing', {}).get('directive_max_days'))
        excluded = account_exclusions(active, args.op, arm, account)
        if excluded:
            return_value = refused(return_value, 'account_excluded', excluded, account)

    if simulation:
        simulated = return_value['target']
        return_value = clear_targets(return_value)
        return_value['simulated_target'] = simulated
        return_value['launch_ready'] = False
        return_value['launch_readiness_basis'] = 'simulation only; no dispatchable target'
        return_value['simulation'] = {'now': at.isoformat(), 'real_clock_at_evaluation': datetime.now(timezone.utc).isoformat(),
                                      'note': 'simulation only; not a dispatch decision'}

    if 'task_link' in extensions:
        return_value['task_link'] = extensions['task_link']
    return_value['choice'] = capture_choice(return_value, extensions.get('choice'))

    def commit_quota():
        if route and not simulation and ctx['substitution']:
            state = ctx['substitution']['state']
            quota_substitution.commit(args.quota_state, state)
            # Recorded receipts are snapshots before the post-append commit.
            # Keep their output identical on replay; unrecorded routes can report it.
            if not args.record:
                summary = return_value['routing']['quota_substitution']
                summary['state_written'] = state['written']
                if state['write_error']:
                    summary['state_write_error'] = state['write_error']
            elif state['write_error']:
                # The receipt is already stored and must stay identical on replay, so say it on stderr.
                print(f"WARN quota substitution state not written after the receipt: {state['write_error']}", file=sys.stderr)

    if (facts or {}).get('snapshot') and return_value.get('destination') != 'dot':
        snapshot_inputs.delete(decision_id)
    if args.record:
        if route and ctx['substitution']:
            return_value['routing']['quota_substitution']['state_commit'] = 'after_receipt'
        recorded = append_receipt(args.receipts, return_value, extensions)
        if recorded.get('replayed'):
            proposed = next((entry.get('target') for entry in dest_entries if entry['name'] == recorded.get('destination')), None)
            apply_experimental_route_policy(recorded, policy, datetime.now(timezone.utc), replay=True, destination_target=proposed)
            return destinations.historical_handoff(recorded)
        commit_quota()
        return recorded
    commit_quota()
    return return_value


def dispatch_identities(result, available=None, destination_target=None):
    """Identify every returned target, retaining provider identity across receipt replay.

    Old receipts have selection arms but no identity list. Destination targets need
    the catalog driver on fresh evaluation; store it so replay never needs live I/O.
    """
    nodes = []

    def visit(value):
        if isinstance(value, dict):
            nodes.append(value)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(result)
    # A generic override replaces the routed pair, so the routed target is no longer a governed destination.
    routing = result.get('routing') or {}
    superseded = {id(routing['chosen'])} if ((routing.get('final') or {}).get('overridden')
                                             and isinstance(routing.get('chosen'), dict)) else set()
    nodes = [node for node in nodes if id(node) not in superseded]
    if destination_target:
        nodes.append({'target': destination_target})
    stored = (result.get('data_policy') or {}).get('targets', [])
    known = {(row['account'], row['model']): row['provider'] for row in stored}
    for node in nodes:
        arm, target = node.get('arm'), node.get('target')
        if isinstance(arm, dict) and isinstance(target, dict) and arm.get('model') == target.get('model'):
            known[(target.get('providerInstanceId'), target.get('model'))] = arm.get('provider')
    live = {provider_instance(row): driver_family(row) for row in providers(available or {})}
    # Refused destinations have no remaining targets. Their descriptive identities
    # must still be governed on replay after declarations or catalog rows disappear.
    identities = list(stored) if result.get('destination') else []
    overrides = (result.get('request') or {}).get('overrides') or {}
    for node in nodes:
        target = node.get('target')
        if not isinstance(target, dict):
            continue
        account, model = target.get('providerInstanceId'), target.get('model')
        provider = live.get(account, known.get((account, model), target.get('driverKind')))
        # Legacy OpenCode receipts/destinations can predate stored provider identity.
        if provider is None and account == 'opencode':
            provider = 'opencode'
        options = target.get('options') or {}
        effort = next((options[key] for key in ('effort', 'reasoningEffort', 'thinking', 'variant', 'thinking_level') if key in options),
                      None)
        identity = {'provider': provider, 'model': model, 'account': account, 'effort': effort}
        if identity not in identities:
            identities.append(identity)
    # A failed direct resolution must still explain a governed request's refusal.
    # A destination replaces this selection, so its fallback cannot authorize it.
    if not result.get('destination'):
        selection = result.get('selection') or {}
        arm = selection.get('arm') or {}
        if arm and selection.get('target') is None:
            identities.append({'provider': arm.get('provider'), 'model': arm.get('model'),
                               'account': overrides.get('account') or (result.get('request') or {}).get('account'),
                               'effort': arm.get('effort')})
    return identities


# The router's own selection bases for a free route: gate-qualified, or asserted adequate by the owner.
AUTOMATIC_FREE_SELECTIONS = ('qualified_free_route', 'owner_authorized_route')


def routed_free_choice(identity, request, routed, route):
    """True when the router itself chose this exact governed identity: a route with no override and no destination,
    whose chosen arm and account are the identity and the declared route's own account. The caller's public assertion and the declared scope are still checked."""
    arm = (routed or {}).get('arm') or {}
    return (request.get('route') is True and not request.get('overrides')
            and all(arm.get(key) == identity[key] for key in ('provider', 'model', 'effort'))
            and (routed or {}).get('instance') == identity['account'] == route['account']
            and (routed or {}).get('selection_basis') in AUTOMATIC_FREE_SELECTIONS)


def normal_route_choice(identity, request, routed, route, item):
    """True when the router itself chose this exact normal identity through its qualified operation."""
    arm = (routed or {}).get('arm') or {}
    return (item['basis'] in (normal_free_routes.QUALIFIED_BASIS, normal_free_routes.OWNER_BASIS)
            and request.get('route') is True and not request.get('overrides')
            and all(arm.get(key) == identity[key] for key in ('provider', 'model', 'effort'))
            and (routed or {}).get('instance') == identity['account'] == route['account']
            and (routed or {}).get('selection_basis') in AUTOMATIC_FREE_SELECTIONS)


def normal_target_refusal(identity, request, sensitive, routes, evaluated_at, *, proof_class=None,
                          generic_destination=False, routed=None):
    """Current authorization for one normal-route identity: exact declaration, public floor, op, proof and effort.

    An automatic choice authorizes only a `qualified_free` or `owner_authorized` operation. Every other normal target, including an
    `unvalidated` one, needs exact overrides with a reason; availability never upgrades confidence by itself.
    """
    route = normal_free_routes.declared_identity(routes, identity['provider'], identity['model'], identity['account'])
    if route is None:
        model_route = normal_free_routes.declared(routes, identity['provider'], identity['model'])
        return model_route, ('account_not_declared_for_normal_route' if model_route else 'model_not_declared_for_normal_route')
    if sensitive:
        return route, 'sensitive_inputs'
    if normal_free_routes.requires_public(route) and request.get('data_classification') != 'public':
        return route, 'public_classification_required'
    if request.get('data_classification') == 'sensitive':
        return route, 'sensitive_inputs'
    if generic_destination:
        return route, 'governed_destination_unsupported'
    op = request.get('op')
    item = normal_free_routes.operation(route, op) if op else None
    if item is None:
        return route, normal_free_routes.OPERATION_MISSING
    if proof_class not in item['proof_classes']:
        return route, normal_free_routes.PROOF_MISSING
    if identity['effort'] not in item['efforts']:
        return route, normal_free_routes.EFFORT_MISSING
    if not normal_free_routes.is_current(route, evaluated_at):
        return route, normal_free_routes.EVIDENCE_FUTURE
    overrides = request.get('overrides') or {}
    explicit = (bool((request.get('reason') or '').strip())
                and all(overrides.get(key) == identity[key] == route[key] for key in ('provider', 'model', 'account'))
                and overrides.get('effort') is not None and overrides['effort'] == identity['effort'])
    if not (explicit or normal_route_choice(identity, request, routed, route, item)):
        return route, 'exact_normal_override_required'
    return route, None


def normal_binding_refusal(result, identity, route, destination_target=None):
    """Check every actual target's carrier key, without changing historical identities or options."""
    routed = result.get('routing') or {}
    superseded = routed.get('chosen') if (routed.get('final') or {}).get('overridden') else None
    targets = []

    def visit(value):
        if isinstance(value, dict):
            if value is superseded:
                return
            target = value.get('target')
            if (isinstance(target, dict)
                    and target.get('providerInstanceId') == identity['account']
                    and target.get('model') == identity['model']):
                targets.append(target)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(result)
    if isinstance(destination_target, dict):
        targets.append(destination_target)
    key = route['effort_option']
    effort_keys = {'effort', 'reasoningEffort', 'thinking', 'variant', key}
    if not targets:
        return 'effort_binding_not_declared_for_normal_route'
    for target in targets:
        options = target.get('options')
        if (not isinstance(options, dict) or set(options).intersection(effort_keys) != {key}
                or options[key] != identity['effort']):
            return 'effort_binding_not_declared_for_normal_route'
    return None


def free_route_kind(identity, previous, request, replay, normal_routes):
    """Which declaration governs one target identity: `normal`, or `experimental` for the retired legacy contract.

    A stored normal or experimental state keeps its own rules on replay. An explicit experimental request stays
    legacy. A pre-governance receipt (replay with no stored state) keeps the legacy identification it was recorded
    under and gains nothing from a later normal declaration.
    """
    state = previous.get('state') or ''
    if state == 'allowed_public_normal':
        return 'normal'
    if state.startswith('allowed_public_experimental') or request.get('experimental_route') is True:
        return 'experimental'
    if replay and not state:
        return 'experimental'
    if normal_free_routes.declared(normal_routes, identity['provider'], identity['model']):
        return 'normal'
    return 'experimental'


def apply_experimental_route_policy(result, policy, evaluated_at, *, available=None, replay=False, destination_target=None):
    """Authorize actual governed targets once, for both fresh decisions and historical replay.

    The name is historical. Only `free_routes` (normal) authorizes a zero-price target. The retired legacy
    `experimental_free_routes` declaration no longer exists, so a stored legacy identity is refused on every path.
    Identification is intentionally independent of current declarations:
    revoking a route cannot turn its old receipts into ordinary authorized dispatches. OpenCode's legacy
    namespace identifies old governed targets; it grants no permission.
    """
    normal_routes = policy.get('free_routes', [])
    previous = result.get('data_policy') or {}
    governed_models = ({row['model'] for row in normal_routes}
                       | {previous.get('route')} | {row['model'] for row in previous.get('targets', [])})
    governed = [identity for identity in dispatch_identities(result, available, destination_target)
                if (identity['provider'] == 'opencode' or identity['account'] == 'opencode'
                    or (identity['model'] or '').startswith('opencode/')
                    or identity['model'] in governed_models)]
    request = result.get('request') or {}
    if not governed:
        if request.get('experimental_route') and not result.get('destination') and not replay:
            raise ValueError('--experimental-route is retired: the free route is a normal declaration and needs no flag')
        return
    sensitive = bool(request.get('sensitive') or (result.get('launch_facts') or {}).get('sensitive'))
    proof_class = (result.get('launch_facts') or {}).get('proof_class')
    for identity in governed:
        normal = free_route_kind(identity, previous, request, replay, normal_routes) == 'normal'
        if normal:
            route, refusal = normal_target_refusal(identity, request, sensitive, normal_routes, evaluated_at,
                                                   proof_class=proof_class,
                                                   generic_destination=bool(result.get('destination')),
                                                   routed=(result.get('routing') or {}).get('chosen'))
            if refusal is None:
                refusal = normal_binding_refusal(result, identity, route, destination_target)
        else:
            route, refusal = None, EXPERIMENTAL_UNDECLARED_REFUSAL
        if refusal:
            break
    if replay and refusal is None:
        return  # Preserve an authorized historical snapshot byte-for-byte.
    if normal:
        item = normal_free_routes.operation(route, request.get('op')) if route and request.get('op') else None
        result['data_policy'] = {'route': identity['model'], 'account': identity['account'], 'provider': identity['provider'],
                                 'classification': request.get('data_classification') or 'unknown',
                                 'basis': item['basis'] if item else None, 'targets': governed,
                                 'state': 'refused' if refusal else 'allowed_public_normal',
                                 'refusal': NORMAL_REPLAY_REFUSAL if replay and refusal else refusal}
    else:
        result['data_policy'] = {'route': identity['model'], 'account': identity['account'],
                                 'classification': request.get('data_classification') or 'unknown',
                                 't3_transport': (route or {}).get('t3_transport') or {},
                                 'targets': governed,
                                 'state': 'refused' if refusal else 'allowed_public_experimental',
                                 'refusal': EXPERIMENTAL_REPLAY_REFUSAL if replay and refusal else refusal}
    if refusal is None:
        return
    cleared = clear_targets(result, refuse_submission=True,
                            basis=REFUSED_NORMAL_READINESS if normal else REFUSED_READINESS)
    result.clear()
    result.update(cleared)
    if isinstance(result.get('selection'), dict):
        result['selection'] |= {'state': 'data_policy_refused', 'target': None}
    result['launch_ready'] = False
    result['launch_readiness_basis'] = REFUSED_NORMAL_READINESS if normal else REFUSED_READINESS
    result.pop('simulated_target', None)
    if result.get('routing'):
        result['routing']['judgment_reasons'].append({'code': 'experimental_data_policy_refused',
                                                      'detail': result['data_policy']['refusal'],
                                                      'applies_to': 'final'})
        result['routing']['judgment_required'] = True
