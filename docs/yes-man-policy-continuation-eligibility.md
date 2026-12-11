# Sequential source eligibility (II-G-FIX-08)

This is the current continuation contract, superseding the earlier blanket
missing-isError stop described in II-G-FIX-01 through 07. It applies only to
the opt-in sequential Policy route. Standard Mode, single-operation routing,
approval behavior and model prompts are unchanged.

## Eligible returned observations

An operation may supply evidence to a dependent operation only when all these
conditions hold:

1. Its immutable ledger record belongs to the original request, is completed
   with a successful invocation status, and has no unresolved execution. Its
   tools/call response is confirmed and is a result, not a JSON-RPC error. This
   is invocation/transport evidence, not a verified business outcome.
2. Exact operation, stage, preparation and available invocation IDs correlate
   with the one retained outcome. The completed tool-execution stage belongs
   to that operation and reserved exactly one call. Canonical tool, original
   server/tool mapping, classification reference and evidence reference agree.
3. Runtime verification retains matching original/fresh receipts, server
   fingerprint and complete definition digest. The classification is an explicit
   administrator_assignment, bound to that same definition and identity. Unknown,
   missing, inferred or mismatched classifications reject. No model text, tool
   name, description or annotation can establish the classification.
4. The negotiated protocol is one of the verified supported versions,
   2024-11-05 or 2025-03-26, and equals the runtime-verification version. Retained
   mcp_status is no_tool_error_reported with business_outcome unverified.
5. Structured redacted evidence is complete, contains the actual result JSON,
   and matches the retained protocol-status fields. The result's content block
   shapes must be supported by that version (text/image/resource; audio only in
   2025-03-26). Malformed, unknown or mismatched blocks/flags reject. Oversized,
   omitted or unavailable evidence never counts as an empty successful result.
6. For **read_only**, isError may be omitted or explicitly Boolean false. The
   omitted case must retain absence in result JSON, application_error null and
   legacy application_status unknown. No flag is inserted or status rewritten.
   Only negotiated protocol semantics permit its no-tool-error interpretation.
7. For **modifying**, isError must remain explicit Boolean false, with explicit
   false application_error and no_mcp_error_reported legacy status. Omitted flags
   do not qualify. This preserves the stricter modifying-result requirement;
   it still does not verify persisted effects or business success.

True, null, strings and numeric isError values cannot pass as false. Denial,
failed stages, uncertain sends, cancellation and unresolved cleanup stop further
execution through the existing guards. A read_only label alone cannot pass any
of these checks.

## Provenance and freshness enforcement

The shared pure source_eligibility predicate is used by the continuation gate
and dependency source validation. The gate remains deterministic over an owned
request snapshot. It never reads configuration, reserves execution by itself,
or accepts routing authority from model/tool output.

The request owner separately rechecks local current definitions and administrator
configuration before committing a continuation reservation, validating proposed
dependency arguments and passing pre-dispatch checks. These are bounded local
reads, not extra model or network requests. The exact original server/tool pair
must still have a complete current catalog record with the same fingerprint and
digest. The current administrator assignment must still have the same label and
binding. Missing/pending/invalidated metadata, changed definitions/connections,
revocation, corrupt storage or an unavailable assignment stops the dependent
operation. Another store revision is allowed only if that exact assignment and
binding remain unchanged; the original captured revision remains historical.

A newer complete runtime scan can reobserve the same source definition. This
supports the existing next-operation reconnect: the runtime publishes its fresh
complete catalog before the request-bound pre-dispatch guard rechecks dependency
sources. Changed source digests then fail even if the target tool's own digest
still matches. Source receipts are not relabeled or replayed.

Dependency validation still requires exact preceding-operation references,
structured JSON pointers, complete retained evidence, unredacted required values,
exact proposed-argument equality and target-schema validation. The proof now
also hashes the source runtime-verification, classification and protocol metadata
in source_eligibility_sha256, in addition to the existing evidence/value digests
and source revision. Rechecks reject absent or changed proof. Values are never
invented, repaired or automatically injected.

The gate may still reserve the existing bounded **proposal-only** preflight while
dependencies await argument validation. It explicitly grants no execution
authority. Actual dispatch still requires the validated dependency proof,
matching preparation and the existing authorization coordinator's independent
permission/approval decision for that invocation.

## Outcomes, limits and remaining boundaries

No business status is upgraded. mcp_status.business_outcome stays unverified;
dependency proofs retain domain_success_verified false. Original results, flag
presence, denials, failures and uncertainty remain immutable in stage evidence.
Source eligibility applies only when a later operation depends on the result.
A terminal operation uses separate outcome/protocol reporting validation; unknown
classification or an omitted isError does not by itself prevent reporting an
already completed invocation. This grants no further execution or business-
success verification. See `yes-man-policy-terminal-finalization.md` for exact
conditions; all dependency-source conditions above remain unchanged.

All limits remain two MCP attempts, two discovery requests, eight model credits,
one pending operation, one native call per proposal and zero retries/parallel
execution. Existing request deadlines, evidence/transport/ledger bounds,
selected-policy revisions, cancellation, cleanup and replay guards remain.
No additional inference or automatic recovery is introduced. Sequential routing
remains disabled without its existing explicit environment and JSON opt-in.

Freshness means current application-observed complete metadata, not an atomic
remote revision lock. Unannounced remote changes between metadata reads and a
call remain a protocol limitation, especially across stateless HTTP POSTs. A
missing current catalog requires fresh explicit/automatic discovery; no fallback
or refresh retry is added here. Delivered verified outcomes now synchronize the
navigator receipt with strict expected-value checks; see
`yes-man-mcp-receipt-lifecycle.md`. Conflicts still require fresh discovery. Generic verified
domain-success predicates for modifying effects remain outside this contract.

No tests, checks, syntax validation, application launches, live operations or
test-file changes were performed for this implementation-only increment.
