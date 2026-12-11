# Live sequential classification evidence (II-G-FIX-07)

Only the explicitly opted-in two-operation Policy route now requires complete
runtime definition verification. Standard Mode and the original single-operation
Policy path keep their existing behavior. No classification affects permission,
approval, invocation budgets, dependency validation or continuation eligibility.

## Exact administrator setup

Run these explicit management commands from the repository root as the same
trusted local configuration owner that launches Yes Man. They were not run
during implementation. `servers` reads saved labels/IDs only; `tools` and `set`
initialize and list metadata, never invoke tools or models.

```sh
python3 scripts/configure_yes_man_mcp_classification.py servers
python3 scripts/configure_yes_man_mcp_classification.py tools --server-id 'EXACT_SAVED_SERVER_ID'
python3 scripts/configure_yes_man_mcp_classification.py set --server-id 'EXACT_SAVED_SERVER_ID' --tool-name 'EXACT_ORIGINAL_TOOL_NAME' --classification read_only
```

Replace the uppercase placeholders with exact IDs/names from the preceding
commands. Administratively review actual tool behavior before choosing the
label. Neither descriptions, schemas, annotations nor a model choose it. To
label a write, use `--classification modifying`. To revoke/withhold a label,
use `--classification unknown`. Repeat `set` separately for each intended tool.
Every assignment uses a fresh full definition and mandatory pre-discovery store
revision; stale edits reject, without retry. The tools listing prints names and
digests only, not schemas, content, endpoints or credentials.

The existing owner-only store remains
`$XDG_CONFIG_HOME/fallout-ui/yes-man-mcp-classifications.json`, defaulting to
`~/.config/fallout-ui/yes-man-mcp-classifications.json`. No MCP permissions are
changed. A definition or connection change makes the label unavailable until
another explicit administrator assignment to that exact current definition.
The local configuration-owner boundary is not a separate OS administrator role.

After configuring, reopen Yes Man so automatic discovery captures fresh complete
receipts in its own process. Keep the existing saved MCP permissions configured
independently. Sequential execution still requires the existing
`YES_MAN_POLICY_SEQUENTIAL=1` launch and explicit two-step JSON command.

## Live evidence chain

Before sequential coordinator submission, the preparation checks its selected
canonical mapping, server fingerprint and full receipt. The complete definition's
input schema and bounded description must match the unchanged model-facing
prepared definition. Missing, stale or mismatched metadata blocks submission;
classification stays unknown. Approval remains solely the existing coordinator's
responsibility.

After normal authorization, runtime claims the receipt and reconnects. Complete
tools/list verification must match the exact server, original tool name and
digest. At final receipt consumption, immediately before tools/call, the runtime
resolves the administrator store against that verified full definition. The
metadata records its classification, reason, store revision, current binding and
source/runtime receipts. Missing assignments, mismatched bindings or corrupt/
unreadable classification configuration yield unknown. An invalid definition
verification still blocks tools/call; unknown classification itself grants
nothing and does not change the old execution policy.

The coordinator validates returned continuity against its original receipt and
prepared canonical/server/tool mapping. Sequential success without matching
continuity is rejected. Denied/not-sent outcomes without verification remain
unknown. Valid historical verification survives later cancellation, failure,
uncertainty or cleanup and is retained with the existing immutable stage output.

The append-only ledger stores `operation_classification` (default unknown) and
`classification_ref`, pointing to that stage outcome's definition_verification.
It rechecks the canonical mapping and classification equality before appending
or completing the operation. No credentials, raw definitions or duplicate result
store are added to the ledger. Existing revision, size, replay, unresolved-state
and terminal-stage protections remain; reservation headroom includes the new
small reference. Sequence reports expose the label as metadata, not authority.

After a verified outcome the orchestrator advances only this request's cached
receipt to its exact verified runtime successor. It does not replace the pinned
model catalog or schemas. A second operation against that server must match its
own full definition to its prepared schema and freshly verify on its next runtime
connection. No metadata retry, model retry or execution replay is introduced.

## Unchanged blockers and limitations

- II-G-FIX-08 adds the narrowly verified read_only omitted-isError path; see
  `yes-man-policy-continuation-eligibility.md` for its complete conditions.
  Modifying sources still require explicit false; a label alone is insufficient.
- Unknown labels never become read_only. Labels do not establish business
  success, authorize an invocation or release an unresolved-execution guard.
- Full-definition/runtime verification limits remain 64 KiB per definition,
  2 MiB per snapshot, 8 MiB retained globally, ten pages/256 tools and a
  twenty-second verification deadline. Request and ledger budgets are unchanged.
- Verified outcomes delivered through the existing settlement callback advance
  navigator receipts through an expected-source/generation-checked metadata CAS.
  See `yes-man-mcp-receipt-lifecycle.md`. Conflicts and undelivered late outcomes
  still fail closed and may require fresh discovery; no guard is cleared.
- HTTP still has no server-side immutable revision/session guarantee across
  POSTs. Verification proves matching observed definitions at the boundary,
  not an atomic remote transaction or truthful implementation.
- Administrator changes after the captured store revision cannot retroactively
  change a completed operation's historical classification. Later operations
  read the store again. Local processes with configuration write access remain
  trusted, as documented by the classification store.

No tests, checks, syntax validation, application launches, live commands or
test-file changes were performed for this implementation-only increment.
