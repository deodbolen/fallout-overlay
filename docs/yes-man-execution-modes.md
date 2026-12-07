# Yes Man execution-mode safety contract

Status: **Leg 0, Task 4/4 — immutable request binding and explicit routing.**
Policy Mode remains deliberately unavailable. Its separate entry point fails
without invoking Standard. No Policy orchestrator, skills integration, or
cross-mode fallback is introduced. Existing Yes Man execution remains the
Standard path. Leg 0 awaits independent validation before acceptance.

## Pure configuration model

`scripts/yes_man_execution_mode.py` defines exactly two values: `standard` and
`policy`. `DEFAULT_MODE` is `standard`.

The proposed isolated document contains only:

```json
{"execution_mode": "standard"}
```

- `validate_mode(value)` returns an exact supported string. Case variants,
  whitespace, empty strings, booleans, nulls, numbers, collections, and unknown
  values raise `ValueError`. Errors never echo configuration or credentials.
- `resolve_mode(configuration)` reads only `execution_mode` from a dictionary.
  A missing field resolves to `standard`, including legacy dictionaries that
  contain unrelated LLM settings. An explicit invalid value always raises;
  failure must never be converted into a default. Non-object documents also fail.
- `validate_config(document)` returns a newly owned mode-only dictionary. It
  rejects unknown fields, keeping future persistence separate from LLM profiles,
  API credentials, tool permissions, and skills. An empty document normalizes to
  the Standard default. No mutable configuration object is shared by helpers.

These functions do no I/O, execute no tools, and import no UI, network, model,
skills, or MCP implementation. Recognizing `policy` is schema validation, not
authorization to run it. The isolated persistence library and preference UI
reuse these helpers; the Standard runner itself does not interpret mode settings.

## Mandatory invariants for future integration

1. **Preserve Standard.** Standard must invoke the existing working Yes Man
   path. Policy must be a distinct, explicit orchestration entry point. Do not
   silently substitute new policy logic into Standard or pass an ignored mode
   field to `yes_man.reply()` and claim Policy is active.
2. **No implicit mode switching.** Only an explicit trusted application/user
   selection may choose a mode. Model names, API protocols, tool results, skill
   contents, model arguments, discovery failures, or exceptions cannot choose it.
   A missing setting means Standard; an invalid explicit setting blocks startup
   of that request. A valid but unimplemented Policy selection must be refused.
3. **No automatic cross-mode fallback or replay.** A timeout, refusal, unavailable
   tool, approval denial, malformed response, or failure in one mode must never
   initiate, resume, retry, or replay work in the other. Preserve uncertain-outcome
   warnings. Do not replay a batch because some earlier invocations completed.
4. **Request-local binding.** Resolve and validate once at submission and bind
   the immutable mode value to that exact request identity, worker, history/tool
   snapshots, approvals, and continuation callbacks before any work starts.
   Do not reread global mode selection to decide an active worker's next step.
5. **No mid-request switching.** Continuations inherit the original binding.
   Changing the selection can affect only a later, explicitly submitted request.
   Cancelling work does not migrate it; starting a different mode is a new
   request, never an automatic continuation of the cancelled one.
6. **Separate credentials and LLM configuration.** Mode is independent of LLM
   profiles, provider/API protocol, visual theme, and credentials. Profile
   loading/saving/selection must not overwrite it. Selecting a mode must not copy
   credentials into mode documents, model messages, diagnostics, or tool data.
7. **Centralized MCP authorization.** Both paths must reuse current MCP server
   and tool permissions, exact trusted request-local mappings, the coordinator,
   `InvocationApproval`, and `invoke_authorized_tool()`. Policy is not a
   permission grant. Disabled servers/tools remain blocked; Always Ask requires
   a new explicit invocation-bound approval; Always Allow still requires current
   permission revalidation. Approval cannot cross modes or invocation identities.
   MCP tools must not acquire an alternative ToolRegistry execution bypass.
8. **No duplicate execution from cross-mode retries.** Keep at most one execution
   attempt per invocation. Never reuse a consumed approval, replay an already
   completed call, or retry an operation whose outcome is unknown. Correlation
   and stale-callback checks must reject results for another request/mode.
9. **Cancellation propagation.** The same request-owned cancellation signal must
   reach model work, permission/approval waits, MCP coordination, dispatch, and
   continuation/result delivery in either mode. Cancelled work cannot execute
   another tool or publish late results. Existing blocking I/O remains cooperative:
   cancellation does not prove the server did not execute an in-flight operation.
   Cancellation and cleanup must never trigger another mode.

Future routers must fail closed if a mode runner is unavailable. Catching a
Policy error and calling Standard is forbidden even when described as recovery.
Task 4 binds the mode and adds an explicit router; it does not implement Policy.

## Existing architectural coupling to address later

- `yes_man.py`: `DEFAULT`/`validate()` cover LLM and legacy search settings;
  validation coerces strings and omits unknown fields. Do not reuse it for strict
  mode validation. `CONNECTION_FIELDS`, `_connection_settings()`, and profile
  persistence intentionally manage connection data, not mode selection.
