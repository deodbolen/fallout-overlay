# Policy MCP model evidence

`yes_man_policy_result_evidence.prepare_result_evidence()` replaces approval
display formatting only at the execution-to-Reasoning evidence boundary.
Approval dialogs, transports, discovery, proposals, authorization and single-call
dispatch are unchanged. No display clipping function is used for model data.

## Representation and completeness

The existing outcome retains status, execution certainty, response kind,
application status/error, request identity, stage identity and preparation ID.
An additional `model_evidence` envelope contains:

- `completeness`: `complete`, `omitted` or `unavailable`.
- `reason`: a fixed category explaining that state.
- `result_present`: whether an actual result was supplied to preparation.
- `redaction_applied`: whether result redaction completed.
- `result_json`: the entire redacted result serialized as valid JSON, or null.
- `content_block_count` and `structured_content_present`: observations for
  complete evidence, otherwise null.
- `version` and `budget_bytes`: representation version and envelope limit.

For complete evidence, all JSON result fields are retained, including MCP
content blocks and `structuredContent`, subject to redaction. The existing
state contract forbids configuration-like keys anywhere in stage objects, so
the data is held in one complete `result_json` string rather than weakening that
guard. The string is JSON-escaped into stage evidence and remains independently
parseable. It is never sliced. A complete result with empty content or an empty
domain collection remains represented as such; missing/omitted data has a null
payload and a distinct state, never a fabricated empty collection.

If the whole redacted envelope cannot fit, the whole result is omitted with
`completeness=omitted`, `reason=evidence_budget_exceeded` and
`result_present=true`. No partial records, broken strings or silent truncation
are sent. Redaction/structure/input-processing failure produces `unavailable`
with `reason=redaction_or_structure_limit`. Denial has
`reason=invocation_denied` and `result_present=false`. The unchanged execution
metadata remains authoritative; completeness is not application success.

## Redaction

Sensitive-key matching retains the existing approval sanitizer's token,
password, secret, credential, authorization, cookie, API-key and private-key
rules. Bearer values are redacted, and nonprintable characters are replaced
with spaces as before. Field names are not clipped; a redaction-induced key
collision fails closed. No UI traversal or per-string clipping is reused.

Strings beginning with a JSON object/array are parsed strictly, including
duplicate-key and non-finite-number rejection. Their fields are recursively
redacted and the full document is serialized back into a string. This protects
JSON carried in MCP text blocks without cutting it inside a record. Malformed
JSON-looking text fails closed into unavailable evidence rather than bypassing
redaction. Other strings retain complete redacted text. This is data handling,
not tool-call parsing, interpretation of instructions or execution authority.
The redactor cannot identify arbitrary unlabelled secrets without known markers;
it does not claim universal secret detection.

## Applicable limits

All values are hardcoded, not new user settings. ASCII-escaped JSON character
counts equal ASCII byte counts; these are not model-token budgets.

| Boundary | Limit | Behavior |
| --- | --- | --- |
| MCP HTTP response / stdio receive guard | Existing 1 MiB raw bytes | Existing transport rejection |
| Evidence redaction input | 1,048,576 ASCII JSON bytes | Explicit unavailable evidence |
| Redaction traversal | 16,384 visited values, depth at most 32; includes parsed embedded JSON | Explicit unavailable evidence |
| Prepared model-evidence envelope | 32,768 ASCII JSON bytes, including result-string escaping and metadata | Whole-result omission |
| Existing outcome summary | 4,096 Python characters | Existing rejection; result data no longer goes here |
| Aggregate continuation evidence | 65,536 ASCII JSON characters; at most 64 stages | Existing fail-closed continuation rejection |
| Each stored stage output | 4,194,304 ASCII JSON characters | Existing rejection |
| Complete invocation input snapshot | 4,194,304 ASCII JSON characters | Existing rejection |
| Historical conversation | 32 messages; 16,384 characters each; 32,768 serialized ASCII JSON characters total | Existing rejection, separate from injected evidence |
| Completed Reasoning answer | 16,384 characters | Existing rejection, separate from tool result size |
| Incoming LLM response | Existing 4 MiB bytes | Existing rejection; not an MCP evidence limit |

The 32-KiB envelope limit reserves headroom within the unchanged aggregate
evidence budget. Large other-stage data can still cause the aggregate guard to
reject rather than truncate; no transport, state or request guard is removed.
Approval display's 512/3400/8192-character clipping is no longer on this path.
The separate Standard navigator IPC limits remain unchanged and are not on the
Policy direct guarded-result path.

## Lifecycle and limitations

Only the complete redacted representation or explicit omission envelope enters
request-local stage state and the retained factual-answer evidence. No raw MCP
response is persisted. Personality continues receiving only the completed
Reasoning answer under its unchanged prompt, never the raw/structured tool
result. Cancellation, failed or uncertain invocations retain their existing
terminal handling without retry. Normal conversation still omits empty stage
evidence; populated evidence still precedes the final current-user message.

Within these budgets, profile count or individual record length cannot cause
display clipping: seven profiles are handled the same as any other valid
result. No live seven-profile payload, tests, checks or application runs were
performed during this implementation. Output fidelity and live Debian behavior
remain independently unverified. Image/audio/base64 and unknown fields are
preserved as JSON when they fit, otherwise omitted atomically; no extraction,
pagination, extra inference or domain-specific compression is introduced.
