"""Explicit, exact-target, one-call Policy workflow; no autonomous chaining."""
from copy import deepcopy
import re
import threading

from yes_man_request import RequestContext, RequestCancelled
from yes_man_execution_mode import POLICY
from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
from yes_man_policy_state import PolicyRequestState
from yes_man_policy_continuation import PolicyModelContinuation
from yes_man_policy_planner import dispatch_next_stage
from yes_man_policy_discovery import PolicyDiscoverySession
from yes_man_policy_mcp_execution import PolicyMcpExecutionPreparation
from yes_man_policy_tool_registry import build_policy_tool_registry
from yes_man_mcp_terminal import policy_prepared_call
from yes_man_policy_result_evidence import prepare_result_evidence


def explicit_policy_operation(messages):
    """Application intent: Execute MCP tool <exact canonical name>: <task>.

    A declaration of intent is not saved permission or user approval. Unknown
    or malformed explicit targets reject; ordinary messages return None.
    """
    if type(messages) is not list or not messages: raise ValueError
    latest=messages[-1]
    if type(latest) is not dict or latest.get('role')!='user' or type(latest.get('content')) is not str: raise ValueError
    text=latest['content'].strip()
    prefix='execute mcp tool '
    if not text.casefold().startswith(prefix): return None
    target, separator, task=text[len(prefix):].partition(':')
    target=target.strip(); task=task.strip()
    if not separator or re.fullmatch(MCP_TOOL_ALIAS_PATTERN,target) is None or not task or len(task)>16384:
        raise ValueError('Use Execute MCP tool <exact canonical name>: <single operation>. No tool was executed.')
    return {'canonical_name':target,'task':task}


def natural_policy_operation(messages):
    """Bounded single-operation intent naming one enabled saved service.

    Exact saved server labels identify scope only, never a tool or permission.
    General discussion remains read-only chat. Action-shaped unsupported or
    ambiguous requests ask for clarification rather than entering reasoning.
    Model output cannot establish intent, and compound/ambiguous requests reject.
    """
    latest=messages[-1]
    text=latest['content'].strip()
    reads={'show','list','display','get','fetch','retrieve','read','inspect','check'}
    writes={'create','add','update','edit','rename','delete','remove','set','enable','disable','start','stop'}
    unsupported={'execute','run','deploy','install','uninstall','send','publish','upload','download',
                 'move','copy','transfer','schedule','restart','reboot','reset','replace','modify'}
    prefix=(r'(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+|'
            r'i\s+(?:want|need)\s+you\s+to\s+)?(?:please\s+)?')
    matched=re.match(prefix+r'(?P<verb>[a-z]+)\b\s+',text,re.IGNORECASE)
    if matched is None: return None
    verb=matched['verb'].casefold()
    if verb not in reads|writes|unsupported: return None
    if verb in unsupported:
        raise ValueError('That action wording is not supported by single-operation MCP routing. Request one explicit operation for a saved service. No tool was executed.')
    import mcp_servers
    servers=[mcp_servers.validate_server(row) for row in mcp_servers.load()['servers']]
    matches=[server for server in servers if
             re.search(r'(?<!\w)'+re.escape(server['name'])+r'(?!\w)',text,re.IGNORECASE)]
    if not matches:
        if verb in writes or re.search(r'(?i)\b(?:mcp|tools?|my)\b',text):
            raise ValueError('Name one enabled saved MCP service for the requested operation. No tool was executed.')
        return None
    if (len(matches)!=1 or not matches[0]['enabled'] or len(text)>1024 or
            any(not char.isprintable() for char in text) or
            re.search(r'[;|&]|[.!?]\s+\S',text) or
            re.search(r'(?i)\b(?:and|or|then|after|before|if|unless|without|not|never|instead|also)\b',text)):
        raise ValueError('Request one clear MCP operation for one enabled saved service, without compound or conditional actions. No tool was executed.')
    # Values stay in the original task, not application-generated arguments.
    # Discovery selects the tool; its schema and proposal determine arguments.
    pattern=(prefix+re.escape(verb)+r'\s+(?:me\s+)?(?:(?:my|the|a|an)\s+)?'+
             re.escape(matches[0]['name'])+r'\s+[\w][^\r\n]*')
    if re.fullmatch(pattern,text,re.IGNORECASE) is None:
        raise ValueError('Use one operation followed by the saved service and resource, with any required named values. No tool was executed.')
    tail=text[matched.end():]
    # Conservative refusal of multiple imperative verbs, even without a
    # conjunction. Ambiguous values are clarified, never automatically split.
    actions=reads|writes|unsupported
    if any(word.casefold() in actions for word in re.findall(r'\b[a-z]+\b',tail,re.IGNORECASE)):
        raise ValueError('The request may contain more than one operation. Clarify one action and its values. No tool was executed.')
    return {'natural_language':True,'server_id':matches[0]['id'],'task':text}


