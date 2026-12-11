# Certainty-aware MCP settlement

Dispatch certainty and cleanup completion are separate evidence. A failed
operation remains failed even when it is safe to settle its execution guard.
Settlement never grants authorization, refunds a reservation, retries, resumes,
or replays an operation.

The existing coordinator's opt-in outcome metadata includes `cleanup_state`
(`not_started`, `pending`, or `complete`) and `cleanup_confirmed`. Runtime cleanup
is confirmed only after its owned continuity/transport cleanup returns normally;
the coordinator also requires any approval token to be consumed, denied, or
cancelled. Cleanup failure preserves pending state and existing certainty.
Default Standard Mode callbacks retain their existing shape.

The Policy preparation owner attaches a settlement record with the exact
request, stage, preparation and (for coordinator outcomes) invocation identity.
A local preflight failure can attest `not_started` cleanup only before entering
the coordinator, without an invocation identity. An exception after coordinator
entry does not establish non-dispatch or cleanup completion.

The UI compares settlement ownership against the preparation announced when
execution starts. The ledger validates ownership against its existing submitted
operation and retained stage outcome, including invocation uniqueness. Only a
correlated `definitely_not_sent` outcome with confirmed cleanup clears that
operation's unresolved flag. Termination preserves that settlement, failure
status, certainty and evidence references. Confirmed normal completion also
requires cleanup confirmation at the UI boundary. Uncertain dispatch, missing
evidence, pending cleanup and conflicting correlation remain guarded.

No pre-existing navigator guard is blanket-cleared. This prevents a clean local
failure from clearing another invocation's unresolved state. Late callbacks
which never reach the original UI settlement path remain conservatively guarded;
this change does not introduce asynchronous reconciliation or recovery.

Existing opt-in `YES_MAN_MCP_RESPONSE_DIAGNOSTICS=1` diagnostics include the fixed
cleanup state and Boolean confirmation alongside dispatch certainty. They do
not emit settlement payloads, credentials, arguments or result bodies.

Implementation-only task: no tests, syntax checks, linters, application launches
or other automated validation were performed. Live cleanup/callback behavior
still requires independent validation.
