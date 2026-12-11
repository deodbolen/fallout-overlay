# Opt-in MCP response classification diagnostics

From the repository root, launch the standalone navigator explicitly:

```sh
YES_MAN_MCP_RESPONSE_DIAGNOSTICS=1 python3 scripts/browser.py 2> /tmp/yes-man-mcp-response-diagnostics.log
```

Wait for fresh automatic discovery, then manually submit the intended operation.
The flag itself initiates no discovery, inference or tool calls. Existing
authorization and approvals still apply. Exit and launch without the flag to
disable it. An embedded launcher must pass the same environment flag to its
navigator and discovery workers. No diagnostic data is persisted by the helper;
the explicit shell redirection above captures stderr to the chosen file. Other
application/subprocess stderr may also appear there; treat that file accordingly.

Fixed-shape JSON events include:

- `mcp_raw_tool_annotations`: standard readOnlyHint, destructiveHint,
  idempotentHint and openWorldHint presence/type/Boolean value; annotation object
  type, title presence and count of other fields. No title, tool names, unknown
  annotation keys or arbitrary annotation values are printed. Tool index is
  local to the tools/list page (at most 256 entries inspected).
- `mcp_raw_response`: ID-matched decoded JSON-RPC tools/call result/error, before
  result extraction; result type and isError presence/type/Boolean value.
- `mcp_runtime_result`: tools/call result returned by the transport, before
  execution-certainty recording and post-response cancellation checks.
- `mcp_policy_coordinator_input` and `mcp_policy_normalized`: result classification
  before and after Policy validation, with fixed status/certainty/application
  metadata. No result contents are logged.
- `mcp_terminal_delivery`: outcome copied by the terminal bridge before return.

Each event has a process-local thread identifier; raw events additionally have
the matching numeric RPC ID. RPC IDs and tool indices are local, not global
cross-process identifiers. Interpret events in order within their worker/process;
do not assume unrelated concurrent invocations share a correlation identity.

For isError, `present=false,type=absent,value=null` means no field. Explicit
false/true have Boolean values. Malformed non-Boolean fields show only their
type and null value, never their contents. Application-error metadata follows
the same content-free shape.

“Raw” means the decoded, ID-matched provider JSON-RPC envelope before client
result extraction, not a dump of HTTP bytes or headers. Malformed, unmatched or
unreceived responses do not produce a raw-response event. A stdio response
received after its deadline can produce a raw event without a runtime result.
Cancellation or validation may suppress result delivery at later boundaries;
compare their metadata rather than assuming absence proves non-execution.

Current tools/list caching drops annotations after transport discovery. Fresh
raw discovery events show what the server supplied even though those fields
do not reach the Policy registry. An annotation remains an untrusted server
hint and never authorizes execution or continuation. The diagnostic does not
change caching, missing-isError handling, permissions, budgets or dispatch.

If isError is absent in the raw event, its absence originated in the received
server envelope. If present there but absent or changed later, the ordered
boundary events locate client-side transformation. Live results are required
to establish which occurred; no tests, checks or live operations were run
during this implementation-only task.

## Continuity and unresolved-guard trace

The same opt-in flag now additionally emits fixed-category `mcp_continuity`
events. Launch manually from the repository root:

```sh
YES_MAN_MCP_RESPONSE_DIAGNOSTICS=1 YES_MAN_POLICY_SEQUENTIAL=1 python3 scripts/browser.py 2> /tmp/yes-man-mcp-continuity.log
```

This is an invocation example only; no application was launched during
implementation. Submit the intended manually authorized workflow through the
existing UI. No diagnostic enables execution, changes permissions, refreshes a
receipt, releases a guard, retries an operation or adds inference requests.

Each event includes UTC timestamp, PID and thread. A process-local random
`request_trace` identifies the original RequestContext across worker/callback
threads. When available, application-generated policy request, stage, preparation,
operation and invocation IDs provide the remaining correlation. An event before
the coordinator exists has `invocation_available=false`; it does not invent a
remote invocation. No receipt IDs, fingerprints, digest values, tool names,
schemas, arguments, prompts, credentials or result bodies are added to these
events. Receipt/digest comparisons are Boolean observations only.

| Subphase | What distinguishes the failure |
| --- | --- |
| policy_preflight | Selection failure, missing/invalid receipt, prepared schema or bounded-description mismatch |
| receipt_lookup | Receipt shape, missing/pending/unavailable cache, refresh/capture/server/connection mismatch, saved configuration, missing exact tool |
| runtime_claim | Failure resolving the baseline, binding mismatch or fresh-generation claim |
| runtime_connect / runtime_initialize | Transport construction/start versus initialization; distinct from digest verification |
| runtime_scan | Request/envelope/definition failure, duplicate/count/size/cursor/page limits, missing tool, digest mismatch, snapshot/publication failure or verification deadline |
| runtime_publish | Invalid complete snapshot, summary mismatch, changed saved configuration/generation or cache memory limit |
| runtime_consume | Spent owner, unavailable verification, wrong transport/identity, expired deadline, stale receipt/digest or invalid classification evidence |
| coordinator_outcome / policy_outcome | Actual status and dispatch certainty, including definitely_not_sent, confirmed_response and uncertain_send |
| guard_settlement | Whether the UI received a settlement and retained cleanup_pending; cleanup_state and cleanup_confirmed are independent of dispatch certainty |
| guard_latch / guard_blocked | New latch versus retained latch; error, cancellation, uncertainty, unconfirmed settlement, worker cleanup or an existing guard |
| ledger_unresolved | Logical ledger submission/retention, separately from the navigator guard and actual tools/call certainty |

Receipt observations include receipt_present, cache_available, cache_state,
generation_match, capture_match, connection_match, server_match and tool_present.
Scan/consume observations add applicable digest, deadline, protocol and transport
comparison Booleans. A rejection identifies the application branch; a nearby
observation is a snapshot, not an assertion that concurrent state cannot change.
Failure categories are not raw exception messages. Nested rejections can occur:
for example receipt_lookup identifies generation mismatch and policy_preflight
reports the enclosing receipt failure. A deadline rejection may precede the
enclosing scan rejection.

`mcp_guard_owner` preserves the first observed navigator latch owner with a
stable process-local guard_trace. Compare its owner request/invocation with the
current blocked request. already_latched=true and result=retained must not be
read as a new operation causing the original latch. If capture was enabled only
after a guard was already latched, owner_known=false; the original owner cannot
be reconstructed. This map is diagnostic-only and never clears execution state.

A stale-receipt failure can now be recognized as cache_state=complete with
generation_match=false and/or capture_match=false, followed by a
receipt_generation rejection. If it occurs before coordinator submission,
policy_outcome reports definitely_not_sent without an invocation ID. A correlated
local-preflight settlement now also confirms cleanup_state=not_started and
cleanup_confirmed=true; guard_settlement then reports cleanup_pending=false
without creating a new latch. A correctly correlated denial can similarly
settle after approval cleanup. Missing cleanup proof or conflicting ownership
still latches conservatively. Existing guards are never blanket-cleared.
Ledger unresolved records can still exist before a network send; their labels
are not proof of uncertain transport execution. See
[certainty-aware settlement](yes-man-mcp-settlement.md).

Enable diagnostics before reproducing to preserve the first latch event. Output
is process-local and records observed branches, not remote business success or
an atomic server revision guarantee. The explicit stderr file may also contain
unrelated application/subprocess messages; the diagnostic helper itself writes
no files. Trace failures are swallowed and do not alter existing execution or
authorization decisions. No tests, checks, syntax validation, launches or
test-file changes were performed for this addition.
