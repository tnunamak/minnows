# Minnows CLI verification

| User journey or entry point | Coverage |
| --- | --- |
| `install.sh`, `~/.local/bin` | covered by install-it/help-TOOL, exact installed link target checked before tool invocation |
| Shipped source packs and installed data folders | covered by install-it/source-unchanged, pack-PACK, idempotent; source bytes captured before install |
| Existing real file at an installed command name | covered by install-it/keep-user-file (synthetic file only) |
| Agent skill symlinks | covered by install-it/idempotent; individual skill content behavior not covered |
| `convo list`, `grep`, `show` | covered by find-an-old-conversation/list, unique-search, pairs-HARNESS |
| `convo sync`, `find` | covered by find-an-old-conversation/index, question |
| `convo status`, `search`, other filters, compressed and malformed foreign histories | not covered; require separate synthetic sources and expectations |
| `uncompact ID --list`, `uncompact ID` | covered by recover-a-conversation/list, new-session, exact-prefix, including Unicode line separators |
| `uncompact --find`, multiple boundaries, compressed histories | not covered; no fixture for these variants |
| `hone validate --all` | covered by validate-a-packet/reject-and-count, two malformed packets; positive full-schema packet not covered |
| `hone inventory`, `plan`, `report`, `reset`, `lane` and ledgers | not covered; need dedicated fixture repositories and deterministic ownership/receipt inputs |
| `hone agenda`, `plan-orders`, `work`, `review-batch`, `run`, `calibrate` | not covered; may invoke models or require substantial additional local fixtures |
| `unfinished list PROJECT`, `done ID NOTE`, ledger/decision files | covered by manage-unfinished/list, decision |
| `unfinished show`, `drop`, `snooze`, `paths`, `render`, `load-resolved`, `self-test` | not covered; separate synthetic state and output assertions needed |
| `unfinished run` | not covered; can request paid models and remote sources |
| `slopgate check --fast --json` | covered by check-a-draft/planted-faults, clean |
| `slopgate calibrate`, `mine`, semantic model checks | not covered; model/network or corpus dependencies intentionally excluded |
| `model-policy-ops resolve` | covered by choose-a-model/current-pack, changed-pack, unknown; published-packs/installed-policy |
| `model-policy-ops check`, `list`, `show`, `route`, `audit`, `close`, `followup`, `directive`, `calibrate`, `observe`, `report`, `allowance` and user policy/receipt/quota inputs | not covered; each requires independent state/decision fixtures; no actual routing, metered activity or policy edits |
| `release-data-pack` without `--push`, `fetch-data-pack` with local index | covered by published-packs/build-PACK-VERSION, install-PACK, older-index, broken-archive, unreachable; verified four packs' bytes |
| Released pricing files | covered as exact downloaded bytes by published-packs/install-model-catalog and install-decision-model-catalog; price calculation not covered |
| `release-data-pack --push`, remote index and explicit remote version | not covered; publishing and internet downloads excluded |
| Direct skill invocation, real agent accounts, actual user history, model services | not covered; only disposable homes and local fixtures are used |

Original detailed paths: [install](install-it.md), [conversation search](find-an-old-conversation.md), [model choice](choose-a-model.md), [draft check](check-a-draft.md).

## Extended offline journeys

| Command or option | Coverage |
| --- | --- |
| `convo list --harness`, aliases, `--all-projects`, `--project`, `--since`, `--limit`, `--json` | conversation-options/harnesses, list-filters, date-filter; existing list covers ordering |
| `convo show ID --harness --all-projects --json --mode full -n` | conversation-options/pairs-qwen, pairs-pi, pairs-dsh, show-tail, damaged-line, compressed; existing pairs cover Claude/Codex/Gemini |
| `convo grep --case-sensitive -i --limit --harness --all-projects --json` | conversation-options/grep-sensitive, grep-ignore-case, grep-insensitive |
| `convo sync`, status, search, context, since, limit, non-UTC human output | conversation-options/index, status, search, search-since, local-time, append |
| `convo --from-user`, `--include-subagents`, direct path/default show, `--mode text`, `--no-color`, `sync --verbose`, `status` human, `find --before/--since/--limit` | not covered by a dedicated oracle; need more identity, output, and time-window fixtures |
| `uncompact --find`, `--list`, default, `--go-back` 2/overlarge/zero, bad ID, compressed | recovery-options/find, list, last, middle, clamped, invalid-depth, wrong-id, compressed |
| `unfinished show`, paths, drop, snooze, render and reopen, ledger ticks, load-resolved, invalid ID | unfinished-options/show, paths, drop, snooze, render-snoozed, reopen, tick, load-resolved, wrong-id |
| `unfinished list`, done | manage-unfinished/list, decision (existing) |
| `unfinished run`, self-test | not covered by these new journeys; run may use external models, self-test has its own built-in fixture |
| shipped timer, service (meaning, not activation) | docs-options/timer, service |
| `hone validate valid packet / malformed field`, reset blocked/pending, report, lane emit dry-run | hone-options/valid, invalid-proof, invalid-gain, invalid-state, pending-reset, reset, report, lane-dry |
| `hone inventory --repo --cog --window`, plan `--top 1`, validate generated packet | inventory-options/inventory, file, plan, planned-validate; requires preinstalled local Biome 2.6.9 and TypeScript, blocked without them; no npm fallback |
| `hone lane gate/land`, --batch, reset --force/--to, report --out | not covered; need more fixture evidence and do not run here |
| `hone agenda`, plan-orders, work, review-batch, run, calibrate | not covered: can run external models or require further fixtures |
| `model-policy-ops check/list/show/resolve --policy`, user policy, unknown ID | policy-options/check, list, show, resolve, user-policy, unknown; values come from changed local policy |
| `route --available FILE --quota FILE --proof-class --purpose --now --no-user-policy` | policy-options/route-empty; empty local catalog simulation, no target/no dispatch |
| `resolve --record --decision-id --parent-model --parent-provider-instance --parent-thread --receipts --available FILE --quota FILE --json` | policy-options/receipt, fixture only |
| `directive list`, allowance status, close, followup, audit and report with explicit local files | policy-options/empty-directives, allowance, close, followup, audit, report |
| Model-policy other route/resolve control flags, quota-nonempty, directive add/end, allowance limit/clear, audit DB, observe/calibrate, advanced evidence and output flags | not covered: need meaningful independent quota/destination/receipt scenarios, no real accounts, policy changes, or dispatch |
| Price source boundary, promo expiry | pricing-options/validity-boundary: actual catalog consumer chooses expected input/output/cache rates at fixed dates; no token-to-cost estimator in this CLI located, no cost claim |
| `slopgate check --file/--stdin --fast --json --kind doc/web/pr/commit --quiet --semantic-only` (always combined with fast) | draft-options/file-rules, human-output, clean-human, clean-quiet, rhythm, bland, semantic-only-fast, short |
| Slopgate corpus-relative names, unavailable optional external word-list, model checks, calibrate, mine | not covered: corpus or external model dependency, do not invoke |
| Root/tool/data README relative links and images (light/dark), installed skill contents in Claude/Codex/Gemini | docs-options/links, installed-skills; README command examples beyond these explicit journeys not comprehensively covered |
