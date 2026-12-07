# Identity Migration Task 3/4 — verified binding and interruption recovery

Update: [Task 4](yes-man-policy-resolution.md) adds read-only verified catalog,
connection, and policy-role resolution. The catalog/resolver gating described
below is the historical Task 3 boundary; Policy execution remains unavailable.
Normal Task 4 lookups do not invoke recovery or modify this binding protocol.

This increment adds an explicit metadata binding protocol between the identity
registry and immutable saved records. It does not enable Policy execution,
connection resolution, the usable policy catalog, UI, or model routing. One
migration task remains: trusted resolver/catalog integration.

## Proof, identities, and interfaces

There are two different IDs: a reservation's `id` (the future external identity
reference) and its target immutable saved-record `record_id` (`_llm_id`). They
must not be interchanged. Binding is one-to-one; duplicate reservation IDs,
record targets, transaction nonces, or overlapping ID namespaces fail validation.
Display names are labels only, never lookup/routing authority.

Historical reservations without `record_id` remain pending and non-resolvable.
An existing name or similar configuration is not evidence of original ownership.
There is no API that adds guessed proof to those old rows. A trusted caller must
explicitly make a new reservation from a current profile snapshot:

```python
source, source_revision = yes_man.profile_snapshot()
registry = yes_man_llm_identity.load()
# The trusted caller confirms this exact saved record, already bearing _llm_id.
registry = yes_man_llm_identity.reserve(
    'Lab', expected_revision=registry['revision'],
    expected_profile_revision=source_revision)
```

With `expected_profile_revision`, `reserve()` checks the exact file snapshot
under the shared profile lock and captures that record's existing immutable ID.
It never assigns a record ID, copies a connection, or guesses an unnamed legacy
connection. Use Task 2's explicit `identify_profile()` first where necessary.
Calling `reserve()` without the source snapshot preserves legacy behavior: it
creates an **unproven** pending row that cannot bind. A new proven reservation may
share an old label with an unproven row, but cannot target an already reserved or
bound record. No old reservation is silently adopted.

`bind(identity_id, *, expected_revision, expected_profile_revision)` requires both
current guarded snapshots and a proven pending row. It resolves the source only
by captured `record_id`, never by the stored label. A rename plus recreation of
the old label still selects the original renamed record. A deleted original
record cannot bind to the replacement, even if its name/endpoint/model are equal.

`verify_binding(identity_id)` validates the current two-sided ID/nonce pair and
returns only `{id, record_id, display_name}`. The display name comes from the
current uniquely identified source record. This is a metadata snapshot, not
credentials, a live configuration snapshot, permission to execute, proof of
connection health, or authority that survives subsequent changes.

The policy-facing `resolve()` remains deliberately unavailable and `available_ids()`
remains `[]`, including for verified bindings, until Task 4. Registry listing is
not a trusted execution catalog. No existing Standard request reads the registry.

## Locks and three writes — not a cross-file transaction

Every operation needing both files locks in one order: **profiles, then registry**.
Registry revisions and source snapshot preconditions are checked under the
corresponding locks. Standard profile edits use the existing profile lock only;
no profile code acquires the registry lock in the reverse order.

Binding performs three individually atomic writes:

1. **Intent:** Write the proven registry row as `preparing` with a fresh random
   transaction `nonce`, retaining its immutable target `record_id`.
2. **Source marker:** Through `yes_man_profile_store.mutate()` (not a second
   profile writer), set the exact record's `_llm_binding` to
   `{identity_id: reservation_id, nonce: transaction_nonce}`. Its existing ID and
   credentials remain unchanged. The profile revision increments in this same
   single-file replacement.
3. **Finalize:** Reacquire both locks and reconcile the current pair. Only an
   exact record-ID/identity-ID/nonce match can change `preparing` to `bound`.

