# Identity Migration Task 4/4 — trusted catalog and policy resolution

The foundation now has read-only verified identity catalog/connection resolution
and role resolution against current saved records. No Policy execution, model
requests, UI, MCP changes, or orchestration are activated. Leg 1 implementation
is ready for independent safety acceptance; do not start the Policy Management
UI leg or claim live Debian validation as part of this increment.

## Secret-free catalog

`yes_man_llm_identity.catalog()` returns:

```python
{
    'revision': {'profiles': profile_snapshot_token, 'registry': registry_revision},
    'connections': [
        {'id': identity_id, 'record_id': immutable_record_id, 'display_name': current_name}
    ]
}
```

Entries are ordered by identity ID and contain only whitelisted metadata. No
URLs, provider models, API keys, nonces, connection dictionaries, or credential
hashes appear. `available_ids()` returns just the current verified IDs.

Only `bound` registry rows with a unique, live, nonretired saved record and an
exact reciprocal identity-ID/record-ID/nonce pair qualify. Name-only historical
reservations, pending/preparing/unavailable rows, orphaned or mismatched markers,
and deleted targets are excluded. Corrupt/ambiguous files or duplicate global
identity metadata fail the entire read instead of being reinterpreted as empty
storage. A valid but unavailable individual binding never selects another model.

Catalog eligibility is verified **identity readiness**, not connectivity, model
health, authentication success, or an execution grant. Catalog projection never
projects credentials. Final connection validation occurs only at the private
resolution boundary, after binding verification.

## Trusted final connection boundary

`yes_man_llm_identity.resolve(identity_id, *, expected_revision=None)` returns:

```python
{
    'id': identity_id,
    'record_id': immutable_record_id,
    'display_name': current_name,
    'connection': validated_connection_settings,
    'revision': protected_snapshot_revision
}
```

**This result contains credentials in `connection`. It is for trusted internal
application code only. Never display, log, serialize it into diagnostics, place
it in a catalog/policy file, or pass it as model conversation content.** The
module itself emits no logs and errors never echo input configuration.

Only after verifying the exact current binding does the private projector access
the selected record's connection fields. It validates through the existing
`yes_man._connection_settings()` client contract and returns only its six known
connection fields. Malformed/missing destination, model, protocol, auth, or TLS
types fail closed; controls and silently trimmed raw values are rejected. There
is no default destination, provider model, credential, or active Standard profile
substitution. The legacy absent `api_protocol` preference alone defaults to
`chat_completions`. Unsupported Ollama/Responses combinations fail rather than
silently changing protocols. No network request or health probe is performed.

Returned dictionaries are independently owned; no caller receives mutable
references into shared source/registry state. Configuration metadata such as IDs,
binding markers, and retirement history is not copied into `connection`.

## Policy roles and saved policies

`scripts/yes_man_llm_policy_resolver.py` separates I/O from the unchanged pure
policy schema:

- `resolve_role(policy, role, *, expected_revision=None)` validates a caller-owned
  policy snapshot against the current verified IDs, uses the existing pure
  `resolve_role()` semantics, then resolves the selected identity under the same
  protected view. Return fields are those above plus `policy_id` and `role`.
- `resolve_saved_role(policy_id, role, *, expected_revision=None,
  expected_policy_revision=None)` reads the existing independent policy store
  while holding the connection/registry/policy locks and returns the same fields
  plus `policy_revision`. It selects by exact policy ID, never display name.

An explicit role assignment wins. Only an omitted role inherits `default_llm`.
An explicit unknown, unavailable, malformed, or revoked reference fails; it never
inherits a different model. Unknown roles fail the pure vocabulary check. All
policy references are validated, including the required default; no fallback to
Standard, the active connection, a similar label, or an implicit legacy policy
exists. Direct policy snapshots do not claim to be the current saved policy;
use `resolve_saved_role()` where current persisted policy state matters.

The policy store's existing all-record referential-integrity validation remains:
an unrelated broken saved policy can block a saved-store read. No invalid policy
is silently pruned, repaired, or substituted. The low-level store still accepts
an explicit trusted identifier catalog from its caller and does not become a
credential resolver. It persists only the unchanged reference-only policy schema.

## Consistency, stale selections, and read-only behavior

Lock order is **profiles → registry → policies** when a saved policy is read;
direct identity/catalog calls need the first two only. Every source/registry
check and selected credential projection occurs before releasing those locks.
Cooperating lifecycle writers wait rather than producing a mixed identity/config
result. Saved policy reads also block cooperating policy writers for their view.
No current writer obtains these locks in reverse order.

Catalog revision tokens let a caller reject a previously displayed choice:

```python
view = yes_man_llm_identity.catalog()
resolved = yes_man_llm_policy_resolver.resolve_saved_role(
    'policy-1', 'reasoning', expected_revision=view['revision'])
# Only trusted internal client-building code may access resolved['connection'].
```

An intervening profile or registry write rejects the old token. Expected saved
policy revision independently rejects an intervening policy write. Tokens accept
the original tuple or its JSON list representation without accepting coerced
Boolean/float counters. Omitting the precondition requests a fresh lookup, not
cached credentials. There are no automatic retries.

Results are point-in-time snapshots, not authority that survives later lifecycle
changes. Future orchestration must resolve/revalidate at its own request boundary.
No storage records, revision counters, or selected profiles are changed during
normal lookup. Existing guard helpers may create/secure private lock files; this
is record-read-only behavior, not a promise of zero filesystem lock activity.

Resolution never calls `recover()`. Preparing rows stay unusable even when their
marker would permit completion. A trusted operator must invoke the documented
[controlled recovery](yes-man-verified-binding.md) explicitly, then obtain a new
catalog snapshot. Uncertain/corrupt/orphaned bindings remain unavailable without
guessing or destructive repair.

## Validation and remaining risks

Tests cover explicit roles and every inherited role, exact credential selection
despite another active Standard profile, name-only/pending/deleted/conflicting
bindings, rename/edit/name reuse, saved policy revisions, corrupt metadata/policy
files, invalid connection data, secret-free catalog/errors, owned results,
read-only bytes, explicit recovery, and interprocess lifecycle mutation during
resolution. Standard/model/MCP regression suites run with mocked external I/O.
No live model, tool, GUI, or deployment validation is claimed.

The existing atomic-file protocol is not hardware rollback protection and lacks
fsync power-loss guarantees. Malicious same-user rewriting, consistent manual
rollback, older noncooperating writers, and loss of retirement history remain
outside its guarantee. Mismatched observed state fails closed; no signature or
name heuristic is invented to reconstruct uncertain history. All application
writers must use the guarded lifecycle. These limitations remain subject to
independent safety acceptance before advancing beyond Leg 1.

No new UI or Policy execution route was implemented. Stop after this task.
