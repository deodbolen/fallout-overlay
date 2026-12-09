# Policy Tool Execution compatibility cases

These are opt-in model requests only. They never approve, register, prepare for
dispatch, or execute a tool. Nothing is retried or switched automatically.
The configured Tool Execution connection is resolved through the trusted policy
resolver. Output contains only fixed diagnostic categories, the case ID,
protocol, HTTP status, native call count, name-match boolean, completion status,
output-token count when supplied, and compatibility result.

Run each case separately:

```sh
python3 scripts/diagnose_yes_man_policy_tools.py --case A
python3 scripts/diagnose_yes_man_policy_tools.py --case B --canonical-name '<exact canonical list_profiles identifier>'
```

- A: original `ping_test` baseline with a synthetic empty object schema.
- B: the supplied canonical name replaces only the baseline function name and
  its reference in the baseline task. Description/schema remain synthetic.
- C: the same baseline task using the exact eligible discovered definition,
  including its description and schema, from the existing Policy registry.
- D: that definition plus the exact production Tool Execution system message
  and original operation task, named choice and production request parameters.

Every case uses `_completion_request()`, extracted from the existing production
completion builder without changing its request options. D also shares
`_tool_proposal_request()` with production proposal generation. Neither helper
performs I/O or dispatch. The probe inspects the raw native response before
using the existing Responses normalization and argument/schema checks. Text,
including JSON-looking text, is never interpreted as a native call.

## Trusted snapshot limitation

The navigator discovery cache is in memory; there is no existing persisted
trusted cache or standalone cache-reading IPC interface. The standalone CLI
therefore returns `trusted_discovery_unavailable` for C/D without making a model
request. It does not reconnect to DailyRoll, read arbitrary schema JSON files,
or hardcode a guessed tool definition.

An explicit trusted application caller with the captured discovery snapshot can
run one case through the existing diagnostic's callable interface:

```python
diagnose('C', canonical_name=exact_name, discovery_metadata=trusted_snapshot)
diagnose('D', canonical_name=exact_name, discovery_metadata=trusted_snapshot,
         user_task=original_operation_task)
```

These are alternatives, not a batch: invoke only the chosen case. The snapshot
is rechecked against current saved server fingerprints and tool eligibility by
the registry and selector. D requires the task passed to production `propose`,
without its UI command prefix. No UI hook is installed by this increment.
Missing, stale, ambiguous or ineligible metadata fails before model I/O.

Exactly one model request is sent for a supported, fully specified case;
unsupported Ollama named choice or unavailable prerequisites send none. The
existing 90-second timeout, TLS/authentication conventions, redirect refusal
and bounded response read remain. HTTP error bodies and provider content are
never displayed. Token usage and completion status are observations, not proof
of MCP execution or application success. No cases or checks were run during
this implementation-only increment.
