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
