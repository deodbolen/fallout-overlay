# Policy MCP dispatch readiness

User-facing Policy execution remains disabled. Explicit internal submission is
available through `PolicyMcpExecutionPreparation.dispatch()`. Preparation and
discovery never authorize execution. Standard Mode behavior is preserved;
shared dispatch has optional restrictive guards and opt-in outcome metadata.
This is a source inspection, not a tested readiness claim.

## Inspected interfaces

- `yes_man_mcp_authorization._arguments_snapshot(arguments)` creates canonical,
  finite JSON object bytes. It does not accept a schema or validate required
  properties, types, enum values, constraints or references against that schema.
- `eligible_tools()` and `model_tool_definitions()` validate tool metadata and
  schema JSON compatibility. They do not validate invocation arguments against
  the discovered input schema.
- `coordinate_tool_invocation()` owns existing Always Ask/Always Allow handling
  and single-use `InvocationApproval`. Its completion statuses are `success`,
  `denied`, `cancelled` and `error`.
- `invoke_authorized_tool()` rechecks saved permissions and connection identity
  after initialization, immediately before its one `tools/call` request. Its
  optional trusted `pre_dispatch_guard` now restricts that boundary after existing
  approval consumption. Absent guards preserve the Standard path.
- `PolicyDiscoverySession._claim_execution_preparation()` checks the issued
  handoff and consumes reserved capacity. That check happens during preparation,
  before any future approval delay. The Policy preparation guard repeats these
  checks without allocating another reservation at the actual dispatch boundary.

## Required interfaces before connecting execution

1. Implemented for Policy preparation by
   `yes_man_policy_mcp_schema.validate_policy_mcp_arguments()`: validates the
   unchanged argument snapshot against the exact claimed definition. It supports
   a strict bounded subset (types, object properties/required/additionalProperties,
   array items/uniqueness, enum/const, composition, sizes and numeric bounds).
   Unknown keywords and unsupported features reject, including `$ref`, `$schema`,
   regex patterns, formats, tuple items and multipleOf. It performs no remote
   reference resolution, default insertion, coercion or argument repair.
   A claimed reservation stays consumed if validation fails. Validation does
   not authorize dispatch or satisfy Always Ask. Standard validation is unchanged.
2. Implemented as `PolicyMcpExecutionPreparation.make_pre_dispatch_guard()` and
   the optional `pre_dispatch_guard` argument forwarded by the existing
   coordinator to the dispatcher. Only an internally stored schema-validated
   preparation can issue a guard. Its first use permanently burns it, including
   cancellation or rejection. It checks exact context/arguments/identity/current
   authorization, session-issued handoff, pending stage and reserved capacity,
   current policy revisions, fresh discovery metadata and the exact schema.
   The metadata reader is trusted application code. Guards cannot grant approval
   or bypass existing Always Ask consumption or permission checks. The internal
   Policy submission method forwards the guard to the existing coordinator.
