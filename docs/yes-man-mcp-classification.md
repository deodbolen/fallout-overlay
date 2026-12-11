# Administrator-owned MCP operation classification

`scripts/yes_man_mcp_classification.py` provides an isolated configuration
capability. Complete-definition discovery reuses its pure digest helper only;
II-G-FIX-07 reads classification storage at verified sequential runtime boundaries
as evidence. Labels never authorize dispatch. II-G-FIX-08 requires verified labels
as one of the conditions for dependent continuation; see
`yes-man-policy-continuation-eligibility.md`. See
`yes-man-mcp-live-classification.md` for administrator commands and live binding.

## Configuration

The store is `$XDG_CONFIG_HOME/fallout-ui/yes-man-mcp-classifications.json`, or
`~/.config/fallout-ui/yes-man-mcp-classifications.json` without XDG_CONFIG_HOME.
It is separate from MCP permissions, connections, policies and credentials.
No active configuration file is created by this implementation.

The version-1 document has `schema_version`, monotonically incremented `revision`
and a `classifications` array. Each record contains only:

| Field | Meaning |
| --- | --- |
| server_id | Exact immutable saved MCP server identifier, not display name |
| tool_name | Exact original MCP tool name, scoped to that server |
| server_binding | SHA-256 connection fingerprint; no connection fields copied |
| definition_digest | SHA-256 of the complete canonical JSON tool definition |
| classification | Explicit `read_only`, `modifying` or `unknown` |

No record means unknown. A changed connection fingerprint or definition digest
also resolves to unknown with `server_changed` or `definition_changed`. Neither
lookup nor discovery updates the stored digest. Reassignment requires another
explicit administrator decision. Explicit unknown can revoke a prior label.

Use the library only from trusted local administrator management code:

```python
from yes_man_mcp_classification import load, set_classification, resolve_classification

document = load()
# server_snapshot: the exact current validated saved server record.
# tool_snapshot: its complete, current decoded tools/list definition.
# These objects must come from trusted application discovery/configuration,
# never a model, arbitrary chat data, or a name-based guessed association.
document = set_classification(server_snapshot, tool_snapshot, "read_only",
                              expected_revision=document["revision"])
decision = resolve_classification(document, server_snapshot, tool_snapshot)
```

Choose the label explicitly after administrative review of actual behavior.
The code does not interpret a name, description, schema or annotation as a label.
Descriptions and annotations are included in the digest only to detect changes.
All supplied definition fields participate, including optional/unknown fields;
object key ordering does not matter, while values, types and array ordering do.
Omitted and empty optional fields remain distinct. SHA-256 uses sorted-key,
ASCII, finite JSON with compact separators. No tool definition or schema is
persisted in the classification file.

The extra server fingerprint hashes normalized `id`, `transport`, `url`,
`bearer_token`, `command`, `args`, `env` and `cwd` fields when present, using
the same canonical encoding. Only the digest is stored. Repointing a saved
server ID or rotating its credentials therefore also makes its label unavailable.
Display-label edits and approval edits do not relabel an operation. Deleted or
disabled servers/tools still cannot execute through existing permission checks;
this library does not enable them or confer any execution authority.

## Storage and trust boundaries

Writes use the repository's atomic_json convention, owner-only permissions and
a dedicated interprocess flock spanning read/modify/write. Every mutation
requires the expected store revision; stale edits reject without retry. Missing
storage returns an empty revision-zero document without writing. Corrupt files,
duplicate identities/JSON keys, unsupported versions, invalid labels, symlinks,
non-regular files or files not owner-only/current-user-owned reject with a
sanitized error. They are not silently reset or interpreted as read_only.

“Administrator-controlled” uses the existing trusted local configuration-owner
boundary. No new OS administrator account, remote administration endpoint,
model-accessible tool, approval system or UI is introduced. Processes that can
write this user's configuration are trusted; this does not protect against a
compromised same-user process. Keep the parent configuration directory trusted.
Use set_classification for coordinated edits rather than unguarded file writes.

Read-only means an administrator's assertion that the operation does not mutate
external state. Modifying means it may do so. Unknown means no usable assertion.
None of these labels prove business success, authorize invocation, satisfy an
approval, validate arguments or dependencies, reserve budgets, or release an
unresolved operation. There is no automatic inference from tool names, model
output or server annotations. No continuation gate reads this store yet.

## Bounds and remaining integration requirements

- 512 records; 256-KiB persisted file; exact identity strings at most 256
  characters; one record per server/tool pair.
- Definition digest input at most 64 KiB of canonical ASCII JSON, at most 8192
  JSON nodes and depth 32. Malformed/nonfinite inputs reject, never truncate.
- Local snapshots are returned as owned copies. Lookup is pure; it requires a
  trusted current server/definition snapshot supplied by its caller. It does not
  perform discovery, connect to servers or transactionally observe MCP config.
- Model-facing discovery caching trims descriptions to 4000 characters and drops
  arbitrary fields/annotations. Do not use those summaries as complete evidence.
  II-G-FIX-05 retains a separate full-definition snapshot; use
  `require_definition(receipt, tool_name)` from `yes_man_mcp_definitions` to obtain
  a current owned definition and matching digest. Reading classifications or
  using their labels alone as continuation authority remains prohibited.
- Matching is snapshot-based. Unobserved historical changes cannot be detected;
  an exact previously reviewed definition/connection can match again. Historical
  revocation requires explicit unknown reassignment or a future lifecycle token.
- Future continuation integration must revalidate this binding against the
  actual selected definition and request snapshot, preserve all independent
  permissions/approvals and provenance checks, and define how protocol status
  differs from domain success. No such integration is enabled here.

No tests, checks, syntax validation, application launches or test-file changes
were performed for this implementation-only increment.
