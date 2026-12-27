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