- `yes_man_ui.py`: `chat()` loads connection configuration at chat entry. Its
  worker closure captures that mutable configuration and request-specific message,
  discovery, activity, approval, and cancellation state. Future routing must bind
  a separate mode snapshot at submission, before that worker begins.
- `yes_man_request.py`: `RequestContext` currently contains cancellation only;
  there is no mode or routing identity in it. A future immutable mode binding
  must preserve its public cancellation behavior and avoid mutable global state.
- `yes_man.reply()` currently owns model continuations, built-in web search,
  MCP snapshots, compatibility-name normalization, ordered batches, and budgets.
  It remains the Standard path; Policy must not silently replace those mechanics.
- Embedded chat uses `embedded_client.mcp_tool_response()` and the GTK host;
  standalone terminal chat uses `yes_man_mcp_terminal.mcp_tool_response()`. Both
  converge on `coordinate_tool_invocation()` and the dispatcher. Future routing
  must preserve that common enforcement boundary and both UI approval adapters.
- `mcp_servers.py` persists server-scoped permissions atomically with locking.
  Runtime authorization reloads them before execution and before dispatch.
  `InvocationApproval` binds exact IDs/arguments and is consumed once. Mode
  persistence must neither edit these records nor cache them as execution grants.
- Conversation/display state and discovery caches are currently owned by the
  navigator. Future modes need explicit ownership for histories, continuations,
  and approvals; sharing read-only discovery cannot imply sharing authorization.

## Isolated persistence library (Task 2)

`scripts/yes_man_execution_mode_store.py` adds explicit `load()` and
`save(document, *, expected=...)` operations. Neither operation selects an active
runner. In particular, saving `policy` does not enable Policy execution. Task 3's
UI uses this library without changing its storage or LLM-profile lifecycle.

Storage uses `ssh_manager.config_dir()/yes-man-execution-mode.json`, separate
from `yes-man.json`, profiles, MCP settings, personality, and history. The store
never reads those files or copies their data. `load()` returns a newly validated
mode-only dictionary. A missing file returns Standard without creating anything.
An empty object uses Task 1's missing-field default. Invalid JSON/UTF-8, duplicate
keys, unsupported values/fields, non-object documents, special files, symlinks,
unreadable files, and files exceeding 4096 bytes produce sanitized errors. Errors
must not be treated as defaults by future callers.

Saving validates both supplied documents before filesystem work. All writers use
an exclusive advisory `flock` on `yes-man-execution-mode.lock` covering the
current-document validation and atomic write. The lock and destination are
owner-only (`0600`); newly created configuration directories use `0700`.
`ssh_manager.atomic_json()` writes a private temporary file in the same directory
then atomically replaces the destination. Readers see a complete old or new
document. Existing malformed storage is not silently overwritten by a save.

The document has one setting. Concurrent unconditional saves are serialized
explicit assignments: the last committed assignment wins, with no partial-file
or read/modify/write field loss. To protect a UI edit based on a previously read
value, future callers should use:

```python
previous = store.load()
store.save({"execution_mode": "policy"}, expected=previous)
```

If another writer changed the stored value, the second call fails and must ask
the caller to reload; it must not retry or overwrite automatically. The optional
check compares values, not revision history, so it does not detect an ABA change
(Standard to Policy and back to Standard). This is configuration persistence,
not a request/execution journal. Request-local binding is independent of storage.

The lock coordinates cooperating writers only. Shared atomic persistence does
not add fsync/power-loss durability guarantees. A save error never initiates
work, changes a running request, selects another mode, or replays an operation.

## Validation boundaries

Unit tests cover strict values, missing-field legacy defaults, invalid explicit
values, mode-only documents, input independence, and sanitized exceptions.
Existing Standard regressions must continue passing. An unavailable Policy
entry point is not an operational Policy orchestrator.

Persistence tests cover missing/invalid configurations, round-trips, private
permissions, atomic replacement and failure, serialized concurrent saves,
expected-value conflicts, and byte-for-byte preservation of unrelated files.

## Saved preference UI and guards (Task 3)

Select **Execution mode** in the Yes Man menu, or **Settings → LLM Connections →
Yes Man execution mode**. The existing highlight-and-Enter menu presents Standard,
Policy (Experimental), and Cancel. It marks the saved preference and separately
states that Standard is available and Policy is not yet available for execution.
This setting is independent of the selected LLM connection profile.

Every save supplies the document loaded when the menu opened as `expected`.
A stale edit is rejected without retrying. Invalid/unreadable storage is shown
as a sanitized error and is never reset. Cancel writes nothing.

Task 4 replaces Task 3's entry/submission availability checks with one saved-mode
resolution at submission. Invalid storage refuses submission before clearing the
draft or appending its message. Missing storage binds Standard. A valid Policy
request reaches the separate unavailable entry point and displays its error
without model or tool execution. Neither `reply()` nor `_completion()` was modified.

