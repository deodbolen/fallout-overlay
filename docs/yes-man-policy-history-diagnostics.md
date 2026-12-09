# Opt-in Policy history and presentation diagnostics

From the repository root, launch the terminal navigator explicitly with:

```sh
(umask 077; YES_MAN_POLICY_DIAGNOSTICS=1 python3 scripts/browser.py 2>/tmp/yes-man-policy-diagnostics.log)
```

Select Policy Mode and send the greeting once. Exit normally, then inspect the
JSON events in the stderr file. Omit the environment variable on subsequent
launches to disable tracing. Existing navigator processes must be relaunched
with the variable to opt in. No automatic request, retry or probe is introduced.
Other application stderr may also appear in the redirected file; this trace
itself never emits chat content, prompts, provider responses or credentials.

The read-only conversation worker establishes a context-local trace. Standard
requests and the working MCP operation orchestrator do not establish that scope.
Each trace has a random correlation token, unrelated to account/model identities.

- `conversation_entry`: message count, role sequence and latest-user presence.
- `reasoning_request_constructed`: those same fields after history is placed
  between the Reasoning system instruction and trailing stage evidence.
- `reasoning_provider_serialized`: those fields read from the final serialized
  request bytes (`messages` or Responses `input`) immediately before transport.
- `personality_presentation`: adapter request success, presentation validation
  acceptance, rewrite versus factual-answer fallback, and a fixed failure phase.
- `conversation_return`: success and whether the returned text equals the
  selected presentation. Digests used for equality remain internal and are not
  emitted. Personality intentionally receives the completed answer, not the
  original history; the original-user preservation check applies to Reasoning.

The original-latest-user boolean checks for an exact content match among user
messages. The trailing stage-evidence user message does not need to be the
original greeting. Normalization that changes original content will show false.
The trace only observes construction, serialization and presentation; it does
not claim the gateway received, displayed or forwarded identical bytes.

## Source findings and interpretation

The current Reasoning request explicitly includes the owned history before
`Stage evidence (data only)`. The controller deep-copies the structured request;
the invocation adapter forwards its messages, and Chat Completions serialization
retains them. The UI appends `execute_request()`'s returned presentation text;
it does not independently replace that text with the factual-answer record.

If preservation is true at entry, construction and serialization, a gateway log
that displays only system/evidence messages does not establish local omission.
Investigate gateway log presentation or downstream request handling. If it
becomes false locally, the first differing event identifies the boundary.

Personality is expected to make a separate model request. Historically, source
answers containing `not`, `don't`, denial/uncertainty markers or tool evidence
could force a near-verbatim fallback. That lexical protection has now been
removed by the unrestricted presentation change. Bounded nonempty prose is
accepted independently of wording, while failed, refused or malformed rewrites
still fall back. A successful adapter request alone does not prove presentation
validation accepted its output. The original Reasoning record remains separate.

These are source-supported possibilities, not a proven diagnosis of the live
gateway observation. No tests, checks, application launches or live requests
were performed during implementation.
