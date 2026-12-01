"""Deterministic routing mechanism. It holds no model names and no preferences.

The pack carries the policy: candidate arms with their evidence basis, and the routing parameters.
`route` pairs each candidate arm with each live catalog account, removes the pairs that a filter
rejects, ranks the rest by a lexicographic key, and explains each step in a trace. It never learns
from outcomes and it never dispatches work.
"""
import math
from datetime import timedelta

import allowance
import pacing
import drain
import quota_bands
import quota_substitution
from directives import matching
from runtime_sources import digest, driver_family, provider_instance, providers, quota_context, quota_forecast, quota_forecast_absent, quota_forecast_window, quota_runout, resolve_arm

ROUTER_VERSION = 1
ARM_KEYS = ('provider', 'model', 'effort')
PACE_RANK = {'on_track': 0, 'unknown': 1, 'at_risk': 2}
USED_PCT_FALLBACK_MAX_AGE = timedelta(hours=1)
USED_PCT_FALLBACK_MAX_PCT = 90   # at 90% used or more, no pace stays unknown: usage alone is not evidence the account is on track
AVAILABILITY_RANK = {'healthy': 0, 'unknown': 1, 'demoted': 2}
DEMOTING = ('rate_limit', 'transport')
SELECTION_BASIS = {'primary': 'primary', 'task_benchmark_prior': 'evidence_prior', 'qualified_free': 'qualified_free_route',
                   'owner_authorized': 'owner_authorized_route'}
EVIDENCE_LABEL = {'primary': 'primary', 'task_benchmark_prior': 'prior', 'qualified_free': 'qualified',
                  'owner_authorized': 'owner-asserted', 'unvalidated': 'unvalidated'}
INDEPENDENCE_LEVELS = ('vendor', 'family', 'model')
EFFECTS = ('avoid', 'prefer', 'authorize', 'allow-metered')
# The filter that removes a pair, in the order the contract applies them, and the reason that a bypass of it raises.
FINAL_REASONS = {'not_runnable': 'final_not_runnable', 'requires_not_met': 'final_requires_not_met',
                 'billing_not_subscription': 'final_metered_without_directive', 'funding_unverified': 'final_funding_unverified',
                 'avoid_directive': 'final_avoided',
                 'quota_exhausted': 'final_quota_exhausted', 'independence': 'final_independence_bypassed'}
SUBSTITUTED = 'quota_substitution_exception'


def expand_candidates(op):
    """Ordered candidates: the op's `expands_to` as the primary, then the pack's `candidates` as alternates."""
    rows = [dict(op['expands_to'], basis='primary'), *op.get('candidates', [])]
    return [{'arm': {k: row[k] for k in ARM_KEYS}, 'basis': row['basis'], 'prior': row.get('prior'),
             'known_gaps': row.get('known_gaps', []), 'evidence_refs': row.get('evidence_refs', []),
             'requires': row.get('requires')} for row in rows]


def catalog_instances(available, family):
    return sorted({instance for provider in providers(available)
                   if isinstance(instance := provider_instance(provider), str) and driver_family(provider) == family})


