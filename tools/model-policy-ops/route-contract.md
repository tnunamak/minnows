# `route` delivery contract (v1, revision 28)

Status: revision 37, 2026-10-29. Revision 37 separates missing forecast data from quota exhaustion and records caller pacing decisions (see the changelog). Revision 36 adds the `owner_authorized` free-route basis (see the changelog). Revision 35 retires the legacy experimental DeepSeek declaration (see the changelog). Revision 34 lets the per-user overlay set an operating point's default arm, alternates, default purpose and xhigh/max reason (see the changelog). Revision 33 bounds observe reads with a private rowid cursor, short batches, indexed lookups and a time budget (see the changelog). Revision 32 lets the user overlay drain an account (see the changelog). Revision 31 lets `route` choose a qualified free route without overrides (see the changelog). Revision 29 adds optional user-overlay forecast bands that schedule among qualified pairs by headroom, a wait receipt when none has headroom, and an account `funding` check (see the changelog). Revision 28 adds an optional per-purpose op scope to destination entries (see the changelog). Revision 27 makes the default route/resolve stdout one small line; `--json` prints the full receipt (see the changelog). Revision 26 records why each destination was not used on every route and resolve receipt (see the changelog). Revision 25 adds optional public-source qualification for implement.oracle-bounded and docs.lookup with oracle proof and high effort. It preserves primary recommendations and generic governed destination refusal. Current qualification is checked on fresh selection and both replay paths. Revision 24 authorizes every actual returned target through one fresh/replay boundary, including destination replacements and nested targets. Revoked declarations cannot authorize old receipts. New effort surfaces require an explicit policy tuple. Revision 23 records owner authorization for public-only experimental T3 evaluation of the exact OpenCode DeepSeek route; sensitive and unknown inputs, undeclared models, and ordinary operations remain refused. Sandbox and MCP isolation remain future hardening. Revision 22 refuses undeclared OpenCode `variant` models and requires unexpired route evidence at evaluation time. The expiry is a local seven-day policy horizon, not a vendor end date; `--now` remains a non-dispatchable simulation. It records that public classification is a caller assertion and shares one durable validator. Revision 21 adds exact, public-input-only experimental free routes. Revision 20 lets a destination return its own T3 target (see the changelog). Revision 19 ties each quota constraint to one quota window, so a constraint never crosses a reset (see the changelog). Revision 18 fixes independence without a maker, defers quota-state commits until acceptance and requires timezone-aware observation timestamps. Revision 17 moves quota-substitution thresholds out of the shipped pack into a per-user overlay (see the changelog). Revision 16 adds quota-aware substitution to `route` (see the changelog). Revision 15 adds observation notes to `route` (see the changelog). Revision 13 applies the observe round-3 review (see the changelog). Revision 12 applies the observe round-2 review (see the changelog). Revision 11 applies the observe review (see the changelog). Revision 10 adds `observe` (see the changelog). Revision 9 applies the destinations round-2 review (see the changelog). Revision 8 applies the destinations review (see the changelog). Revision 7 adds destinations (see the changelog). Revision 5 applies the checker's round-2 findings (report r2): all
child runs of a maker, the directive cap on write and on read, and final-pair judgment after an
override (see the changelog). Revision 4 applies the independent checker's
findings (report r1): maker provenance from the T3 child run, a model line key for
independence and freshness, override safety, directive validation, alternates-only
`candidates`, and the AC6 clustering key. Revision 3 applied the scope review decision on evidence classification and the amendments from the owner-side
scope review (Astra). The bounded v1 direction is accepted. The implementation is
not accepted yet. This file is the spec for the maker, the independent checker,
and the acceptance journey.

## Motivation and scope of the evidence

In a local decision ledger, parents overrode the pack in most recorded
decisions. Their override reasons showed six kinds of decision that `resolve`
cannot make, so parents made them by hand, often repeating the same reason:

| ID | Decision | Addressed by `route`? |
|----|----------|-----------------------|
| D1 | Which account serves the model, given quota state and reset times | Yes |
| D2 | Which vendor substitutes when the op's arm is blocked | Yes, within quality eligibility |
| D3 | Checker independence from the maker | Yes |
| D4 | Time-bounded owner instructions, repeated on each launch | Yes, as directives with an expiry |
| D5 | A pack model that is missing from the catalog, or a newer model on the same line | Yes (no override seen; a silent failure is possible) |
| D6 | An account that is failing now (rate limits, transport errors) | Yes |

A large share of overrides chose a different arm to fit a specific task. `route`
does not automate that: it stays parent judgment, and `calibrate` reports
repeated clusters as candidate new ops. The ledger is one owner's, over about
one day. It is not a population rate, and it does not prove that each feature is
necessary.

## What v1 is, and what it is not

v1 is **operational adaptation plus proposals**. It is not automatic quality
calibration.

- Operational adaptation is automatic at each `route` call. The inputs are quota
  pace and exhaustion (clawmeter), availability classified from T3 failure
  events, live catalog presence, and directive expiry. These inputs change the
  route without a human step.
- Quality evidence (outcomes, closes) is descriptive decision support. It never
  reorders candidates. Assignment is not random, closes are mostly parent claims,
  procedure costs overlap, and parent overhead is unknown.
- Proposals (`calibrate`, and the notes embedded in each `route` output) suggest
  changes to the pack. They never apply a change.

Non-goals: learned quality routing, dot routing (the dot-first skill rule stays),
dispatch, dollar estimates, T3 app changes, network calls other than the existing
local CLIs, and redistribution of AA data.

## Mechanism and policy are separate

The **mechanism** is the code in `lib/routing.py`. It contains no model names and
no preferences. The **policy** is the pack data. Each op has an optional
`candidates` list. Every candidate is an exact arm with eligibility data:

```json
{"provider": "claude", "model": "claude-opus-5-5", "effort": "high",
 "basis": "primary | task_benchmark_prior | unvalidated",
 "evidence_refs": ["catalog://..."], "prior": {"board": "AA Terminal-Bench 4.0", "board_cited_for_op": true, "effort_matched": true,
           "harness_matched": false, "note": "48.0 vs 29.8 at medium (pack gap text, 2026-10-07)"},
 "known_gaps": ["No local validation as a reviewer"],
 "requires": {"proof_class": ["oracle"]}}
```

- `candidates` lists the **alternates only**. The primary is always the op's
  `expands_to` (`basis: primary`), implied and not repeated. When `candidates` is
  absent, there are no alternates. A `candidates` row has the basis
  `task_benchmark_prior` or `unvalidated`. `resolve`, `check`, `list` and `show`
  do not depend on candidates beyond their schema.
- `task_benchmark_prior` is a prior. It is not proof that the arm is adequate for the
  task. It is allowed only when all three of these conditions are true:
  - the board is one that the pack cites for this op's task family;
  - the comparison is at the same effort;
  - the candidate is clearly at or above the primary on that board.

  Even then, the harness differs: the board's harness is not T3, Claude Code or
  Codex. These candidates are eligible for automatic selection, and the output
  labels them `evidence: prior`.
- `unvalidated` covers these cases:
  - weaker arms;
  - arms with no comparable evidence;
  - aggregate-only support (an intelligence index or ARC);
  - mixed boards that disagree;
  - a board from another task family (task transfer).

  An unvalidated candidate stays available, but selecting it needs judgment.
- `requires` is optional. `proof_class` uses the existing launch-fact values. When
  the launch fact is absent (unknown), a candidate that requires a value is not
  eligible without judgment.

## Inputs

### Free route gate (normal declaration)

