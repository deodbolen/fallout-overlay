# Navigator discovery receipt synchronization

Verified runtime discovery receipt advancement now updates navigator-owned
metadata as well as the existing request-local snapshot. Normal independent
sequential interactions no longer inherit the original consumed receipt.

## Existing handoff, unchanged settlement

The existing Policy execution activity callback receives the coordinator's
normalized outcome, including its already-validated definition_verification.
After applying its original settlement rules, it attempts a metadata-only
synchronization. This happens synchronously before returning to the sequence,
so two operations can advance A to B and then B to C without queue/coalescing
races. A denied second invocation supplies no new verification and leaves the
first operation's verified successor receipt in the navigator cache.

No new dispatcher, approval channel, model request, discovery scan or execution
retry is introduced. The callback still uses exactly the same status/certainty
rules, unresolved latch and cleanup behavior. Metadata update failure cannot
turn an executed operation into failure, clear a guard, retry anything or change
its result. The existing request-local receipt handoff also remains unchanged.

## Atomic compare-and-swap

The navigator initializes one RLock for discovery metadata. Automatic/manual
discovery writes, refresh invalidation, tool-picker snapshots and request
snapshots share it. A trusted coordinator-outcome handoff may update the metadata
on its worker under this lock; it never touches curses or conversation data.

Synchronization takes the navigator lock and then the complete-definition store
lock. Both remain held through all checks and publication of one owned new cache
entry. No network I/O occurs under these locks. The exact conditions are:

1. definition_verification passes the existing historical verification validator.
2. The navigator still has the exact server entry and its current receipt equals
   source_receipt. No approximate ID/name matching or successor guessing occurs.
3. The navigator connection fingerprint equals the verified fingerprint.
4. runtime_receipt resolves in the current complete-definition store: server,
   refresh generation, capture ID, connection and exact tool must all match.
5. The current complete tool digest equals the verified digest.
6. The complete current catalog's model-facing projection equals the navigator's
   existing bounded catalog. Comparison uses exact canonical JSON values keyed
   by original tool name, independent of listing order; no existing catalog
   content is replaced. Duplicate names, tool/schema/description changes or
   unavailable catalog data reject the update.
7. Current receipt and saved connection validation succeeds again before commit.

Only complete_definition_receipt changes; the navigator's tool ordering,
definitions, schemas and connection identity remain intact. Runtime receipt
single-use claim behavior is unchanged. Duplicate, stale, conflicting,
invalidated or superseded updates reject without partial mutation. A refresh or
reconnect that wins first therefore prevents an older outcome from replacing its
metadata. A new process cannot use a receipt whose complete store no longer exists.

This is an in-process transaction across the two metadata locks, not an atomic
transaction with external server configuration writers or remote MCP behavior.
Actual request/dispatch guards still revalidate their own boundaries.

## Diagnostics and limitations

The existing YES_MAN_MCP_RESPONSE_DIAGNOSTICS=1 flag adds
navigator_receipt_sync passed/rejected events. Fixed rejection reasons identify
verification, expected-source, connection, current receipt, digest or catalog
conflicts. Existing context/invocation correlation and receipt comparison
diagnostics remain. No raw definitions, arguments, results or credentials are
logged. Failed synchronization is metadata rejection only; execution settlement
continues unchanged and later use fails closed if its receipt is stale.

This handoff uses outcomes delivered through the existing settlement callback.
Late coordinator outcomes that never reach that callback do not synchronize the
navigator. They remain subject to the existing unresolved-execution guard; no
guard reconciliation or automatic recovery is added. A failed/conflicting update
or a reconnect without delivered verification can still require fresh discovery.
Already-stale navigator state is not silently rebound to a guessed successor,
and existing unresolved guards are not cleared. Fresh discovery is still needed
to establish a baseline in those preexisting stale states.
Remote changes between listing and execution remain a protocol limitation.

No tests, checks, syntax validation, application launches, live operations or
test-file changes were performed for this implementation-only task.
