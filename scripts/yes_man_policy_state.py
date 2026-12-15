"""Request-local Policy stage bookkeeping; no invocation or persistence."""
from copy import deepcopy
import json
import threading
import time
from uuid import uuid4

from yes_man_execution_mode import POLICY
from yes_man_llm_policy import ROLES, _ID
from yes_man_request import RequestContext, RequestCancelled
from yes_man_policy_operation_ledger import _OperationLedger
from yes_man_policy_budget import MODEL_REQUEST_BUDGET

# Compatibility name retained for callers that inspect the state ceiling.
MAX_MODEL_REQUESTS=MODEL_REQUEST_BUDGET


def _output_snapshot(output):
    """Accept JSON stage data, never connection/configuration containers.

    Trusted callers must supply only stage results, never secrets in free text.
    This structural guard is not a credential detector or content redactor.
    """
    forbidden={'connection','connections','config','configuration','api_key','bearer_token',
               'authorization','credentials','password','headers','env','endpoint','url'}
    def check(value):
        if type(value) is dict:
            for key,item in value.items():
                if type(key) is not str or key.lower() in forbidden: raise ValueError
                check(item)
        elif type(value) is list:
            for item in value: check(item)
        elif value is not None and type(value) not in (str,bool,int,float): raise ValueError
    try:
        if type(output) is not dict: raise ValueError
        check(output)
        encoded=json.dumps(output,ensure_ascii=True,allow_nan=False)
        if len(encoded)>4*1024*1024: raise ValueError
        return json.loads(encoded)
    except Exception:
        raise ValueError('Invalid or unsafe Policy stage output.') from None