The zero-price route is declared under the root `free_routes` list. The retired `experimental_free_routes` key is a pack error. The normal declaration qualifies exactly `implement.oracle-bounded` and `docs.lookup`, requiring `--proof-class oracle` and high effort, and declares `review.rule-check` as an unvalidated alternative that needs exact reasoned overrides. Implementation is limited to small PUBLIC source changes whose full acceptance standard has a deterministic oracle. Lookup is limited to known PUBLIC sources with a structured fact oracle, excluding open-ended research. Primary recommendations are unchanged. `review.audit`, `implement.standard` and `advisor.deep` remain excluded. The current normal `fanout.explore` free-route authorization is separate from the retired experimental authority: its `owner_authorized` declaration allows `judged` or `none` proof at high effort. The experimental retirement did not remove that current declaration. `resolve --no-op` does not authorize the free route.

For a governed public route, pass `--task-digest sha256:<64 lowercase hex>` to `route` or `resolve`: hash the UTF-8 bytes of the exact task text the caller will send. The authorization hook supplies the digest of the actual text to `authorize-launch`. For an otherwise allowed launch, it refuses with `task_digest_missing_in_receipt`, `task_digest_missing_in_call`, or `task_digest_mismatch` when that binding is absent or different. Receipts without a digest must be rerouted before launch. A digest binds the caller's public declaration to the task text; it does not establish that the text is public.

Both qualified operations support `route` and `resolve` with exact provider/model/effort/account overrides, a reason and `--data-classification public`. No experimental flag exists. `--sensitive` always refuses. Public classification and proof class are caller assertions, not content scanning, proof certification or a runtime sandbox guarantee. `--inputs github` does not establish public contents. The free billing exception matches only the exact tuple; paid or unknown models and account aliases do not inherit it. Effort option keys and values come from the live T3 catalog and appear in `target.options`.

**Qualified free candidates.** `route` adds a declared free route to the candidate list, after
the pack's candidates, when all of these hold: the op is one of the route's qualified
operations; `--proof-class` is in that qualification's `proof_classes`; `--data-classification public` is
given and `--sensitive` is not; the declaration's evidence is current at the evaluation
time; and the effort is the qualified effort. The candidate has `basis: qualified_free`, evidence
label `qualified`, and `selection_basis: qualified_free_route`. It is class 0 (no judgment) and `requires` the
qualified proof class. The ordinary filters then apply to it: live catalog account and effort surface,
`avoid` directives, checker independence and quota exhaustion. The free billing exception matches only the declared
account. A free pair has no quota to pace, so it never adds `pace_not_on_track`. The router removes the pair
as `cooling_down` while the account has `failure_demote_count` demoting events inside the lookback; unknown
telemetry is `unknown` availability, which ranks after healthy and is neither a permanent block nor healthy.
No cooldown is stored: the next route reads the events again.
An unqualified op, proof class or effort, missing or `sensitive` classification, future evidence, a
missing catalog entry and an avoided account add no candidate or remove it. The decision needs no flag,
`--override` or `--reason`; the receipt keeps `request.overrides` empty and `routing.final.overridden: false`.
The authorization check on the returned target accepts either the exact manual override or the router's own
`qualified_free_route` choice, and then applies the same scope and currency checks, on fresh decisions and on replay.
A receipt that the current declaration no longer qualifies is refused on replay, as before.

The current entry is `opencode` / `opencode/deepseek-v4.1-flash-free` / account
`opencode`, temporarily free at $0 as of 2026-10-15. Auth is recorded as
`none_observed_owner_smoke` with official docs inconclusive. Numeric rate limits
remain unknown despite no observed throttles in the small matched benchmark.
The pack records the upstream zero-retention/no-training attribution separately
from OpenCode's unpaid-content service-improvement terms. Temporary source fees
do not measure provider usage or complete workflow cost; both remain unknown.
The bundled evidence records eight pairs across six contexts, 16 deterministic
gate passes and one review inspection-scope failure. It does not establish broad
audit quality or 16 whole-task acceptances.

Missing, future-dated, malformed or expired source evidence refuses the route.
The UTC expiry is a local seven-day recheck horizon, not a vendor end date.
Undeclared OpenCode models using `variant` are refused. Shared OpenCode host
tools and injected `t3_thread_read` private-thread access remain known risks;
provider sandbox and MCP isolation remain later hardening. Private repositories,
PDPP data, secrets, Jev text and personal data are prohibited.

Fresh target authorization and receipt replay require current exact identity,
operation, proof, effort and source evidence eligibility. Replay checks recorded
launch facts on early lookup and locked append-race replay, without rewriting
historical ledger bytes. Stored governance metadata and legacy OpenCode
identities identify governed receipts after declarations are revoked or renamed.
Generic governed destinations remain refused even when catalog resolution fails;
fallback approval cannot authorize a replacement. Refusal recursively clears
targets, dispatch, submit, how_to and manual readiness advice in full and brief
output. Descriptive identity persists without submission authority. Ordinary
destinations and unrelated providers retain their existing behavior.

1. **Pack**: `candidates`, and an optional `routing` object with these declared
   parameters:
   - `pace_windows`, for example `["7d", "7d All"]`;
   - `failure_lookback_minutes` and `failure_demote_count`;
   - `review_task_families`;
   - `independence_default`, for example `vendor` for review. A review op
     (its `task_family` is in `review_task_families`) with no `independence_default`
     requires `vendor`; other ops require nothing;
   - `directive_max_days` (14): no directive may expire later than this;
   - `lineage_key`: maps each provider to the model-catalog field that names a
     model line, for example `{"claude": "family", "codex": "tier", "grok": "family"}`.
     A **line** is (provider, value of that field). Independence by family and the
     D5 freshness check both use it. A provider with no mapping, or a model that the
     model-catalog pack lacks, has line `unknown`.

   `check` validates all of them.
2. **Live catalog**: `--available FILE|auto`. The existing reader is unchanged.
3. **Quota**: `--quota FILE|auto` (`clawmeter --json`). It adds
   `forecast.windows.<name>.projected_pct` and records `fetched_at`, the cache
   state, and `resets_at` for each window. Pace class:
   - `exhausted`: the existing rule, utilization of 100 or more on a relevant
     window;
   - `at_risk`: projected 100 or more on a pace window;
   - `on_track`: all pace windows have a projection below 100 and the data is not
     stale;
   - `unknown`: no forecast, an expired reset time, a source error, or an
     unmapped account.

   Unknown is never treated as headroom.
4. **Account map**: `~/.config/model-policy/accounts.json` (override it with
   `--accounts`). It maps each T3 instance to `{quota_provider, quota_source,
   billing[, substitution_rank]}`. `free` and `subscription` pass without a
   metered-spend directive. `metered` passes only when an active `allow-metered`
   directive matches. A missing or unmapped billing classification is excluded.
5. **Directives**: `directives.jsonl` beside the receipts. Effects:
   - `avoid`: hard exclusion.
   - `prefer`: a rank key only.
   - `authorize`: a scoped permission to act on an `unvalidated` candidate without
     a new judgment. It does not change the evidence basis or remove a gap. The
     output keeps `basis: unvalidated` and adds `selection_basis:
     authorized_exception` with the directive ID, source and expiry. This is
     different from `selection_basis: primary` and from `selection_basis:
     evidence_prior`.
   - `allow-metered`.

   The match keys are `provider`, `model`, `account` and `op`. `--until` (RFC 3339),
   `--reason` and `--source owner|lead` are required. `--until` cannot be later than
   `directive_max_days`. `directive add` and `directive end` record the real clock and refuse `--now`, so
   a directive cannot be dated into the past or future. `route --now T` is a simulation: it cannot be recorded, every `target` key in its output is null (nested ones included), and it has `launch_ready: false`, `simulated_target` and `simulation`, and it never replays a stored receipt. A reader ignores a live row, reports it in
   `directives_rejected` (ID and reason), and `directive list` shows it as state `rejected`, when
   `until - recorded_at` exceeds `directive_max_days` or `recorded_at` is later than the
   evaluation time. `directive add` rejects a `provider`, `model` or `op` that the
   pack, the live catalog and the model catalog do not declare, and warns for an
   unknown `account`. `route` reports `directives_unmatched`: the active directives
   that matched no pair. A directives file that group or world can write is refused.
   A `prefer` never defeats a
   hard filter or quality eligibility. When an `avoid` and a `prefer` or
   `authorize` match the same pair, `avoid` wins and the conflict is reported.
   Expired directives are ignored. `directive list` shows active, expired, ended and rejected
   directives.
