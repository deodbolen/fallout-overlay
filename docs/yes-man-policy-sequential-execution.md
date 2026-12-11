# Explicit two-operation Policy execution (II-E)

For the current source-result continuation rules after II-G-FIX-08, see
`yes-man-policy-continuation-eligibility.md`. Its verified read-only exception
supersedes the historical blanket omitted-isError stops recorded below.

Disabled by default. This path requires BOTH process opt-in and an explicit
current-user two-step plan. Ordinary natural-language and canonical single-tool
commands keep their existing route and limits. No autonomous plan generation,
background workflow, parallel dispatch or automatic retry is installed.

## Opt in

For the standalone navigator, launch explicitly from the repository root:

```sh
YES_MAN_POLICY_SEQUENTIAL=1 python3 scripts/browser.py
```

An embedded navigator must inherit the same environment setting from its normal
launcher; an existing process is unaffected. Select Policy Mode and wait for
automatic metadata discovery to complete. Send a command with this structure:

```text
Execute MCP sequence: {"operations":[{"task":"Show me my Service items.","dependencies":[]},{"task":"Create a Service entry named Example.","dependencies":[{"source_operation":0,"result_json_pointer":"/content/0/text","embedded_json_pointer":"/items/0/id","argument_pointer":"/parentId"}]}],"timeout_seconds":600}
```

This is a shape example, not a universal tool schema. Replace Service with an
actual enabled saved server label, tasks with intended operations, and pointers
with known exact result/argument locations. For structured MCP data use a
`result_json_pointer` such as `/structuredContent/items/0/id` and omit the
embedded pointer. No service names, tool names, schemas or argument keys are
hardcoded in execution code. The existing input-field length limit still applies.

The plan must contain exactly two operations; the first has no dependencies,
and the second has 1–16 dependencies referring only to operation index zero.
Both tasks must satisfy the existing generic single-operation service grammar.
Duplicate source references, overlapping argument destinations, invalid pointers
and invalid task shapes reject before the first operation. Plans are strict JSON
with no duplicate keys/non-finite numbers, at most 16,384 characters overall.
Tasks are at most 1,024 characters. The current message must have user role;
assistant output is never interpreted as an executable plan.

## Integrated lifecycle

`run_two_policy_operations(..., enabled=False)` is the worker entry point. It
requires `enabled=True` and revalidates the explicit original command and process
opt-in. The original RequestContext, selected policy revisions, cached discovery
metadata, terminal approval handler and existing UI unresolved-operation callback
remain owned by the request.

For each operation:

1. Both immutable planned ledger identities are created before starting work.
   Reserve bounded operation credits only when that operation is permitted.
2. Use the existing Tool Discovery role/session. Require one eligible canonical
   selection from the saved service explicitly named in that step.
3. Issue a fresh session receipt/handoff and operation-labelled execution stage.
4. For step two, project bounded exact returned values from step one's retained
   redacted evidence. Supply them as untrusted data with the original task.
5. Use the existing Tool Execution model, production builder and named native
   function choice. No textual function-call conversion is performed.
6. Validate the actual proposed arguments through the existing schema/dependency
   resolver. No values are injected, repaired or guessed by the application.
7. Record preparation/submission and call the existing `policy_prepared_call()` /
   `PolicyMcpExecutionPreparation.dispatch()` authorization coordinator.
8. Recheck deadline, operation/stage/preparation ownership and dependency receipt
   plus complete argument/definition digests before coordinator submission and
   again in its existing pre-dispatch guard after authorization/initialization.
9. Retain structured outcome evidence in the existing stage; complete its ledger
   record, including available invocation ID, then run outcome Reasoning.

Only after step two's outcome Reasoning does the existing Personality stage
produce the final presentation. Personality receives the completed answer,
not raw tool records. The original factual answer remains available through the
existing UI mechanism. The Prompt Debugger requires no changes and groups these
role requests under the same original interaction.

### Proposal versus execution continuation

II-C required dependency validation before any reservation, but target discovery
and native proposal are needed to validate against the actual selected schema.
For explicitly execution-enabled states only, the gate can therefore reserve
**proposal-only** credits while dependencies are unvalidated. The decision
explicitly says `execution_authorized=false`. Required source evidence must
already be complete/confirmed and free of reported MCP error. Invalid/rejected
dependencies cannot obtain this preflight allowance.

Actual execution remains blocked until post-proposal dependency validation and
dispatch-time receipt/digest checks succeed. Discovery/preparation and a ledger
label still grant no permission. The preparatory `for_bounded_continuation()`
default remains non-executable; only the explicit entry opts in.

