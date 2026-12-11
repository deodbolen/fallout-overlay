# Complete MCP tool definition retention (II-G-FIX-05)

The production discovery worker in `yes_man_mcp_test.py` now retains full decoded
tools/list definitions before constructing its existing summaries. Despite its
filename, this module implements application initialization/discovery; no
automated test files are changed or run.

## Separate representations

The existing `tools` result and model-facing catalog remain unchanged: names,
descriptions limited to 4000 characters, and input schemas. Optional annotations,
full descriptions, output schemas and other extension fields are retained only
in a separate complete-definition snapshot. No raw full definition is added to
model prompts, transcript messages, logs, persisted settings or authorization.

Complete means the entire decoded definition for every tool across all completed
tools/list pages. It does not mean byte-for-byte JSON wire capture. Optional
fields and their absence, arrays, schemas and unknown extension fields remain
intact; nothing is repaired, truncated or silently dropped. The definition digest
reuses `yes_man_mcp_classification.definition_digest`: SHA-256 over finite,
sorted-key, compact ASCII JSON, including every supplied definition field.
Object-key ordering does not change a digest; values and array order do.

The worker passes a bounded complete snapshot to its parent only on successful
pagination. `run_discovery()` removes it from the outward result and publishes
it in the process-local store in `yes_man_mcp_definitions.py`. The outward result
gets `complete_definition_status` (complete/unavailable) and, only on successful
publication, `complete_definition_receipt`. The navigator keeps this receipt
beside the old summaries. Policy/Standard model registries still whitelist their
old fields; they never consume the complete definitions.

## Identity and freshness

A snapshot binds the exact saved server ID to the navigator's existing connection
fingerprint (id, transport, endpoint/credentials or stdio command/arguments/env/
cwd). Only the digest is retained, not connection configuration or credentials.
Each discovery refresh gets a new application-generated refresh ID; each complete
scan also gets a capture ID. A receipt contains these IDs and the fingerprint.
They are references to owned local state, not authorization tokens.

Refresh invalidates the previous server entry before discovery. Starting a new
automatic scan invalidates all previous full snapshots immediately. Manual
refresh invalidates the affected server before launching its worker. Reconnect
through the existing connection-initialization action or actual runtime tool
invocation invalidates that server's full definitions before connecting. This
metadata invalidation does not change approvals, dispatch, budgets or callbacks.
Failed/cancelled scans and failed worker startup cannot retain a usable old
receipt. A late worker can publish only its original pending refresh ID; it
cannot replace a newer refresh or resurrect an invalidated snapshot.

Publication revalidates the saved connection and exact summary/full-definition
correspondence. Consumers obtain full data with:

```python
from yes_man_mcp_definitions import require_definition

# entry comes from the trusted navigator cache, not chat/model output.
record = require_definition(entry['complete_definition_receipt'], exact_tool_name)
full_definition = record['definition']
digest = record['definition_digest']
```

Lookup rejects missing/incomplete entries, changed receipts, unknown exact tool
names and changed/deleted/ambiguous saved server records. It rechecks connection
configuration before and after copying and invalidates a detected changed
connection. Return values are owned copies; model output cannot install a record
or refresh its receipt. The original server/tool mapping remains exact.

The store has one entry per server and exists only in the owning application
process. No raw definitions are written to disk. Disabled tools may still have
definition metadata; that is not eligibility or permission to invoke them.
Every future consumer must independently recheck current permissions.

## Bounds and failure handling

- Existing discovery guards remain: at most 256 tools, 10 pages, 2 MiB of summary
  metadata, 20 seconds plus bounded cleanup; transport size/time guards unchanged.
- Each complete definition uses the existing classification digest bounds:
  64 KiB canonical ASCII JSON, 8192 nodes and depth 32.
- Complete snapshots are at most 2 MiB including the snapshot envelope. The
  in-memory store allows at most 256 servers and 8 MiB of complete snapshots.
- An oversized, malformed, incomplete or unavailable full snapshot is rejected
  as a whole. No partial snapshot can be mistaken for complete. Its full lookup
  fails with a sanitized error. Existing bounded summary discovery can still
  succeed, preserving the working model-facing discovery path.

## Remaining boundaries

Retention itself grants no continuation. II-G-FIX-08 uses verified classifications
and complete definitions as part of its narrow source-eligibility contract; see
`yes-man-policy-continuation-eligibility.md`. No tools, approvals or model requests
are added by retention.

Freshness is local snapshot/refresh evidence, not proof that a remote server
never changed since tools/list. No list-change subscription, persistent runtime
session, remote revision protocol or cross-process reconnect tracking is added.
After a runtime reconnect, full-definition users need a new successful discovery
receipt; old receipt copies cannot resolve. Future classification-to-execution
integration must address same-session definition continuity and revalidation
without weakening the existing authorization or replay guards. This task does
not establish a transaction between saved configuration and remote metadata;
consumers must revalidate at their actual use boundary.

II-G-FIX-06 adds an optional runtime continuity boundary on the existing
coordinator/dispatcher; see `yes-man-mcp-definition-continuity.md`. It atomically
claims the old receipt, scans complete definitions on the initialized runtime
transport and requires exact digest/generation matching before tools/call.
II-G-FIX-07 opts sequential callers into it and retains administrator
classification as evidence; see `yes-man-mcp-live-classification.md`.
II-G-FIX-08 adds the bounded read-only continuation conditions documented above.

No tests, checks, syntax validation, launches, live discovery or test-file
changes were performed. Independent validation remains required.
