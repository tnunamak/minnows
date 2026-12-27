# Find an old conversation

## Sub-features

- List three synthetic sessions in the expected order with their dates.
- Find a random word in exactly one session.
- Pair a question with its last answer, not an intermediate draft.

## How to get to it (user POV)

Run `convo list`, `convo grep`, and `convo show`.

## Driving it with the harness

```sh
python3 .agents/skills/verify-minnows/scripts/verify.py find-an-old-conversation --evidence-dir artifacts/verify-minnows
```

Fresh toy transcripts for Claude, Codex and Gemini are stored beneath the temporary home, with prescribed IDs, message dates and mtime order. Search for the random marker; inspect each final exchange and compare timestamps.

## Gotchas

Only those three transcript formats and controlled examples are qualified. The harness may never read a real agent's history.