def quota_view(quota, quota_meta, arm, entry, pace_windows, now, bands=None, drain_entry=None, hold=None):
    """Quota facts for one account: exhaustion, pace class, and the window that binds the pace.

    Pace is `unknown` for an unmapped account, a quota source that is not a plain snapshot, a pace
    window with no forecast, an expired window, or no pace window at all. Unknown is never headroom.
    With `bands` (see `quota_bands`), the pace window with the least headroom binds, and the pace is `at_risk`
    when that headroom is not positive; a reset time that is unusable makes the pace `unknown`.
    A live `drain_entry` (see `drain`) makes the pace `on_track` and is recorded as `drain`; the projection stays as read.
    """
    view = {'state': 'unmapped', 'provider_id': None, 'source_id': None, 'fetched_at': None, 'cache': None,
            'windows': [], 'exhausted': False, 'pace': 'unknown', 'pace_reason': 'unmapped_account', 'binding': None}
    if bands:
        view['banded'] = True
    if not entry or not entry.get('quota_provider'):
        return view
    provider_id, source_id = entry['quota_provider'], entry.get('quota_source')
    info = quota_context(quota, quota_meta, arm, provider_id, source_id, now)
    forecast = quota_forecast(quota, provider_id, source_id) or {}
    projections = {name: {'projected_pct': pct} for name, pct in forecast.items()}
    for window in info['windows']:
        name = window['name']
        raw = quota_forecast_window(quota, provider_id, source_id, name)
        utilization = window.get('utilization')
        reset = quota_substitution.parse_time(window.get('resets_at'))
        fetched_at = quota_substitution.parse_time(info.get('timestamp'))
        sample_is_fresh = (fetched_at is not None and timedelta(0) <= now - fetched_at <= USED_PCT_FALLBACK_MAX_AGE)
        if (name not in projections and isinstance(raw, dict) and raw.get('indicator') == 'unknown'
                and sample_is_fresh and window['state'] == 'reported' and type(utilization) in (int, float)
                and math.isfinite(utilization) and 0 <= utilization < USED_PCT_FALLBACK_MAX_PCT and reset and reset > now):
            projections[name] = {'projected_pct': utilization, 'projection_basis': 'used_pct_no_pace'}
    forecast = {name: detail['projected_pct'] for name, detail in projections.items()}
    runout = quota_runout(quota, provider_id, source_id)
    cache = quota.get('cache')
    windows = [w | projections.get(w['name'], {'projected_pct': None}) |
                    {'remaining_pct': max(0, 100 - w['utilization']) if isinstance(w.get('utilization'), (int, float)) else None}
               for w in info['windows'] if w['relevant'] or w['name'] in pace_windows]
    view.update(state=info['state'], provider_id=provider_id, source_id=source_id, fetched_at=info.get('timestamp'),
                cache=cache if isinstance(cache, dict) else None, windows=windows, source_state=quota_meta['state'])
    if info['state'] != 'snapshot':
        return view | {'pace_reason': f'quota_{info["state"]}'}
    view['exhausted'] = any(w['state'] == 'exhausted' for w in info['windows'])
    by_name = {w['name']: w for w in windows}
    configured = [name for name in pace_windows if name in by_name or name in forecast]
    considered = list(configured)
    held_window = None
    if bands:
        considered += [name for name in runout if name not in considered and name in by_name and by_name[name]['relevant']]
        # A short-window guard owns its hysteresis until release or reset. A
        # cleared runout signal alone must not make that window disappear.
        if hold and hold['window'] not in pace_windows:
            reset = quota_substitution.parse_time(hold.get('resets_at'))
            name = hold['window']
            window = by_name.get(name)
            if (reset is None or reset > now) and (window is None or quota_substitution.same_window(
                    hold, {'window': name, 'resets_at': window['resets_at']}) is not False):
                held_window = name
                if name not in considered:
                    considered.append(name)
    if not considered:
        return view | {'pace_reason': 'no_pace_window'}
    # a live drain entry needs current use only, not a forecast: it can apply when the forecast or band is missing
    usable = all(name in by_name and by_name[name]['state'] != 'stale' for name in configured)
    if drain_entry and usable:
        view['drain'] = drain.status(drain_entry, drain.current_pct([by_name[name] for name in configured]), now)
    draining = (view.get('drain') or {}).get('applies', False)
    on_track = {'pace': 'on_track', 'pace_reason': None, 'binding': None}
    if any(name not in forecast or name not in by_name or by_name[name]['state'] == 'stale' for name in considered):
        # Numeric normalization can discard malformed values, and usage rows need
        # not cover every supplied projection. Neither is genuine forecast absence.
        view['forecast_absent'] = quota_forecast_absent(quota, provider_id, source_id, names=set(by_name) | set(considered))
        if runout:
            view['runout'] = runout
        return view | (on_track if draining else {'pace_reason': 'no_forecast_or_expired_window'})
    if bands:
        banded = {name: quota_bands.headroom(bands, forecast[name], by_name[name]['resets_at'], now) for name in considered}
        if any(found is None for found in banded.values()):
            return view | (on_track if draining else {'pace_reason': 'no_band_for_window'})
        for name in considered:
            if name in runout:
                # The owner's band stays visible. Running out before reset has
                # no headroom even inside that band; record the effective cap.
                limit = min(banded[name]['band']['high'], 100, forecast[name])
                banded[name] |= {'headroom': round(limit - forecast[name], 2),
                                 'headroom_limit_pct': limit, 'exhaustion': runout[name]}
        binding = min(considered, key=lambda name: (banded[name]['headroom'], name))
        pace = 'on_track' if banded[binding]['headroom'] > 0 else 'at_risk'
    else:
        binding = max(considered, key=lambda name: (forecast[name], name))
        pace = 'at_risk' if forecast[binding] >= 100 else 'on_track'
    bindings = {name: {'window': name, 'projected_pct': forecast[name],
                       **({'projection_basis': projections[name]['projection_basis']} if 'projection_basis' in projections[name] else {}),
                       'utilization': by_name[name]['utilization'],
                       'remaining_pct': by_name[name]['remaining_pct'], 'resets_at': by_name[name]['resets_at']}
                      | (banded[name] if bands else {}) for name in considered}
    # Hold ownership decides release; the worst current window decides risk.
    # Keeping them separate prevents an older hold from hiding a hotter window.
    if held_window and forecast[held_window] >= banded[held_window]['band']['low']:
        view['hold_binding'] = bindings[held_window]
    return view | {'pace': 'on_track' if draining else pace,
                   'pace_reason': 'runs_out_before_reset' if bands and binding in runout and not draining else None,
                   'binding': bindings[binding]}


