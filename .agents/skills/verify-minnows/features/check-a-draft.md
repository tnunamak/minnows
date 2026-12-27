# Check a draft

## Sub-features

- A poor draft reports planted deterministic rules at the correct lines and exits nonzero.
- A clean control exits zero with no findings or detector failure.

## How to get to it (user POV)

Run `slopgate check --stdin --fast --json --kind doc`.

## Driving it with the harness

```sh
python3 .agents/skills/verify-minnows/scripts/verify.py check-a-draft --evidence-dir artifacts/verify-minnows
```

Three planted frame rules cover two lines. Check the names, the lines, and the exit. A separate clean control checks that the detector isn't simply rejecting every text.

## Gotchas

Always pass --fast; the semantic layer is not part of this proof.
