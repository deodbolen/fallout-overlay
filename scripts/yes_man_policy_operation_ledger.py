"""Bounded append-only operation bookkeeping; no scheduling or execution.

Owned exclusively by PolicyRequestState's lock. References to private receipts,
schemas and preparations are correlation, never proof of authorization. Bodies,
argument values, schemas, results and connection settings are not stored here.
"""
from copy import deepcopy
import json
import re
from uuid import uuid4

MAX_OPERATIONS=16
MAX_DEPENDENCIES=16
MAX_POINTER_CHARS=512
MAX_POINTER_SEGMENTS=32
MAX_EVENTS=128
MAX_LEDGER_BYTES=256*1024
_TERMINAL={'completed','denied','failed','cancelled','uncertain','skipped','not_attempted'}
_REASONS={'user_cancelled','request_failed','dependency_unavailable','dependency_rejected',
          'budget_exhausted','out_of_scope','unsupported_operation','not_required','request_finished'}


def _token(value):
    if type(value) is not str or re.fullmatch(r'[0-9a-f]{32}',value) is None: raise ValueError
    return value


def _outcome_fields(call,request_id,stage_id,preparation_id):
    """Validate coordinator metadata, never infer application success."""
    if (type(call) is not dict or call.get('request_id')!=request_id or
            call.get('stage_id')!=stage_id or call.get('preparation_id')!=preparation_id): raise ValueError
    status=call.get('status'); certainty=call.get('execution_certainty'); kind=call.get('response_kind')
    error=call.get('application_error'); app=call.get('application_status')
    if status not in ('success','denied','error','cancelled'): raise ValueError
    if certainty not in ('definitely_not_sent','confirmed_response','uncertain_send'): raise ValueError
    if kind not in (None,'result','jsonrpc_error') or (certainty=='confirmed_response')!=(kind is not None): raise ValueError
    if error is not None and (type(error) is not bool or kind!='result'): raise ValueError
    if app not in ('reported_error','no_mcp_error_reported','unknown'): raise ValueError
    if status=='denied' and certainty!='definitely_not_sent': raise ValueError
    if status=='success' and (certainty!='confirmed_response' or kind!='result'): raise ValueError
    if app=='no_mcp_error_reported' and (error is not False or kind!='result'): raise ValueError
    if app=='reported_error' and error is not True and kind!='jsonrpc_error': raise ValueError
    if 'mcp_status' in call:
        from yes_man_mcp_status import checked_mcp_status
        protocol=checked_mcp_status(call['mcp_status'])
        if certainty!='confirmed_response': raise ValueError
        if (kind=='jsonrpc_error')!=(protocol['tool_status']=='protocol_error'): raise ValueError
        expected={'omitted':None,'false':False,'true':True,'malformed':None}
        field=protocol['is_error_field']
        if field in expected and error is not expected[field]: raise ValueError
    label=call.get('operation_classification','unknown')
    if type(label) is not str or label not in ('read_only','modifying','unknown'): raise ValueError
    if 'definition_verification' in call:
        from yes_man_mcp_definition_continuity import checked_runtime_verification
        verified=checked_runtime_verification(call['definition_verification'])
        if verified['classification']['classification']!=label: raise ValueError
    elif label!='unknown': raise ValueError
    if 'cleanup_confirmed' in call and type(call['cleanup_confirmed']) is not bool: raise ValueError
    if call.get('cleanup_state') not in (None,'not_started','pending','complete'): raise ValueError
    if 'settlement' in call:
        from yes_man_mcp_settlement import checked_settlement
        checked_settlement(call,{'request_id':request_id,'stage_id':stage_id,'preparation_id':preparation_id})
    return {key:call[key] for key in ('execution_certainty','response_kind','application_error','application_status')}


def _classification_fields(call,reference,record):
    label=call.get('operation_classification','unknown')
    verification=call.get('definition_verification')
    if verification is None:
        if label!='unknown': raise ValueError
        return {'operation_classification':'unknown','classification_ref':None}
    from yes_man_mcp_definition_continuity import checked_runtime_verification
    verified=checked_runtime_verification(verification)
    binding=record['tool_mapping'][record['execution_target']]
    if (verified['model_tool_name']!=record['execution_target'] or
            verified['server_id']!=binding['server_id'] or verified['tool_name']!=binding['tool_name'] or
            verified['classification']['classification']!=label): raise ValueError
    return {'operation_classification':label,
            'classification_ref':dict(reference,field='definition_verification')}