def quota_summary(views, instance, arm, view):
    """Store the full quota view once in `views`; return the key that a trace row cites.

    The key is the instance. A view that differs by arm (relevant windows) gets the model name appended.
    """
    key = instance
    if key in views and views[key] != view:
        key = f'{instance}:{arm["model"]}'
    views[key] = view
    return key


def quota_row(view, ref):
    """What a filter or rank key used from the quota view; the full view is in `routing.quota`[ref]."""
    row = {'pace': view['pace'], 'pace_reason': view['pace_reason'], 'exhausted': view['exhausted'],
           'projected_pct': view['binding']['projected_pct'] if view['binding'] else None, 'ref': ref}
    if view.get('banded'):
        row['headroom'] = view['binding']['headroom'] if view['binding'] else None
    return row


def availability_view(failures, demote_count, instance):
    """`healthy`, `unknown` or `demoted`. Only rate_limit and transport events demote. Telemetry gone is unknown.

    Failure events that do not join to an instance could belong to any of them, so availability is unknown for all.
    """
    if failures['state'] != 'observed' or demote_count is None:
        return {'class': 'unknown', 'reason': failures['reason'] or 'no_demote_count_in_pack', 'events': {}}
    if failures.get('unjoined'):
        return {'class': 'unknown', 'reason': 'unjoined_failure_events', 'unjoined': failures['unjoined'], 'events': {}}
    events = failures['instances'].get(instance, {})
    demoting = sum(events.get(name, 0) for name in DEMOTING)
    return {'class': 'demoted' if demoting >= demote_count else 'healthy', 'reason': None,
            'demoting_events': demoting, 'threshold': demote_count, 'events': events}


def maker_targets(maker):
    """The (vendor, requested model) pairs that a checker must differ from. Empty when the maker's vendor is unknown.

    A maker with several child runs lists every run whose vendor is known.
    """
    if maker.get('runs'):
        return [(r['provider'], r['model']) for r in maker['runs'] if r['provider']]
    if maker['requested'] is None or maker['vendor']['value'] is None:
        return []
    return [(maker['vendor']['value'], maker['requested']['model'])]


def maker_vendor_coverage(maker):
    """(known vendors, complete). Complete is false when any maker run has an unknown vendor, or when there is no maker."""
    if not maker:
        return [], False
    if maker.get('runs'):
        return sorted({r['provider'] for r in maker['runs'] if r['provider']}), all(r['provider'] for r in maker['runs'])
    vendors = sorted({v for v, _ in maker_targets(maker)})
    return vendors, bool(vendors)


def independence_check(level, maker, arm, line_of, vendor_of=lambda provider, model: provider):
    """(ok, requested_only, why_not). A different vendor is fixed by the T3 driver kind.

    `vendor_of` names the vendor that trained a model. By default it is the driver kind. A free route that serves another
    vendor's model through its own driver declares that vendor, so a checker never shares a vendor with its maker.

    Within one vendor, family and model rest on the requested model only, so they are `requested_only`.
    The family is the model line from `line_of`: a different version of the same line is the same family,
    and a line that is unknown cannot pass. The checker must pass against every maker target.
    """
    requested_only = False
    for vendor, model in maker_targets(maker):
        if vendor_of(vendor, model) != vendor_of(arm['provider'], arm['model']):
            continue
        if level == 'vendor':
            return False, False, 'same_vendor'
        requested_only = True
        if level == 'family':
            mine, theirs = line_of(arm['provider'], arm['model']), line_of(vendor, model)
            if mine is None or theirs is None:
                return False, False, 'line_unknown'
            if mine == theirs:
                return False, True, 'same_family'
        elif arm['model'] == model:
            return False, True, 'same_model'
    return True, requested_only, None


def eligibility(candidate, authorizers, proof_class):
    """(class, selection_basis, reasons). Class 0 selects without judgment, class 1 needs it."""
    reasons = []
    requires = (candidate['requires'] or {}).get('proof_class')
    if requires and proof_class is None:
        reasons.append('requires_unknown')
    basis = candidate['basis']
    selection = SELECTION_BASIS.get(basis)
    if basis == 'unvalidated':
        if authorizers:
            selection = 'authorized_exception'
        else:
            reasons.append('unvalidated_candidate')
    return (1 if reasons else 0), (None if reasons else selection), reasons


