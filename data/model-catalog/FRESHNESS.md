# Freshness cadence

| Tier | Files | Cadence | Stale after |
|------|-------|---------|-------------|
| **Load-bearing** | pricing for models in policy ops; capabilities effort surfaces | monthly or on vendor price change | 45 days |
| **Boards** | AA live, Terminal-Bench, SEAL SWE, ARC | monthly | 45 days |
| **Launch tables** | vendor GPT/Sonnet launch docs | on new launch only | n/a |
| **Digitized** | chart extracts | only when an op decision needs them | n/a |

## CI hook

```bash
# Fail if any load-bearing retrieved_at is older than 45 days (CI passes --fail):
./scripts/check_freshness.py --max-age-days 45 --fail
```

Pricing and capability files are checked by name. Boards are checked by their **newest
snapshot**: the most recent `performance/` file that cites a source on that board's URL
(`BOARDS` in the script). A re-read that found no new rows still counts when its file
cites the board's source (for example, a board-coverage file). Superseded snapshots keep
their original `retrieved_at` and are not checked one by one, because old dated snapshots
are never rewritten. To clear a stale board, add a new dated snapshot or coverage note.

Promo rates must carry `valid_until` (e.g. Sonnet 5 intro → 2026-08-31).
An expired historical row is allowed when its model resolves to `status: "historical"`
and a current, non-expired row for the same model family already exists; the closed
`valid_from`…`valid_until` window records what used to apply, not a lapsed live rate.
An expired live promo can also pass when its `post_valid_until` supplies a complete
follow-on rate (all four prices, as for Argon); never mark a live model historical
to silence a missing rate.

The OpenAI Sol recheck requires an individually dated source, dated 2026-12-08 or later
and not in the future, for both GPT-6.2 Sol and GPT-5.6 Sol. In the card's notes, add a line per re-read:
`[pricing-recheck gpt-6.2-sol retrieved_at=YYYY-MM-DD source=SOURCE_ID]`.
Cite that evidence in the card's `source_ids`; changing the shared card date does not
re-verify either model, and one model's note never re-verifies the other.
