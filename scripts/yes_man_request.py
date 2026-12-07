"""Thread-safe cooperative cancellation for a Yes Man request."""
import threading
from dataclasses import dataclass, field
from yes_man_execution_mode import STANDARD, validate_mode


class RequestCancelled(Exception):
    """The request has been explicitly cancelled."""


@dataclass(frozen=True, eq=False)
class RequestContext:
    """Identity-owned cancellation signal with an immutable execution-mode binding.

    The legacy no-argument constructor binds Standard. Storage is never read
    here: the submitting application supplies its once-resolved preference.
    Freezing the fields does not prevent signalling the owned Event.
    """
    execution_mode: str = STANDARD
    _cancelled: threading.Event = field(default_factory=threading.Event, init=False, repr=False)

    def __post_init__(self):
        validate_mode(self.execution_mode)

    def cancel(self):
        """Request cancellation; repeated calls are safe."""
        self._cancelled.set()

    def is_cancelled(self):
        return self._cancelled.is_set()

    def raise_if_cancelled(self):
        if self.is_cancelled():
            raise RequestCancelled('Request cancelled.')