class PolicyRequestState:
    """Thread-safe state owned by one original Policy RequestContext.

    begin_stage(name, role, *, model_requests=0, discovery_requests=0,
    mcp_calls=0) atomically reserves independent budgets and returns a unique
    stage token. Discovery model work must reserve BOTH model and discovery
    costs. Reservations are never refunded, retried or replayed. A stage name
    may be used once; only one stage may be pending at a time.

    complete_stage(token, output) stores an owned JSON result; fail_stage(token)
    is terminal for this request. finish() marks the overall request completed.
    cancel() signals the original context. snapshot() returns owned bookkeeping
    and outputs, never the context or resolved connection configurations.
    Cancellation observed externally discards pending work. Completed results
    remain historical evidence, not permission to consume a late response.

    Output callers must whitelist data before passing it here; configuration
    containers are rejected, and credentials must never be embedded in text.
    This object performs no model/tool work and is not an authorization grant.
    """
    def __init__(self, policy_id, context, *, model_requests=MODEL_REQUEST_BUDGET,
                 discovery_requests=3, mcp_calls=8,
                 execution_target=None, single_operation_discovery=False):
        if (type(policy_id) is not str or _ID.fullmatch(policy_id) is None or
                not isinstance(context,RequestContext) or context.execution_mode!=POLICY):
            raise ValueError('A stable policy identity and Policy request context are required.')
        context.raise_if_cancelled()
        budgets={'model_requests':model_requests,'discovery_requests':discovery_requests,'mcp_calls':mcp_calls}
        if (any(type(value) is not int or value<0 for value in budgets.values()) or
                model_requests>MODEL_REQUEST_BUDGET):
            raise ValueError('Policy budgets must be nonnegative integers.')
        if execution_target is not None and (type(execution_target) is not str or not execution_target or mcp_calls!=1):
            raise ValueError('An explicit single-call target requires exactly one MCP reservation.')
        if (type(single_operation_discovery) is not bool or
                (single_operation_discovery and (execution_target is not None or mcp_calls!=1 or discovery_requests!=1))):
            raise ValueError('Single-operation discovery requires one unbound MCP call and one discovery request.')
        self._context=context
        self._lock=threading.RLock()
        self._policy_id=policy_id
        self._request_id=uuid4().hex
        self._remaining=budgets
        self._status='pending'
        self._stages=[]
        self._execution_target=execution_target
        self._single_operation_discovery=single_operation_discovery
        self._operations=_OperationLedger(self._request_id)
        self._continuation_contract=None

    @classmethod
    def for_bounded_continuation(cls,policy_id,context,*,workflow_timeout_seconds,enable_execution=False):
        """Bounded state; execution requires an explicit application opt-in.

        The default remains preparatory. The two-step entry point alone opts
        into guarded executable stages; original single-operation budgets stay
        unchanged. Reservations never replace authorization.
        """
        from yes_man_policy_continuation_gate import SEQUENTIAL_LIMITS, deadline_at
        if type(enable_execution) is not bool: raise ValueError('Invalid sequential execution opt-in.')
        deadline=deadline_at(time.monotonic(),workflow_timeout_seconds)
        state=cls(policy_id,context,model_requests=SEQUENTIAL_LIMITS['model_requests'],
                  discovery_requests=SEQUENTIAL_LIMITS['discovery_requests'],mcp_calls=SEQUENTIAL_LIMITS['mcp_calls'])
        state._continuation_contract={'limits':deepcopy(SEQUENTIAL_LIMITS),
            'deadline_monotonic':deadline,'terminal_decision':None,'execution_enabled':enable_execution}
        return state

    def reserve_continuation(self,operation_id,*,context,expected_snapshot):
        """Application-owned decision plus atomic, nonrefundable reservation.

        None proposes completion. A continue result burns one MCP allowance,
        one discovery and three model credits, recorded on the existing ledger.
        It is not a dispatch permit. No stage, model or tool is started here.
        """
        from yes_man_policy_continuation_gate import decide_continuation, OPERATION_COST
        with self._lock:
            if context is not self._context:
                return {'decision':'stop_invalid','reason':'request_owner_mismatch'}
            current=self.snapshot()
            if context.is_cancelled():
                return {'decision':'stop_cancelled','reason':'request_cancelled'}
            if expected_snapshot!=current:
                return {'decision':'stop_invalid','reason':'stale_request_snapshot'}
            decision=decide_continuation(current,operation_id,now=time.monotonic())
            if decision['decision']=='continue':
                from yes_man_policy_continuation_gate import operation_heads
                from yes_man_policy_source_eligibility import current_source_eligibility
                heads=operation_heads(current)
                proposed=next((row for row in heads if row['operation_id']==operation_id),None)
                if proposed is not None:
                    for source in heads:
                        if source['sequence']>=proposed['sequence'] or source['state']!='completed': continue
                        eligibility=current_source_eligibility(current,source)
                        if not eligibility['eligible']:
                            decision={'decision':'stop_evidence_unavailable','reason':eligibility['reason']}
                            if self._continuation_contract is not None:
                                self._continuation_contract['terminal_decision']=deepcopy(decision)
                            return decision
            if decision['decision']=='continue':
                try:
                    self._active(new_work=True)
                    record=self._operations.reserve_continuation(operation_id,OPERATION_COST)
                except RequestCancelled:
                    return {'decision':'stop_cancelled','reason':'request_cancelled'}
                except Exception:
                    if time.monotonic()>=self._continuation_contract['deadline_monotonic']:
                        decision={'decision':'stop_deadline_expired','reason':'workflow_deadline_expired'}
                        self._continuation_contract['terminal_decision']=deepcopy(decision)
                        return decision
                    return {'decision':'stop_invalid','reason':'reservation_rejected'}
                # Ledger append can reject before this point. Once appended,
                # all costs are burned under the same lock, with no refund API.
                for key,cost in OPERATION_COST.items(): self._remaining[key]-=cost
                return dict(decision,request_id=self._request_id,operation_id=operation_id,
                            reservation=deepcopy(record['continuation_reservation']))
            if self._continuation_contract is not None and decision['decision']!='stop_invalid':
                self._continuation_contract['terminal_decision']=deepcopy(decision)
            return decision

    def create_operation(self, *, expected_snapshot, dependencies=None, operation_id=None):
        """Append a planned identity only; no reservation, scheduling or authority.

        dependencies are {operation_id, result_json_pointer} references to
        preceding ledger operations. Values are not extracted or bound here.
        The original context and full owned snapshot guard every ledger write.
        """
        with self._lock:
            self._active(new_work=True)
            try:
                if expected_snapshot!=self.snapshot(): raise ValueError
                return self._operations.create(dependencies,operation_id)
            except Exception:
                raise ValueError('Policy operation creation is invalid, duplicate, stale, or exceeds its state limit.') from None

    def transition_operation(self, operation_id, transition, details, *, expected_snapshot):
        """Append one deterministic bookkeeping transition; never call a tool.

        reserve references an EXISTING single-call stage budget. bind references
        its preceding discovery mapping/receipt/schema. prepare/submit correlate
        private preparation/invocation IDs only. complete references a retained
        stage outcome/evidence, without copying result bodies. skip/not_attempted
        require fixed application reason categories. Completed heads are sealed.
        Dependencies require the separate deterministic validation API; a ledger
        verdict still cannot authorize or dispatch an operation.
        """
        with self._lock:
            self._active(new_work=transition not in ('complete','skip','not_attempted'))
            try:
                current=self.snapshot()
                if expected_snapshot!=current: raise ValueError
                return self._operations.transition(current,operation_id,transition,details)
            except Exception:
                raise ValueError('Policy operation transition is invalid, stale, terminal, or exceeds its state limit.') from None

    def validate_operation_dependencies(self,operation_id,bindings,proposed_arguments,*,
                                        session,canonical_name,current_discovery_metadata,
                                        context,expected_snapshot):
        """Validate exact retained observations and append a one-shot verdict.

        The session owns the trusted schema catalog. Returned arguments and
        projection are private caller data; only digests/references enter the
        ledger. This neither binds an executable preparation nor grants access.
        """
        from yes_man_policy_continuation_gate import operation_heads
        from yes_man_policy_dependencies import validate_dependencies
        from yes_man_policy_discovery import PolicyDiscoverySession
        from yes_man_policy_tool_registry import build_policy_tool_registry, select_policy_tools
        from yes_man_llm_policy_resolver import resolve_selected_roles
        def rejected(reason): return {'status':'rejected','reason':reason}
        with self._lock:
            if context is not self._context: return rejected('request_owner_mismatch')
            self._active(new_work=True)
            current=self.snapshot()
            if expected_snapshot!=current: return rejected('stale_request_snapshot')
            operation=next((row for row in operation_heads(current) if row['operation_id']==operation_id),None)
            executable=(self._continuation_contract is not None and
                        self._continuation_contract.get('execution_enabled') is True)
            allowed=('planned','bound') if executable else ('planned',)
            if (operation is None or operation['state'] not in allowed or not operation['dependencies'] or
                    operation['dependency_validation']!='unvalidated' or operation['dependency_check'] is not None):
                return rejected('dependent_operation_invalid_or_already_checked')
            pending=[stage for stage in self._stages if stage['status']=='pending']
            if pending and not (executable and len(pending)==1 and operation['state']=='bound' and
                    pending[0]['id']==operation['stage_id'] and pending[0].get('operation_id')==operation_id):
                return rejected('stage_pending')
            check={'status':'rejected','reason':'trusted_selection_unavailable','proof':None}
            result=rejected(check['reason'])
            acquired=False
            try:
                if not isinstance(session,PolicyDiscoverySession) or session._context is not context: raise ValueError
                # Existing session code takes its lock before reading state.
                # Never wait for that lock while holding the state lock.
                acquired=session._lock.acquire(blocking=False)
                if not acquired: return rejected('discovery_session_busy')
                if session._policy['policy_id']!=self._policy_id: raise ValueError
                resolved=resolve_selected_roles(expected_revision=session._policy['revision'],
                    expected_policy_revision=session._policy['policy_revision'],
                    expected_selection_revision=session._policy['selection_revision'])
                if resolved['policy_id']!=self._policy_id: raise ValueError
                del resolved
                registry=build_policy_tool_registry(current_discovery_metadata)
                if registry!=session._registry: raise ValueError
                selection=select_policy_tools(registry,[canonical_name],limit=1)
                definition=selection['definitions'][0]
                from yes_man_policy_source_eligibility import current_source_eligibility
                for dependency in operation['dependencies']:
                    source=next(row for row in operation_heads(current) if row['operation_id']==dependency['operation_id'])
                    eligibility=current_source_eligibility(current,source)
                    if not eligibility['eligible']:
                        check={'status':'rejected','reason':eligibility['reason'],'proof':None}
                        result=rejected(eligibility['reason'])
                        raise ValueError
                check,result=validate_dependencies(current,operation_id,bindings,proposed_arguments,
                                                   definition,registry['configuration_token'])
            except RequestCancelled:
                raise
            except Exception:
                pass  # Keep fixed rejection, never configuration/exception text.
            finally:
                if acquired: session._lock.release()
            self._active(new_work=True)
            if current!=self.snapshot(): return rejected('stale_request_snapshot')
            try: record=self._operations.record_dependency_check(operation_id,check)
            except ValueError: return rejected('dependency_ledger_capacity_or_state_invalid')
            return dict(result,operation_id=operation_id,validation_revision=record['revision'])

    def bind_discovered_execution_target(self, canonical_name, *, expected_snapshot):
        """Bind once after a single completed discovery selection; no authority.

        The existing session receipt/handoff must still prove this metadata and
        current eligibility before preparation or authorization can proceed.
        """
        with self._lock:
            self._active()
            if expected_snapshot!=self.snapshot(): raise ValueError('Policy target selection is stale.')
            stage=self._stages[-1] if self._stages else None
            if (not self._single_operation_discovery or self._execution_target is not None or
                    len(self._stages)!=1 or stage['role']!='tool_discovery' or stage['status']!='completed' or
                    self._remaining['mcp_calls']!=1 or type(canonical_name) is not str or
                    stage['costs']!={'model_requests':1,'discovery_requests':1,'mcp_calls':0}):
                raise ValueError('Policy target cannot be bound.')
            output=stage.get('output')
            if (type(output) is not dict or set(output)!={'tool_mapping','execution_authorized','advisory_only'} or
                    output['execution_authorized'] is not False or output['advisory_only'] is not True):
                raise ValueError('Policy discovery evidence is invalid.')
            mapping=output['tool_mapping']
            if type(mapping) is not dict or list(mapping)!=[canonical_name]:
                raise ValueError('Policy discovery must select exactly one tool.')
            self._execution_target=canonical_name

    def check_sequential_dispatch(self,stage_id,preparation_id,canonical_name,arguments,definition):
        """Restrictive recheck only; the existing coordinator still authorizes."""
        with self._lock:
            if self._continuation_contract is None: return
            self._active(new_work=True)
            if self._continuation_contract.get('execution_enabled') is not True:
                raise ValueError('Sequential dispatch is disabled.')
            from yes_man_policy_continuation_gate import operation_heads
            from yes_man_policy_dependencies import checked_dependency_receipt, _digest
            snapshot=self.snapshot()
            stage=self._pending(stage_id)
            operation=next((row for row in operation_heads(snapshot)
                            if row['operation_id']==stage.get('operation_id')),None)
            if (operation is None or operation['state']!='submitted' or
                    operation['stage_id']!=stage_id or operation['preparation_id']!=preparation_id or
                    operation['execution_target']!=canonical_name or stage['costs']['mcp_calls']!=1 or
                    operation['continuation_reservation'] is None):
                raise ValueError('Sequential dispatch ownership is invalid.')
            if operation['dependencies']:
                from yes_man_policy_source_eligibility import current_source_eligibility
                for dependency in operation['dependencies']:
                    source=next(row for row in operation_heads(snapshot) if row['operation_id']==dependency['operation_id'])
                    if not current_source_eligibility(snapshot,source)['eligible']:
                        raise ValueError('Sequential source definition or classification is unavailable.')
                if operation['dependency_validation']!='validated' or not checked_dependency_receipt(snapshot,operation):
                    raise ValueError('Sequential dependencies are not validated.')
                proof=operation['dependency_check']['proof']
                if (proof['target']['canonical_name']!=canonical_name or
                        proof['target']['definition_sha256']!=_digest(definition) or
                        proof['arguments_sha256']!=_digest(arguments)):
                    raise ValueError('Sequential preparation differs from validated dependencies.')
            elif operation['sequence']!=1 or operation['dependency_validation']!='not_required':
                raise ValueError('A later operation requires validated dependencies.')
            self._active(new_work=True)

    def retain_sequence_outcome(self,outcome):
        """One immutable coordinator observation, even after request termination.

        Reporting-only: cannot reserve work, reopen a stage or clear cleanup.
        Full raw result is redacted once into the existing stage evidence slot.
        """
        with self._lock:
            if self._continuation_contract is None or self._continuation_contract.get('execution_enabled') is not True:
                return None
            self._observe_cancellation()
            from yes_man_policy_sequence_report import retained_outcome
            call=retained_outcome(outcome)
            if call['request_id']!=self._request_id: raise ValueError('Sequence outcome ownership mismatch.')
            operation=next((row for row in self._operations._heads() if row['stage_id']==call['stage_id']),None)
            if operation is None or operation['preparation_id']!=call['preparation_id'] or not operation['submitted']:
                raise ValueError('Sequence outcome correlation mismatch.')
            stage=next(row for row in self._stages if row['id']==call['stage_id'])
            owned=_output_snapshot({'mcp_outcomes':[call]})
            if stage.get('output') is not None:
                if stage['output']!=owned: raise ValueError('Retained sequence outcome cannot be overwritten.')
                return deepcopy(stage['output']['mcp_outcomes'][0])
            candidate=self.snapshot()
            target=next(row for row in candidate['stages'] if row['id']==stage['id'])
            target['output']=owned
            self._operations.observe_outcome(candidate,operation['operation_id'])
            stage['output']=owned
            return deepcopy(call)

    def stop_sequence(self,*,cancelled=False):
        """Seal future work while preserving every retained stage/outcome."""
        with self._lock:
            if self._continuation_contract is None or self._continuation_contract.get('execution_enabled') is not True:
                raise ValueError('An explicitly enabled sequence is required.')
            self._observe_cancellation()
            reason='user_cancelled' if cancelled or self._context.is_cancelled() else 'request_failed'
            if self._status=='pending':
                self._status='cancelled' if reason=='user_cancelled' else 'failed'
                if self._stages and self._stages[-1]['status']=='pending':
                    self._stages[-1]['status']=self._status
            self._operations.terminate(reason)
            return self.snapshot()

    def _observe_cancellation(self):
        if self._context.is_cancelled() and self._status=='pending':
            self._status='cancelled'
            if self._stages and self._stages[-1]['status']=='pending':
                self._stages[-1]['status']='cancelled'
            self._operations.terminate('user_cancelled')

    def _active(self,*,new_work=False):
        self._observe_cancellation()
        self._context.raise_if_cancelled()
        if self._status!='pending': raise ValueError('Policy request is terminal.')
        if new_work and self._continuation_contract is not None:
            if time.monotonic()>=self._continuation_contract['deadline_monotonic']:
                raise ValueError('Policy workflow deadline expired. No new work is permitted.')
            if self._continuation_contract['terminal_decision'] is not None:
                raise ValueError('Policy continuation has stopped. No new work is permitted.')

    def _pending(self, token):
        self._active()
        if (type(token) is not str or not self._stages or
                self._stages[-1]['id']!=token or self._stages[-1]['status']!='pending'):
            raise ValueError('Policy stage is unknown or already resolved.')
        return self._stages[-1]

    def begin_stage(self, name, role, *, model_requests=0, discovery_requests=0, mcp_calls=0,
                    expected_snapshot=None, operation_id=None):
        with self._lock:
            self._active(new_work=True)
            if expected_snapshot is not None and expected_snapshot!=self.snapshot():
                raise ValueError('Policy stage plan is stale.')
            if (type(name) is not str or not name.strip() or len(name)>128 or not name.isprintable() or
                    type(role) is not str or role not in ('default',*ROLES)):
                raise ValueError('Invalid Policy stage or role.')
            if any(stage['name']==name or stage['status']=='pending' for stage in self._stages):
                raise ValueError('Policy stage is pending or cannot be replayed.')
            costs={'model_requests':model_requests,'discovery_requests':discovery_requests,'mcp_calls':mcp_calls}
            if role=='routing' and (
                    costs!={'model_requests':1,'discovery_requests':0,'mcp_calls':0} or
                    operation_id is not None or self._stages or self._execution_target is not None or
                    self._single_operation_discovery or self._operations._latest):
                raise ValueError('Routing requires one initial, non-executable model reservation.')
            allowance=self._remaining
            prepaid=False
            if self._continuation_contract is not None:
                executable=self._continuation_contract.get('execution_enabled') is True
                if expected_snapshot is None or (mcp_calls!=0 and not
                        (executable and operation_id is not None and role=='tool_execution' and mcp_calls==1)):
                    raise ValueError('Sequential execution integration is unavailable; executable MCP stages remain disabled.')
                if operation_id is not None:
                    from yes_man_policy_continuation_gate import operation_heads
                    record=next((row for row in operation_heads(self.snapshot()) if row['operation_id']==operation_id),None)
                    if record is None or not (record['state']=='workflow_reserved' or
                            (executable and role=='reasoning' and record['state']=='completed')):
                        raise ValueError('A current operation reservation is required.')
                    allowance=dict(record['continuation_reservation']['costs'])
                    for prior in self._stages:
                        if prior.get('operation_id')==operation_id:
                            for key,cost in prior['costs'].items(): allowance[key]-=cost
                    prepaid=True
                elif role not in ('routing','reasoning','personality') or discovery_requests!=0:
                    raise ValueError('Tool stages require an operation reservation.')
                if model_requests!=1 or discovery_requests!=int(role=='tool_discovery'):
                    raise ValueError('Sequential model stages require their exact reserved costs.')
            elif operation_id is not None:
                raise ValueError('Operation stage credits require the opt-in continuation contract.')
            if any(type(value) is not int or value<0 or value>allowance[key] for key,value in costs.items()):
                raise ValueError('Policy stage exceeds its remaining execution budget.')
            token=uuid4().hex
            if not prepaid:
                for key,value in costs.items(): self._remaining[key]-=value
            stage={'id':token,'name':name,'role':role,'status':'pending','costs':costs}
            if operation_id is not None: stage['operation_id']=operation_id
            self._stages.append(stage)
            return token

    def complete_stage(self, token, output):
        with self._lock:
            stage=self._pending(token)
            owned=_output_snapshot(output)
            if (self._continuation_contract is not None and stage.get('output') is not None and
                    stage['output']!=owned):
                raise ValueError('Retained sequence stage evidence cannot be overwritten.')
            self._active()
            stage.update(status='completed',output=owned)

    def claim_model_stage(self, token, *, expected_snapshot):
        """Burn one already-budgeted Routing, reasoning, or final model invocation."""
        with self._lock:
            self._active(new_work=True)
            stage=self._pending(token)
            if expected_snapshot!=self.snapshot(): raise ValueError('Policy model stage is stale.')
            if (stage['role'] not in ('routing','reasoning','personality') or stage['costs']['model_requests']!=1 or
                    stage.get('model_invocation_claimed')):
                raise ValueError('Policy model stage is not reserved or was already invoked.')
            stage['model_invocation_claimed']=True

    def fail_stage(self, token):
        with self._lock:
            self._pending(token)['status']='failed'
            self._status='failed'
            self._operations.terminate('request_failed')

    def claim_tool_proposal_stage(self, token, *, expected_snapshot):
        """Burn one model-only proposal stage; zero tool execution capacity."""
        with self._lock:
            self._active(new_work=True)
            stage=self._pending(token)
            if (expected_snapshot!=self.snapshot() or stage['role']!='tool_execution' or
                    stage['costs']['model_requests']!=1 or stage['costs']['mcp_calls']!=0 or
                    stage.get('model_invocation_claimed')):
                raise ValueError('Policy tool proposal stage is stale, unreserved, or already used.')
            stage['model_invocation_claimed']=True

    def claim_single_call_model(self, token, *, expected_snapshot, canonical_name):
        with self._lock:
            self._active(new_work=True)
            stage=self._pending(token)
            if (expected_snapshot!=self.snapshot() or self.snapshot()['execution_target']!=canonical_name or
                    stage['role']!='tool_execution' or stage['costs']['model_requests']!=1 or
                    stage['costs']['mcp_calls']!=1 or stage.get('model_invocation_claimed')):
                raise ValueError('Explicit single-call model stage is stale, unreserved or already used.')
            stage['model_invocation_claimed']=True

    def finish(self, *, expected_snapshot=None):
        with self._lock:
            self._active()
            if expected_snapshot is not None and expected_snapshot!=self.snapshot():
                raise ValueError('Policy completion plan is stale.')
            if not self._stages or self._stages[-1]['status']!='completed':
                raise ValueError('Policy request has no completed final stage.')
            if not self._operations.all_terminal():
                raise ValueError('Policy operations are pending or unresolved.')
            self._status='completed'

    def cancel(self):
        with self._lock:
            if self._status!='pending': return
            self._context.cancel()
            self._observe_cancellation()

    def snapshot(self):
        with self._lock:
            self._observe_cancellation()
            target=self._execution_target
            if self._continuation_contract is not None and self._stages:
                operation_id=self._stages[-1].get('operation_id')
                if operation_id is not None:
                    heads=self._operations._heads()
                    operation=next((row for row in heads if row['operation_id']==operation_id),None)
                    if operation is not None: target=operation['execution_target']
            return deepcopy({'policy_id':self._policy_id,'request_id':self._request_id,
                             'execution_target':target,
                             'single_operation_discovery':self._single_operation_discovery,
                             'status':self._status,'remaining':self._remaining,
                             'current_stage':self._stages[-1]['id'] if self._stages else None,
                             'assigned_role':self._stages[-1]['role'] if self._stages else None,
                             'operation_ledger':self._operations.snapshot(),
                             'continuation_contract':self._continuation_contract,
                             'stages':self._stages})

    def uses_context(self, context):
        """Identity comparison only; never expose or replace the owned context."""
        return context is self._context
