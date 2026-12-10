# Bounded Policy continuation contract (preparatory only)

No live caller is added. Existing single-operation request construction, six
model/one discovery/one MCP budgets, prompts, approvals and execution are
unchanged. The new contract is explicitly created through:

```python
state = PolicyRequestState.for_bounded_continuation(
    policy_id, original_policy_context, workflow_timeout_seconds=600)
```

The timeout is mandatory: positive finite seconds, at most 1800. This is not a
new execution route or a replacement authorization coordinator.

## Decision API

The application creates operation identities using the existing ledger, then
calls:

```python
decision = state.reserve_continuation(
    operation_id, context=original_policy_context,
    expected_snapshot=state.snapshot())
```

Passing null operation ID proposes workflow completion. The result has fixed
`decision`/`reason` fields; a successful reservation also returns request and
operation identity plus its unique reservation ID and costs. No model response
or tool-content routing instruction is accepted by this API.

| Decision | Meaning |
| --- | --- |
| continue | Permitted bookkeeping reservation committed, not execution authorized |
| complete | No planned/open operations remain |
| stop_denied | An earlier invocation was denied |
| stop_failed | Request/operation failed or MCP application error was reported |
| stop_uncertain | Execution is uncertain, unconfirmed or unresolved |
| stop_evidence_unavailable | Required evidence is incomplete/unavailable, application outcome unknown, or dependencies unvalidated |
| stop_budget_exhausted | Required model/discovery/MCP allowance or final-answer headroom is unavailable |
| stop_deadline_expired | Monotonic workflow deadline reached |
| stop_cancelled | Original request or a previous operation was cancelled |
| stop_invalid | Wrong ownership, stale/duplicate/out-of-order proposal, pending stage/operation, unproven scope or malformed state |

Ownership uses the original context object and the state-generated request ID.
Full-snapshot equality includes ledger revision, budgets and stage state. Pure
`decide_continuation()` evaluates the owned snapshot with application-supplied
monotonic time; only `PolicyRequestState` commits reservations.

Before another operation, the gate rechecks the preceding operation's retained
stage outcome correlation and model-evidence envelope, not only copied ledger
labels. Reported errors, denied or unresolved operations stop execution. A
confirmed response with isError=false means no reported MCP error, not proven
business success. Required observations still need validated dependencies.
Skipped/not-attempted predecessors do not grant permission to continue.

A new identity cannot reopen a used reservation. Later operations also require
dependency scope and validation: an unrelated fresh ID alone is insufficient to
repeat completed work. The II-D dependency resolver can now append validated
provenance receipts; the gate rechecks their source operation identity, retained
stage/evidence reference and digest. A model-supplied `validated` assertion is
not an accepted input. Unvalidated, rejected or stale evidence still blocks.
This changes only the state contract; executable sequential stages remain disabled.

## Budgets and single-use semantics

Fixed limits for this opt-in state only:

- Two MCP attempts, two discovery model requests, eight total model requests.
- One pending operation/stage, one native call per proposal.
- Zero automatic retries, no parallel execution.

An accepted operation reservation appends `workflow_reserved` to the existing
ledger and atomically subtracts one MCP, one discovery and three model credits
from the existing request counters under the same RLock. The three credits
cover discovery, proposal and outcome Reasoning. At least one unreserved model
credit remains for final presentation. Initial planning/final model stages use
the remaining unreserved model pool. There is no second execution counter.

`begin_stage(..., operation_id=..., expected_snapshot=...)` may use prepaid model
and discovery credits for that reserved operation. Consumption is calculated
from existing stage records, not a competing credit ledger. Unreserved tool
stages reject. Successful reservations and stage starts are single-use; failures,
skips and incomplete use never refund credits. Ledger capacity remains 16
identities and does not expand the two-attempt allowance. Full ledger capacity
rejects a reservation before budget debit.

**Executable MCP stages are deliberately disabled for the opt-in contract.**
`begin_stage()` rejects positive MCP stage costs, so existing preparation cannot
obtain a dispatchable stage from this future-path state. Reserved MCP allowance
is bookkeeping only. Dependency-validation and dispatcher-consumption integration
remain future work; this increment does not weaken or replace existing dispatch
guards, allow a second live operation, or modify the terminal bridge.

## Deadline and terminal handling

The immutable deadline is computed once from `time.monotonic()` at construction.
Remaining-time fields are not inserted into snapshots, preserving reliable
snapshot comparisons. Deadline checks guard new continuation reservations,
operation mutations that start work, stage starts and one-shot model claims.
An expired deadline prevents further reservations or model work; no executable
dispatch is possible in this preparatory state in the first place.

The deadline does not cancel the original context or claim to interrupt blocked
network I/O. Stage completion and retained-outcome ledger completion remain
available after expiration while the original request is otherwise active.
Confirmed/uncertain outcome evidence already received is not discarded. Existing
explicit cancellation semantics remain unchanged, including conservative
unresolved-operation retention. No late callback reconciliation is added.

Non-invalid stop/complete decisions seal the continuation contract against new
work without deleting stage evidence or restarting execution. Invalid/stale
proposals reject without poisoning a valid outstanding reservation. Cleanup
skip/not-attempted transitions and outcome recording may still occur; no automatic
retry, scheduling, refund, fallback or replay occurs. Cancellation or terminal
request failure still takes precedence under the existing state rules.

The current planner/dispatcher is not wired to spend operation-labelled credits;
this API establishes the boundary for future explicit orchestration only.
Finalization scheduling and partial-completion UI reporting are not implemented.
No tests, checks, application launches or live model/MCP requests were performed.
Live single-operation regressions and the new contracts remain independently
unverified in this implementation increment.
