# LLM Policy foundation — Leg 1, Task 2/4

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

Next: Leg 1 Task 3/4 — policy management and selection, subject to the identity
dependency above. Two tasks remain; no UI or model routing is implemented here.
