# LLM Policy foundation — Leg 1, Task 3/4

Current status: [Identity Migration Task 4](yes-man-policy-resolution.md) now
provides a verified catalog and read-only policy-role/connection resolver. The
historical blocked states below document earlier increments. Leg 1 foundation
implementation is ready for independent safety acceptance, not Policy execution.

Task 4 audit outcome: **blocked; Leg 1 is not complete**. Production identity
resolution remains disabled. See [the lifecycle audit](yes-man-identity-lifecycle-audit.md)
for the complete writer inventory, reproduced stale-write failures, cross-file
transaction gap, and proposed smaller atomic migration tasks.

[Identity Migration Task 1](yes-man-profile-transactions.md) subsequently added
shared profile transactions and stale-edit guards. Pending identity activation
and verified binding remain deferred; this does not complete Leg 1.

[Identity Migration Task 2](yes-man-record-identities.md) adds immutable saved-record
IDs and retirement history. These are not yet usable catalog bindings; Policy
execution and historical pending reservations remain unavailable until verified
binding and recovery are implemented in Task 3.

[Identity Migration Task 3](yes-man-verified-binding.md) implements verified
metadata binding/recovery while leaving policy connection resolution and the
usable catalog gated for Task 4. Historical name-only reservations remain pending.

`scripts/yes_man_llm_policy.py` is a pure reference-only schema. It is not loaded
by the application. Standard execution, profile selection, MCP authorization,
cancellation, and the unavailable Policy execution route remain unchanged.

```json
{
  "schema_version": 1,
  "id": "personal-policy",
  "name": "Personal policy",
  "default_llm": "Qwen",
  "roles": {
    "reasoning": "Sol",
    "personality": "Qwen"
  }
}
```

The required fields are `schema_version`, `id`, `name`, and `default_llm`.
`roles` is optional and normalizes to `{}`. Unknown fields are rejected, including
connection settings. Version must be the integer `1`, not a Boolean or string.
IDs are case-sensitive ASCII letters/digits followed by letters/digits, `_`, or
`-`, up to 64 characters; they must stay stable independently of display names.
Names contain 1–128 printable characters with no leading/trailing whitespace.

References are exact case-sensitive saved configuration identifiers, currently
profile names of 1–64 printable characters with no surrounding whitespace. They
are not provider model IDs. The caller supplies identifiers only, never profile
objects or credentials. Every explicit reference, including the required default,
must be present in that supplied collection. Missing references fail instead of
selecting another configuration. Errors never echo submitted values.

Public interfaces:

- `validate_policy(policy, llm_ids)` returns a new normalized dictionary.
- `validate_policies(policies, llm_ids)` validates a list, rejects duplicate policy
  IDs, and preserves list order. Duplicate human-readable names are allowed.
- `resolve_role(policy, role)` returns its explicit reference or `default_llm`.
  It revalidates structure. It cannot check current catalog existence without a
  supplied catalog: callers must validate with current identifiers first. It
  never substitutes a default for a malformed or unknown explicit reference.
- `implicit_policy(llm_id, llm_ids)` returns an ephemeral `legacy-single-model`
  policy with that exact default and no role overrides. It performs the same
  referential validation; it does not read or migrate legacy configurations.

`llm_ids` accepts a list, tuple, set, or frozenset of unique identifiers. A mapping
of profiles is deliberately rejected; its caller must extract identifiers first.
All operations return owned dictionaries and never modify their inputs.

The initial explicit vocabulary is `reasoning`, `personality`, `tool_discovery`,
and `tool_execution`. The default is not duplicated as a `default` role. Future
summarization, memory extraction, vision, or code-generation roles require an
explicit supported-vocabulary/schema change and tests. Arbitrary extension names
are rejected now. Role assignment itself does not enable any feature, discover
tools, authorize execution, or bypass the centralized permission coordinator.

Architectural issues for later tasks:

- Existing profiles use their editable names as identities, without separate
  immutable IDs. Policy persistence must address rename/deletion integrity and
  revalidate references before use. Do not infer identity from endpoint/model.
- A legacy active connection need not have a saved named profile. A future
  trusted adapter must explicitly identify it if compatibility requires it;
  this pure helper cannot create a profile or guess an identifier. Its synthetic
  policy ID is for an ephemeral view and must not be silently merged into stored
  user policies (duplicate IDs are rejected normally).
- The pure Task 1 module does not persist policies, choose an active policy, resolve secrets,
  route roles, or implement the FortiDLP Workflow Benchmark. Policy execution
  stays unavailable; the benchmark is a future regression reference only.

Pure schema tests use in-memory policies and catalogs. No live models, GUI,
filesystem persistence, or MCP operations are exercised by those tests.

## Isolated persistence library (Task 2)

