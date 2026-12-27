---
name: verify-minnows
description: Verify the actual installed Minnows CLI tools with disposable homes, synthetic conversation histories, local data packs, and the free slopgate detector. Use when changing installation, conversation reading, policy expansion or deterministic draft checks.
---

## Launch and doctor

From the repository root, with Python 3, Node, and bash on PATH:

```sh
python3 .agents/skills/verify-minnows/scripts/verify.py all --evidence-dir artifacts/verify-minnows
```

The harness runs the checked-out install.sh in a newly created HOME, sets HOME/XDG and DATA_PACKS_HOME, and builds a narrow PATH: the fresh install, links to Node, Python and bash, and the system folders. Every tool must come from the fresh install; a copy in a system folder doesn't count. No current conversation, credentials, remote model, or live file is used. If prerequisites are absent, the script refuses rather than falling back to a real installation.

## Drive

See [features](features/README.md). Run individual journeys with the literal commands below:

```sh
python3 .agents/skills/verify-minnows/scripts/verify.py install-it --evidence-dir artifacts/verify-minnows
python3 .agents/skills/verify-minnows/scripts/verify.py find-an-old-conversation --evidence-dir artifacts/verify-minnows
python3 .agents/skills/verify-minnows/scripts/verify.py choose-a-model --evidence-dir artifacts/verify-minnows
python3 .agents/skills/verify-minnows/scripts/verify.py check-a-draft --evidence-dir artifacts/verify-minnows
```

Allow about 0.5 minute for all four; every CLI call has a 40-second deadline. PASS asserts specific result values. FAIL or BLOCKED returns nonzero.

## Evidence and cleanup

Every CLI action records argv, exit, stdout, and stderr in a unique directory below the selected evidence path. Save the emitted claim lines and checkout commit next to the transcripts. Only the harness's temporary homes are removed; the evidence survives. install.sh invokes sync.sh and may refresh generated skill files in this checkout. Run from an owned working copy, not someone else's workspace.

When a user journey changes, change its feature file and its claims in the same commit, and break the journey once to see the claim fail.