3. Implemented with `McpExecutionEvidence` at the actual dispatcher boundary:
   `definitely_not_sent` until `transport.request('tools/call', ...)` is about to
   be entered; `uncertain_send` from that attempt until a validated ID-matched
   result or JSON-RPC error; `confirmed_response` once that response is known.
   An attempt is conservatively uncertain even if a transport subsequently fails
   before writing. Neither worker startup nor initialization marks tools/call
   as attempted. There is no inference of definite non-execution after entry.

   Both transports now use the sanitized RuntimeError subtype `McpRemoteError`
   for validated matching JSON-RPC errors, preserving their existing messages.
   The dispatcher distinguishes these from transport/malformed-response errors.
   A matching stdio response received at an expired deadline raises the existing
   timeout category through `McpResponseTimeout`, carrying only response-kind
   and application-error evidence. The timeout remains a failure while certainty
   remains confirmed_response; raw response content is not attached to errors.
   Result return values remain unchanged. Direct callers may supply an evidence
   object; raised invocation/cancellation/cleanup exceptions also carry a
   secret-free `execution_evidence` dictionary. Evidence is monotonic and never
   reset by later cancellation or cleanup failure.

   `coordinate_tool_invocation(..., include_execution_evidence=True)` includes
   `execution_certainty`, `response_kind` (result/jsonrpc_error/null) and
   `application_error` (the MCP result's boolean isError, otherwise null).
   These fields survive a late cancellation changing callback status or a cleanup
   error preventing result delivery. A confirmed response is NOT application
   success: a result may contain isError=true or have an unknown application
   outcome. Standard callback payloads are unchanged unless opted in. Existing
   Standard routing/formatting does not forward these new fields automatically;
   future Policy integration must explicitly request and retain them.

## Internal coordinator integration

### Single-call live execution remains gated

The current live Policy flow creates `PolicyRequestState(..., mcp_calls=0)`,
uses a proposal-only handoff and stores no executable preparation. Its
approval-only decisions are cancelled decision acknowledgements, not reusable
execution credentials. The UI worker currently tracks unresolved MCP execution
only for Standard's result bridge. Turning proposal approval into dispatch
would bypass both budget and unresolved-operation ownership safeguards.

`yes_man_mcp_terminal.policy_prepared_call()` is a worker-only prerequisite for
an independently verified executable preparation. It reuses the existing
terminal InvocationApproval adapter and `owner.dispatch()`; no second approval
mechanism is installed. It requests a fresh execution authorization, not a prior
approval-only decision. It returns the guarded coordinator's original result
and certainty fields without passing them through legacy result formatting.
Cancellation/delivery errors retain certainty evidence; missing completion after
submission is conservatively uncertain_send. No retry is installed, and the
callback closure retains the preparation owner/stage through late completion.
Existing Standard calls do not use the private hook and retain their behavior.

This prerequisite is deliberately not called by live Policy routing. Activation
still requires one explicit application-owned operation intent, exactly one
budgeted call, a verified executable preparation that cannot reuse any
approval-only receipt, and UI unresolved-execution registration before dispatch.
That guard must remain set after uncertain cancellation or delivery failure.
The existing fixed read-only Reasoning/Personality request path is unchanged.

### Proposal approval without execution

`PolicyMcpExecutionPreparation.request_proposal_approval()` accepts only a stored,
unchanged proposal from the same preparation owner and still-pending request
stage. It rechecks the session-issued handoff, current cached metadata, policy
revisions, exact mapping and schema before requesting approval and again before
reporting an approved decision. Repeated submission is rejected even if the
first submission fails or is cancelled. Arguments and credentials are not put
in outcome summaries.

It uses `coordinate_tool_invocation(..., approval_only=True,
include_execution_evidence=True)` with the existing UI adapter. Always Allow
still requires current enabled permissions; Always Ask uses the existing
InvocationApproval/UI decision flow. Denial remains denial. In this opt-in
mode the coordinator never invokes the dispatcher, creates a transport, or
calls tools/call. An approved in-memory approval is cancelled rather than
exported as future execution authority. Callback status `approved` records only
the decision; certainty is definitely_not_sent and execution_authorized remains
false. Standard callers retain approval_only=False and their existing behavior.

The live Policy worker now passes the existing terminal approval queue callback
and retains the preparation owner through `policy_proposal_approval()`. That
worker-only bridge reuses `mcp_tool_response()`'s existing InvocationApproval
adapter via a private approval-only callback hook, not another approval system.
The Policy stage stays pending until approved, denied, cancelled or unavailable.
Per-prompt completion events dismiss resolved/timed-out prompts independently of
later model continuations. The existing 300-second terminal deadline remains;
timeouts/unavailable UI deny outstanding proposals and are reported unavailable.
Cancellation propagates on the original request. Approved decisions remain
definitely_not_sent and do not enable dispatch. Standard bridge calls do not
use the hook and retain their existing approval/execution behavior.

`PolicyMcpExecutionPreparation.dispatch(prepared, current_discovery_metadata,
dialog, on_complete, *, schedule=None, request_approval=None)` submits only an
internally stored, unchanged, schema-validated preparation. It burns submission
before asynchronous work, rechecks the session-issued handoff and current
metadata, and forwards the original context, exact mapping and single-use guard
to `coordinate_tool_invocation(..., include_execution_evidence=True)`. Existing
approval UI and permission checks remain the sole execution authority. No new
dispatcher or approval system is introduced.

The callback preserves coordinator status plus execution certainty independently.
Denied is definitely_not_sent; cancellation can still be uncertain_send or
confirmed_response. Validated result content and boolean isError are checked
before delivering raw result data to trusted application code. isError=true is
reported_error; explicit false is no_mcp_error_reported, not proof of domain
success. Missing flags remain unknown. Malformed results fail while retaining
confirmed-response evidence. Cancellation discards result content but retains
certainty. Snapshots store secret-free summaries, never raw tool results.

Duplicate callbacks are suppressed; used preparations/guards never reopen.
Uncertain or error outcomes fail the execution stage conservatively. A
coordinator launch exception is uncertain because a worker may already exist;
it is never retried. Completion uses the existing main-loop scheduler. This
internal method is not imported by the live Policy reply route, which remains
unavailable. No permissive validator, alternate authorization path or inferred
execution success is installed. Implementation has not been tested here.

Future outcome handling must keep denied, definitely failed before execution,
completed and uncertain outcomes distinct. Cancellation during blocking I/O
does not prove non-execution. All consumed reservations remain consumed after
failure or uncertainty; no automatic retry or replay is permitted.

`policy_mcp_dispatch_readiness()` exposes only fixed non-secret blocker codes.
It neither probes servers nor enables dispatch. Live Policy routing remains
unavailable. No tests, syntax checks or application runs were performed for this
implementation-only increment.
