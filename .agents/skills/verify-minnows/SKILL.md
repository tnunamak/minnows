---
name: verify-minnows
description: Verify the installed Minnows command line with disposable homes, invented histories, local data packs, and deterministic offline fixtures.
---

## Launch

Use a disposable writable checkout: install.sh runs sync.sh and rebuilds its generated skills. Do not run in someone else's working copy.

From the checkout root:

```sh
python3 .agents/skills/verify-minnows/scripts/verify.py all --evidence-dir artifacts/verify-minnows
```

Python 3, Node and bash are needed. The longer journeys (`scripts/whole_journeys.py`) play one person's day with the tools; every outside service in them is a stand-in on this computer. Published-pack journeys also need jq and curl; all their URLs use local files. The inventory journey needs Biome and TypeScript in the checkout's node_modules (`npm install --no-save @biomejs/biome@2.6.9 typescript@5.8.3`, in the disposable checkout only); without them its claims are BLOCKED and the run exits 2. Compressed-history fixtures need zstd; the nightly ledger needs openssl and git. No real accounts, history, model calls, remote downloads or publication. The environment is fresh, with a refusing proxy for ordinary HTTP traffic; it is not a network namespace.

## Read results

See [features](features/README.md) for the coverage map. Run one journey by replacing `all` with its name. Each action has a 40-second timeout; the complete run normally takes less than eight minutes.

PASS means that the claim held. FAIL means that it did not, and the line says what was expected and what was seen; the claims after it still run. BLOCKED means that a claim could not be judged, because a program is missing or the journey was stopped before it. Exit 1 takes precedence over 2 (only blocked). The evidence folder records declared claim names, process identity and exit status, not arbitrary stdout/stderr or command arguments. Both streams are checked for the invented private marker. If an owned process group remains, the fixture is retained rather than silently deleted.

When adding a claim, declare its expected name before launch, derive its expectation from independently invented input or pre-install bytes, and prove it turns red for a deliberately broken disposable fixture. Do not use product output as the expected result.
