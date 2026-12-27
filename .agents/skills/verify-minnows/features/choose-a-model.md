# Choose a model

## Sub-features

- Expand a known operation to its declared arm using the current pack.
- A changed fixture pack must change the selected effort; an unknown operation errors.

## How to get to it (user POV)

Run `model-policy-ops resolve implement.standard --json`.

## Driving it with the harness

```sh
python3 .agents/skills/verify-minnows/scripts/verify.py choose-a-model --evidence-dir artifacts/verify-minnows
```

Read `operating-points.json` independently and compare `selection.arm`. Repeat with an explicitly supplied disposable pack whose effort differs. No account is configured; this verifies arm expansion, not authentication, launch readiness, routing quality, or model execution.

## Gotchas

Do not modify the real policy or dispatch a model. The fixture is not a proposed routing change.
