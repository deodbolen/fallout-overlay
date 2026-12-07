# LLM Policy foundation — Leg 1, Task 1/4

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
- This task does not persist policies, choose an active policy, resolve secrets,
  route roles, or implement the FortiDLP Workflow Benchmark. Policy execution
  stays unavailable; the benchmark is a future regression reference only.

Tests use in-memory policies and catalogs. No live models, GUI, filesystem
persistence, or MCP operations are exercised by the new module tests.

Next: Leg 1 Task 2/4 — isolated policy persistence and referential integrity.
Three tasks remain after this increment; do not begin them automatically.