Every invocation obtains fresh authorization through the existing coordinator.
Always Ask prompts separately per invocation; Always Allow and disabled-tool
behavior are unchanged. Approval-only tokens are not reused. Old handoffs,
preparations, stage reservations and completed operation targets cannot replay.

## Limits and stopping

- Two MCP attempts maximum; one native call per proposal; one pending operation.
- Two discovery model requests; eight total model credits. The fixed path uses
  seven inferences: two discovery, two proposal, two outcome Reasoning and one
  Personality. No planning inference is added.
- Operation credits are reserved once and consumed by existing stage records,
  not debited twice. Unused credits are not refunded or retried.
- Monotonic workflow timeout defaults to 600 seconds; explicit finite values
  must be positive and at most 1800. Model I/O keeps its 90-second timeout;
  existing MCP/approval deadlines remain. Expiry cannot interrupt blocked I/O.
- Existing 32-KiB result/projection, 64-KiB source/aggregate evidence, redaction,
  pointer and transport limits are unchanged. The proposal task plus dependency
  data must also fit the existing 16,384-character proposal input bound.

Denial, execution error, uncertainty, MCP-reported application error, unknown
application status, unavailable required evidence, invalid dependency, deadline
or budget failure stops subsequent execution. A confirmed response is not a
business-success claim. The only supported dependency observation is returned
value; persisted business effects are not generically verified.

Failures return fixed phase/reason diagnostics, confirmed-response counts,
retained safe outcomes and ledger references. They identify partial completion
without manufacturing an overall successful answer. Earlier completed evidence
is retained. Submitted/late uncertain operations retain the existing UI cleanup
guard; neither an error nor a new operation ID clears it. If the coordinator has
already made a request terminal, its ledger remains conservatively unresolved
while the returned outcome retains any known certainty. No reconciliation,
automatic rollback or replay is attempted. Do not blindly resubmit a partially
completed modifying sequence.

Large cumulative evidence can still exceed the unchanged aggregate limit and
stop model finalization after operations have completed. A deterministic report
from retained ledger/stage evidence remains available without another inference.
Exact paths and argument
provenance must be supplied; arbitrary semantic dependencies and inferred plans
are not supported. Disabling the environment setting on the next launch restores
the default rejection of sequence commands; no saved settings are modified.

No tests, checks, syntax validation, application launches, live approvals or MCP
operations were performed during this implementation-only task. The new path
requires independent Debian validation; existing single-operation regression
behavior has not been exercised here.

## Partial completion and failure reporting (II-F)

Every terminated sequence returns a structured `sequence_report` with two
ordered operation rows, counts, request/ledger revision, phase and fixed reason.
Rows distinguish completed invocations, failed, denied, cancelled, uncertain and
not-attempted operations. Confirmed transport responses are explicitly distinct
from verified business success. An unstarted successor remains not attempted.

The existing stage output is the only result evidence store. The coordinator
retains its sanitized outcome there before failure or cancellation can terminate
the stage; ledger revisions reference that evidence and never copy raw results.
An observation cannot reopen work, replace an outcome, refund a budget or clear
an unresolved-execution guard. Late observations may preserve certainty after
termination, but never resume the sequence. Reports are snapshots as of their
ledger revision; already displayed reports are not automatically refreshed for
later coordinator observations.

Denial, cancellation, deadline expiry, dependency failure and evidence exhaustion
stop further operations. Previous confirmed outcomes remain visible. Aggregate
evidence exhaustion is reported as `evidence_budget_exhausted`; it does not cause
result slicing or an additional finalization inference. Successful and cancelled
reports use a display-only terminal queue, including when the chat is reopened;
failed reports use the existing error display. Reports do not become conversation
history or Personality input. No retry, rollback or automatic resume is provided.

All existing bounds remain: two execution attempts, two discovery requests,
eight total model credits, one pending operation, 600-second default workflow
deadline (1800 maximum), 32-KiB result evidence envelope and 64-KiB aggregate
serialized stage evidence. The ledger remains bounded to 16 operations, 128
revisions and 256 KiB; observation/termination headroom is reserved before
submission. Deadline expiration does not interrupt blocking I/O or discard an
already submitted operation's later evidence.

For manual validation use exactly the launch command and two-step JSON above,
after substituting the real enabled service label and verified schema paths.
The illustrative paths are not promises about any server's schema. Validate
denial/cancellation and partial completion separately before using modifying
workflows. No automated or live validation was performed for II-F, as requested.

## Read-result continuation blocker (II-G-FIX-01)

A confirmed MCP response alone cannot currently qualify an unknown-status read
result for dependency continuation. The source path explains the observed stop:

