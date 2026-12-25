# Routing guidance (provisional)

This note says how to use `model-policy-ops` records when you choose a model. It
describes a recording procedure and its limits. It is not learned routing, and no
code here changes a policy or a default.

## Objective

The objective belongs to the owner who deploys this tool. This note does not set
one, and no code here encodes one. Write yours down before you read the audit, for
example: choose the option whose verified outcome justifies its total cost,
including review, repair and owner effort. Cost means more than tokens. Declare the
objective and any exploration budget ahead of time, so the records can test them.

## Complete procedures

Judge a *procedure*, not a single call: for example, a cheap maker plus an
independent checker. The ledger records **decisions**. A procedure with a maker and
a checker is at least two decisions. A checker can name its maker (`--maker`) and
decisions can share a `--task-link`, but neither makes the audit aggregate them.
Parent overhead and
nested subagent usage are unknown. So the audit cannot give the cost or quality of a
whole procedure, and it must not be read as one.

## Procedure

1. At launch, pass `--purpose` and `--proof-class` when you know them. Declare
   `exploration` before the work, not after a bad result.
2. When you integrate or discard a delegated result, run `close` with typed
   evidence. Use `unknown` rather than a guess.
3. When you touch the same work again, run `followup` with a stated scope.
4. Read the audit strata. Check close coverage first. A low coverage means the
   other numbers describe only the closed part.

## Spend a reset credit

When the owner holds a one-off quota reset credit for a subscription account, the router would steer work away
from that account while its projection is high. Set `routing.drain_accounts` for it in the user overlay (see
README, Drain an account): `{"<instance>": {"until_current_pct": 95, "expires_at": "<zoned time>", "reason": "..."}}`.
While it applies (unexpired, with current use known and below `until_current_pct`),
pairs on that account rank ahead of other pairs that passed every filter in the same
eligibility, preference and price class; those classes still rank first. Remove the entry
(or let it expire) once the credit is spent. Never put it in the shipped pack.

## Limits

- Outcomes are caller claims. A parent that judges its own delegate leans optimistic;
  sample some closes with an independent judge.
- Evidence checks cover existence and hashes only.
- Arms are compared across tasks that were not assigned at random, so differences are
  confounded. The audit prints descriptions, not effects.
- Small strata say little. Read the counts before the rates.
- Follow-ups are sampled. Their absence is not evidence of quality.