def assess_pair(ctx, op_id, arm, instance, requires, free_route=None):
    """Every fact and every filter hit for one (arm, account) pair, in the contract's filter order.

    `route` removes a pair on its first hit. The final pair after an override gets the same assessment,
    so the owner sees every filter that the override bypassed. `free_route` is the declared free route that
    a qualified candidate came from; it makes the pair free only on the declared account.
    """
    facts = {'provider': arm['provider'], 'model': arm['model'], 'account': instance, 'op': op_id}
    matched = {effect: matching(ctx['directives'], effect, **facts) for effect in EFFECTS}
    entry = ctx['accounts'].get(instance)
    billing = entry['billing'] if entry else 'unmapped'
    free_route = free_route if free_route and free_route['account'] == instance else None
    selection = resolve_arm(arm, ctx['available'], ctx['available_meta'], instance, free_route=free_route)
    holds = ((ctx['substitution'] or {}).get('state') or {}).get('_prior') or {}
    view = quota_view(ctx['quota'], ctx['quota_meta'], arm, entry, ctx['pace_windows'], ctx['now'], ctx['bands'],
                      ctx['drain'].get(instance), holds.get(instance))
    proof_class = ctx['proof_class']
    hits = []
    if selection['state'] != 'catalog_present':
        hits.append(('not_runnable', {'state': selection['state']}))
    if requires and proof_class is not None and proof_class not in requires:
        hits.append(('requires_not_met', {'proof_class': proof_class, 'requires': requires}))
    if free_route:
        billing = 'free'
    if billing not in ('subscription', 'free') and not matched['allow-metered']:
        hits.append(('billing_not_subscription', {'billing': billing}))
    elif billing == 'metered' and 'funding' in entry and not funded(entry['funding'], ctx['now']):
        hits.append(('funding_unverified', {'verified_until': entry['funding']['verified_until']}))
    if matched['avoid']:
        hits.append(('avoid_directive', {'directives': [d['id'] for d in matched['avoid']]}))
    if view['exhausted']:
        hits.append(('quota_exhausted', {'windows': [w['name'] for w in view['windows'] if w['state'] == 'exhausted']}))
    requested_only = False
    if ctx['level'] and ctx['maker']:
        ok, requested_only, why = independence_check(ctx['level'], ctx['maker'], arm, ctx['line_of'], ctx['vendor_of'])
        if not ok:
            hits.append(('independence', {'level': ctx['level'], 'why': why}))
    return {'matched': matched, 'billing': billing, 'selection': selection, 'view': view, 'hits': hits, 'requested_only': requested_only}


def funded(funding, now):
    """True when the owner's own check of the account's credit still holds. The router cannot read a balance, so an
    account that declares `funding` is metered work only until `verified_until`; null or a past time is unverified."""
    until = quota_substitution.parse_time(funding['verified_until'])
    return until is not None and until > now


NEUTRAL_ARM = {'provider': None, 'model': '', 'effort': None}


def substitution_context(params, accounts, quota, quota_meta, now, state_path, *, write, authorized_by, stack=None):
    """The `substitution` input of `make_context`, or None when neither the pack nor the user policy enables the feature.

    Each mapped subscription account gets the binding projection of its pace windows. Those windows are
    the same for every model, so the arm does not matter here. An account with no known projection is
    unknown: neither constrained nor a substitution target.
    """
    bands = params.get('quota_bands')
    thresholds = {'quota_bands': bands} if bands else params.get('quota_substitution')
    if not thresholds:
        return None
    def observed(memory):
        # Evaluate against the same locked memory snapshot that will be updated.
        found = {}
        for instance, entry in sorted(accounts.items()):
            if entry['billing'] != 'subscription' or not entry.get('quota_provider'):
                continue
            view = quota_view(quota, quota_meta, NEUTRAL_ARM, entry, params.get('pace_windows', []), now, bands,
                              (params.get('drain_accounts') or {}).get(instance), memory.get(instance))
            if (view.get('drain') or {}).get('applies'):
                continue  # draining leaves this account's stored memory unchanged
            binding = view.get('hold_binding') or view['binding']
            found[instance] = ({k: binding[k] for k in ('projected_pct', 'window', 'resets_at', 'utilization', 'band', 'headroom', 'exhaustion') if k in binding}
                               if binding else None)
        return found
    return {'thresholds': thresholds, 'authorized_by': authorized_by,
            'state': quota_substitution.evaluate(state_path, thresholds, observed, now, write=write, stack=stack),
            'ranks': {instance: entry['substitution_rank'] for instance, entry in accounts.items() if entry.get('substitution_rank') is not None}}


def is_review(op, params):
    return op.get('task_family') in params.get('review_task_families', [])


