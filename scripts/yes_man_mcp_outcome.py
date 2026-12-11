"""Secret-free MCP transport/dispatch evidence, never execution authorization."""
import threading


class McpRemoteError(RuntimeError):
    """A validated, ID-matched JSON-RPC error response; no remote message/data."""
    def __init__(self, code):
        super().__init__('MCP JSON-RPC request failed with error code '+str(code)+'.')


class McpResponseTimeout(TimeoutError):
    """A validated matching response arrived, but the request deadline expired."""
    def __init__(self, *, remote_error=False, application_error=None):
        super().__init__('MCP request timed out.')
        self.remote_error=remote_error
        self.application_error=application_error


class McpExecutionEvidence:
    """Single-invocation monotonic evidence owned by the authorized dispatcher.

    uncertain_send means tools/call was attempted, not proof bytes were sent.
    confirmed_response means a matching valid JSON-RPC result/error arrived,
    not that the application operation succeeded. No raw result is retained.
    """
    def __init__(self):
        self._lock=threading.Lock()
        self._claimed=False
        self._certainty='definitely_not_sent'
        self._response_kind=None
        self._application_error=None
        self._protocol_version=None
        self._mcp_status=None
        self._definition_verification=None
        self._cleanup_state='not_started'

    def _cleanup_finished(self,confirmed):
        with self._lock:
            self._cleanup_state='complete' if confirmed is True else 'pending'

    def _verified_definition(self,record):
        from copy import deepcopy
        with self._lock:
            if self._certainty!='definitely_not_sent': raise ValueError('Invalid definition evidence transition.')
            self._definition_verification=deepcopy(record)

    def _negotiated(self,version):
        from yes_man_mcp_status import SUPPORTED_VERSIONS
        with self._lock:
            if self._certainty!='definitely_not_sent': raise ValueError('Invalid MCP negotiation evidence transition.')
            self._protocol_version=version if type(version) is str and version in SUPPORTED_VERSIONS else None

    def _claim(self):
        with self._lock:
            if self._claimed: raise ValueError('MCP execution evidence is already in use.')
            self._claimed=True
            self._cleanup_state='pending'

    def _attempt(self):
        with self._lock:
            if not self._claimed or self._certainty!='definitely_not_sent':
                raise ValueError('MCP dispatch cannot be replayed.')
            self._certainty='uncertain_send'

    def _response(self, result=None, *, remote_error=False, result_available=True):
        with self._lock:
            if self._certainty!='uncertain_send': raise ValueError('Invalid MCP response evidence transition.')
            self._certainty='confirmed_response'
            self._response_kind='jsonrpc_error' if remote_error else 'result'
            if not remote_error and type(result) is dict and type(result.get('isError')) is bool:
                self._application_error=result['isError']
            from yes_man_mcp_status import classify_mcp_result
            self._mcp_status=classify_mcp_result(result,self._protocol_version,
                remote_error=remote_error,result_available=result_available)

    def snapshot(self):
        with self._lock:
            result={'execution_certainty':self._certainty,'response_kind':self._response_kind,
                    'application_error':self._application_error,'cleanup_state':self._cleanup_state}
            if self._mcp_status is not None: result['mcp_status']=dict(self._mcp_status)
            if self._definition_verification is not None:
                from copy import deepcopy
                result['definition_verification']=deepcopy(self._definition_verification)
            return result

    def _attach(self, error):
        # Metadata only; preserve legacy exception types/messages and never copy
        # transport errors, arguments, endpoints, results or credentials.
        error.execution_evidence=self.snapshot()
        return error