6. **Harness telemetry** (read-only): `--db ~/.t3/userdata/statev2.sqlite`.
   - Failure events come from terminal-failure turn items. They join to the
     instance through the run. If any event does not join, availability is
     `unknown` for all instances, and the count is reported.
   - Classes, with patterns on the observed text:
     - `rate_limit`: "rate limit reached".
     - `transport`: "Connection error", "stream closed", "stream disconnected",
       "Connection refused".
     - `auth_config`: "could not authenticate", "No conversation found", "Insufficient
       context allowance", "still running background agents".
     - `content_policy`: "flagged for possible".
     - `unknown`: everything else, for example "Claude API unknown" and "Provider
       turn failed".
     - User cancellations and interruptions are not failures.
   - Only `rate_limit` and `transport` count toward demotion. `auth_config` on an
     instance is reported and makes `judgment_required` true when it is the
     chosen instance. The other classes are reported only.
   - A missing db or a changed schema gives `availability: unknown`. It does not
     mean healthy, and route does not crash.
7. **Model catalog pack**: family, tier and status. With `lineage_key` it gives the
   model line, which is used for D5 and for family-level independence.
8. **Maker provenance**: `--maker DECISION_ID`, or `--maker-model PROVIDER:MODEL`
   as a caller claim for direct or native work.
   - Provenance levels:
     - `t3_run_config`: the maker's T3 child run has the same instance and model
       as the receipt target. Find the run through the audit join. An effort
       difference does not change provenance; it is reported in `effort_mismatch`.
     - `receipt_only`
     - `caller_claim`
     - `unknown`: the receipt has no target, or the run's instance or model differs
       from the receipt, or the run's instance is not in the live catalog, or the
       decision ID started several runs that differ in instance or model
       (issue `multiple_child_runs`; `runs` lists each one).
   - When the run is found, the vendor is the driver kind of the run's instance and
     the requested model is the run's `modelSelection`, never the receipt's. If the
     run differs from the receipt, the checker is still filtered against the run.
     With several runs, the checker is filtered against the vendors, lines and models of
     all of them. Runs that agree keep `t3_run_config`; an effort-only difference goes in
     `effort_mismatch`.
     `--maker-model` takes a provider that the pack or the live catalog names.
   - Two facts are kept apart in the output:
     - `maker_vendor: {value, basis}`, with basis `t3_driver_kind`, or `receipt_arm`
       when the receipt's instance is not in the live catalog, or `caller_claim`.
       A Claude driver cannot serve an OpenAI model, so the driver establishes the
       vendor.
     - `served_model: unattested`. T3 records the requested model, not the
       served model. So the served model is
     always `unverified`.
   - Vendor-level independence holds from provenance `t3_run_config` or
     `receipt_only`, because the T3 driver kind fixes the vendor.
   - Family-level and model-level independence rest on the requested model only.
     When the chosen pair depends on them (same vendor), `judgment_required` is
     true.
   - A different version of the same line is not independent (`gpt-5.6-sol` and
     `gpt-6.1-sol` share the line (codex, sol); `gpt-6-luna` is another line). When
     a line is `unknown`, family independence does not pass: the pair is removed and
     `independence_line_unknown` is a judgment reason.
   - `--independence vendor|family|model` sets the requirement. Default: the
     pack's `independence_default` for review families. `routing.independence.required_source`
     says where the level came from: `flag`, `pack` or `mechanism_default`.

## Algorithm

`route OP` expands each candidate to (arm, account) pairs.

**Filters** apply in this order. Each removal records its reason.

1. Not runnable (the existing `resolve_arm` rules).
2. Billing is not `free` or `subscription`, and no `allow-metered` directive matches; or the account declares
   `funding` and its `verified_until` is missing or past (`funding_unverified`).
3. An `avoid` directive matches.
4. A relevant window is exhausted.
5. The independence requirement fails against the maker.

An override (`--override`) stays allowed, because the parent decides. The final
pair after an override goes through the same filters and the same judgment rules as a
routed pair. The receipt records `final.billing`, `final.filters_bypassed` and
`final.pace`. Each bypassed filter raises a `final_*` reason: `final_not_runnable`,
`final_requires_not_met`, `final_metered_without_directive`, `final_avoided`,
`final_quota_exhausted`, `final_independence_bypassed`. The pair rules below (basis,
`requires`, pace, `auth_config`, independence provenance, missing maker, newer GA
model) apply to the final pair too. A final pair that the pack does not name is
`unvalidated`; a pair matches a pack candidate by exact provider, model and effort, so
an effort-only override is `unvalidated`.
A final pair with no target raises `final_target_null`. A final pair on a quota-constrained account (revision 16) raises `final_account_quota_constrained`.

**Rank** is lexicographic, and every key is printed:

1. Eligibility. `primary` and `task_benchmark_prior` (with `requires` met), and
   `authorize`-d exceptions, rank first. Candidates that need judgment rank after
   them.
2. A `prefer` directive.
3. Pace class: `on_track`, then `unknown`, then `at_risk`.
4. Availability: healthy, then unknown, then demoted.
5. Pack candidate order.
6. Load balancing: lower `projected_pct` on the binding pace window first.
   Unknown sorts last. With `quota_bands` (revision 29): the most headroom below the
   band upper limit first, then the earliest reset; unknown sorts last.
7. Instance ID.

**Quota substitution** (revision 16) runs after the rank, and only when the effective
`routing` object (the pack, with the per-user overlay of revision 17 merged in; the pack
does not ship it) has `quota_substitution: {activate_projected_pct, release_projected_pct}`
with `0 < release < activate <= 200`. An account is constrained when its binding
pace-window projection is at or above `activate_projected_pct`; it stays constrained
until the projection is below `release_projected_pct`, and between the two the previous
state holds (memory in `quota-substitution.json` beside the receipts, committed only after
a real-clock route passes validation and, when recording, successfully appends its receipt).
Unknown quota is not forecast headroom. Revision 37 permits a selected eligible model with a missing forecast and usable current nonexhausted readings, without relabelling pace as known; an explicit caller choice can acknowledge pacing. Missing readings alone still wait.

A constraint belongs to one window (revision 19): the binding window's name and its
`resets_at`. Two readings are the same window when the names match and the reset times
differ by at most 60 seconds (within one window the source's reset time moves by about a
second; consecutive windows differ by hours). At a reset boundary:

- a known reading of a different window drops the stored constraint; the new window
  is judged from the activation threshold, so the hysteresis band never carries a
  constraint into the next window;
- an unknown reading after the stored window's reset time ends the constraint
  (`ended_with_window`); the account is then unknown, not headroom, and its pace is
  `unknown`;
- an unknown reading before that time holds the constraint (`held_unknown`);
- an early reset followed only by unknown readings holds until the stored reset time,
  because nothing shows the window changed;
- a different window name always ends the stored constraint, and so does a stored reset
  time that has passed, even when the new reading's reset time is unusable;
- a stored row without a usable `resets_at` (written before revision 19, or observed from
  a source time without a zone, which is not stored) keeps the old rule, and the next
  known reading with a zoned reset time records it. Inside one window the stored reset
  time is not rewritten, so source jitter writes nothing.

