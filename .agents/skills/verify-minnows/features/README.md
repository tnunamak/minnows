# Minnows CLI verification

| User journey or entry point | Coverage |
| --- | --- |
| `install.sh`, `~/.local/bin` | covered by install-it/help-TOOL, exact installed link target checked before tool invocation; install-it/parallel-installs checks concurrent install and sync in an invented checkout |
| Shipped source packs and installed data folders | covered by install-it/source-unchanged, pack-PACK, idempotent; source bytes captured before install |
| Existing real file at an installed command name | covered by install-it/keep-user-file (synthetic file only) |
| Agent skill symlinks | covered by install-it/idempotent; individual skill content behavior not covered |
| `convo list`, `grep`, `show` | covered by find-an-old-conversation/list, unique-search, pairs-HARNESS |
| `convo sync`, `find` | covered by find-an-old-conversation/index, question |
| `uncompact ID --list`, `uncompact ID` | covered by recover-a-conversation/list, new-session, exact-prefix, including Unicode line separators |
| `hone validate --all` | covered by validate-a-packet/reject-and-count, two malformed packets; a valid packet is in hone-options/valid |
| `hone agenda`, `plan-orders`, `work`, `review-batch`, `run`, `calibrate` | not covered; may invoke models or require substantial additional local fixtures |
| `unfinished list PROJECT`, `done ID NOTE`, ledger/decision files | covered by manage-unfinished/list, decision |
| `slopgate check --fast --json` | covered by check-a-draft/planted-faults, clean |
| `model-policy-ops resolve` | covered by choose-a-model/current-pack, changed-pack, unknown; published-packs/installed-policy |
| `release-data-pack` without `--push`, `fetch-data-pack` with local index | covered by published-packs/build-PACK-VERSION, install-PACK, older-index, broken-archive, unreachable; verified four packs' bytes |
| `scripts/check_pack_versions.py` | published-packs/next-version, lower-version, damaged-description, against an invented local tag history |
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
| `convo list/show/grep/search --from-user`, `find` with a question | find-my-own-words (all claims): the person's words apart from agents, programs and typed commands, from logs and from the index |
| One conversation ID in several assistants or accounts, part of an ID | same-id-twice (all claims) |
| `convo --include-subagents`, direct path/default show, `--mode text`, `--no-color`, `sync --verbose`, `status` human, `find --before/--since/--limit` | not covered: no invented source for them yet |
| `uncompact --find`, `--list`, default, `--go-back` 2/overlarge/zero, bad ID, compressed | recovery-options/find, list, last, middle, clamped, invalid-depth, wrong-id, compressed |
| `unfinished show`, paths, drop, snooze, render and reopen, ledger ticks, load-resolved, invalid ID | unfinished-options/show, paths, drop, snooze, render-snoozed, reopen, tick, load-resolved, wrong-id |
| `unfinished list`, done | manage-unfinished/list, decision (existing) |
| `unfinished run`: conversations, T3 threads, pull requests, notes, unpushed work, checks, the next night, ticks, two runs at once, without T3 and GitHub | a-nightly-ledger (all claims), with stand-ins for `claude`, `gh`, T3 and the judging service; unreadable-asked-again checks a malformed successful reply is retried in the same night; `without-t3-and-github` shows that the list is written, not that neither was asked |
| `unfinished run` with the real models; `misses_files`, `open_section_files`, waspflow lanes; `self-test` | not covered: paid models give no fixed answer; the other sources need invented files; self-test checks itself |
| shipped timer, service (meaning, not activation) | docs-options/timer, service |
| `hone validate valid packet / malformed field`, reset blocked/pending, report, lane emit dry-run | hone-options/valid, invalid-proof, invalid-gain, invalid-state, pending-reset, reset, report, lane-dry (that the packet stays unchanged; not that no other program was started) |
| `hone inventory --repo --cog --window`, plan `--top 1`, validate generated packet | inventory-options/inventory, file, plan, planned-validate; requires preinstalled local Biome 2.6.9 and TypeScript, blocked without them; no npm fallback |
| `hone lane gate/land`, --batch, reset --force/--to, report --out | not covered; need more fixture evidence and do not run here |
| `hone agenda`, plan-orders, work, review-batch, run, calibrate | not covered: can run external models or require further fixtures |
| `model-policy-ops check/list/show/resolve --policy`, user policy, unknown ID | policy-options/check, list, show, resolve, user-policy, unknown; values come from changed local policy |
| `route --available FILE --quota FILE --proof-class --purpose --now --no-user-policy` | policy-options/route-empty; empty local catalog simulation, no target/no dispatch |
| `resolve --record --decision-id --parent-model --parent-provider-instance --parent-thread --receipts --available FILE --quota FILE --json` | policy-options/receipt, fixture only |
| `directive list`, allowance status, close, followup, audit and report with explicit local files | policy-options/empty-directives, allowance, close, followup, audit, report |
| `route --record`, `--relaunch-of`, `--escalate-from`, `--why`, `--destinations`, `directive add/end`, `audit --db`, `observe`, `close --supersedes` | a-day-of-launches (all claims), with an invented T3 database |
| `route --accounts --quota --maker --now`: a full account, two full accounts, a new week, an account that is switched off, review by another maker | accounts-run-low (all claims) |
| `allowance limit/clear`, free routes, quota substitution, draining an account, `--task-link`, `--choice`, `model-policy-ops calibrate` | not covered: no invented scenario yet |
| `route`/`resolve` with `--brief`, `--override`, `--no-op`, `--urgent`, `--account`, `--pool`, `--sensitive`, `--maker-model`, `--independence`; `unfinished run --since`, `--check` | not covered: no invented scenario yet |
| Price source boundary, promo expiry | pricing-options/validity-boundary: actual catalog consumer chooses expected input/output/cache rates at fixed dates; installed-card dotted-model claim checks the documented alias mapping with invented rates; no token-to-cost estimator or cost claim |
| `slopgate check --file/--stdin --fast --json --kind doc/web/pr/commit --quiet --semantic-only` (always combined with fast) | draft-options/file-rules, human-output, clean-human, clean-quiet, rhythm, bland, semantic-only-fast, short |
| `slopgate check` with the paid judge, without a key, with the service down; `slopgate calibrate` on own examples | judge-to-my-taste (all claims), with a stand-in for the judge's library |
| `slopgate mine`, names that need a corpus, the optional outside word list | not covered: needs the internet or a corpus |
| Root/tool/data README relative links and images (light/dark), installed skill contents in Claude/Codex/Gemini | docs-options/links, installed-skills (links in Markdown brackets only, and a link that leaves the repository isn't noticed); README command examples beyond these explicit journeys not comprehensively covered |
