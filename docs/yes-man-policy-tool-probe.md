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
python3 scripts/diagnose_yes_man_policy_tools.py --case C
python3 scripts/diagnose_yes_man_policy_tools.py --case D --task 'List my DailyRoll profiles'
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

## Fresh trusted discovery for C/D

C/D now initialize and enumerate enabled saved MCP servers through the existing
`run_discovery()` client, using a diagnostic-local RequestContext and its bounded
process cleanup. Discovery performs initialization and `tools/list`, never
`tools/call`, approval or dispatch. A/B do not contact MCP servers.

The diagnostic constructs the existing cache format with saved connection
fingerprints, rejects configuration changes during discovery and builds the
existing trusted Policy registry and bounded selection. It accepts no external
schema or metadata file. Only a unique eligible original tool named exactly
`dailyroll_list_profiles` is selected; its canonical identifier and full trusted
definition come from the registry. Multiple matches fail closed.

Use `--server-id '<exact saved server ID>'` to limit discovery to one enabled
saved server, or `--canonical-name '<exact canonical identifier>'` to constrain
the exact discovered match. Neither option permits guessed identity resolution.
Without a server filter, every enabled saved server is enumerated; any failed
enumeration rejects the case before model I/O rather than using a partial cache.

Each command runs only its chosen case and makes one model inference after
successful discovery/selection. D's `--task` must be the task passed to production
`propose`, without the `Execute MCP tool ...:` prefix. The example above matches
the profile-listing acceptance task. No UI hook or normal application behavior
is changed. Missing, stale, ambiguous or ineligible metadata fails before model
I/O. Ctrl-C cancels the diagnostic-local context; blocking model I/O is not
claimed to be cooperatively interrupted by that context.

Exactly one model request is sent for a supported, fully specified case;
unsupported Ollama named choice or unavailable prerequisites send none. The
existing 90-second timeout, TLS/authentication conventions, redirect refusal
and bounded response read remain. HTTP error bodies and provider content are
never displayed. Token usage and completion status are observations, not proof
of MCP execution or application success. No cases or checks were run during
this implementation-only increment.