`projected_pct` is the quota source's forecast, not observed use. Clawmeter projects
the elapsed-average rate to the reset, so early in a window it multiplies observed use
by window length over elapsed time. Clawmeter does not report how much of the window
the forecast is based on, so `route` cannot grade the forecast's reliability, and it does
not compute a second forecast. Rows carry `utilization` (observed) beside
`projected_pct` (forecast).

When the best pair sits on a constrained account, the first surviving pair of the op's pack candidates
on an account that is not constrained and has a known projection below the activation
threshold replaces it: candidate order, then the account's `substitution_rank`, then
lower projection, then instance ID. The substitute keeps its `basis`; `selection_basis`
is `quota_substitution_exception`, and `unvalidated_candidate` does not apply to it (an
exception authorized by the pack or the user policy that enables it). With no such pair, `route` keeps the
best pair and raises `quota_substitution_unavailable`. An override to a constrained
account raises `final_account_quota_constrained`. The record is `routing.quota_substitution`.

The quota sidecar lock is held from evaluation through acceptance. Any nested receipt
lock is acquired after that lock; no path acquires them in reverse order. Before an
append, the decision ID is rechecked under the receipts lock. A replay does not commit
its losing evaluation, and a validation or receipt-write error leaves the quota-state
JSON unchanged. The state file and its sidecar lock must differ from every other ledger, including
through a symlink or hard link. Acquiring the lock may create the directory and sidecar
lock file.
Unrecorded routes commit at the end and report `state_written` and any `state_write_error`.
Recorded receipts are immutable snapshots before the commit: `state_written` is false
and `state_commit: "after_receipt"` identifies the commit order, not its success or whether
a write was needed. The commit runs only after the receipt append is flushed, fsynced
and closed, while the quota lock remains held. State-write failures remain advisory; the receipt
stays accepted, the state may be stale, and a replay does not repair it. The quota-state
file holds the current persisted state.

Key 6 is a declared **load-balancing heuristic**, not a measure of subscription
value. The clawmeter projection already includes current use and the time to
reset. The output also reports `remaining_pct` and `resets_at`. No weights or
scalar utilities are used. Identical inputs give identical output.

**`judgment_required`** is true when any reason in this list applies. The output
lists the reasons. Each reason has `applies_to`: `routed` or `final`. Without an override,
all are `routed`. With an override, the list keeps the routed reasons for the record, and
`judgment_required` is true only when a non-informational `final` reason exists.
`independence_line_unknown` and `directive_conflict` describe the routing and are `routed`.

- There is no eligible pair (`target` is null).
- The chosen candidate is `unvalidated` and no `authorize` directive covers it.
- A `requires` fact is unknown.
- The chosen pair is not `on_track`.
- `auth_config` events exist on the chosen instance.
- Independence rests on requested-only family or model provenance, or the maker
  is `unknown` (whatever the reason), or a family line is `unknown`.
- The final pair after an override fails a filter (see above), has no target, or
  meets any rule in this list for the pair.
- A review op or an op with `--independence` has no maker. The reason is
  `review_without_maker` for review ops and `independence_without_maker` otherwise.
- Directives conflict for the chosen pair.
- A newer GA model on the same line as the chosen model is in the live catalog
  but not in the pack. This reason is informational: it is listed with
  `informational: true` and does not set `judgment_required`.

Even with judgment required, the best target is returned (unless it is null), and
the parent decides. `--override ... --reason` records both the routed choice and
the final choice.

**Evidence and notes (decision support only)**:

- For the chosen exact arm and op: decision counts, close counts by outcome, by
  check type and by launch `purpose` (`unknown` when absent), and follow-up
  coverage. The label is `descriptive_only`. The block carries a fixed
  `outcome_scope`: a close describes the delegated result only; for
  `purpose=review` it describes the review (findings accepted), not the success of
  the reviewed work or the cost of the whole procedure. `abandoned_by_choice` and
  `superseded` never count as rejections or arm failures.
- Recent failure events for the chosen instance, by class.
- `calibration_notes` for this op: override clusters, stale pack entries, and
  oracle-checked or independently checked rejections.

Evidence is keyed on the exact model, effort and provider. A new version inherits
nothing.

## Receipts, use and calibration flow

- `route --record` writes a valid `resolve` receipt, so the existing `audit`,
  `close`, `followup`, replay and `--escalate-from` work. The receipt adds
  `request.route: true`, `request.maker`, and a `routing` block:
  `router_version`, the parameters hash, the applied and unmatched directive IDs,
  the trace, `chosen`, the judgment reasons, and the evidence snapshot. Each trace
  row keeps only the pace class, `projected_pct`, the exhaustion flag and a `ref`
  to the single per-account quota view in `routing.quota`.
- `audit` adds `route_coverage`: the app-owned delegate calls whose receipt came
  from `route`, from `resolve`, or from no receipt.
- Ordinary data reaches the router with no extra report step:
  - quota, catalog and T3 failure events are read at each call;
  - receipts are written by `route --record` during normal delegation;
  - closes are written by the parent's integration step, as the skill already
    requires.
  - `calibration_notes` appear in the `route` output, so proposals reach the
    parent during normal delegation.
  - `calibrate` gives the full report on demand.
- Changes to pack policy:
  - **Routine** changes need an independent review, not the owner. Examples:
    - replace a model with a newer GA version in the same tier, by rule 1, when
      the pack's evidence is at least as strong;
    - refresh evidence references;
    - remove a model that is missing from the catalog;
    - add a candidate with `basis: task_benchmark_prior` from evidence that
      is already in the catalog.
  - **Consequential** changes need the owner. Examples:
    - change an op's primary tier or vendor;
    - authorize an `unvalidated` substitute permanently;
    - spend metered dollars;
    - set efforts of xhigh or max;
    - change the objective or a preference.
  - A rollback is the previous pack, or `--policy`.

## Acceptance criteria

- **AC1**: fixture tests cover every filter, every rank key, every judgment
  trigger, the directive effects with expiry and conflict, metered and
  unknown-billing exclusion, the failure classes, the provenance levels, and
  determinism.
- **AC2**: all existing tests pass (193 at baseline `82f2b80`). On fixtures, the
  legacy commands give byte-identical output. A pack without the new fields still
  validates.
- **AC3**: a `route` receipt and an export fixture of the delegate call give
  `request_match` true and `route_coverage` 1 in `audit`.
- **AC4**: a pinned snapshot of the live catalog, quota and T3 failure events,
  captured 2026-10-10 and scrubbed, is committed under
  `tests/fixtures/route-live-20261010/`. The tests assert the routed outputs for
  these cases:
  - `implement.quota-tight`;
  - `review.audit` with a Sonnet maker;
  - `review.audit` with an `avoid provider=codex` directive;
  - an account that is exhausted;
  - a metered instance.

  Live state is not asserted.
- **AC5**: real journey. The independent checker for this PR is launched with
  `route --record` and `delegate_task`, using the routed target and the decision
  ID. Its close is `--judged-by independent --check independent_judged`, and it
  carries the checker's report as evidence. The pytest log is separate `check`
  evidence. A hash of a test log does not validate a judged verdict. `audit --db`
  shows the matched receipt.
- **AC6**: `calibrate` on the live ledger shows override clusters as proposals, with
  counts. It changes no file. The clusters are keyed by (op, final arm, account, the
  overridden fields). The tool does not classify the free-text reasons by keyword; it
  lists them with counts. The hand-classified table in the Motivation section is a
  manual analysis and is not an acceptance target.
- **AC7**: adaptation tests on the pinned snapshot, with one input changed at a
  time:
  1. A Codex window changes from `on_track` to `at_risk`. The
     `implement.quota-tight` route stays on Claude. For `fanout.dollar-tight`, the
     route moves to the `task_benchmark_prior` Sonnet candidate with no judgment.
     For `review.audit`, the route keeps the at-risk primary, sets
     `judgment_required`, and lists the Opus alternative as `unvalidated`.
  2. `rate_limit` events on an instance move the route to another account.
  3. `auth_config` events do not demote, and they make `judgment_required` true.
  4. A user cancellation changes nothing.
  5. A model is removed from the catalog. The route falls back, and
     `judgment_required` is true when the fallback is `unvalidated`.
