# Runtime MCP definition continuity (II-G-FIX-06)

The existing authorization coordinator and authorized dispatcher now accept an
optional application-owned `definition_receipt`. A caller must obtain it from
successful complete-definition discovery, not reconstruct it from a model tool
schema. II-G-FIX-07 enables this option for the explicit sequential Policy path
and retains administrator classifications as operation evidence. Standard and
single-operation callers keep their default path. II-G-FIX-08 adds the narrow
source-eligibility contract in `yes-man-policy-continuation-eligibility.md`.

This is a bounded verification capability on the existing dispatcher, not a
second dispatcher or approval mechanism. Trusted future application callers can
pass `definition_receipt=entry['complete_definition_receipt']` to
`coordinate_tool_invocation()` and request `include_execution_evidence=True`.
That does not bypass any existing mapping, argument, permission, approval,
cancellation, single-use or pre-dispatch guard. Approval-only mode rejects the
option because approval cannot verify runtime execution continuity.

## Verification lifecycle

1. The existing coordinator resolves the canonical identifier through its exact
   saved mapping and obtains/consumes the normal invocation-specific approval.
2. Before reconnecting, the dispatcher atomically claims the complete discovery
   receipt for the exact saved server and original tool name. Current saved
   configuration, connection fingerprint, scan generation and retained digest
   must match. The old receipt is immediately invalidated; concurrent claims
   cannot both consume it. A pending fresh generation replaces it.
3. The dispatcher creates and initializes its normal runtime transport. The
   verifier requires the supported version returned by this initialization.
4. A single bounded tools/list scan runs on that same initialized transport,
   before any tools/call attempt. It completes pagination, retains full fields,
   rejects duplicate identities and recomputes the existing canonical digest.
   The selected exact original tool name and complete definition digest must
   equal the claimed baseline. No fuzzy match or summarized definition is used.
5. Only a matching complete scan can publish a fresh connection-bound receipt.
   Saved server identity/connection and pending generation are checked again.
6. Existing permission/configuration and request-bound dispatch guards still
   run. Immediately before tools/call, the verifier consumes its one-use owner
   and checks transport-object identity, exact server/tool binding, current
   receipt generation, digest and verification deadline again. A refresh,
   reconnect or configuration change in the meantime blocks dispatch.
7. Secret-free definition_verification metadata is retained in the existing
   execution-evidence object before the tools/call attempt. It contains source
   and fresh runtime receipts, server/tool/canonical identifiers, fingerprint,
   digest and negotiated version. Opt-in coordinator outcomes retain this
   evidence even when later cancellation or cleanup fails. It proves only the
   definition observation, never authorization, application success or a send.

A failed claim/scan/consume cannot retry or reopen its owner. It leaves the
matching pending generation unavailable, without deleting a newer independent
refresh. A confirmed tools/call response or uncertain send retains the existing
certainty rules. Failure during metadata verification remains definitely_not_sent
for the **tools/call operation**; it does not claim no metadata RPC was sent.

Closing the runtime releases the verifier's transport reference and permanently
spends its owner. A retained runtime-scan receipt is still only catalog evidence;
any later connection must atomically claim and freshly verify it again. It is
never a reusable permission or a live-connection proof.

## Bounds and unchanged boundaries

- At most one verification scan per owner, ten pages, 256 complete definitions,
  4096-character cursor limit and no repeated cursors.
- Twenty-second monotonic metadata-verification deadline, checked between calls
  and at final consumption; each transport call uses at most its existing
  ten-second timeout, capped to remaining time. Deadline/cancellation does not
  interrupt blocking network I/O or discard evidence from an attempted tool call.
- Existing definition bounds stay 64 KiB per canonical definition, 8192 nodes,
  depth 32, 2 MiB per complete snapshot and 8 MiB retained globally. No raw
  schemas are copied into the small continuity owner or execution metadata.
- Existing transport byte limits, approvals, MCP execution budgets, model
  budgets, selected-policy revisions, single-operation and sequential opt-in
  behavior are unchanged. Metadata scans do not reserve execution capacity or
  authorize continuation. No additional model request is introduced.

## Remaining limitations and integration work

Sequential Policy preparation now opts into this boundary and retains
definition_verification through stage/ledger references. Its request-local
receipt advances to a verified runtime successor; delivered settlements also
synchronize navigator metadata through the strict compare-and-swap described in
`yes-man-mcp-receipt-lifecycle.md`. Single-operation callers do
not opt in. Classification alone is not authority. II-G-FIX-08 uses verified
classification, current definitions and complete protocol/result evidence for
its bounded read-only continuation exception.

The verification establishes equal observed definitions immediately before a
guarded operation; it is not an atomic remote transaction. MCP offers no generic
server-side definition revision lock. A server can change after tools/list, or
lie about its implementation. For stdio, the transport owns the actual child
process; requests already reject closed/restarted processes. For HTTP, the
existing client uses separate POSTs and has no persistent server session/revision
token: “same transport” means the same initialized client object and configured
endpoint, not proof that every POST reached the same backend process. Stronger
remote guarantees would require additional server/session protocol support.

Trusted classification, authorization and business-effect verification remain
independent. No safety is inferred from names, descriptions, annotations, model
output or an unchanged schema. No tests, checks, syntax validation, application
launches or test-file changes were performed in this implementation-only task.