def _pointer(value):
    # RFC 6901 pointer into the decoded redacted result_json document. No value
    # is extracted here; no wildcard, append or executable path language exists.
    if (type(value) is not str or len(value)>MAX_POINTER_CHARS or
            any(not char.isprintable() for char in value)): raise ValueError
    if value=='': return value
    if not value.startswith('/') or len(value.split('/'))-1>MAX_POINTER_SEGMENTS: raise ValueError
    for segment in value.split('/')[1:]:
        if segment in ('*','**','-') or re.search(r'~(?![01])',segment): raise ValueError
    return value


def _dependency_reference(dependency):
    if (type(dependency) is not dict or
            set(dependency) not in ({'operation_id','result_json_pointer'},
                                   {'operation_id','result_json_pointer','embedded_json_pointer'})):
        raise ValueError
    base=_pointer(dependency['result_json_pointer'])
    embedded=dependency.get('embedded_json_pointer')
    if 'embedded_json_pointer' in dependency:
        _pointer(embedded)
        if (len(base)+len(embedded)>MAX_POINTER_CHARS or
                base.count('/')+embedded.count('/')>MAX_POINTER_SEGMENTS): raise ValueError
    return (dependency['operation_id'],base,embedded)


class _OperationLedger:
    def __init__(self,request_id):
        self._request_id=request_id
        self._events=[]
        self._latest={}

    def snapshot(self):
        return deepcopy({'revision':len(self._events),'records':self._events})

    def _append(self,record):
        owned=deepcopy(record)
        diagnostic_previous=(self._events[self._latest[owned['operation_id']]].get('outcome_unresolved',False)
                             if owned['operation_id'] in self._latest else False)
        # Reserve space for cancellation/failure of every open head. Filling
        # the ledger must never prevent observing the original cancellation.
        heads={head['operation_id']:head for head in self._heads()}
        heads[owned['operation_id']]=owned
        terminal_reserve=[]
        for head in heads.values():
            opened=head['state'] not in _TERMINAL
            terminal=dict(head,revision=head['revision']+1,state='cancelled',
                          reason='dependency_unavailable',outcome_unresolved=head['submitted'])
            if head['submitted'] and head['outcome_ref'] is None:
                # Reserve both observation+completion, or termination+late
                # observation, before any invocation can be submitted.
                reference={'stage_id':head['stage_id'],'outcome_index':0}
                terminal.update(execution_certainty='definitely_not_sent',response_kind='jsonrpc_error',
                    application_status='no_mcp_error_reported',application_error=False,observed_status='cancelled',
                    outcome_ref=reference,evidence_ref=dict(reference,field='model_evidence'),
                    evidence_state='unavailable',invocation_id='0'*32)
                terminal.update(operation_classification='modifying',
                    classification_ref=dict(reference,field='definition_verification'))
                terminal['settlement_ref']=dict(reference,field='settlement')
                terminal_reserve.append(terminal)
                if opened: terminal_reserve.append(dict(terminal,revision=head['revision']+2))
            elif opened: terminal_reserve.append(terminal)
        projected=self._events+[owned]+terminal_reserve
        if len(projected)>MAX_EVENTS: raise ValueError
        encoded=json.dumps({'revision':len(projected),'records':projected},
                           ensure_ascii=True,allow_nan=False).encode('ascii')
        if len(encoded)>MAX_LEDGER_BYTES: raise ValueError
        self._events.append(owned)
        self._latest[owned['operation_id']]=len(self._events)-1
        if owned['outcome_unresolved'] or diagnostic_previous:
            from yes_man_mcp_response_diagnostics import continuity_event
            continuity_event('ledger_unresolved',
                ('retained' if diagnostic_previous else 'latched') if owned['outcome_unresolved'] else 'observed',
                'ledger_append',
                policy_request_id=self._request_id,operation_id=owned['operation_id'],
                stage_id=owned['stage_id'],preparation_id=owned['preparation_id'],
                outcome={'invocation_id':owned['invocation_id'],'status':owned['observed_status'],
                         'execution_certainty':owned['execution_certainty']},
                already_latched=diagnostic_previous,outcome_unresolved=owned['outcome_unresolved'],ledger_state=owned['state'])
        return deepcopy(owned)

    def _heads(self):
        return [self._events[index] for index in self._latest.values()]

    def create(self,dependencies=None,operation_id=None):
        if len(self._latest)>=MAX_OPERATIONS: raise ValueError
        identifier=operation_id if operation_id is not None else 'op_'+uuid4().hex
        if type(identifier) is not str or re.fullmatch(r'op_[0-9a-f]{32}',identifier) is None: raise ValueError
        if identifier in self._latest: raise ValueError
        dependencies=[] if dependencies is None else deepcopy(dependencies)
        if type(dependencies) is not list or len(dependencies)>MAX_DEPENDENCIES: raise ValueError
        seen=set()
        for dependency in dependencies:
            key=_dependency_reference(dependency)
            predecessor=dependency['operation_id']
            if type(predecessor) is not str or predecessor not in self._latest: raise ValueError
            if key in seen: raise ValueError
            seen.add(key)
        return self._append({'operation_id':identifier,'sequence':len(self._latest)+1,
            'request_id':self._request_id,'revision':1,'state':'planned',
            'execution_target':None,'tool_mapping':None,'discovery_ref':None,'schema_ref':None,
            'stage_id':None,'preparation_id':None,'invocation_id':None,
            'reservation_ref':None,'submitted':False,'completion_state':None,
            'continuation_reservation':None,
            'execution_certainty':None,'response_kind':None,'application_error':None,'application_status':None,
            'outcome_ref':None,'evidence_ref':None,'evidence_state':'not_available',
            'observed_status':None,
            'operation_classification':'unknown','classification_ref':None,
            'settlement_ref':None,
            'dependencies':dependencies,'dependency_validation':'unvalidated' if dependencies else 'not_required',
            'dependency_check':None,
            'reason':None,'outcome_unresolved':False})

    def transition(self,snapshot,operation_id,transition,details):
        if snapshot['request_id']!=self._request_id or type(operation_id) is not str: raise ValueError
        index=self._latest.get(operation_id)
        if index is None or type(details) is not dict: raise ValueError
        record=deepcopy(self._events[index])
        previous=record['state']
        if previous in _TERMINAL: raise ValueError
        record['revision']+=1
        stages=snapshot['stages']
        by_id={stage['id']:stage for stage in stages}
        if transition=='reserve':
            if previous not in ('planned','workflow_reserved') or set(details)!={'stage_id'}: raise ValueError
            # One existing stage reservation, one operation owner, no new cost.
            stage=by_id.get(details['stage_id'])
            if (stage is None or stage['id']!=snapshot['current_stage'] or stage['status']!='pending' or
                    stage['role']!='tool_execution' or stage['costs']['mcp_calls']!=1): raise ValueError
            for other in self._heads():
                if other['stage_id']==stage['id']: raise ValueError
                if other['sequence']<record['sequence'] and other['state'] not in _TERMINAL: raise ValueError
            record.update(state='reserved',stage_id=stage['id'],
                          reservation_ref={'stage_id':stage['id'],'mcp_calls':1})
        elif transition=='bind':
            if previous!='reserved' or set(details)!={'canonical_name','discovery_stage_id','discovery_id','schema_ref'}:
                raise ValueError
            stage=by_id.get(record['stage_id'])
            discovery=by_id.get(details['discovery_stage_id'])
            if (stage is None or stage['id']!=snapshot['current_stage'] or stage['status']!='pending' or
                    discovery is None or discovery['role']!='tool_discovery' or discovery['status']!='completed' or
                    stages.index(discovery)>=stages.index(stage)): raise ValueError
            name=details['canonical_name']
            mapping=discovery.get('output',{}).get('tool_mapping')
            if type(name) is not str or type(mapping) is not dict or name not in mapping: raise ValueError
            from yes_man_mcp_runtime import MCP_TOOL_ALIAS_PATTERN
            if re.fullmatch(MCP_TOOL_ALIAS_PATTERN,name) is None: raise ValueError
            if snapshot.get('execution_target') is not None and snapshot['execution_target']!=name: raise ValueError
            check=record.get('dependency_check')
            if record['dependency_validation']=='validated' and check['proof']['target']['canonical_name']!=name:
                raise ValueError
            binding=mapping[name]
            if type(binding) is not dict: raise ValueError
            server=binding.get('server_id'); tool=binding.get('tool_name')
            if (type(server) is not str or not server or len(server)>128 or not server.isprintable() or
                    type(tool) is not str or not tool or len(tool)>256 or not tool.isprintable()): raise ValueError
            receipt=_token(details['discovery_id'])
            schema={'discovery_id':receipt,'canonical_name':name}
            if details['schema_ref']!=schema: raise ValueError
            # Receipt existence/schema provenance still belongs to the existing
            # session handoff; this ledger can verify only its stage reference.
            record.update(state='bound',execution_target=name,
                tool_mapping={name:{'server_id':server,'tool_name':tool}},
                discovery_ref={'stage_id':discovery['id'],'discovery_id':receipt},schema_ref=schema)
        elif transition=='prepare':
            if previous!='bound' or set(details)!={'preparation_id'}: raise ValueError
            stage=by_id.get(record['stage_id'])
            if (stage is None or stage['id']!=snapshot['current_stage'] or stage['status']!='pending' or
                    stage.get('model_invocation_claimed') is not True): raise ValueError
            preparation=_token(details['preparation_id'])
            if any(other['preparation_id']==preparation for other in self._heads()): raise ValueError
            record.update(state='prepared',preparation_id=preparation)
        elif transition=='submit':
            if previous!='prepared' or set(details)!={'invocation_id'}: raise ValueError
            stage=by_id.get(record['stage_id'])
            if (stage is None or stage['id']!=snapshot['current_stage'] or stage['status']!='pending' or
                    record['dependency_validation'] not in ('not_required','validated')): raise ValueError
            invocation=details['invocation_id']
            if invocation is not None:
                _token(invocation)
                if any(other['invocation_id']==invocation for other in self._heads()): raise ValueError
            record.update(state='submitted',submitted=True,invocation_id=invocation,outcome_unresolved=True)
        elif transition=='complete':
            if previous!='submitted' or set(details)!={'outcome_index'}: raise ValueError
            stage=by_id.get(record['stage_id'])
            position=details['outcome_index']
            if stage is None or stage['status']!='completed' or type(position) is not int or position<0: raise ValueError
            calls=stage.get('output',{}).get('mcp_outcomes')
            if type(calls) is not list or position>=len(calls): raise ValueError
            call=calls[position]
            _outcome_fields(call,self._request_id,record['stage_id'],record['preparation_id'])
            if (type(call) is not dict or call.get('request_id')!=self._request_id or
                    call.get('stage_id')!=record['stage_id'] or call.get('preparation_id')!=record['preparation_id']):
                raise ValueError
            if record['invocation_id'] is not None and 'invocation_id' in call and call['invocation_id']!=record['invocation_id']:
                raise ValueError
            status=call.get('status'); certainty=call.get('execution_certainty'); kind=call.get('response_kind')
            error=call.get('application_error'); app=call.get('application_status')
            if status not in ('success','denied','error','cancelled'): raise ValueError
            if certainty not in ('definitely_not_sent','confirmed_response','uncertain_send'): raise ValueError
            if kind not in (None,'result','jsonrpc_error') or (certainty=='confirmed_response')!=(kind is not None): raise ValueError
            if error is not None and (type(error) is not bool or kind!='result'): raise ValueError
            if app not in ('reported_error','no_mcp_error_reported','unknown'): raise ValueError
            if status=='denied' and certainty!='definitely_not_sent': raise ValueError
            if status=='success' and (certainty!='confirmed_response' or kind!='result'): raise ValueError
            if app=='no_mcp_error_reported' and (error is not False or status!='success'): raise ValueError
            if app=='reported_error' and error is not True and kind!='jsonrpc_error': raise ValueError
            terminal=('uncertain' if certainty=='uncertain_send' else
                      {'success':'completed','denied':'denied','error':'failed','cancelled':'cancelled'}[status])
            reference={'stage_id':record['stage_id'],'outcome_index':position}
            record.update(_classification_fields(call,reference,record))
            from yes_man_mcp_settlement import checked_settlement
            try:
                checked_settlement(call)
                record['settlement_ref']=dict(reference,field='settlement')
            except ValueError: record['settlement_ref']=None
            evidence_ref=None; evidence_state='unavailable'
            if 'model_evidence' in call:
                from yes_man_policy_result_evidence import checked_result_evidence
                evidence=checked_result_evidence(call['model_evidence'])
                evidence_ref=dict(reference,field='model_evidence')
                evidence_state=evidence['completeness']
            record.update(state=terminal,completion_state=status,execution_certainty=certainty,response_kind=kind,
                application_error=error,application_status=app,outcome_ref=reference,
                evidence_ref=evidence_ref,evidence_state=evidence_state,
                outcome_unresolved=(record['settlement_ref'] is None or certainty=='uncertain_send' or
                    (certainty=='confirmed_response' and status!='success')))
            if record['invocation_id'] is None and call.get('invocation_id') is not None:
                invocation=_token(call['invocation_id'])
                if any(other['operation_id']!=operation_id and other['invocation_id']==invocation for other in self._heads()):
                    raise ValueError
                record['invocation_id']=invocation
        elif transition in ('skip','not_attempted'):
            if previous not in ('planned','workflow_reserved','reserved','bound','prepared') or set(details)!={'reason'}: raise ValueError
            if details['reason'] not in _REASONS: raise ValueError
            record.update(state='skipped' if transition=='skip' else 'not_attempted',reason=details['reason'])
        else: raise ValueError
        return self._append(record)

    def reserve_continuation(self,operation_id,costs):
        """Called only under the state's atomic continuation/budget guard."""
        index=self._latest.get(operation_id)
        if index is None: raise ValueError
        record=deepcopy(self._events[index])
        if record['state']!='planned' or record['continuation_reservation'] is not None: raise ValueError
        record.update(revision=record['revision']+1,state='workflow_reserved',
            continuation_reservation={'reservation_id':uuid4().hex,'costs':dict(costs)})
        return self._append(record)

    def record_dependency_check(self,operation_id,check):
        """Only the owning state's deterministic resolver supplies this verdict."""
        index=self._latest.get(operation_id)
        if index is None: raise ValueError
        record=deepcopy(self._events[index])
        if (record['state'] not in ('planned','bound') or record['dependency_validation']!='unvalidated' or
                record['dependency_check'] is not None or not record['dependencies']): raise ValueError
        if type(check) is not dict or set(check)!={'status','reason','proof'}: raise ValueError
        if check['status'] not in ('validated','rejected'): raise ValueError
        record.update(revision=record['revision']+1,dependency_validation=check['status'],dependency_check=deepcopy(check))
        return self._append(record)

    def terminate(self,reason):
        """Observe original request termination, retaining known outcome fields.

        No certainty is invented for a submitted operation without retained
        outcome evidence. Such records explicitly remain unresolved.
        """
        for head in list(self._heads()):
            if head['state'] in _TERMINAL: continue
            record=deepcopy(head)
            terminal=('not_attempted' if head['state']=='planned' else
                      'cancelled' if reason=='user_cancelled' else 'failed')
            no_send_settled=(head['execution_certainty']=='definitely_not_sent' and
                type(head['outcome_ref']) is dict and
                head.get('settlement_ref')==dict(head['outcome_ref'],field='settlement'))
            record.update(revision=head['revision']+1,state=terminal,
                          reason=reason,outcome_unresolved=head['submitted'] and not no_send_settled)
            self._append(record)

    def observe_outcome(self,snapshot,operation_id):
        """Append one immutable observation, including after failure/cancellation.

        Never reopen a terminal operation. Only correlated, confirmed cleanup
        of a definitely-not-sent attempt settles its unresolved flag. Prior
        records remain intact; later complete() still owns normal finalization.
        """
        index=self._latest.get(operation_id)
        if index is None: raise ValueError
        record=deepcopy(self._events[index])
        if not record['submitted'] or record['state'] not in ('submitted','failed','cancelled'): raise ValueError
        stage=next(row for row in snapshot['stages'] if row['id']==record['stage_id'])
        call=stage['output']['mcp_outcomes'][0]
        fields=_outcome_fields(call,self._request_id,record['stage_id'],record['preparation_id'])
        reference={'stage_id':stage['id'],'outcome_index':0}
        fields.update(_classification_fields(call,reference,record))
        from yes_man_mcp_settlement import checked_settlement, settled_without_send
        try:
            checked_settlement(call)
            fields['settlement_ref']=dict(reference,field='settlement')
        except ValueError: fields['settlement_ref']=None
        if record['outcome_ref'] is not None:
            if record['outcome_ref']!=reference or record['observed_status']!=call['status'] or any(
                    record[key]!=value for key,value in fields.items()): raise ValueError
            return deepcopy(record)
        from yes_man_policy_result_evidence import checked_result_evidence
        evidence=checked_result_evidence(call['model_evidence'])
        record.update(fields,revision=record['revision']+1,observed_status=call['status'],
            outcome_ref=reference,evidence_ref=dict(reference,field='model_evidence'),
            evidence_state=evidence['completeness'])
        if settled_without_send(call): record['outcome_unresolved']=False
        if call.get('invocation_id') is not None:
            invocation=_token(call['invocation_id'])
            if record['invocation_id'] is not None and record['invocation_id']!=invocation: raise ValueError
            if any(other['operation_id']!=operation_id and other['invocation_id']==invocation for other in self._heads()):
                raise ValueError
            record['invocation_id']=invocation
        return self._append(record)

    def all_terminal(self):
        return all(record['state'] in _TERMINAL and not record['outcome_unresolved'] for record in self._heads())
