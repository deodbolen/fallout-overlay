# Policy MCP dispatch readiness

Policy MCP dispatch remains disabled. Preparation and discovery never authorize
execution. No Standard Mode dispatch, approval, transport or routing code was
changed for this increment. This is a source inspection, not a tested readiness
claim.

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
  after initialization, immediately before its one `tools/call` request. It has
  no Policy handoff/stage validation callback at that point.
- `PolicyDiscoverySession._claim_execution_preparation()` checks the issued
  handoff and consumes reserved capacity. That check happens during preparation,
  before any future approval delay; it cannot prove the handoff is still current
  immediately before a later dispatch.

## Required interfaces before connecting execution

1. A trusted argument/schema validator receiving the exact immutable proposed
   argument snapshot and selected trusted schema. Invalid schemas and unsupported
   schema features must reject explicitly. JSON serialization is insufficient.
   Validation must not resolve remote references through network requests.
2. A trusted optional pre-dispatch guard in the existing authorized dispatcher,
   after approval and initialization and before `tools/call`. It must reject a
   cancelled request, changed discovery metadata, revoked selection, stale
   handoff/stage, or exhausted/already-consumed invocation reservation. It must
   not replace saved permission checks or single-use user approval. Standard
   callers must retain their existing behavior when the guard is absent.
3. Execution-certainty metadata from the actual dispatch boundary. A failure
   before sending must be distinguishable from a failure after sending may have
   begun. A completed remote call followed by cleanup failure must not become a
   definite non-execution. The current dispatcher collapses most exceptions to
   one RuntimeError; the coordinator then collapses these to `error`. It also
   turns cancelled late results into `cancelled` without retaining send-phase
   evidence. Its internal `attempted` flag is set before dispatcher validation
   and therefore is not proof that `tools/call` was sent.

Adding all three contracts requires changes to shared authorization/dispatch
interfaces and a schema-validation foundation. They cannot be supplied by a
wrapper around the existing preparation result. No permissive validator,
alternate authorization path or inferred execution success is installed.

Future outcome handling must keep denied, definitely failed before execution,
completed and uncertain outcomes distinct. Cancellation during blocking I/O
does not prove non-execution. All consumed reservations remain consumed after
failure or uncertainty; no automatic retry or replay is permitted.

`policy_mcp_dispatch_readiness()` exposes only fixed non-secret blocker codes.
It neither probes servers nor enables dispatch. Live Policy routing remains
unavailable. No tests, syntax checks or application runs were performed for this
implementation-only increment.
