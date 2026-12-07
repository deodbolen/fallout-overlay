# Identity migration Task 1/4 — shared profile transactions

[Task 4](yes-man-policy-resolution.md) reuses these locks for trusted read-only
connection snapshots and policy resolution; no writer/request routing is changed.

Update: [Migration Task 2](yes-man-record-identities.md) adds guarded per-record
IDs and retirement metadata to this transaction boundary. Its known `_llm_id`
field is preserved by edits; arbitrary unknown per-record fields still follow
the existing whitelist behavior. Policy binding remains gated for Task 3.

[Task 3](yes-man-verified-binding.md) additionally preserves `_llm_binding` and
retires bound reservation IDs on deletion, using this same transaction helper.
Only verified metadata is available; policy resolver/catalog integration remains
Task 4 work.

This increment addresses the lost-update/profile-resurrection findings from
[the lifecycle audit](yes-man-identity-lifecycle-audit.md). It does **not** bind
identities, activate pending reservations, or enable Policy execution. Leg 1
remains incomplete; three migration increments remain after this task.

## Protected writers and read boundaries

`scripts/yes_man_profile_store.py` provides the single transaction mechanism for
all supported mutations of `yes-man.json`:

| API in `yes_man.py` | Intent and precondition |
| --- | --- |
| `save_profile(name, config, overwrite=False, expected=...)` | Create a new name, checked against the latest collection under lock. Duplicate names reject; optional snapshot check also rejects any intervening write. |
| `save_profile(..., overwrite=True, expected=...)` | Update an existing record only. A trustworthy snapshot token is required; a deleted record cannot become an accidental upsert. |
| `save(config, expected=...)` | Update unnamed/top-level connection settings from a guarded snapshot. Initial creation in an empty store is allowed without an old token. |
| `select_profile(name, expected=...)` | Change only top-level connection fields/active selection in the latest locked document. Cached menus supply their snapshot token. Without a token this is an explicit latest-state command, never an instruction to restore cached record data. |
| `rename_profile(name, new_name, *, expected)` | Library-only guarded rename; moves the existing record and updates active name if necessary. No new UI. |
| `delete_profile(name, *, expected)` | Library-only guarded deletion; removes only the named record and clears its active name if selected. Keeps unnamed/top-level connection settings. No new UI. |

UI Save and Save as still use `save_profile`. Save as creates a distinct named
record and is not a rename. Selection via Settings, the Yes Man menu, or the tool
belt converges on `select_profile`. Programmatic unnamed saves are protected
too. There is no supported profile import/export API. `settings()`, `profiles()`,
`active_profile()`, diagnostics, and the pending identity adapter are readers;
none independently persists a profile snapshot.

Each writer locks `yes-man-profiles.lock` using an exclusive interprocess
`fcntl.flock`, then reads the current document, checks its precondition, applies
only the intended mutation, and atomically replaces that one file. There is no
process-local-only lock and no retry loop. A waiting writer checks its token
**after** acquiring the lock. Independent new-name creates can merge; cached
edits based on one revision have at most one winner, even when they edit different
profiles. The other caller must explicitly reload before saving. There is no
automatic field merge that could conceal a stale edit.

## Snapshot tokens and backward compatibility

`profile_snapshot()` returns `(document, revision)` from one opened-file snapshot.
`profile_editor_state()` returns connection settings, active profile name, and
revision from that same snapshot. Editor fields and their token therefore cannot
come from different reads. The existing profile editor and selection menu carry
their captured token into the corresponding write; stale values stay in the
editor with a clear reload error rather than overwriting newer data.

For programmatic edits:

```python
document, revision = yes_man.profile_snapshot()
edited = dict(document['profiles']['Lab'], model='new-model')
yes_man.save_profile('Lab', edited, overwrite=True, expected=revision)
```

`settings()` and `select_profile()` return `ProfileConfig`, a `dict` subclass
with a nonserialized `revision` attribute. Ordinary dictionary keys, equality,
JSON serialization, and LLM validation stay unchanged. Editing that object (or
its `.copy()`) preserves the revision automatically:

```python
editable = yes_man.settings()
editable['model'] = 'new-model'
yes_man.save(editable)
```

Inputs retain their original token after a successful save. Reload settings or
capture a new snapshot before starting another edit; tokens are not refreshed
silently and failed writes are never retried automatically.

`dict(editable)` intentionally loses that attribute; pass the original token
explicitly if constructing a new plain dictionary. Bare overwrite dictionaries
cannot prove which old state was edited and now fail closed with **LLM profiles
changed; reload before saving.** Existing method names/positional arguments and
successful create/select behavior remain supported. The old `overwrite=True`
upsert of a missing name is deliberately rejected; use explicit create instead.

The token combines a monotonically incremented `_profile_revision` counter and
the opened file's metadata. Legacy files without the counter use zero. Reads
never migrate or rewrite them. On an explicit successful mutation, the optional
counter is committed in the **same** atomic `yes-man.json` replacement as the
profile change. No separate revision file or cross-file transaction is claimed.
It detects intervening cooperating writes even if connection values change back.
This write token is not an LLM identity, contains no credential content/hash,
and must not be used as a model reference.

Connection/profile fields, keys, secrets, unrelated metadata, and other profiles
are preserved according to the existing writer semantics. The revision is the
only new top-level metadata. Lock and committed configuration use `0600`, with
new directories `0700`; writes reuse `ssh_manager.atomic_json()`. Replacement
failure leaves the prior JSON/counter intact and removes the temporary file.
Existing fsync/power-loss limitations remain. Legacy symlink reads continue to
work; an explicit atomic save replaces the configured pathname rather than
modifying its former target, matching the previous atomic writer's behavior.

## Remaining boundaries and validation

All current in-repository profile writer APIs use the shared transaction. Raw
filesystem editing, manual import/restore, direct use of generic `atomic_json`,
and older application builds that ignore the lock are **not coordinated**.
Snapshot metadata can detect already-observed external replacement, but this is
not protection against a noncooperating writer changing the file during a locked
transaction. All application writer processes must run the updated code before
relying on this synchronization. No claim of arbitrary filesystem-writer safety
or adversarial tamper resistance is made.

Identity record markers, retained IDs, tombstones, and verified source/registry
reconciliation remain separate work. The current profile-edit whitelist still
removes unrecognized per-record metadata; the audit test records that remaining
blocker. Pending reservations remain unusable, the policy identity catalog stays
empty, and no mode routing, reply orchestration, MCP authorization, or cancellation
code was modified by this increment.

Tests cover stale same/distinct-profile edits, interprocess creates and edits,
lock waiting/precondition order, stale rename/delete/selection, deletion followed
by same-name recreation, selection preserving unrelated edits, UI stale saves,
legacy format and unnamed settings, optional counter behavior, permission bits,
and atomic failure. Historical lost-update audit tests now assert rejection and
no resurrection. Model/MCP regressions use mocked transports; no live Debian GUI,
LLM, modifying tool, or deployment validation is claimed.

Next: Identity Migration Task 2/4 — immutable saved-record identity and explicit
lifecycle semantics. Stop here; do not activate reservations or advance to UI.