def make_context(op, params, *, available, available_meta, quota, quota_meta, accounts, directives, maker, independence,
                 proof_class, line_of, failures, freshness, now, substitution=None, critical_path=False,
                 free_candidates=(), exhausted_pools=None, vendor_of=None):
    """The inputs that every pair assessment shares. A review op without a pack `independence_default` requires `vendor`.

    `level_source` says where the level came from: the `flag`, the `pack` or the `mechanism_default`.
    `substitution` is None when the pack does not enable quota substitution, else {thresholds, state, ranks}.
    `critical_path` is the caller's launch fact (see `pacing`); it changes nothing without forecast bands.
    `free_candidates` are the declared free routes that this request qualifies for; `route` ranks them after the pack's candidates.
    `exhausted_pools` maps each exhausted allowance pool (see `allowance`) to its stored row; `vendor_of(provider, model)` names the
    model's vendor for checker independence.
    """
    review = is_review(op, params)
    if independence:
        level, source = independence, 'flag'
    elif review:
        level, source = params.get('independence_default', 'vendor'), 'pack' if 'independence_default' in params else 'mechanism_default'
    else:
        level, source = None, None
    return {'available': available, 'available_meta': available_meta, 'quota': quota, 'quota_meta': quota_meta,
            'accounts': accounts, 'directives': directives, 'maker': maker, 'level': level, 'level_source': source, 'review': review,
            'proof_class': proof_class, 'line_of': line_of, 'failures': failures, 'freshness': freshness,
            'pace_windows': params.get('pace_windows', []), 'bands': params.get('quota_bands'), 'now': now,
            'substitution': substitution, 'critical_path': critical_path is True, 'demote_count': params.get('failure_demote_count'),
            'free_candidates': list(free_candidates), 'drain': params.get('drain_accounts') or {},
            'allowance': exhausted_pools or {}, 'vendor_of': vendor_of or (lambda provider, model: provider)}


def tag(reasons, applies_to):
    return [r | {'applies_to': applies_to} for r in reasons]


def final_view(ctx, op, arm, instance, views, free_route=None):
    """The final pair after an override, through the same filters and judgment rules as a routed pair.

    The override stays allowed. The block records every filter that the override bypassed. The reasons
    are the routed-pair rules applied to the final pair, plus one `final_*` reason per bypassed filter.
    The final pair is matched to a pack candidate by exact provider, model and effort, because evidence
    is keyed on the exact arm; a pair that the pack does not name, including an effort change, is
    `unvalidated`.
    """
    key = ('provider', 'model', 'effort')
    candidate = next((c for c in expand_candidates(op) if all(c['arm'][k] == arm[k] for k in key)),
                     {'basis': 'unvalidated', 'requires': None})
    found = assess_pair(ctx, op['id'], arm, instance, (candidate['requires'] or {}).get('proof_class'), free_route)
    view = found['view']
    ref = quota_summary(views, instance, arm, view)
    bypassed = [{'filter': name, 'detail': detail} for name, detail in found['hits']]
    _, _, ineligible = eligibility(candidate, found['matched']['authorize'], ctx['proof_class'])
    reasons = [{'code': FINAL_REASONS[name], 'detail': detail} for name, detail in found['hits']]
    reasons += pair_reasons(ctx, arm=arm, instance=instance, pace=view['pace'], eligibility_reasons=ineligible,
                            requested_only=found['requested_only'] and not any(name == 'independence' for name, _ in found['hits']))
    sub = ctx['substitution']
    if sub and instance in sub['state']['constrained']:
        constrained = sub['state']['constrained'][instance]
        reasons.append({'code': 'final_account_quota_constrained',
                        'detail': {'instance': instance, 'projected_pct': constrained['projected_pct'], 'window': constrained['window']}})
    exhausted = ctx['allowance'].get(allowance.pool_key(free_route)) if free_route and free_route.get('allowance') else None
    if exhausted:
        # The override stays exact. The caller learns that the pool is spent until its known reset.
        reasons.append({'code': 'final_allowance_exhausted', 'informational': True,
                        'detail': {'pool': allowance.pool_key(free_route), 'exhausted_until': exhausted['until']}})
    cooling = pacing.cooldown(ctx['failures'], instance, ctx['demote_count'], DEMOTING)
    if cooling['state'] == 'cooling_down':
        # The override stays exact. The caller learns when recent failures leave the lookback.
        reasons.append({'code': 'final_account_cooling_down', 'informational': True, 'detail': {'instance': instance} | cooling})
    return {'billing': found['billing'], 'filters_bypassed': bypassed, 'pace': view['pace'], 'quota_ref': ref}, tag(reasons, 'final')


