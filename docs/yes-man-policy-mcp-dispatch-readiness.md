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
   or bypass existing Always Ask consumption or permission checks. No Policy
   caller is wired to dispatch; execution-certainty handling is still required.
3. Execution-certainty metadata from the actual dispatch boundary. A failure
   before sending must be distinguishable from a failure after sending may have
   begun. A completed remote call followed by cleanup failure must not become a
   definite non-execution. The current dispatcher collapses most exceptions to
   one RuntimeError; the coordinator then collapses these to `error`. It also
   turns cancelled late results into `cancelled` without retaining send-phase
   evidence. Its internal `attempted` flag is set before dispatcher validation
   and therefore is not proof that `tools/call` was sent.

The remaining execution-certainty contract requires changes to shared
authorization/dispatch interfaces. It cannot be supplied by a wrapper around the existing
preparation result. No permissive validator,
alternate authorization path or inferred execution success is installed.

Future outcome handling must keep denied, definitely failed before execution,
completed and uncertain outcomes distinct. Cancellation during blocking I/O
does not prove non-execution. All consumed reservations remain consumed after
failure or uncertainty; no automatic retry or replay is permitted.

`policy_mcp_dispatch_readiness()` exposes only fixed non-secret blocker codes.
It neither probes servers nor enables dispatch. Live Policy routing remains
unavailable. No tests, syntax checks or application runs were performed for this
implementation-only increment.
