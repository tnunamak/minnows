# Install it

## Sub-features

- All six README tools expose help through PATH.
- Four installed pack identities match this checkout.
- Reinstall preserves links; a conflicting user file is refused and unchanged.
- Concurrent installs and a sync from one invented checkout finish with complete, nonnested skills and installed links.

## How to get to it (user POV)

Run `./install.sh`, then invoke the tools from `~/.local/bin`.

## Driving it with the harness

```sh
python3 .agents/skills/verify-minnows/scripts/verify.py install-it --evidence-dir artifacts/verify-minnows
```

The harness compares each installed pack.json with the checkout, verifies links and reruns installation, then replaces only a disposable fixture symlink with a synthetic file and expects a refusal.

## Gotchas

This checks bundled pack versions and installation state, not remote release downloads, timestamps, or files outside the fresh home.