def route(op, params, ctx):
    """Return the `routing` block. `chosen` is None when no pair survives every filter."""
    demote_count = params.get('failure_demote_count')
    failures = ctx['failures']
    trace = []
    conflicts = []
    applied = set()
    views = {}
    drains = {}  # instance -> drain status, kept by exact identity (a quota ref key is not an identity)
    candidates = expand_candidates(op) + ctx['free_candidates']
    for index, candidate in enumerate(candidates):
        arm = candidate['arm']
        normal_basis = candidate['basis'] if candidate.get('normal_free') else None
        instances = catalog_instances(ctx['available'], arm['provider'])
        if candidate.get('free_route'):
            instances = [i for i in instances if i == candidate['free_route']['account']]  # a declaration is exact: other accounts are not it
        base = {'candidate': index, 'arm': arm, 'basis': candidate['basis']}
        if not instances:
            state = ctx['available_meta']['state']
            trace.append(base | {'instance': None,
                                 'removed_by': 'no_catalog_account' if state == 'snapshot' else 'catalog_unavailable',
                                 'detail': {'catalog': state, **({'issue': ctx['available_meta']['issue']} if ctx['available_meta'].get('issue') else {})}})
        for instance in instances:
            found = assess_pair(ctx, op['id'], arm, instance, (candidate['requires'] or {}).get('proof_class'), candidate.get('free_route'))
            matched, view = found['matched'], found['view']
            applied.update(d['id'] for rows in matched.values() for d in rows)
            row = base | {'instance': instance, 'billing': found['billing'],
                          'exact_override_required': normal_basis == 'unvalidated',
                          'directives': {effect: [d['id'] for d in rows] for effect, rows in matched.items() if rows}}
            if matched['avoid'] and (matched['prefer'] or matched['authorize']):
                conflicts.append({'candidate': index, 'instance': instance, 'avoid': [d['id'] for d in matched['avoid']],
                                  'overridden': [d['id'] for d in matched['prefer'] + matched['authorize']], 'resolution': 'avoid wins'})
            row['quota'] = quota_row(view, quota_summary(views, instance, arm, view))
            if view.get('drain'):
                drains[instance] = view['drain']
            if found['hits']:
                removed, detail = found['hits'][0]
                trace.append(row | {'removed_by': removed, 'detail': detail})
                continue
            if found['billing'] == 'unmapped':
                # A metered directive is not a billing classification. Only mark pairs
                # that passed the other filters so the no-choice diagnostic stays precise.
                trace.append(row | {'removed_by': 'billing_not_subscription',
                                    'detail': {'billing': 'unmapped', 'reason': 'billing_unclassified'}})
                continue
            if candidate.get('free_route'):
                exhausted = ctx['allowance'].get(allowance.pool_key(candidate['free_route'])) if candidate['free_route'].get('allowance') else None
                if exhausted:
                    trace.append(row | {'removed_by': 'allowance_exhausted',
                                        'detail': {'pool': allowance.pool_key(candidate['free_route']), 'exhausted_until': exhausted['until']}})
                    continue
            if candidate.get('free_route') and found['billing'] == 'free':
                cooling = pacing.cooldown(failures, instance, demote_count, DEMOTING)
                if cooling['state'] == 'cooling_down':
                    trace.append(row | {'removed_by': 'cooling_down', 'detail': cooling})
                    continue
            klass, selection_basis, reasons = eligibility(candidate, matched['authorize'], ctx['proof_class'])
            health = availability_view(failures, demote_count, instance)
            # Explicit owner preference follows eligibility. Zero source price then precedes
            # quota draining and pace: spending subscription tokens is not a model preference.
            price_class = 0 if normal_basis in ('qualified_free', 'owner_authorized') else 1
            rank = {'eligibility': klass, 'price_class': price_class, 'prefer': 0 if matched['prefer'] else 1,
                    'pace': PACE_RANK[view['pace']],
                    'availability': AVAILABILITY_RANK[health['class']], 'candidate_order': index,
                    'projected_pct': view['binding']['projected_pct'] if view['binding'] else None, 'instance': instance}
            if ctx['drain']:
                rank['drain'] = 0 if (view.get('drain') or {}).get('applies') else 1
            if ctx['bands']:
                rank |= {'headroom': view['binding']['headroom'] if view['binding'] else None,
                         'resets_at': view['binding']['resets_at'] if view['binding'] else None}
            trace.append(row | {'removed_by': None, 'availability': health, 'eligibility_reasons': reasons,
                                'selection_basis': selection_basis, 'requested_only_independence': found['requested_only'], 'rank': rank,
                                '_target': found['selection']['target'], '_authorizers': matched['authorize'], '_view': view})
    survivors = sorted((t for t in trace if t['removed_by'] is None), key=lambda t: rank_tuple(t['rank']))
    picked, move, unavailable = substituted_row(ctx, survivors)
    held = {instance for instance, row in (((ctx['substitution'] or {}).get('state') or {}).get('report') or {}).items()
            if row.get('state') in quota_substitution.ACTIVE_STATES} if ctx['bands'] else set()
    picked, pace_decision = pacing.pick(survivors, picked, held, ctx['critical_path']) if ctx['bands'] else (picked, None)
    chosen = chosen_view(picked, candidates) if picked else None
    for position, row in enumerate(survivors):
        row['rank_position'] = position
    for row in trace:
        for private in ('_authorizers', '_target', '_view'):
            row.pop(private, None)
    unknown_line = sum(1 for t in trace if t['removed_by'] == 'independence' and t['detail']['why'] == 'line_unknown')
    reasons = routed_reasons(ctx, chosen, picked, conflicts, unknown_line)
    if unavailable:
        reasons += tag([{'code': 'quota_substitution_unavailable',
                         'detail': {'constrained': {instance: {k: row[k] for k in ('projected_pct', 'window')}
                                                    for instance, row in ctx['substitution']['state']['constrained'].items()}}}], 'routed')
    reasons = pacing.relax_pacing_reasons(reasons, pace_decision)
    drained = drain_summary(ctx, drains, chosen) if ctx['drain'] else None
    if drained and drained['chosen_drained']:
        applied_entry = drained['accounts'][chosen['instance']]
        reasons += tag([{'code': 'drain_account_active', 'informational': True,
                         'detail': {'instance': chosen['instance']} | {k: applied_entry[k] for k in ('reason', 'until_current_pct', 'current_pct', 'expires_at')}}], 'routed')
    block = {'router_version': ROUTER_VERSION, 'params': params, 'params_sha256': digest(params),
            'independence': {'required': ctx['level'], 'required_source': ctx['level_source'], 'maker': ctx['maker']},
            'directives_applied': sorted(applied), 'directives_unmatched': sorted(d['id'] for d in ctx['directives'] if d['id'] not in applied),
            'conflicts': conflicts,
            'rank_keys': ['eligibility', 'prefer', 'price_class (normal qualified free before paid work)', *(['drain_account'] if ctx['drain'] else []),
                          'pace', 'availability', 'candidate_order',
                          'headroom below band upper (most first), then earliest reset' if ctx['bands'] else 'projected_pct (load-balancing heuristic)', 'instance'],
            'quota': views, 'trace': trace, 'chosen': chosen, 'judgment_required': judgment_needed(reasons), 'judgment_reasons': reasons}
    if drained:
        block['drain_accounts'] = drained
    if ctx['substitution']:
        block['quota_substitution'] = quota_substitution.summary(ctx['substitution'], move=move)
    if pace_decision:
        block['pacing'] = pace_decision
    return block


