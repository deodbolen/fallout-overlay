# Yes Man execution-mode safety contract

Status: **Leg 0, Task 1/4 — configuration contract only.** Policy Mode is
reserved and experimental. This increment does not activate it, select a mode,
load/save mode settings, route requests, or integrate skills or LLM policies.
Existing Yes Man behavior remains the Standard execution path.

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
authorization to run it. No production caller imports this module yet.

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
No execution path, fallback, approval, or cancellation behavior changes here.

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

## Validation boundary and next task

Unit tests cover strict values, missing-field legacy defaults, invalid explicit
values, mode-only documents, input independence, and sanitized exceptions.
Existing Standard regressions must continue passing. Runtime invariants above
are requirements for later integration; no test here claims an inactive Policy
runner, cross-mode router, or immutable request binding already exists.

**Next: Leg 0 Task 2/4 — isolated mode persistence and selection, after independent
validation.** Persistence must distinguish a missing file from invalid content;
invalid explicit settings must not be silently reset. No filename, writer, UI,
Policy runner, LLM orchestration, or skills integration is introduced in Task 1.