`scripts/yes_man_llm_policy_store.py` provides library operations only. No live
application module imports it. It stores `yes-man-llm-policies.json` under the
existing `ssh_manager.config_dir()`, separately from Standard profiles, execution
mode selection, MCP settings, personality, and history. It never reads those
other files, selects a connection, activates Policy, or migrates any profile.

The storage envelope is:

```json
{
  "schema_version": 1,
  "revision": 0,
  "policies": []
}
```

Policies retain Task 1's schema. For persistence their LLM references must be
opaque stable identifiers of the form `llm_` followed by 32 lowercase hexadecimal
characters, supplied through a trusted catalog. Names such as `Qwen` in the
earlier pure example are not accepted as permanent stored bindings. The store
does not generate IDs or automatically associate any IDs with current profiles.

Interfaces (each requires the current stable-ID catalog as `llm_ids`):

- `load(llm_ids)` returns the complete envelope, sorted by exact policy ID.
  Missing storage returns revision zero and an empty list without creating any
  files/directories. Invalid/unreadable storage or unavailable references fail
  with a sanitized error; there is no reset or fallback.
- `save(policy, llm_ids)` creates one new validated policy, rejects duplicate IDs,
  increments the store revision, and returns the committed envelope. Concurrent
  creates merge under the exclusive lock instead of overwriting each other.
- `update(policy_id, policy, llm_ids, *, expected_revision)` replaces the existing
  exact ID only. The mandatory revision must equal the current store revision;
  any intervening write rejects the edit without retrying, even if values have
  changed back. A successful update increments revision and returns the envelope.
  Revisions apply to the whole store, so an unrelated policy edit also requires
  reloading before saving a previously opened edit.

Every read/create/update reuses the pure policy validators and verifies all
references against the supplied identifier snapshot. Unknown or missing IDs are
never rebound to another identifier/default. Normalized output dictionaries are
independent of caller input. Duplicate JSON keys, non-finite values, unsupported
envelopes, symlinks, nonregular files, and files over 1 MiB are rejected. Writes
are also size-checked before replacement. Errors do not echo configuration data.

An advisory exclusive `flock` on `yes-man-llm-policies.lock` covers each complete
read/validate/modify/write transaction. Lock and destination use owner-only
`0600`; a newly created directory uses `0700`. The existing `atomic_json()` writes
a private same-directory temporary file and atomically replaces the destination.
Readers see a complete old or new document. Tests inject replacement failure and
confirm the old bytes/revision survive and temporary files are removed. Existing
atomic-write conventions do not promise fsync/power-loss durability. Locks and
revision checks coordinate cooperating writers; they do not protect against
manual file replacement/deletion or arbitrary noncooperating writers.

### Stable identity dependency deliberately deferred

The current profile lifecycle (`save_profile`, `save`, `select_profile`) has no
immutable connection ID or identity history. A name can be reused or overwritten.
A separate sidecar keyed by that name cannot distinguish an unchanged connection
from a deleted/replaced one with the same name. Generating IDs from names, model
strings, URLs, or credentials would not solve this safely.

Therefore **current named and unnamed Standard connections are not automatically
eligible for policy persistence**. This increment implements only the separable
store. The `llm_ids` catalog is an explicit trusted-library boundary, not proof
that a production catalog provider already exists. Its future provider must own
stable IDs, never silently recycle them, validate that they still identify the
intended connection, and coordinate catalog/policy changes. Merely passing a
well-formed invented ID is not an approved connection-binding procedure.

A later explicit profile-lifecycle migration/adapter is required before a policy
UI can bind real connections. Preserve IDs across display-only renames; retire
IDs on deletion and assign a new identity on replacement. Policies referencing
retired/missing IDs must become unavailable, never silently select a new profile
with the same display name. This module does not perform that migration.

Unnamed legacy connections remain unchanged in Standard. Task 1's pure
`implicit_policy()` is still an ephemeral caller-supplied view, not a permanent
binding. The store rejects name/empty references and does not assign a global
`legacy` connection ID that could later identify different credentials.

If an already-stored reference is unavailable, reads and writes fail closed and
leave the file untouched. There is deliberately no automatic repair/rebinding
API: safely repairing such configurations is part of the future identity and
referential-integrity migration. Catalog freshness is the caller's responsibility;
this library neither locks nor reads the existing name-based connection file.

Tests use explicit fixture catalogs (not live connection registrations) and
temporary directories. They cover create/update, duplicates, stale revisions,
deterministic listing, missing/replaced IDs and rejected legacy names, corrupt
storage, atomic failure, private permissions, threaded/process concurrency,
sanitized errors, and byte-for-byte preservation of Standard/MCP settings.

## Identity reservations and lifecycle gate (Task 3)

`scripts/yes_man_llm_identity.py` implements **only the independently safe
reservation prerequisite**. It is not imported by the running application.
Production connection binding and referential integrity remain blocked. An ID
reservation is not proof of ownership of a connection, nor a usable policy
reference. No existing profile-editing operation was changed.