The navigator owns a locked set of worker tokens. Selection rejects changes both
before opening the menu and immediately before saving if any worker remains.
Escape cancels a request but does not remove its token: only worker completion
does. This preserves responsive cancellation without claiming that a cancelled,
blocking network operation has already finished. Starting a new Standard chat
retains its existing behavior; mode switching remains blocked until workers exit.

The MCP bridge can return cancellation or a delivery failure before remote
cleanup is confirmed. If a worker entered that bridge and did not receive its
successful completion envelope, the navigator conservatively retains a switching
block until Fallout Overlay (or the standalone navigator process) restarts.
Reopening chat alone does not reset it. Successful denied/error tool-result
envelopes do not imply an unknown lifecycle. This guard does not alter MCP
permissions, approval, dispatch, or retry behavior.

Limitations: activity tracking is local to one navigator, not a cross-process
execution lock. External preference writers cannot redirect an already-admitted
Standard worker; CAS protects UI saves, not an execution journal. The current
bridge has no separate cleanup acknowledgment. Direct callers of the Standard
`reply()` engine are unchanged and are not a Policy entry point.

UI tests exercise legacy labels, persistence/reopening, stale saves, corrupt
storage, unavailable Policy, submission binding, active and cancelled workers,
unconfirmed MCP cleanup, sanitized write failures, profile-menu navigation, and
unchanged unrelated configuration. These use mocked terminal/model/bridge I/O;
they do not establish real Debian curses/VTE interaction.

## Immutable binding and routing (Task 4)

`RequestContext(execution_mode='standard')` is now a frozen, identity-based
dataclass. Its validated mode and owned cancellation Event cannot be reassigned
or deleted through normal attribute access. Existing `RequestContext()` callers
retain Standard and the same `cancel()`, `is_cancelled()`, and
`raise_if_cancelled()` methods. Repeated concurrent cancellation is safe. Mode
validation imports no Policy, UI, storage, model, or MCP implementation.

`yes_man_ui._begin_request()` holds the navigator activity lock, loads the mode
document once, resolves and binds its mode to a new context, and registers the
worker token. The worker captures that exact context with its existing message,
discovery, approval, and activity state. No continuation reloads the saved mode.
External writes affect later submissions, never this worker's engine.

`yes_man_execution.execute_request(config, messages, *, context, **capabilities)`
requires a bound context and checks cancellation before routing and after a
completed result. Standard calls the original `yes_man.reply()` exactly once,
passing its original configuration, messages, context, and capability arguments.
It does not consult Policy or mode storage. All built-in searches, MCP batches,
manual calls, permissions, approval prompts, continuations, and model calls
remain owned by that original engine. No new model calls are added.

Policy instead calls `yes_man_execution.policy_reply()`, a separate reserved
entry point that checks cancellation then raises the fixed message **Policy Mode
is not yet available for execution.** The UI worker skips Standard-specific MCP
capability preparation and manual-tool validation for this route. The stub never
loads credentials, calls a model, connects MCP, prompts approval, or executes a
tool. Exceptions and cancellation propagate; the router has no catch/fallback,
retry, or replay path. An explicit new submission is not an automatic retry.

The existing worker completion/identity checks and cancellation mechanisms are
unchanged. Mode switching remains guarded by active worker tokens and the sticky
unconfirmed-MCP-cleanup flag. A completed model call cannot clear that flag. A
failed or cancelled Policy request with no unresolved operation releases its
token, allowing the user to select Standard immediately without restarting.

Routing tests cover once-only resolution, legacy/explicit Standard dispatch,
immutable bindings, invalid bindings and storage, saved changes before/during a
worker, cancellation before/after routing, no fallback/retry on errors, Policy
isolation, safe switching back, and uncertainty surviving subsequent model work.
Existing terminal/embedded bridge, batch, approval, search, model protocol, and
profile regressions provide Standard coverage with mocked model/transport I/O.

Remaining validation/limitations:

- Real Debian curses/VTE typing, selector navigation, Escape during blocking
  operations, manual tools, and Always Ask approval/denial need independent live
  validation; tests do not contact real LLMs or execute live modifying tools.
- Cancellation cannot interrupt an existing blocking network operation or prove
  remote nonexecution. Cleanup uncertainty still requires a navigator/application
  restart before mode changes; there is no new cleanup acknowledgment protocol.
- Embedded IPC owns a separate host-side cancellation context. Only Standard can
  currently reach that bridge. Any future Policy implementation must explicitly
  preserve trusted request/mode ownership across IPC and callbacks, reuse central
  permission enforcement, and independently validate history/approval isolation.
- Python frozen dataclasses protect normal application attribute access; they
  are not a sandbox against arbitrary trusted Python code using reflection.
- The guard is per navigator; file CAS is value-based, not a cross-process request
  lock or an ABA-detecting journal. An external preference save cannot redirect a
  running bound context.

**Leg 0: 4/4 tasks implemented, zero remaining, subject to independent validation.**
Stop here; Policy orchestration is not part of this leg.