def drain_summary(ctx, drains, chosen):
    """The `routing.drain_accounts` block: every configured entry with whether it applied, and why not when it did not.

    An account with no quota reading (not in the catalog, unmapped, stale) has unknown use, so its entry does not apply.
    """
    rows = {}
    for instance, entry in sorted(ctx['drain'].items()):
        rows[instance] = drains.get(instance) or drain.status(entry, None, ctx['now'])
    return {'accounts': rows, 'chosen_drained': bool(chosen and rows.get(chosen['instance'], {}).get('applies'))}


def substituted_row(ctx, survivors):
    """(row to choose, move, unavailable). The best row is chosen unless it sits on a constrained account.

    A constrained best row is replaced by `quota_substitution.substitute` when that finds a pair. The substitute
    keeps its evidence basis. This is an owner-authorized exception by the pack policy, so `unvalidated_candidate`
    does not apply to it; every other judgment reason still does. `unavailable` is true when a constrained best
    row has no substitute.
    """
    sub = ctx['substitution']
    best = survivors[0] if survivors else None
    if not sub or best is None or best['instance'] not in sub['state']['constrained']:
        return best, None, False
    found = quota_substitution.substitute(survivors, sub)
    if found is None:
        return best, None, True
    known = sub['state']['known']
    side = lambda row: {'instance': row['instance'], 'model': row['arm']['model'], 'effort': row['arm']['effort'],
                        'projected_pct': known.get(row['instance'])}
    picked = found | {'selection_basis': SUBSTITUTED, 'eligibility_reasons': [r for r in found['eligibility_reasons'] if r != 'unvalidated_candidate']}
    return picked, {'from': side(best), 'to': side(found)}, False