- **AC8**: the pack `candidates` and `routing` values are in a separate commit,
  marked for review, with the evidence in the table below. The mechanism ships
  even if those values change.
- **AC9**: the t3-orchestrate skill makes `route` the default path for app-owned
  delegation. The real delegations in this thread use it after install. Use by
  other threads is monitored with `route_coverage` and is not assumed.
- **AC10**: an independent reviewer that uses a model other than the maker's finds
  no unresolved P0 or P1 finding.

## Proposed candidates (pack evidence only, no new research)

The metrics are quoted from the pack's own `known_gaps` text (catalog v0.5.12 and
the 2026-10-07 re-checks). The test for `task_benchmark_prior` is: a board the
pack cites for this op's task family, the same effort, and a clear margin. No row
has a harness match.

| Op (primary) | Candidate | Basis | Reason |
|---|---|---|---|
| implement.quota-tight (claude-sonnet-5-5 medium) | gpt-6.2-sol medium | unvalidated | Was `task_benchmark_prior` on GPT-6.1 Sol's AA TB4 reading at medium (48.0 vs 29.8); the prior does not transfer to GPT-6.2 Sol, which has no stored Artificial Analysis Terminal-Bench row |
| fanout.dollar-tight (gpt-6-luna medium) | claude-sonnet-5-5 medium | task_benchmark_prior | AutomationBench at medium, 54.9 vs 40.5. This board is cited for fanout ops |
| review.audit (gpt-6.2-sol high) | claude-opus-5-5 high | unvalidated | Only aggregate support (AA Intelligence Index 53.6 vs 50.2, ARC-AGI-2). No audit-quality board |
| | claude-sonnet-5-5 high | unvalidated | No comparable evidence |
| implement.standard (claude-opus-5-5 medium) | gpt-6.2-sol medium | unvalidated | Weaker (GPT-6.1 Sol reading): Vals TB4 55.1 vs 65.2 |
| implement.oracle-bounded (gpt-6-luna high) | claude-sonnet-5-5 medium | unvalidated | No board at matched efforts. Requires `proof_class: oracle` |
| fanout.explore (gpt-6.2-sol medium) | claude-opus-5-5 medium | unvalidated | Mixed boards: AutomationBench 61.2 vs 62.6, GDPval-AA higher |
| | claude-sonnet-5-5 medium | unvalidated | Weaker: AutomationBench 54.9 vs 62.6 |
| recover.report, docs.lookup (claude-haiku-5-5 medium) | claude-sonnet-5-5 medium | unvalidated | TB4 does not measure docs or recovery work (task transfer) |
| advisor.deep, implement.accuracy-first (claude-opus-5-5 high) | gpt-6.2-sol high | unvalidated | Weaker on the aggregate index (GPT-6.1 Sol reading: 50.2 vs 53.6) |
| ui.computer-use (gpt-6.2-sol medium) | claude-opus-5-5 medium | unvalidated | Mixed and borderline: AutomationBench 61.2 vs 62.6 |

The `task_benchmark_prior` substitute (fanout.dollar-tight) costs more than its primary. It
protects quality, not quota.

## Changelog

- Revision 42 (2026-11-29): `resolve` names a destination that would also fit. When a destination with a `target` is listed for the request's purpose and op (`eligibility` is none) and the launch facts (`--inputs local`, `--urgent`, `--sensitive`, with the same typed-capability lifts as `route`) do not decline it, the result gains `destination_alternative` for the first such destination: `{name, target?, brief_first_line, clientRequestId, capacity: "not_probed", how}`. `target` appears only when the live catalog lists it (the `route` rule); `brief_first_line` and `clientRequestId` follow `route`'s dispatch rules with the decision ID as root, and a decision ID that fails `request_id_pattern` yields no alternative. The default one-line output gains `alternative`, one sentence ("the NAME also fits this job at no cost: delegate_task target=... clientRequestId=... mode=async first line of task: ..."). It is advisory: no capacity probe runs, the resolved model target, ranking, judgment and `destination_skip` are unchanged, and a replay returns the stored receipt. Receipts without the key stay valid.