def run_single_policy_operation(messages, selected_policy, context, intent, discovery_metadata,
                                 approval_handler, execution_activity):
    """Worker-only fixed workflow, one reserved/submitted MCP call maximum.

    UI execution_activity must register unresolved ownership BEFORE submission;
    it receives started/settled events and never derives safety from tool names.
    Only the existing guarded coordinator authorizes and executes. Approval-only
    records are never used. Selected roles/revisions stay bound for this request.
    Raw tool data never goes to Personality: reasoning sees a bounded redacted
    untrusted rendering plus exact certainty/error metadata. Domain success is
    not inferred from transport success. Failed/uncertain operations terminate
    without model fallback, replay, retry or another tool call.
    """
    state=None; started=False; settled=False; observed=None
    diagnostic_lock=threading.Lock()
    current={'phase':'intent_validation','reason':'invalid_intent_or_worker'}
    phases={'intent_validation','registry_validation','initial_reasoning','tool_discovery',
            'stage_handoff','tool_proposal','schema_preparation','execution_submission',
            'approval','dispatcher_response','answer_continuation'}
    def mark(phase,reason):
        # Only application code calls this hook; no model text/exception data.
        if phase in phases and type(reason) is str and re.fullmatch(r'[a-z_]{1,64}',reason):
            with diagnostic_lock: current.update(phase=phase,reason=reason)
    def failure(evidence=None, *, cancelled=False):
        certainty='uncertain_send' if started else 'definitely_not_sent'
        if type(evidence) is dict and evidence.get('execution_certainty') in (
                'definitely_not_sent','uncertain_send','confirmed_response'):
            certainty=evidence['execution_certainty']
        with diagnostic_lock: detail=dict(current,execution_certainty=certainty)
        return result('cancelled' if cancelled else 'error',diagnostic=detail,
            error='Policy MCP operation '+('cancelled' if cancelled else 'failed')+
            ' [phase='+detail['phase']+'; reason='+detail['reason']+'; certainty='+certainty+
            ']. No retry was attempted.')
    def result(status,**fields):
        if state is not None: fields['request_id']=state.snapshot()['request_id']
        return dict(fields,status=status)
    if not isinstance(context,RequestContext): return failure()
    try:
        context.raise_if_cancelled()
        if context.execution_mode!=POLICY or threading.current_thread() is threading.main_thread(): raise ValueError
        if not callable(approval_handler) or not callable(execution_activity): raise ValueError
        expected=explicit_policy_operation(messages)
        natural=expected is None
        if natural: expected=natural_policy_operation(messages)
        if expected is None or expected!=intent: raise ValueError
        target=None if natural else expected['canonical_name']
        mark('registry_validation','target_unavailable_or_stale')
        registry=build_policy_tool_registry(discovery_metadata)
        if natural:
            if not any(tool['server_id']==expected['server_id'] for tool in registry['tools']): raise ValueError
        elif target not in registry['tool_mapping']: raise ValueError
        policy={key:deepcopy(selected_policy[key]) for key in
                ('policy_id','policy_revision','selection_revision','revision')}
        mark('stage_handoff','initial_operation_state_rejected')
        state=PolicyRequestState(policy['policy_id'],context,model_requests=6,discovery_requests=1,
                                 mcp_calls=1,execution_target=target,single_operation_discovery=natural)
        continuation=PolicyModelContinuation(state,policy,context,read_only=True)
        initial=state.snapshot()
        # Application intent fixes a single operation's scope. Natural-language
        # intent binds its exact target only after a single discovery selection.
        # No pre-execution factual answer is needed or fabricated. Reserve the
        # actual discovery stage through the guarded planner before model I/O.
        discovery_stage=dispatch_next_stage(state,{'request_id':initial['request_id'],
            'stage_id':None,'decision':'natural_operation' if natural else 'explicit_operation'})
        mark('tool_discovery','discovery_or_policy_rejected')
        session=PolicyDiscoverySession(context,discovery_metadata,limit=5,max_requests=1,selected_policy=policy)
        discovery_task=(expected['task'] if natural else
                        'Select the exact canonical tool '+target+' for this requested operation: '+expected['task'])
        discovered=session.discover(discovery_task,discovery_metadata,state=state)
        context.raise_if_cancelled()
        if discovered.get('status')!='success': raise ValueError
        mark('tool_discovery','requested_tool_not_selected')
        if natural:
            mark('tool_discovery','single_tool_selection_required')
            mapping=discovered['tool_mapping']
            if len(mapping)!=1: raise ValueError
            target=next(iter(mapping))
            selected=next(tool for tool in registry['tools'] if tool['canonical_name']==target)
            if selected['server_id']!=expected['server_id']: raise ValueError
        elif target not in discovered['tool_mapping']: raise ValueError
        mark('stage_handoff','handoff_or_budget_rejected')
        state.complete_stage(discovery_stage['stage_id'],{'tool_mapping':deepcopy(discovered['tool_mapping']),
                             'execution_authorized':False,'advisory_only':True})
        if natural:
            state.bind_discovered_execution_target(target,expected_snapshot=state.snapshot())
        handoff=session.handoff(state,discovered,discovery_metadata,mcp_calls=1,execution_target=target)
        owner=PolicyMcpExecutionPreparation(session,state,context)
        mark('tool_proposal','proposal_rejected')
        prepared=owner.propose(handoff,expected['task'],discovery_metadata,_single_execution=True,_diagnostics=mark)
        context.raise_if_cancelled()
        mark('execution_submission','submission_or_lifecycle_rejected')
        execution_activity('started',None)
        started=True
        execution=policy_prepared_call(owner,prepared,lambda:discovery_metadata,context,
                                       on_approval=approval_handler,_diagnostics=mark)
        # The guarded callback/bridge is the source of certainty, not phase.
        observed={key:execution.get(key) for key in ('execution_certainty','response_kind','application_error')}
        if execution.get('status')!='error': mark('dispatcher_response','response_correlation_rejected')
        if execution.get('request_id')!=initial['request_id'] or execution.get('stage_id')!=handoff['stage']['stage_id']:
            raise ValueError
        safe={key:execution[key] for key in ('status','execution_certainty','response_kind','application_error',
                'application_status','request_id','stage_id','preparation_id')}
        observed=deepcopy(safe)
        execution_activity('settled',execution)
        settled=True
        context.raise_if_cancelled()
        if execution.get('execution_certainty')=='uncertain_send' or execution.get('status')=='error':
            return failure(safe)
        if execution.get('status')=='cancelled': context.cancel(); raise RequestCancelled('Request cancelled.')
        if execution.get('status') not in ('success','denied'): raise ValueError
        mark('answer_continuation','result_summary_or_continuation_rejected')
        safe['model_evidence']=prepare_result_evidence(execution)
        safe['summary']=('Invocation denied. No tool was executed.' if execution['status']=='denied' else
            'MCP response received. Redacted result evidence is '+safe['model_evidence']['completeness']+
            '. Omitted or unavailable data is not an empty domain result. '
            'A response is not proof of business success.')
        execution_stage=handoff['stage']['stage_id']
        state.complete_stage(execution_stage,{'mcp_outcomes':[safe]})
        plan=continuation.reserve({'request_id':initial['request_id'],'stage_id':execution_stage,'decision':'need_reasoning'})
        answer=continuation.invoke(plan['stage_id'],messages)
        if answer.get('status')!='success':
            mark('answer_continuation',answer['reason'])
            raise ValueError
        plan=continuation.reserve({'request_id':initial['request_id'],'stage_id':plan['stage_id'],'decision':'answer'})
        answer=continuation.invoke(plan['stage_id'],messages)
        context.raise_if_cancelled()
        if answer.get('status')!='success' or state.snapshot()['status']!='completed': raise ValueError
        return result('success',text=answer['text'],factual_answer=answer['factual_answer'],execution=safe)
    except RequestCancelled as error:
        if started and not settled:
            execution_activity('settled',dict(getattr(error,'execution_evidence',{}),status='cancelled'))
        if state is not None: state.snapshot()
        return failure(observed if observed is not None else getattr(error,'execution_evidence',None),cancelled=True)
    except Exception as error:
        if started and not settled:
            execution_activity('settled',dict(getattr(error,'execution_evidence',{}),status='error'))
        if context.is_cancelled():
            return failure(observed if observed is not None else getattr(error,'execution_evidence',None),cancelled=True)
        if state is not None:
            snapshot=state.snapshot()
            if snapshot['status']=='pending' and snapshot['current_stage']:
                try: state.fail_stage(snapshot['current_stage'])
                except (ValueError,RequestCancelled): pass
        return failure(observed if observed is not None else getattr(error,'execution_evidence',None))
