"""Request-local Policy stage bookkeeping; no invocation or persistence."""
from copy import deepcopy
import json
import threading
from uuid import uuid4

from yes_man_execution_mode import POLICY
from yes_man_llm_policy import ROLES, _ID
from yes_man_request import RequestContext
from yes_man_policy_operation_ledger import _OperationLedger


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
    def __init__(self, policy_id, context, *, model_requests=6, discovery_requests=3, mcp_calls=8,
                 execution_target=None, single_operation_discovery=False):
        if (type(policy_id) is not str or _ID.fullmatch(policy_id) is None or
                not isinstance(context,RequestContext) or context.execution_mode!=POLICY):
            raise ValueError('A stable policy identity and Policy request context are required.')
        context.raise_if_cancelled()
        budgets={'model_requests':model_requests,'discovery_requests':discovery_requests,'mcp_calls':mcp_calls}
        if any(type(value) is not int or value<0 for value in budgets.values()):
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

    def create_operation(self, *, expected_snapshot, dependencies=None, operation_id=None):
        """Append a planned identity only; no reservation, scheduling or authority.

        dependencies are {operation_id, result_json_pointer} references to
        preceding ledger operations. Values are not extracted or bound here.
        The original context and full owned snapshot guard every ledger write.
        """
        with self._lock:
            self._active()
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
        Dependencies stay unvalidated and block submission in this increment.
        """
        with self._lock:
            self._active()
            try:
                current=self.snapshot()
                if expected_snapshot!=current: raise ValueError
                return self._operations.transition(current,operation_id,transition,details)
            except Exception:
                raise ValueError('Policy operation transition is invalid, stale, terminal, or exceeds its state limit.') from None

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

    def _observe_cancellation(self):
        if self._context.is_cancelled() and self._status=='pending':
            self._status='cancelled'
            if self._stages and self._stages[-1]['status']=='pending':
                self._stages[-1]['status']='cancelled'
            self._operations.terminate('user_cancelled')

    def _active(self):
        self._observe_cancellation()
        self._context.raise_if_cancelled()
        if self._status!='pending': raise ValueError('Policy request is terminal.')

    def _pending(self, token):
        self._active()
        if (type(token) is not str or not self._stages or
                self._stages[-1]['id']!=token or self._stages[-1]['status']!='pending'):
            raise ValueError('Policy stage is unknown or already resolved.')
        return self._stages[-1]

    def begin_stage(self, name, role, *, model_requests=0, discovery_requests=0, mcp_calls=0,
                    expected_snapshot=None):
        with self._lock:
            self._active()
            if expected_snapshot is not None and expected_snapshot!=self.snapshot():
                raise ValueError('Policy stage plan is stale.')
            if (type(name) is not str or not name.strip() or len(name)>128 or not name.isprintable() or
                    type(role) is not str or role not in ('default',*ROLES)):
                raise ValueError('Invalid Policy stage or role.')
            if any(stage['name']==name or stage['status']=='pending' for stage in self._stages):
                raise ValueError('Policy stage is pending or cannot be replayed.')
            costs={'model_requests':model_requests,'discovery_requests':discovery_requests,'mcp_calls':mcp_calls}
            if any(type(value) is not int or value<0 or value>self._remaining[key] for key,value in costs.items()):
                raise ValueError('Policy stage exceeds its remaining execution budget.')
            token=uuid4().hex
            for key,value in costs.items(): self._remaining[key]-=value
            self._stages.append({'id':token,'name':name,'role':role,'status':'pending','costs':costs})
            return token

    def complete_stage(self, token, output):
        with self._lock:
            stage=self._pending(token)
            owned=_output_snapshot(output)
            self._active()
            stage.update(status='completed',output=owned)

    def claim_model_stage(self, token, *, expected_snapshot):
        """Burn one already-budgeted reasoning/final model invocation, no I/O."""
        with self._lock:
            stage=self._pending(token)
            if expected_snapshot!=self.snapshot(): raise ValueError('Policy model stage is stale.')
            if (stage['role'] not in ('reasoning','personality') or stage['costs']['model_requests']!=1 or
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
            stage=self._pending(token)
            if (expected_snapshot!=self.snapshot() or stage['role']!='tool_execution' or
                    stage['costs']['model_requests']!=1 or stage['costs']['mcp_calls']!=0 or
                    stage.get('model_invocation_claimed')):
                raise ValueError('Policy tool proposal stage is stale, unreserved, or already used.')
            stage['model_invocation_claimed']=True

    def claim_single_call_model(self, token, *, expected_snapshot, canonical_name):
        with self._lock:
            stage=self._pending(token)
            if (expected_snapshot!=self.snapshot() or self._execution_target!=canonical_name or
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
            return deepcopy({'policy_id':self._policy_id,'request_id':self._request_id,
                             'execution_target':self._execution_target,
                             'single_operation_discovery':self._single_operation_discovery,
                             'status':self._status,'remaining':self._remaining,
                             'current_stage':self._stages[-1]['id'] if self._stages else None,
                             'assigned_role':self._stages[-1]['role'] if self._stages else None,
                             'operation_ledger':self._operations.snapshot(),
                             'stages':self._stages})

    def uses_context(self, context):
        """Identity comparison only; never expose or replace the owned context."""
        return context is self._context
