# Leg 1 Task 4 — lifecycle audit and architectural stop

Current status: the four scoped migration increments are implemented through
[trusted read-only resolution](yes-man-policy-resolution.md). This historical
audit remains the baseline finding, not a claim that its old writer race still
exists. Leg 1 is ready for independent safety acceptance; Policy execution is
still unavailable and no Policy Management UI has been implemented.

Update: [Identity Migration Task 1](yes-man-profile-transactions.md) now coordinates
the profile writers and closes the cooperating-writer lost-update/resurrection
window described below. The corresponding audit tests assert the new guards.
The writer inventory and reproductions below describe the historical audited
baseline. Identity lifecycle/binding and cross-file recovery remain blocked;
Leg 1 is still not complete.

[Migration Task 2](yes-man-record-identities.md) now preserves recognized record
IDs through edit/rename/selection and retires them on deletion. Historical pending
reservations still cannot prove their original record; verified registry binding
and interrupted-write recovery remain Task 3 work.

[Task 3](yes-man-verified-binding.md) now provides guarded proof capture, binding,
and fail-closed explicit recovery. The historical findings below remain relevant
to unproven old reservations and uncoordinated writers. Policy resolver/catalog
activation is still deferred to Task 4; Leg 1 is not complete.

**Status: blocked; Leg 1 is not complete.** No production identity resolution
was enabled. The safe improvement in this increment is executable audit/guard
coverage and a staged migration plan, with no application behavior changes.
Policy Mode remains unavailable, pending identities remain non-resolvable, and
the usable identity catalog remains empty.

## Complete in-repository writer inventory

The audit searched repository-wide for `yes-man.json`, `_profile_document`,
profile APIs, direct assignments, and persistence calls. Scope includes the
navigator, embedded host, diagnostics, installer/update/restore scripts, and
programmatic entry points, not just GUI menus.

| Lifecycle path | Actual implementation and persistence | Coverage / problem |
| --- | --- | --- |
| Create saved profile | `yes_man.save_profile(..., overwrite=False)` in `scripts/yes_man.py` | Reads the whole document, adds a name-keyed record, replaces the file. No shared profile lock/revision. |
| Edit/overwrite saved profile | `save_profile(..., overwrite=True)` | Replaces the record with `_connection_settings()`'s six whitelisted fields. No distinction between editing the same connection and replacing it with another. |
| UI Save | `yes_man_ui.configure()` → `save_profile()` | Captures mutable connection settings at editor entry; no expected profile/document revision is supplied at save. |
| Duplicate / Save as | `configure()` → `save_profile(new_name, config)` | New name-keyed record; no immutable source identity is copied/tracked. Save as does not rename/delete the source. |
| Unnamed/legacy connection save | Programmatic `yes_man.save(config)` | Rewrites top-level connection fields and possibly clears `active_profile`; also rewrites the surrounding document. Must not be omitted just because the current UI uses `save_profile()`. |
| Selection | `yes_man.select_profile(name)` | Rewrites top-level settings/active name from a whole-document snapshot. A stale selection can overwrite unrelated edits or resurrect removed records. |
| Selection callers | `yes_man_ui.select_profile()`, `configure()`, `run()`, plus `browser.Navigator.application_actions()` and Settings navigation | Ultimately use the same selection writer. No separate binding-aware transaction exists. |
| Rename | No supported rename API/action found | Save as is not rename. Direct/manual document edits can move a record to a new key; there is no tracked identity operation. |
| Delete | No supported profile deletion API/action found | Manual/direct edits or external configuration replacement can remove/recreate the name. No retired-ID tombstone exists. |
| Import/export | No LLM-profile import/export API found | Copying/restoring `yes-man.json` manually is an external writer. Its historical record ownership cannot be inferred from contents. |
| Direct/programmatic callers | All three public writers above can be called without the UI | UI-only locking cannot establish lifecycle coverage. |

`yes_man.settings()`, `profiles()`, `active_profile()`, and the tool-format
diagnostic are readers. `yes_man_tool_settings.settings()` reads the legacy file
only as a compatibility fallback; its writer uses `yes-man-tools.json`.
`yes_man_llm_identity.reserve()` reads the selected profile but writes only its
separate registry. Policy and execution-mode stores also use separate files.
No additional in-repository writer of `yes-man.json` was found. Installer,
updater, and restore entry points do not implement profile import/restore.

External editors and older application versions remain noncooperating writers;
future binding must reject missing/ambiguous markers or inconsistent transaction
state rather than infer continuity by name, model, endpoint, credentials, or hash.