def finalize(block, ctx, op, arm, instance, selection, *, routed, overridden):
    """Add `routed` and `final` to the routing block. With an override, `judgment_required` follows the final pair.

    The routed reasons stay in the list, tagged `routed`. A final pair with no target needs judgment.
    """
    if instance:
        # A declared free route binds its exact account. Pass it for an override too: the pair only
        # becomes free when the account matches, so an override to another account keeps its billing.
        free_route = next((c['free_route'] for c in ctx['free_candidates'] if c['arm'] == arm), None)
        facts, final_reasons = final_view(ctx, op, arm, instance, block['quota'], free_route)
    else:
        facts, final_reasons = {'billing': None, 'filters_bypassed': [], 'pace': None, 'quota_ref': None}, []
    if selection['target'] is None and overridden:
        final_reasons += tag([{'code': 'final_target_null', 'detail': {'state': selection['state'], 'account': instance}}], 'final')
    block |= {'routed': routed, 'final': {'arm': arm, 'account': instance, 'overridden': overridden, 'target': selection['target']} | facts}
    if overridden:
        block['judgment_reasons'] += final_reasons
        block['judgment_required'] = judgment_needed(final_reasons)


def judgment_needed(reasons):
    return any(not r.get('informational') for r in reasons)


def rank_tuple(rank):
    if 'headroom' in rank:
        reset = quota_bands.reset_time(rank['resets_at'])
        load = (float('inf') if rank['headroom'] is None else -rank['headroom'], float('inf') if reset is None else reset)
    else:
        load = (float('inf') if rank['projected_pct'] is None else rank['projected_pct'],)
    return (rank['eligibility'], rank['prefer'], rank.get('price_class', 1), rank.get('drain', 1), rank['pace'], rank['availability'], rank['candidate_order'], load, rank['instance'])


def chosen_view(row, candidates):
    candidate = candidates[row['candidate']]
    authorizers = row['_authorizers'] if row['selection_basis'] == 'authorized_exception' else []
    return {'candidate': row['candidate'], 'arm': row['arm'], 'instance': row['instance'], 'target': row['_target'],
            'basis': candidate['basis'], 'selection_basis': row['selection_basis'], 'evidence': EVIDENCE_LABEL[candidate['basis']],
            'prior': candidate['prior'], 'known_gaps': candidate['known_gaps'], 'evidence_refs': candidate['evidence_refs'],
            'authorized_by': [{'id': d['id'], 'source': d['source'], 'until': d['until']} for d in authorizers],
            'pace': row['quota']['pace'], 'quota_binding': row['_view']['binding'], 'availability': row['availability']['class']}


def routed_reasons(ctx, chosen, row, conflicts, unknown_line):
    """Judgment reasons for the routed pair, each tagged `routed`. A non-empty list means the parent decides."""
    reasons = []
    if unknown_line:
        reasons.append({'code': 'independence_line_unknown', 'detail': {'level': ctx['level'], 'pairs_removed': unknown_line}})
    if chosen is None:
        return tag([{'code': 'no_eligible_pair', 'detail': 'every candidate pair was removed by a filter'}] + reasons, 'routed')
    reasons += pair_reasons(ctx, arm=chosen['arm'], instance=chosen['instance'], pace=chosen['pace'],
                            eligibility_reasons=row['eligibility_reasons'], requested_only=row['requested_only_independence'],
                            paced=row['billing'] != 'free')
    if conflicts:
        reasons.append({'code': 'directive_conflict', 'detail': [c['avoid'] + c['overridden'] for c in conflicts]})
    return tag(reasons, 'routed')


def pair_reasons(ctx, *, arm, instance, pace, eligibility_reasons, requested_only, paced=True):
    """The judgment rules that depend on one (arm, account) pair; the routed pair and the final pair share them.

    Each reason is {code, detail}. `informational` reasons keep the target. A routed free pair has no quota
    to pace, so it passes `paced=False`.
    """
    level, maker, failures = ctx['level'], ctx['maker'], ctx['failures']
    reasons = [{'code': code, 'detail': arm} for code in eligibility_reasons]
    if paced and pace != 'on_track':
        reasons.append({'code': 'pace_not_on_track', 'detail': pace})
    events = failures['instances'].get(instance, {}) if failures['state'] == 'observed' else {}
    if events.get('auth_config'):
        reasons.append({'code': 'auth_config_events', 'detail': {'instance': instance, 'count': events['auth_config']}})
    if level and maker:
        if maker['provenance'] == 'unknown':
            reasons.append({'code': 'independence_maker_unknown', 'detail': maker.get('issue')})
        if requested_only:
            reasons.append({'code': 'independence_requested_only', 'detail': level})
        if maker['provenance'] == 'caller_claim':
            reasons.append({'code': 'independence_caller_claim', 'detail': 'maker vendor and model are the caller\'s claim'})
    if level and not maker:
        code = 'review_without_maker' if ctx['review'] else 'independence_without_maker'
        reasons.append({'code': code, 'detail': 'independence cannot be checked'})
    for newer in ctx['freshness'].get('newer_ga_not_in_pack', []):
        if newer['pack_model'] == arm['model']:
            reasons.append({'code': 'newer_ga_model_not_in_pack', 'informational': True, 'detail': newer})
    return reasons
