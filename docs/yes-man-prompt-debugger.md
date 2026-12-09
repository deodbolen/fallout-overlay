# Yes Man Prompt Debugger

Open **Yes Man → Prompt Debugger**, toggle **Capture** on, return to Chat and
send a message. Return to Prompt Debugger → **Inspect captured requests** to
choose a user interaction, an individual inference, and its request or response.
Capture is disabled by default and its preference is not persisted.

The body viewer supports **R** for raw text, **F** for formatted JSON and **C**
to copy the full original body. Scrolling uses arrows/Page Up/Page Down. These
keys are local to the debugger screen; chat and navigator shortcuts are unchanged.
Formatting never overwrites raw captures. Terminal control characters are made
safe for display; UTF-8 decoding errors are shown as byte escapes. Copy sends
the original bytes through OSC52 base64 without filtering or a client size cap.
Terminal clipboard support/size limits still apply and successful delivery
cannot be confirmed by the application. There is no automatic disk export.

## Capture boundary and scope

`yes_man_prompt_debugger.open_llm()` wraps the shared urllib opener immediately
after `Request.data` has been constructed from the final provider-specific JSON.
The captured request is that exact immutable byte body, not reconstructed input
messages. Response reads are teed before JSON parsing and normalization. HTTP
error bodies use the same capture reader and preserve existing exception/body
handling. No headers, cookies, API-key fields from configuration, authorization
records or transport objects are retained as metadata.

Supported paths:

- Standard `reply()` requests and their search/MCP continuations.
- Policy Reasoning, Personality, Tool Discovery and Tool Execution through the
  existing invocation adapter.
- The isolated asynchronous model-continuation helper.
- Both opt-in diagnostic commands, through the same wrapper.
- Chat Completions, Responses and native Ollama body formats.

MCP HTTP/stdio traffic, tools/list, tools/call and local search HTTP requests are
not LLM inference and are intentionally excluded. The standalone diagnostic
commands run in separate processes: capture must be explicitly enabled in that
process with `yes_man_prompt_debugger.set_enabled(True)` if used programmatically.
The navigator toggle cannot inspect another process's memory. No persisted or
cross-process capture service is installed.

All current LLM requests are non-streaming. The same reader captures `read`,
`read1`, `readline`, `readinto` and iteration bytes, preserving streaming event
text if a consumer uses it; no live streaming inference path currently exists.
This captures the HTTP entity body exposed by urllib, not TLS packets, headers
or transfer-encoding framing. No additional requests, retries or model fallback
are introduced.

## Metadata and ownership

Records contain UTC timestamp, opaque interaction correlation ID, per-interaction
sequence number, explicitly supplied Policy role/stage when available, method,
endpoint, HTTP status, elapsed duration and capture-completeness state. Endpoint
metadata excludes userinfo, query and fragment. Stage labels come from the
application invocation contract, never from prompt text. Direct calls without
an enclosing interaction get their own group; context-bound worker continuations
reuse the original RequestContext's correlation group.

Captures live only in this navigator process's memory and grow without a body
truncation or summarization policy. Full prompt/result bodies may themselves
contain sensitive user-supplied data or model echoes; they are intentionally not
redacted because raw-body comparison requires fidelity. Transport credentials
are never added to capture metadata. Explicit copying transfers a body to the
user's clipboard, which may have its own history behavior.

**Clear all captures** discards stored bodies, including pending capture buffers,
and prevents an old pending record from reappearing. Disabling capture stops
new captures; already-started captures finish unless cleared. Process exit also
releases the in-memory collection. Existing model histories are unaffected.

## Completeness and limitations

Normal inference still receives its original bounded read and parsing behavior.
While enabled, closing a captured response drains any unread remainder so error
or oversized bodies are not silently truncated at the inference reader's limit.
This debug-only work can add response-close time and memory use, particularly
for large bodies. Capture read/drain failures are suppressed where they are
debug-only; the record is explicitly marked partial. A broken connection cannot
provide bytes that never arrived. Original inference transport failures are
still raised, and partial evidence never becomes a successful model response.

Capture allocation/recording failures do not initiate fallback or stop inference.
No prompt, provider payload, policy classification, execution decision or
authorization behavior is changed. No tests, syntax checks, application launches,
live curses/VTE interaction, clipboard transfer or streaming validation were run
for this implementation. Live Debian validation remains required.