## Demonstrated blockers

`scripts/test_yes_man_identity_lifecycle_audit.py` uses deterministic interleaving
at the existing `atomic_json()` boundary to establish the following:

1. `save_profile()`, `save()`, and `select_profile()` each read an old snapshot.
   An intervening `save_profile()` successfully changes another profile; the
   outer stale write then restores its previous value. Atomic replacement
   prevents partial JSON, not this lost update.
2. A selection snapshot can contain a profile that is deleted before replacement.
   The selection's stale whole-document write restores the deleted record.
3. An experimental opaque marker inserted into a profile record is discarded by
   the current `save_profile()` whitelist on its next edit. Adding a marker only
   in the identity adapter would therefore not establish lifecycle preservation.
4. Pending registry records contain only ID, descriptive label, and pending state.
   They do not contain an immutable original-record marker or source revision.
   Once the record has changed, there is no trustworthy evidence that the current
   same-name record is the one originally selected. This evidence cannot be
   reconstructed from an endpoint, model, key, hash, or list position.

Thus enabling a name-based resolver, or adding tags without coordinating all
writers, would violate the requested acceptance conditions. The required work
includes a shared profile transaction boundary, explicit lifecycle semantics,
and verified cross-file recovery. This is a broader migration than one isolated
identity-adapter change, so the architectural stop condition applies.

Existing pending reservations must **not** be automatically promoted, even if
the original label still exists. If original ownership cannot be proven, keep
the old reservation unavailable and require a new explicitly selected binding
under the completed transaction protocol. A newly confirmed current connection
must not silently acquire a historical reservation's ID.

## Partial writes and current fail-closed boundary

The source configuration and identity registry are different files.
`atomic_json()` guarantees replacement of one file only. Two successful calls
are **not** a transaction, and this increment makes no such claim.

Fault tests cover a committed pending registry followed by failed profile write,
and committed profile edit followed by failed registry write. They also cover a
missing/corrupt registry and a forged half-promoted `bound` state. All remain
unavailable because production resolution is still gated. These tests do not
prove an active-binding crash recovery algorithm; none exists yet.

The new coverage also checks actual UI Save, programmatic unnamed save, select,
copy, rename/delete/recreate via direct document edits, and no identity promotion
from any of them. Existing tests cover revision conflicts, concurrent registry
writers, duplicate IDs/labels, policy-catalog rejection, permission bits, secret
exclusion, and Standard configuration preservation.

## Proposed smaller atomic tasks before UI work

1. **Coordinate the profile document.** Introduce one shared read/modify/write
   transaction for all three profile writers, with a private lock and revision
   guard. Carry editor snapshots into saves and preserve legacy API behavior
   explicitly. Validate that creates merge, stale edits reject, selection cannot
   resurrect deletions, and credentials/active selection remain correct.
2. **Define and preserve record identity.** Add an explicit, versioned immutable
   marker and lifecycle APIs for edit, rename, delete, copy, and replacement.
   Distinguish edit from replacement intentionally; do not guess from changed
   connection contents or the existing overwrite flag. Define unnamed legacy
   handling and retired-ID semantics. Test marker preservation on edit/rename,
   new IDs on copy/recreation, ambiguity rejection, and unchanged Standard use.
3. **Implement binding with interruption recovery.** Choose an authoritative
   identity source and a verified cross-file commit/reconciliation protocol.
   Make source/registry disagreement unavailable until reconciled using immutable
   markers and transaction identities, never labels. Do not reactivate unproven
   old pending reservations. Inject failure/interruption before and after every
   durable step; each state must resolve only the intended marked record or fail
   closed, with no duplicated credentials or retired-ID reuse.
4. **Expose the verified resolver/catalog.** Include only uniquely bound,
   consistent, live identities; connect policy reference validation to that
   catalog without changing Standard dispatch or enabling Policy execution.
   Test rename/edit continuity, deletion/replacement invalidation, missing and
   corrupt stores, stale writers, policy assignments, and full Standard
   regressions. Only after independent safety acceptance plan policy management
   UI; do not advance to it merely because an ID has the correct shape.

These are proposed increments, not work performed here. No model requests, live
MCP tools, GUI execution, migration, or production bindings were exercised. Real
Debian validation and fault-injection coverage of the eventual transaction
protocol remain required.

**Do not close Leg 1.** Pending reservations stay pending. Stop after this audit
and safe test improvement; split remaining lifecycle integration before advancing.