- `McpExecutionEvidence._response()` in `yes_man_mcp_outcome.py` records
  `application_error` only when the remote result contains a Boolean `isError`.
- `PolicyMcpExecutionPreparation.dispatch()` in
  `yes_man_policy_mcp_execution.py` validates the result and maps explicit false
  to `no_mcp_error_reported`, true to `reported_error`, and absent `isError` to
  `unknown`. A matching response is not promoted to business success.
- `run_two_policy_operations()` rejects unknown application status before
  scheduling dependent work. The continuation gate independently requires
  `no_mcp_error_reported`; dependency `_source()` also requires explicit false
  in both the retained outcome metadata and decoded result evidence.

The observed phase/reason is consistent with absent `isError`, not a transport
failure. This inspection did not access the live response, so its actual field
contents remain unverified.

No trusted read-only classification is available to justify an exception:
`yes_man_mcp_test.py` discovery retains name, description and input schema only;
`eligible_tools()` in `yes_man_mcp_runtime.py` whitelists those fields plus exact
server identity and saved permissions. The Policy registry likewise contains
canonical identity, description and schema. Saved permission validation permits
only tool name, enabled and approval fields, none of which establish read-only
semantics. Model claims, names, descriptions, argument schemas and Always Allow
are not read-only authority. Forwarding a server-supplied annotation alone would
not establish application trust either.

Therefore no executable continuation change is made. A future change needs an
application-trusted, exact-tool read classification with defined provenance,
freshness and request/snapshot binding, carried through preparation, retained
outcome, ledger, gate and dependency validation. Any read exception must still
require a confirmed valid result, complete validated evidence and exact
dependency provenance, reject explicit errors and uncertainty, and never imply
business success. Unknown classifications must remain blocked; write outcomes
must retain the stricter existing requirements. Do not default missing
`isError` to false globally or infer reads from tool names.

This task changes documentation only. Execution, authorization, budgets,
cancellation and replay guards are unchanged. No tests, checks or live calls
were performed.

## Protocol status versus business outcome (II-G-FIX-03)

The negotiated versions enforced by the current transports are MCP 2024-11-05
(stdio) and 2025-03-26 (Streamable HTTP). Both official CallToolResult schemas
declare optional Boolean `isError` with omitted meaning false:

- https://github.com/modelcontextprotocol/specification/blob/main/schema/2024-11-05/schema.ts
- https://github.com/modelcontextprotocol/specification/blob/main/schema/2025-03-26/schema.ts

Runtime evidence records the version returned by successful initialization and
retains a separate, bounded `mcp_status` on confirmed responses. It contains:

- `protocol_version`: supported negotiated version, otherwise null.
- `is_error_field`: omitted, false, true, malformed or unavailable. No field is
  inserted into the raw result; malformed values are never copied into metadata.
- `tool_status`: no_tool_error_reported for valid omitted/false results under
  the supported versions, tool_error_reported for true, malformed_result for
  invalid structures/flags, protocol_error for a matching JSON-RPC error, or
  unavailable when the response/version evidence is insufficient.
- `business_outcome`: always unverified. Neither a transport response nor a
  protocol-level absence of error verifies persisted effects or domain claims.

The original `application_error` remains the observed explicit Boolean or null;
the compatibility `application_status` remains the existing conservative
explicit-flag classification, not a business-success predicate. Thus omitted
isError now has **known MCP tool status** while its old application_status still
reads unknown. Explicit false also never establishes verified business success.

The coordinator, retained stage evidence, ledger evidence references, sequence
report and Reasoning evidence preserve the separate status. Metadata is checked
against correlation and raw flag evidence; terminal/cleanup failures do not
convert confirmed responses into definitely-not-sent. A response retained only
as timeout metadata has unavailable raw-field evidence, never a fabricated
explicit flag. Default Standard callbacks and raw result objects are unchanged.

Continuation policy is deliberately unchanged in this increment. The two-step
operation path, continuation gate and dependency resolver still require their
existing explicit-false metadata and complete evidence, including explicit
false in decoded dependency source data. Consequently the confirmed DailyRoll
result with an omitted flag still stops dependent execution, despite its MCP
status now correctly reporting no_tool_error_reported. Changing those guards
requires a separately scoped continuation contract, not relabeling protocol
success as business success. Trusted read-only classification and generic domain
success verification remain unavailable. No safety is inferred from tool names,
descriptions, missing annotations or model assertions. Authorization, budgets,
deadlines, replay protections and sequential opt-in are unchanged.

No tests, checks, application launches or live calls were performed for this
implementation. Negotiation semantics were established from source and the
official versioned schemas, not a new server connection.