The registry lock for intent is released before the normal source commit; the
profile lock remains held through that commit. All other identity mutations also
take the profile lock first. Between source commit and finalization a legitimate
edit/rename/delete may occur: finalization checks current immutable IDs/markers,
not cached profile contents. Readers can observe intermediate registry states;
those states are not usable bindings. There is no claim that the two files are
atomically committed together.

Ordinary profile edits preserve both `_llm_id` and `_llm_binding` from the current
locked record, ignoring forged input metadata. Rename moves the same marker.
Copies get a new record ID and no binding marker. Deletion retires both the
record ID and its reservation ID in the same source write, using
`_retired_llm_ids` and `_retired_llm_binding_ids`. Allocation checks live and
retired IDs, including after registry loss. Metadata contains IDs/nonces only;
registry serialization never includes endpoints, models, keys, or connections.

## Explicit recovery matrix

`recover()` inspects current state under both locks. It may rewrite **only the
registry**; it never writes/retries source data or executes any operation.

| Registry/source observation | Recovery/result |
| --- | --- |
| Unproven historical pending row | Leave pending; no name lookup or promotion. |
| Proven pending row, same live unmarked record | Remain pending. |
| Preparing row, original live record has no marker | Return to pending and discard nonce. No source write occurred in the observed state; a new explicit bind needs fresh snapshots. |
| Preparing row, exact reciprocal record/identity/nonce marker | Finalize bound. |
| Bound row, exact current reciprocal marker | Remain bound; recovery is idempotent. |
| Original record deleted/missing, or marker conflicts | Mark proven row terminal `unavailable`; never retarget or overwrite a marker. |
| Bound row loses its source marker | Terminal unavailable, not a guessed rollback or automatic rebind. |
| Pending registry rolled back while source marker exists | Unavailable: missing intent nonce cannot be reconstructed from a label or assumed authorization. |
| Corrupt source/registry or duplicate/malformed IDs/markers | Raise sanitized error; do not repair or reset either file. Verification fails. |
| Registry missing | Old reference cannot verify. No registry reconstruction from names/source markers; marked records cannot receive a new reservation implicitly. |

`unavailable` is terminal in this API. Restoring a source marker alone cannot
reactivate it. Orphan/conflicting markers are not cleared automatically; uncertain
bindings remain non-resolvable and require a separately designed repair rather
than guessing continuity. Registry rows retain their immutable identity/target
on invalidation, preventing reuse through supported APIs.

An error after a successful filesystem replacement may mean the metadata commit
completed despite the caller seeing failure. Call explicit recovery/verification
to inspect the current pair; do not automatically retry binding or any model/tool
operation. No retry loop is present.

## Validation and limits of the guarantee

Tests inject interruption before and after reservation creation and each of the
three binding writes: intent, source marker, and final registry state. They
verify pending rollback, exact-pair completion, idempotence, and zero source
writes during recovery. They also cover stale snapshots, historical unproven
reservations, rename/name reuse, ordinary edits, delete/recreate/copy, duplicate
targets/markers, registry loss/corruption, source loss/corruption/conflict,
retired-ID reuse prevention, sanitized I/O failure, and concurrent processes.

These tests simulate process interruption at atomic-replacement boundaries; they
are not live power-cut or hardware-durability tests. The existing `atomic_json()`
does not provide directory/file fsync guarantees. Any observed mismatched or
corrupt pair fails closed. Consistent manual/hardware rollback of all private
metadata, malicious same-user file rewriting, older noncooperating writers, or
irretrievable loss of all retirement history are outside this guarantee; shape
alone is not proof against those events. No source/registry file is signed or
protected from its own privileged owner. Run all writers on the updated code.

No live Debian GUI, LLM request, MCP tool, policy execution, credential copying,
or model routing was performed. Standard continues to use its existing pipeline.
Task 4 must obtain a fresh verified source/configuration snapshot and define
catalog behavior for unavailable references before enabling trusted policy
resolution. It must not use a previously returned metadata result as lasting
execution authority. Stop after this task; Leg 1 is not yet complete.