- Revision 41 (2026-11-28): a clawmeter forecast window whose `indicator` is `unknown` or `stale` is no forecast. clawmeter writes `projected_pct: 0` beside those indicators as a placeholder (its docs/machine-interface.md says to read the number only when the indicator is a percentage); the router read it as a real zero forecast, so a window too young to forecast looked on track. Such a window is now absent: pace `unknown` (`no_forecast_or_expired_window`), no quota constraint is created or activated from it, and `forecast_absent` follows the same rule. A window with a percentage indicator, or no indicator, reads as before.
- Revision 40 (2026-11-28): the default line gains `selection` (`state`, `accounts`) when a model arm has no target and its catalog selection is not `catalog_present`, so an `unavailable_account` or `ambiguous_account` names the instances the provider offers. Nothing else changes.
- Revision 39 (2026-11-05): a `close` whose `--note` reads as a cap notice exhausts the pool that served the decision. The note must mention a limit (a short-lived rate limit does not count) and contain `reached`, `exceeded`, `quota` or `reset`; the pool is the declared one for the receipt's target account and model. The reset is the provider's stated one ("resets in 6 days, 23 hours") counted from the close's `recorded_at`, else the declared schedule. The row has `source` `close_note`. A replayed close adds nothing. `route` still reads only the state file unless `--db` is given; the `--db` scan is for on-demand use. This covers providers that report a spent cap as a completed message, with no failed item in T3 (Antigravity does).
- Revision 38 (2026-11-05): allowance pools. A declared free route may add `allowance` (`pool`, `period` `daily_utc` or `weekly` with a zoned `anchor`, lowercase `limit_markers`) and `vendor` (who trained the model, for checker independence). A route may declare `data_policy.classification_required: any`: it then needs no public assertion, and `--sensitive` or `--data-classification sensitive` still refuse it. A pool is exhausted when a terminal T3 failure on its account (and, when the run records one, its model) mentions a limit in any wording (a short-lived rate limit does not count) or carries one of the pool's declared `limit_markers`. `route` stores the exhaustion in `allowance-exhaustion.json` beside the receipts, until the provider's own "resets in N days/hours" or else the next 00:00 UTC or weekly boundary. The pair is removed as `allowance_exhausted` (detail: pool, `exhausted_until`) and the next arm serves; the stored row expires by itself, and `route --now` reads it but never writes. A limit event with no model counts only when the account has one pool. `allowance status|limit|clear` shows, records or clears a pool; a malformed state file is an error. An override onto an exhausted pool adds the informational `final_allowance_exhausted`. A free route's `vendor` replaces the driver kind in the independence check, so Claude served through Antigravity never checks Claude work. Adds the review op `review.first-pass` (advisory; `review.audit` with a different vendor still follows before merge) and declares Antigravity `gemini-3.8-flash` (pools `gemini`) and `claude-sonnet-4-6` (pool `claude-gpt`) as owner-authorized arms for `implement.oracle-bounded` and `docs.lookup` (and, for Gemini, `review.first-pass`) at medium thinking level. The DeepSeek free cap now holds until 00:00 UTC instead of the failure lookback.
- Revision 37 (2026-10-29): a banded `route` with no `--quota` reads live quota automatically. Missing forecasts with current source-declared snapshots, finite nonexhausted utilization and valid future resets no longer create a wait on their own; pace and judgment remain unknown. Current and retained constraints, mixed known forecasts, stale or malformed readings remain conservative. Missing-forecast views carry `forecast_absent` from the raw source and retain `runout` warnings; neither discarded malformed projections nor forecasts without usage rows count as pure absence. A validated `--choice` reason authorizes pacing only for the already eligible chosen model and records `routing.pacing_authorization`; `selected_waiting` does not authorize it. Hard filters, funding checks, simulations and historical replay remain in force.
- Revision 36 (2026-10-26): add the `owner_authorized` basis for a declared free route's operation. It records the owner's assertion of adequacy (Tim, 2026-10-26: "it's basically a luna or haiku equivalent but free. plus we review everything.") with `evidence_basis: owner_decision`; no gate sample or board backs it. The DeepSeek V4.1 Flash Free route gains it for `implement.quota-tight`, `fanout.dollar-tight` and `fanout.explore` at high effort (`implement.oracle-bounded` keeps its stronger `qualified_free` basis). Selection works as for `qualified_free`: zero price ranks first, `selection_basis: owner_authorized_route`, evidence label `owner-asserted`, and the router's own choice authorizes the target. The public-input floor is unchanged: without `--data-classification public`, or with `--sensitive`, no free candidate exists and the paid primaries serve. `resolve` stays paid: automatic `resolve` selection never returns the free arm, and only `route` picks it. The one exception matches the qualified ops: an exact `--override` of provider, model, account and high effort with `--reason` and `--data-classification public` is accepted on `resolve` for these ops too; without public input, or with `--sensitive`, it is refused. The evidence file binds the declaration: each `owner_authorized` operation must appear in the file's `authorizes` rows for the route's exact identity, with at least its efforts and proof classes, or `check` and `validate_data_pack.py` fail. The free tier's cap ("Free usage limit reached", observed 2026-10-26 after a few concurrent lanes) reuses the existing failure cooldown: the message classifies as `rate_limit`, so after `failure_demote_count` events inside the lookback the free pair is removed as `cooling_down` and the paid primary serves. No new state is stored.
- Revision 35 (2026-10-22): retire the legacy experimental DeepSeek declaration. The root `experimental_free_routes` key is a pack error; the free route is the normal `free_routes` declaration only, with no flag, no expiry and no transport grant. `route` and `resolve` no longer report `verification_expired` or any experimental candidate. The `--experimental-route` flag stays accepted so historical request shapes compare equal, and it refuses. A stored legacy identity is refused on replay with `experimental_route_receipt_not_currently_authorized`. `fanout.explore` and `resolve --no-op` no longer authorize the DeepSeek route. Wait output drops `alternatives_considered.free_routes`. The public-only and `--sensitive` floors are unchanged.
- Revision 28 (2026-10-16): destination op scope. A destination entry may add `op_scope` `{PURPOSE: [OP, ...]}`; a listed purpose is eligible only for those ops, other purposes keep every op. Out-of-scope requests are `not_eligible` with `op_not_in_scope`, and resolve's `listed_for_purpose` applies the same rule. Facts, proof rules, ranking and dispatch are unchanged.
- Revision 34 (2026-10-21): per-user operating-point overrides. The overlay may hold `operating_points`, keyed by an existing op id, beside `routing`. An entry may set `expands_to` (the default arm, replacing the pack's), `candidates` (the alternates, replacing the pack's; each must be `unvalidated` and may not carry a `prior`), `purpose` (the default `--purpose` for `route` when the flag is omitted; an explicit flag wins) and `reason` (required when the arm or an alternate uses `xhigh` or `max`; it satisfies the `--reason` requirement for that op's routes). Unknown ids, keys and malformed values fail `route` and `check` with `FAIL`. The merge replaces only the overridden fields, and the pack's evidence fields stay as shipped. An overlay primary routes with basis `primary`. `routing.user_policy` gains `operating_points` (the overridden op ids) only when the overlay sets any, so existing overlays and receipts are unchanged.
- Revision 33 (2026-10-20): `observe` stores a private rowid high-water mark under `$XDG_STATE_HOME/model-policy/` (default `~/.local/state/model-policy/`), starts with the last 50,000 `turn_items` rowids, reads at most 500 rows per transaction, and has a default 60-second time budget with resumable progress. It refreshes known delegation rows by indexed rowid and follows primary/indexed lookups for runs, attempts, provider turns and threads. Its output reports the initial window and progress. The `observe` fact schema and IDs are unchanged.

- Revision 32 (2026-10-19): drain accounts. The user overlay may set `routing.drain_accounts`, `{instance: {until_current_pct, expires_at, reason}}` (`0 < until_current_pct <= 100`, `expires_at` a zoned ISO time, non-empty `reason`); the shipped pack has none. An entry applies while `now < expires_at` and the account's current use (highest `utilization` among the pace windows) is known and below `until_current_pct`. While it applies the account's pace is `on_track` whatever its projection (a drained account is not constrained, held or a wait; `quota_exhausted` and every other filter still run), the rank key `drain_account` follows `eligibility` and precedes `prefer` (present only when the key is set), and `substitute` prefers its pairs. The block gains `routing.drain_accounts` (`accounts` with `applies`, `why`, `current_pct`, the entry; `chosen_drained`) and, when the chosen pair is drained, the informational reason `drain_account_active`. Without the key nothing changes; an entry that has stopped applying leaves routing as without it. Overrides are unchanged.
- Revision 29 (2026-10-16): forecast bands. The user overlay may set `routing.quota_bands` (ordered `{min_days_left, exclusive?, low, high}` rules; the shipped pack has none and no defaults exist in code). With bands, pace is `on_track` only with positive headroom (`high - projected_pct` of the pace window with the least headroom), so an account that is inside its band no longer ranks as `at_risk` at 100% or below an unmapped metered account. Rank key 6 is the most headroom, then the earliest reset, then the instance ID. Substitution constrains an account at its band `high` and releases it below `low`; a substitute needs known positive headroom and is ordered by candidate order, availability, most headroom, earliest reset, instance ID (`substitution_rank` unused). Quota rows gain `headroom` and bindings gain `band`, `days_left`, `headroom`; an unusable reset time is `no_band_for_window`. Models and efforts never change. With bands, a routed subscription pair without known positive headroom (at risk, unknown, stale or held constrained) is a wait: null target, `launch_ready` false, no `dispatch`, `waiting` `{state: no_forecast_headroom}` and judgment reason `wait_no_forecast_headroom`; an explicit override is not withheld for quota. An account-map entry with `funding: {verified_until}` is removed by the new filter `funding_unverified` unless the time is future, and the final target of an override or destination on such an account is a wait (`funding_unverified`); the router cannot verify the claim. Without `quota_bands` and without `funding` nothing changes.
- Revision 31 (2026-10-16): qualified free routes are routed candidates. For a `route` with explicit public classification, a qualified op and proof class, and current evidence, the declared free route joins the candidate list after the pack's candidates (`basis: qualified_free`, `selection_basis: qualified_free_route`). It takes the ordinary filters; a cooling account is removed as `cooling_down` and reconsidered on the next route; the free billing exception covers only the declared account; a routed free pair adds no `pace_not_on_track`. It therefore precedes a pacing wait and the critical-path exception. Authorization accepts the router's own choice as well as the exact override. Overrides, the manual path, destinations, the data-policy limits and replay refusal are unchanged. Wait evidence still lists the opt-in for a request that does not qualify.
- Revision 30 (2026-10-16): critical-path pacing exception and wait order. New route-only launch fact `--critical-path` (`launch_facts.critical_path: true`; absent is false). With forecast bands, a route whose best pair cannot launch first takes the first ranked launchable pair (funded prepaid, free or a subscription with headroom; `routing.pacing.state` `alternative_before_wait`), which repairs a wait on an unknown-pace subscription while verified credit existed. With the flag and no launchable pair, it takes the eligible subscription with the least overshoot above its own band (`critical_path_exception`; `critical_path_pacing_exception` informational); unknown, stale and exhausted accounts have none and a route with no known overshoot still waits. A pacing wait gains `dispatches`, `retry_after`, `retry` and `alternatives_considered` (destination, metered pairs, declared experimental free routes with qualification and cooldown). `read_failures` keeps event times so a rate-limit cooldown reports `retry_after` and expires by itself; an override onto a cooling account adds the informational `final_account_cooling_down`. Funding, filters, overrides, destinations and receipts of older versions are unchanged.
- Revision 27 (2026-10-15): default stdout. `route` and `resolve` print one small JSON line: `decision_id`, `target`, `destination`, `launch_ready`, `dispatch`, `judgment_required`, `judgment` (`APPLIES_TO:CODE`), `reason`, `receipt`, `replayed`, and when present `waiting`, `data_policy`, the simulation keys and (target null only) `destination_offer`. `--json` prints the full receipt; `--brief` is unchanged. The ledger, validation, ranking and dispatch are unchanged.
- Revision 26 (2026-10-15): destination skip reasons. `routing.destination.not_eligible` names each destination whose purposes exclude the request (`purpose_not_listed` or `purpose_unknown`, with the purpose). Later eligible destinations after a chosen one are in `considered` as `not_probed_earlier_chosen`. With no config read, `routing.destination` is `{chosen: model, considered: [], not_considered: destinations_<state>}`. Every resolve receipt has `destination_skip` `{reason: explicit_resolution, destinations: [{name, listed_for_purpose}]}` or `{reason, destinations_state: missing|unreadable}`; resolve reads the file but never probes, and a bad or unreadable file never blocks it. `choice.considered` repeats these as destination rows. Audit adds `spend_first_daily` with exclusive classes. No ranking, target or dispatch changes.
- Revision 25 (2026-10-15): admit optional oracle/high qualification for small public implementation and known-source lookup; share scope checks across selection and actual-target authorization. Recheck current eligibility on both replay paths. Preserve generic governed destination refusal and primary recommendations; bundle sanitized matched benchmark evidence.

- Revision 24 (2026-10-15): apply current exact experimental authorization to every returned target on fresh decisions and replay, including destination replacements, nested selections, revoked routes and legacy OpenCode receipts. Clear dispatch instructions on refusal. Restrict new effort surfaces to a policy-declared provider/model tuple.

- Revision 23 (2026-10-15): record the owner's narrow public-only experimental T3 authorization for exact overrides to the DeepSeek OpenCode route, while keeping sensitive/unknown inputs, sibling models, and ordinary operations refused. Record shared-host and private-thread access risks plus per-instance binary/MCP isolation as future hardening.

- Revision 22 (2026-10-15): close the undeclared OpenCode `variant` launch path; require unexpired, non-future UTC evidence for the exact temporary-free route, with a local seven-day recheck horizon and no vendor end-date claim. Keep qualified operations empty, document caller-asserted public classification, and use one shared evidence/privacy validator.

- Revision 21 (2026-10-15): exact experimental free-route metadata and refusal gate. Dispatch requires explicit public classification, exact reasoned overrides, and rejects `--sensitive`; neither `--inputs github` nor other OpenCode models inherit free billing. The live T3 effort option key is preserved in the exact target.

- Revision 20 (2026-10-11): destination targets. A destination entry may declare `target` `{providerInstanceId, model, driverKind?}`, `brief_token` (one line holding `<root_decision_id>` once), `max_chain_failures` (1–10) and an optional `request_id_pattern`. When it is chosen and the live catalog lists the instance, driver and model (both able to run a child task now), and the root decision ID matches the pattern, the output has that `target` with `launch_ready: true` and `dispatch` `{clientRequestId, mode: "async", brief_first_line, root_decision_id}`; every other `target` stays null and `destination_offer` stays. `routing.destination.target_state` is `in_catalog`, `not_in_catalog` or `decision_id_not_accepted`. The root is the first decision of the `--relaunch-of` chain. Earlier routes to the same destination in the chain count as failures; at `max_chain_failures` it is declined (`declined_by_chain`), and with none left the fallback is `{reasons: ["chain_failures"], source: "chain"}` and a model is picked. A destination without `target` is unchanged. See README, Destinations.

- Revision 19 (2026-10-11): quota constraints are per window. State rows gain an optional `resets_at`, written only as an ISO time with a zone; a stored value that is not one makes the file `unreadable`. A different window name is always a different window; with the same name, same window means reset times within 60 seconds. A known reading of a different window drops the stored constraint and evaluates from the activation threshold; an unknown reading after the stored reset time ends the constraint with state `ended_with_window` (not constrained, not a target); an unknown reading before it stays `held_unknown`, which after an early reset can last until the stored (later) reset time. A row without a usable reset time (legacy, or a source time without a zone) keeps the revision 18 rule except that a name change still ends it. `active_accounts` rows gain `utilization` and `resets_at`, and `previous_window`: `{window, resets_at}` when a reset dropped the stored constraint, `"not_recorded"` for a row stored before revision 19, `"not_comparable"` when the observed reset time has no zone or cannot be parsed. An `ended_with_window` or `released` row appears once, in the evaluation that removes the stored row. Before this, a constraint stored in one window held through the hysteresis band in the next one and held indefinitely while quota was unknown. State files written by revision 18 stay readable.

- Revision 18 (2026-10-11): interaction fixes. Explicit independence without a maker adds the non-informational `independence_without_maker`; review ops keep `review_without_maker`. Both remain destination-level reasons when a destination is chosen. Quota substitution evaluates in memory and commits only after all validation and a successful receipt append; the locked decision-ID recheck discards replay evaluations. Lock order is quota sidecar then receipts. Recorded quota blocks use `state_commit: "after_receipt"` with pre-commit `state_written: false`; unrecorded routes report the completed write. Observation writers and readers require timezone-aware collection and source timestamps; an invalid ledger produces `observations_missing` in route notes.

- Revision 17 (2026-10-11): per-user policy overlay. Personal preferences do not belong in the shipped pack, so the pack no longer carries `routing.quota_substitution` (an owner-specific threshold pair) and substitution is off by default. Other commands are unchanged. `route` and `check` gain `--user-policy FILE` (default `~/.config/model-policy/user-policy.json`, `$XDG_CONFIG_HOME` honored) and `--no-user-policy`. The file is `{"schema_version": 1, "routing": {...}}`, and `routing` may hold only `quota_substitution`, `observation_max_age_hours` and `observation_window_days`; each key replaces the pack value whole. A missing file means no overlay. A symlink is followed; the resolved target must be a regular file owned by the current user and not group- or world-writable. An unknown key, a bad value, a dangling link, a non-regular file or loose permissions fail closed (`route` exits 1 with `FAIL ...`); the pack validator checks the merged values. Every `route` output and receipt gains `routing.user_policy`: `{path, resolved_path, sha256, keys}` when an overlay applied, `null` otherwise, and receipts gain `effective_policy_sha256` (pack plus overlay); `policy_sha256` keeps meaning the pack hash. `routing.quota_substitution.authorized_by` is now `"user policy overlay <path>"` or `"pack routing.quota_substitution"` (was `"pack routing.quota_substitution (owner directive)"`). None of this is in `request`; a replay returns the stored receipt unchanged. Receipts at revision 16 lack the new keys and stay valid.

- Revision 16 (2026-10-11): quota-aware substitution. The pack `routing` object gains optional `quota_substitution` (`activate_projected_pct`, `release_projected_pct`; `0 < release < activate <= 200`); without it nothing below happens and no key changes. The accounts file gains optional `substitution_rank` (non-negative integer). `route` gains `--quota-state FILE` (default `quota-substitution.json` beside `--receipts`, private-ledger rules, a sidecar `.lock` for the exclusive lock, never the same file as another ledger). When the best pair sits on a constrained account, a pack-candidate pair on an unconstrained account with a known projection below the activation threshold replaces it (`chosen.selection_basis: quota_substitution_exception`, basis unchanged, no `unvalidated_candidate`); otherwise the judgment reason `quota_substitution_unavailable` is added. An override to a constrained account adds `final_account_quota_constrained`. `routing.quota_substitution` records the constrained accounts, thresholds, state-file status and the substitution. It is outside `request`, a replay returns the stored receipt without reading the state, and `route --now` never writes the state. Destinations, filters and the other judgment rules are unchanged.

- Revision 15 (2026-10-10): `route` observation notes. `routing.calibration_notes.observations` is a list that exists only when a note applies: an evidence note (`observations_missing`, `observations_stale`, `observation_source_not_ok`) from the latest `source_run`, and `destination_blocked_share` for a chosen destination (at least 3 decisions with a result, at least 1 blocked; one count per `decision_id` by its latest report outcome; same purpose; `observation_window_days`). The pack `routing` object gains optional positive-integer `observation_max_age_hours` (3) and `observation_window_days` (14). The notes are added after the destination decision and are descriptive: ranking, `target`, `judgment_required` and `request` are byte-identical with and without them. No existing key changes.

- Revision 14 (2026-10-10): `close` and `followup` keep the git answer for commit evidence. A row with commit evidence gains an optional top-level `evidence_verification`, a list parallel to `evidence`: `null` for other evidence and `{state, recorded_at}` with `state` one of `exists`, `missing`, `timeout`, `error` for a commit. `verified_state` keeps its two commit values, `exists` and `unverified_missing`, so a git failure still reads `unverified_missing` there; the new field alone tells it from absence. The key is top-level because a CLI at revision 13 ignores unknown top-level keys but rejects a replay whose stored evidence entries carry an extra key. `schema_version` stays 1 and revision 13 CLIs read, replay and audit new rows. A row without the key reads as `not_recorded` in every reader and is never reclassified. `audit` adds `outcomes.commit_evidence_verification` (`denominator`, `exists`, `missing`, `operational_failure`, `not_recorded`), a `commit_verification` list on each close view and followup item; `calibrate` adds the same counts; `observe` prints `recorded_commit_verification` and stores nothing new. No existing key changes meaning.

- Revision 13 (2026-10-10): `observe` round-3 fix. The repository and root probes use explicit `lstat`/`stat`; only real absence (`ENOENT`, `ENOTDIR`) is ineligible (`repo_missing`, `not_a_repository_root`). A permission or I/O error is `filesystem_unreadable` in `failed`, so the git source is `partial` or `error`, never healthy.

- Revision 12 (2026-10-10): `observe` round-2 fixes. Every retained T3 id (call, thread, child run, attempt, turn item, provider turn) must fit the T3 id grammar (`[A-Za-z0-9%:._-]`, 1-1024 characters) and every ordinal must be a non-negative integer; a value that does not becomes null in the fact with `unknown.<field>` set to `invalid_id` or `invalid_ordinal`, and the row is kept. A child run id that fails is an unknown reference: no run facts follow it. `audit` applies the same grammar to the usage it reports. `close` evidence and `observe` check a commit with `git cat-file --batch-check`: only an explicit `missing` line is absence (`sha_missing`); a non-zero exit, signal, timeout or malformed output is `git_failed` or `git_timeout`. `close` still records `exists` or `unverified_missing`. A repository root is a directory with `.git` or the files of a bare repository, which git then confirms; a directory without them is `not_a_repository_root`, and a failed confirmation (dubious ownership, unreadable config, any non-zero exit) is `git_failed`, so the git source is `partial` or `error`, never healthy. No `route`, `resolve`, `close` or `audit` key changes.

- Revision 11 (2026-10-10): `observe` review fixes. Retained T3 and destination strings are members of fixed per-field sets (options keep six ids with known values and count the rest in `options_dropped`; usage scope and statuses become `other`; destination strings become `redacted`), replacing the character filter. Every git call sets `GIT_NO_LAZY_FETCH=1` and `--no-optional-locks`, including the `commit_exists` check of `close`. Source timestamps and their unknown state join the observation ID; collection time stays out. Operational git failures set the git source to `partial` or `error` with `failed` counts (ineligible evidence stays in `skipped`); `partial` joins the source states. One destination name contract (`^[a-z0-9][a-z0-9_-]{0,31}$`) is enforced when the config is read, and every pending row and the `source_run` are validated before any append. No `route`, `resolve`, `close` or `audit` key other than `observations.latest_source_runs` (additive `skipped`, `failed`) changes. Observations written by revision 10 do not verify under the new ID; the revision 10 build is not on main.

- Revision 10 (2026-10-10): `observe`. Automatic, factual observations of recorded decisions go to `observations.jsonl` beside the receipts, from the T3 database, a destination `observe_command` and git (candidate signals only). Facts carry source IDs and timestamps, `requested` config with `served_model: unattested`, and fixed labels. IDs are content hashes, so a repeat run appends nothing; each run appends one `source_run` row, so a failed source differs from zero events. `audit` and `calibrate` add an `observations` section; no existing key changes and no close, outcome or verdict is created. See README, Observe.

- Revision 9 (2026-10-10): destinations round-2 fixes. Mixed independence declines and unavailable probes fall back with `reasons: ["independence", "unavailable"]` and `by_destination` (no crash); the probe kills its process group even after the leader exits; a maker run with an unknown vendor always adds `destination_independence_unknown` while known runs still exclude the destination.

- Revision 8 (2026-10-10): destinations review fixes. The offer is built before the single `target` clear; the probe reads a bounded stream and fails closed on overflow (`output_too_large`) and its total time is the timeout plus 1 s; a destination may carry `vendor`, compared with the maker vendor at level `vendor` (`declined_by_independence`, fallback `independence`; `destination_independence_unknown` when unknown); with a destination chosen, model-pair reasons are `informational` with `applies_to: "model_fallback"` and `judgment_required` follows destination-level reasons only.

- Revision 7 (2026-10-10): destinations. An ordered, optional `destinations.json` names external workers with purposes, a capacity command and a submit template. After the model ranking, a listed purpose goes to the first destination with capacity, unless launch facts (`--inputs local`, `--urgent`, `--sensitive`) or `--skip-destination REASON --reason` decline it. A chosen destination nulls every `target` and returns `destination_offer`; `decision_id` is the request ID. `test-design` joins the purposes. Audit adds `destination_routes` and `spend_first`; destination receipts are not unmatched anomalies. See README, Destinations.

- Revision 6 (2026-10-10): `--now` is a read-only simulation. `route --now --record` fails before any write; `route --now` nulls every `target` key in its output and returns `launch_ready: false`, `simulated_target` and `simulation`, so a synthetic clock cannot revive an expired `authorize` or `allow-metered` directive inside a dispatchable receipt. Commands that write state (`resolve`, `close`, `followup`, `audit`, `directive add|end`) refuse `--now`.

- Revision 5 (2026-10-10): checker report r2 fixes. R1: every T3 child run of the maker decision is read (`multiple_child_runs`). R2: `directive add` refuses `--now`; readers reject rows beyond the cap or recorded after the evaluation time (`directives_rejected`, state `rejected`). R3: an override with a null target raises `final_target_null`. R4: reasons carry `applies_to`; the final pair gets the same judgment rules; `judgment_required` follows the final pair. R5: `freshness.unchecked` and state `partial`. Also `independence.required_source`.

- Revision 4 (2026-10-10): checker report r1 fixes (maker provenance from the run, `lineage_key`, override filters, directive validation and lifetime cap, alternates-only `candidates`, AC6 key); revision 3 was the scope review decision on evidence classification.