Lifecycle inspection:

| Existing operation | Identity/lifecycle concern |
| --- | --- |
| `yes_man.save_profile(name, config, overwrite=...)` | Replaces the complete profile record with connection fields; same-name overwrite has no immutable marker/history. |
| `yes_man.save(config)` | Reads and rewrites the whole document; updates the unnamed/top-level connection and active-profile selection. |
| `yes_man.select_profile(name)` | Reads and rewrites the whole document to update active selection; credentials/profile records remain in that document. |
| `yes_man_ui.configure()` Save / Save as | Uses `save_profile`; Save as is a new name, not a tracked rename of the original identity. |
| Rename/delete/recreate via file editing or future APIs | No shared identity transaction, tombstone, or immutable original-record marker exists. |

Those writers currently use atomic replacement without a common profile lock or
stale-edit guard. An independent registry lock cannot prevent a concurrent
Standard writer from replacing/recreating the original profile. Tagging a record
without integrating all writers could lose a credential update or restore stale
data. A profile-name sidecar cannot distinguish replacement from continuity.
Neither copying secrets nor hashing connection configurations is acceptable.

The safe prerequisite stores only:

```json
{
  "schema_version": 1,
  "revision": 1,
  "identities": [
    {"id": "llm_0123456789abcdef0123456789abcdef", "display_name": "Qwen", "state": "pending"}
  ]
}
```

The example ID is illustrative. Real reservations use `uuid.uuid4().hex` with
the `llm_` prefix. IDs are never derived from a label, URL, model, key, or hash.
`display_name` is descriptive metadata, separate from immutable ID, and **must
never be used as a lookup key for connection resolution**. No API here changes
an identity or renames a connection. Metadata editing can be added later without
changing the opaque ID; it cannot establish a binding either.

Public interfaces:

- `load()` returns an independently owned, ID-sorted registry; missing storage
  returns `{schema_version: 1, revision: 0, identities: []}` without creating it.
- `reserve(profile_name, *, expected_revision)` requires an explicit, exact saved
  profile name. It checks the current `yes-man.json` snapshot for that dictionary
  entry and records a pending reservation only. It never selects an active
  profile, guesses an unnamed connection, modifies Standard configuration, or
  returns connection data. Missing/ambiguous JSON and duplicate profile keys are
  rejected. The snapshot is not a binding transaction with Standard writers.
- `resolve(identity_id)` **always fails closed**, including for an unchanged
  original profile. Pending IDs cannot return either the original connection or
  any replacement; name/model/endpoint similarity is never considered.
- `available_ids()` validates the registry, then returns `[]`. This is the only
  usable-catalog boundary provided here. Pending IDs from `load()` must not be
  passed to policy storage as if they were active bindings. Policies presented
  with this empty catalog fail reference validation rather than silently rebind.

Registry storage uses `yes-man-llm-identities.json` and a separate
`yes-man-llm-identities.lock` under `config_dir()`. Writes reuse `atomic_json`,
owner-only `0600`, exclusive `flock`, and a mandatory store-revision comparison.
Concurrent requests based on the same revision cannot both commit; the rejected
caller must reload explicitly. Duplicate reservation labels/IDs reject without
overwrite or retry. A retired/recreated label cannot silently reuse an old ID.
Only `pending` is accepted: a forged `active` state is invalid, not executable.
Strict duplicate-key parsing, regular-file checks, symlink rejection, a 1 MiB
read/write bound, and sanitized errors preserve the existing fail-closed style.

Lifecycle blockers for Task 4:

1. Coordinate **all** profile writers with locking and stale-edit protection
   before writing any immutable identity marker into a saved connection record.
2. Define tracked rename/delete/overwrite semantics and non-reusable tombstones.
   Preserve identity only for a deliberate continuity operation; never infer it
   from display name or connection contents.
3. Reconfirm the operator's intended connection before associating a pending
   reservation with a marked record. An old label is not historical proof of
   identity. Do not automatically promote pending records based on name existence.
4. Only after those paths are covered may a resolver return a uniquely marked
   original record and a usable catalog expose its ID. Unnamed connections need
   explicit handling; none are guessed here.

Tests cover explicit random reservation creation, duplicate labels/IDs, identical
endpoints, missing/renamed/deleted/recreated/overwritten profiles, a profile edit
racing reservation persistence, stale revisions, separate-process writers,
corruption/forged active records, atomic failure, private permissions, no secret
duplication, policy-catalog exclusion, and exact Standard-file preservation.
These are pending-boundary tests, **not successful connection-resolution tests**.
Production-ready referential integrity is not claimed.

Next: Leg 1 Task 4/4 — remaining identity lifecycle integration and safe policy
management, scoped to these blockers. One task remains. No new UI, model routing,
MCP behavior, cancellation behavior, or Policy execution was introduced here.
