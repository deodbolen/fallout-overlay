# Policy presentation and original answer

Personality's valid bounded prose is the default visible Policy answer for
ordinary conversation and completed MCP responses. Presentation validation no
longer compares words, denial markers, identifiers or near-verbatim text. It
retains nonempty/size/control-character checks and rejects JSON objects/arrays
as malformed presentation. Provider refusals, request failures and rejected
presentation still use the completed original answer without another invocation.
Cancellation never becomes fallback success.

Reasoning's existing factual-answer record is retained unchanged with the
displayed response, along with the operation's structured execution summary
when present. No parallel answer repository is introduced. Original text is
not replaced by Personality text. Presentation is not proof of tool success and
does not update evidence, permissions or application execution state. Existing
tool execution outcomes remain authoritative independently of either model's
wording. Standard Mode and all model prompts are unchanged.

## Original inspection

This checkout did not contain an existing chat response-selection/O handler.
It also discarded the factual-answer record when converting the Policy outcome
to UI text. The integration now forwards that existing record to the display
transcript through a Policy-only presentation receiver. It is not inserted into
model history or passed to Standard Mode.

In Policy chat, with no running request (any input draft is preserved):

1. Press **Ctrl+O** to open the response selector.
2. Select a retained Policy response with the existing navigator menu.
3. Press **Ctrl+O** on that response to inspect its original Reasoning answer.
4. Scroll with arrows/Page Up/Page Down; Enter or Esc returns to chat.

Plain lowercase/uppercase O remain ordinary input. Ctrl+O is consumed without
inserting text; during a running request it displays a wait notice. The existing
navigator Ctrl+O actions outside Yes Man are unchanged. Its menu key reader
passes this control byte through, so it does not conflict with the viewer.

The viewer uses existing navigator menu/draw and wrapping widgets. It reads the
retained factual record, never reconstructs an original from rewritten text.
Responses made before this integration have no retained original and are not
offered. Records live with the current in-memory transcript and clear with a
new conversation; no history persistence format is changed.

No tests, checks, application launches or live curses/VTE interactions were
performed during this implementation-only increment.
