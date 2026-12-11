# Terminal operation finalization

Dependency-source eligibility and reporting an already completed operation are
separate decisions. The sequential operation loop now consults the retained
application-owned ledger to determine whether a later operation actually
references the current operation as a dependency source. Incoming dependencies
on the current operation do not make its own result a source for further work.

## Results used by later operations

If a later operation references this result, the existing
current_source_eligibility check remains mandatory. Its administrator label,
definition freshness, complete result evidence, negotiated protocol, exact
mapping and retained provenance requirements are unchanged. The continuation
gate, argument dependency validation, pre-dispatch rechecks and independent
authorization for the subsequent invocation are unchanged. Modifying sources
still require explicit isError=false; unknown classifications cannot supply
dependent execution.

## Terminal result reporting

When no later operation depends on the result, terminal_result_reporting validates
the retained outcome without applying dependency-source eligibility. It requires:

- A completed invocation with a confirmed result response and no unresolved
  execution, with matching request/operation/stage/preparation/invocation and
  outcome/evidence references. The original completed records are not rewritten.
- Valid retained runtime continuity and classification metadata. Unknown remains
  a valid recorded classification; no administrator assignment or new live
  classification/catalog lookup is required to describe historical completion.
- A supported negotiated MCP version matching the runtime verification, valid
  no_tool_error_reported protocol status and business_outcome=unverified.
- Consistent raw-flag metadata: omitted isError retains application_error=null
  and application_status=unknown; explicit false retains its original Boolean
  and legacy no_mcp_error_reported status. No default is inserted into raw data.
- A valid bounded evidence envelope matching the ledger reference/completeness
  and indicating that a result was present. Complete result JSON is parsed and
  its supported content-block types and protocol status are checked against
  retained metadata. Omitted/unavailable bodies keep explicit omission metadata;
  they never become a complete or empty domain result.

Thus an already executed terminal write with omitted isError and unknown
classification can reach factual Reasoning and Personality when its protocol
and retained evidence support reporting. This grants no permission for another
operation and does not verify that the write achieved its intended business
effect. Business-success fields remain unverified, including when a user reports
independent confirmation outside the application's own evidence.

Denials, reported tool errors, failed/uncertain execution and cancellation still
take their existing stop paths. Invalid terminal reporting evidence produces an
answer_continuation failure with a fixed terminal reason, retaining completed
operation records. It is no longer mislabeled as dependency_validation merely
because source classification is unknown. No operation is retried or replayed.

The settlement callback, navigator receipt synchronization, authorization,
continuity dispatch guards, budgets, deadlines, Reasoning/Personality prompts
and Standard Mode are unchanged. Finalization consumes only the already planned
Reasoning/Personality stages; no new inference stage is added. Existing model,
aggregate evidence or deadline failures can still prevent a polished final
answer after operations completed; deterministic sequence reporting retains
those completed outcomes without rerunning them.

No tests, checks, syntax validation, application launches, live operations or
test-file changes were performed for this implementation-only task.
