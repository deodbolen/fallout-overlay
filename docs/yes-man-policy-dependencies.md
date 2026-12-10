# Deterministic Policy evidence dependencies (II-D)

This is request-local validation only. No live caller, scheduler, model stage,
MCP dispatch or persistent store is added. The existing single-operation path
does not call this API. The opt-in sequential state still rejects executable
MCP stages, and existing authorization/preparation guards remain mandatory.

## References and argument bindings

An operation's immutable dependency list supports a pointer into the decoded
redacted MCP result:

```json
{"operation_id":"op_<preceding identity>","result_json_pointer":"/structuredContent/items/0/id"}
```

For a JSON object/array in an MCP text block, decoding must be explicit:

```json
{"operation_id":"op_<preceding identity>","result_json_pointer":"/content/0/text","embedded_json_pointer":"/items/0/id"}
```

Pointers use exact RFC 6901 locations and escapes, not JSONPath, fuzzy matching,
queries, wildcards or executable expressions. Array indices must be canonical
nonnegative decimal indices. Both pointer lengths/depths count toward the same
existing reference bounds. Duplicate source locations and overlapping destination
argument locations reject as ambiguous. Missing is distinct from a present null.

Application-owned bindings identify a dependency and proposed argument location:

```json
{"dependency_index":0,"argument_pointer":"/itemId","observation":"returned_value"}
```

There must be exactly one binding for every dependency. Bindings do not supply
replacement values. Only returned-value observations are supported: a matching
response establishes that data was returned, not that an action succeeded or
persisted. Required observations such as business success, entity existence or
completed mutation need a separately trusted verifier; they cannot be asserted
by choosing a value-containing result. Unsupported observation types reject.

## State API and provenance

The trusted application calls:

```python
result = state.validate_operation_dependencies(
    operation_id, bindings, proposed_arguments,
    session=owned_discovery_session, canonical_name=selected_canonical_name,
    current_discovery_metadata=current_metadata,
    context=original_context, expected_snapshot=state.snapshot())
```

The method holds the existing state lock, checks original context/snapshot and
allows one validation attempt for a planned dependent operation. Pending stages,
stale/foreign requests and duplicate validation reject. It acquires the session
lock nonblocking to avoid reversing the existing session/state lock order.
The original session, policy/connection revisions, registry fingerprints and
current tool eligibility are checked before selecting the exact schema from the
trusted catalog. Caller-supplied schema documents are not accepted.

The resolver locates a strictly preceding ledger operation and its existing
completed Tool Execution stage, correlating request/stage/preparation and
available invocation identities. Source outcome must be success with confirmed
result response, explicit isError=false/no_mcp_error_reported, no unresolved
execution, and complete retained model evidence. Denial, error, uncertain or
unknown application status, omitted/unavailable data or mismatched references
reject. This conservative precondition does not assert domain success.

The complete `result_json` is parsed strictly. Explicit embedded JSON requires a
`content/<index>/text` field in a text block and a complete JSON object/array.
Non-JSON prose, scalar JSON and additional implicit decoding layers are not
interpreted as structured evidence. Duplicate keys and non-finite numbers reject.
Values containing the redaction marker or sensitive-key subtrees are unusable;
the marker is never substituted with guessed data.

Proposed arguments are validated through the existing exact selected tool schema
validator. Source and destination values must have identical types and values,
including exact strings, ordered arrays and distinct bool/int/float types. No
case conversion, whitespace trimming, coercion, defaults or argument repair is
performed. Dictionary order is insignificant; signed floating zero is preserved.

## Ledger and continuation integration

Validation appends a ledger revision with `dependency_validation` validated or
rejected and `dependency_check` containing a fixed reason/provenance receipt.
Successful receipts retain source operation/revision, field references, stage
evidence reference/digest, argument locations, value digests and the target
definition/configuration/argument digests. They do not copy source results,
schema bodies or private argument values into the ledger. Existing retained
evidence is never overwritten or reparsed into another persistent evidence store.

Private successful return data contains the unchanged schema-validated argument
object and a bounded projection of observed dependency values. Do not log or
display those values as diagnostic metadata. Rejections return fixed categories
without payloads or raw exceptions. A rejected validation cannot be retried on
the same operation. Context/stale/busy precondition rejections are not recorded
as a completed validation attempt; exhausted ledger capacity rejects explicitly.

The continuation gate requires a successful receipt and rechecks immutable
source identity, retained evidence references and digests. It does not accept a
bare model assertion that dependencies were validated. The receipt never grants
approval or demonstrates business success. It records `domain_success_verified`
as false. Later binding cannot silently change its canonical target.

No executable argument preparation is created by validation. Future dispatch
integration must compare the actual selected definition and proposed arguments
with the receipt digests and independently perform current eligibility,
schema, authorization and approval checks. No such integration is activated here.

## Resource limits and limitations

No existing budgets are increased:

| Resource | Bound |
| --- | --- |
| Dependencies per operation | Existing 16 |
| Source pointer(s), combined | Existing 512 Python characters / 32 segments |
| Argument pointer | 512 characters / 32 segments |
| Each complete source evidence envelope | Existing 32,768 ASCII JSON bytes |
| Total distinct source envelopes plus decoded embedded input strings | 65,536 bytes; envelope ASCII JSON and embedded input UTF-8 |
| Combined parsed evidence traversal | Existing 16,384 values / depth 32, including embedded documents |
| Returned model-facing dependency projection | 32,768 ASCII JSON bytes; whole projection rejects on overflow |
| Proposed argument/schema snapshots | Existing 1 MiB each; 4,096 nodes / depth 64 |
| Ledger | Existing 16 operations / 128 events / 256 KiB ASCII JSON, including terminal headroom |
| Aggregate Reasoning evidence | Existing 64 KiB; unchanged |

Repeated references reuse parsed source documents within this validation call,
not across requests. Full evidence remains in its original stage. Required data
that exceeds a parsing or projection bound causes an explicit rejection; there
is no truncation, source re-execution or extra inference. Projection data is
returned only to the trusted caller; no model request is sent by this task.

Existing evidence sanitation may already have normalized nonprintable characters;
the resolver preserves exact retained values and cannot recover raw pre-redaction
content. Literal `[redacted]` data is conservatively unusable. Arbitrary semantic
predicates and business-success validation are outside this contract.

No tests, validation commands, syntax checks, application launches, live model
requests or MCP operations were performed. The source-supported implementation
and its interaction with existing guards remain independently unverified.
