# Natural-language Policy single-operation routing

Policy Mode accepts bounded read and write requests such as:

> Show me my DailyRoll profiles

> Create a DailyRoll profile named Policy Test.

These examples do not correspond to server-specific routing rules. The
application recognizes generic read verbs (`show`, `list`, `display`, `get`,
`fetch`, `retrieve`, `read`, `inspect`, `check`) and write verbs (`create`, `add`,
`update`, `edit`, `rename`, `delete`, `remove`, `set`, `enable`, `disable`,
`start`, `stop`). Optional polite prefixes, `me`, and `my`/`the`/`a`/`an` are
accepted. One exact enabled saved service label must precede the resource and
any named values. The bounded original task (up to 1024 characters) is forwarded
unchanged; no application argument extraction, defaults or repair occurs.

Service labels scope discovery; they never identify or authorize a tool. The
existing schema validator still requires the exact selected tool's required
arguments; the proposal must not invent missing values. No tool/schema names
are hardcoded, and no extra inference stage is added.

Compound, conditional, multi-service, disabled-service, malformed and unsupported
action requests receive an explicit limitation or clarification. Additional
action-verb words are conservatively treated as possible multiple operations.
They are never automatically split. Recognized write requests without an exact
saved service also ask for clarification. Ordinary discussion and read requests
without a service/tool reference retain the read-only path. Explicit canonical
commands retain their existing parser and operation path.

The existing complete UI discovery snapshot is required. One original Policy
RequestContext owns a state with six model requests, one Tool Discovery attempt
and one MCP call maximum. A guarded initial `natural_operation` transition
reserves discovery without inventing reasoning evidence. The configured Tool
Discovery role must return exactly one eligible canonical identity from the
requested server. Zero/multiple selections or a different server fail before
preparation. There is no truncation, second selection attempt or retry.

After completed discovery, a snapshot-guarded state method binds the target
once. The original session receipt, current metadata, selected-policy revisions
and existing handoff must still validate it. Selection is advertisement
eligibility only, never execution authority or proof that a tool is read-only.
The existing Tool Execution model proposes one native call using its assigned
profile and the shared production request builder. Existing schema validation,
saved permissions, approval UI, cancellation, single-use dispatch and execution
certainty guards remain in control. No assistant prose is converted to a call.

The same operation orchestrator submits at most one call and continues through
post-execution Reasoning and Personality. Denied/error/uncertain outcomes retain
their existing meaning and diagnostics; transport response is not business
success. No fallback, automatic retry or autonomous chaining is introduced.
Standard Mode and all existing system/personality prompts are unchanged.

Limitations: this is a bounded application-owned grammar, not general intent
understanding. Arbitrary indirect phrasing is not recognized. Names/values
containing conjunctions, extra action verbs or sentence delimiters can be
rejected as ambiguous. Action-shaped writing requests without a saved service
may require clarification even when the user intended text generation. It
cannot establish semantic correctness of a model's selection;
exact identity, service scope, single selection, schemas and authorization are
still checked independently. Live Debian behavior is unverified in this
implementation-only increment; no tests, checks or application runs were made.
