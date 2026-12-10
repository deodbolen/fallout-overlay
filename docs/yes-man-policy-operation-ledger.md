# Request-local Policy operation ledger

This is a state contract only. The current operation orchestrator does not call
the ledger APIs. Live routing, one MCP call, discovery/proposal prompts,
authorization, terminal bridge, cancellation signals and transport behavior are
unchanged. Creating ledger records cannot reserve stage budgets, authorize,
dispatch, retry or schedule any work.

## Ownership and storage

`PolicyRequestState` owns a private `_OperationLedger` under its existing RLock.
Its snapshot now includes `operation_ledger: {revision, records}`. `records` is
an append-only sequence of owned operation revisions. A private index identifies
the latest revision; it is not a second evidence store. Earlier revisions are
never edited or removed. All public returns/snapshots are independent copies.

`create_operation(*, expected_snapshot, dependencies=None, operation_id=None)`
creates a planned record and returns its owned first revision. IDs are generated
as `op_<32 lowercase hex>` unless the application supplies an explicit unique ID
in that format. Sequence numbers are assigned once, starting at 1. Neither ID,
sequence, request ownership, dependencies nor a bound target can be edited.

`transition_operation(operation_id, transition, details, *, expected_snapshot)`
appends an allowed revision. Both methods require the current complete request
snapshot, including ledger revision. Stale writes, foreign operations, malformed
details, terminal requests, cancellation and duplicate identifiers fail closed
with fixed errors. The original context stays owned by the original state.

Each record supports:

- Operation ID, immutable sequence/request ID, record revision and state.
- Operation-local canonical execution target and original server/tool mapping.
- Discovery stage/receipt reference and selected-schema reference.
- Execution stage, preparation and optional invocation IDs.
- Reference to the existing stage's one-call budget reservation; submitted flag.
- Completion status, execution certainty, response kind, application error/status.
- Stage/outcome-index reference and optional `model_evidence` field reference.
- Dependency references/validation state, fixed skip reasons and unresolved flag.

No argument values, schemas, approval objects, credentials, connection settings
or result bodies are copied into ledger records. The retained stage remains
the source of execution/result evidence.

## Transitions

| Transition | Required prior state | Details and effect |
| --- | --- | --- |
| create | absent identity | Append `planned`; no stage or execution reservation |
| reserve | planned | `{stage_id}`: reference the current pending Tool Execution stage with exactly one already-reserved MCP call |
| bind | reserved | `{canonical_name, discovery_stage_id, discovery_id, schema_ref}`: bind once against a preceding completed discovery mapping |
| prepare | bound | `{preparation_id}`: correlate a unique preparation after that stage's model invocation was claimed |
| submit | prepared | `{invocation_id}`: record submission once; nullable ID when not yet available; unresolved dependencies reject |
| complete | submitted | `{outcome_index}`: read an existing completed stage's correlated `mcp_outcomes` entry and reference its evidence |
| skip / not_attempted | planned/reserved/bound/prepared | `{reason}`: append a sealed terminal record without refunding any budget |

`schema_ref` is exactly `{discovery_id, canonical_name}` and identifies the
session-owned selected definition. The ledger validates the discovery stage,
mapping and reference consistency; it cannot inspect the session's private
receipt/preparation stores. Receipt authenticity, exact schema ownership and
authorization remain the existing handoff/coordinator's responsibility. A ledger
`bound`, `prepared` or `submitted` label is bookkeeping, not dispatch evidence.

An existing stage can belong to only one ledger operation, even if that
operation is skipped. Reserving a later operation requires earlier operation
heads to be terminal. A failed reservation does not alter stage budgets.

Completion validates request/stage/preparation correlation and outcome metadata
invariants. It copies only small status metadata and stores references to the
original stage output. A response with MCP-reported errors can still be a
completed invocation; application status/error retain that distinction. Complete
transport evidence never becomes a business-success assertion.

Terminal states are completed, denied, failed, cancelled, uncertain, skipped and
not_attempted. They cannot transition again, be rebound or be resubmitted. A
request cannot finish while ledger heads remain open or unresolved.

## Dependencies

Dependencies have the exact shape:

```json
{"operation_id": "op_<preceding operation identity>", "result_json_pointer": "/structuredContent/id"}
```

The pointer is an RFC 6901 location relative to the decoded redacted
`model_evidence.result_json` document. Empty pointer means the whole document;
`~0`/`~1` escapes are supported. Wildcard/append segments and malformed escapes
are rejected. Every reference must name an already-created preceding operation;
duplicates, forward references and self-reference are rejected.

Records start with `not_required` for no dependencies and `unvalidated`
otherwise. The separate II-D deterministic dependency API can now append a
validated/rejected verdict and provenance receipt. See
`yes-man-policy-dependencies.md` for the optional embedded-JSON pointer format.
Unvalidated/rejected dependencies still block submission recording. The ledger
does not extract values itself or treat validation as execution authorization.

## Failure, cancellation and limits

Original request cancellation appends cancelled revisions for open operations.
`fail_stage()` appends failed revisions for open operations. Completed records
remain untouched. Submitted operations with no retained outcome stay unresolved;
certainty remains null rather than inventing definitely_not_sent or a response.
Known coordinator certainty is retained when completion references an outcome.
Late callback ingestion/reconciliation is not added by this task, and no ledger
state can clear the existing UI unresolved-operation guard.

Limits are fixed and in-memory only:

- 16 distinct operations per request.
- 16 dependency references per operation.
- 512 Python characters and 32 segments per evidence pointer.
- 128 append-only revision events.
- 262,144 bytes of ASCII-serialized ledger state.
- Correlation IDs: 32 lowercase hex characters; operation ID adds `op_`.
- Canonical name: existing MCP alias validator; original server/tool labels are
  bounded to 128/256 printable characters.

Capacity checks reserve enough events/bytes to terminate every open record on
cancellation/failure. They reject normal mutations before consuming that reserve.
Unchanged stage output limits and live execution budgets still apply. Creating
16 planned entries does not create 16 executable reservations.

Skip reasons are fixed application categories: user_cancelled, request_failed,
dependency_unavailable, dependency_rejected, budget_exhausted, out_of_scope,
unsupported_operation, not_required and request_finished. Arbitrary error text
or model content is not accepted as a reason.

No persistence, new UI, scheduler, coordinator changes, model calls or MCP calls
are introduced. No tests, syntax checks, validation commands or application runs
were performed. Live single-operation regression behavior is not independently
verified here. Coordinator lifecycle wiring, dependency validation and bounded
sequential orchestration remain separate future work.
