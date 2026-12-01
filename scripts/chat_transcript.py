"""Display-only Yes Man transcript with mutation-aware wrapped-line caching."""
from collections.abc import MutableSequence


class _Message(dict):
    def __init__(self, message, changed, index):
        super().__init__(message)
        self._changed = changed
        self._index = index
        self._layout_key = None
        self._lines = ()

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if key in ('role', 'content'):
            self._changed(self._index)

    def __delitem__(self, key):
        super().__delitem__(key)
        if key in ('role', 'content'):
            self._changed(self._index)

    def update(self, *args, **kwargs):
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def setdefault(self, key, default=None):
        if key not in self:
            self[key] = default
        return self[key]

    def pop(self, key, *default):
        if key in self:
            value = self[key]
            del self[key]
            return value
        return super().pop(key, *default)

    def popitem(self):
        key, value = super().popitem()
        if key in ('role', 'content'):
            self._changed(self._index)
        return key, value

    def clear(self):
        super().clear()
        self._changed(self._index)

    def __ior__(self, other):
        self.update(other)
        return self

    def wrapped(self, width, wrap):
        key = (self['role'], self['content'], width)
        if key != self._layout_key:
            lines = [{'user': 'YOU', 'assistant': 'YES MAN', 'error': 'ERROR',
                      'tool': 'MCP TOOL', 'notice': 'SYSTEM'}.get(self['role'], 'SYSTEM')]
            for line in self['content'].splitlines():
                lines.extend(wrap(line, width))
            lines.append('')
            self._lines = tuple(lines)
            self._layout_key = key
        return self._lines


class ChatTranscript(MutableSequence):
    """Own display messages and layout; unchanged redraws perform no history scan.

    Messages are copied into tracked dictionaries so in-place role/content edits
    invalidate layout. Appends preserve existing wrapped lines. Structural edits
    rebuild the affected flat suffix while reusing unchanged message layouts.
    Only one width is retained; history and scroll position are never truncated.
    """
    def __init__(self, messages=()):
        self._messages = [_Message(message, self._invalidate, index)
                          for index, message in enumerate(messages)]
        self._dirty = 0
        self._width = None
        self._lines = []
        self._starts = []

    def _invalidate(self, index):
        index = max(0, min(index, len(self)))
        self._dirty = index if self._dirty is None else min(index, self._dirty)

    def _reindex(self, start):
        for index in range(start, len(self)):
            self._messages[index]._index = index

    def __len__(self):
        return len(self._messages)

    def __getitem__(self, index):
        return self._messages[index]

    def __setitem__(self, index, value):
        if isinstance(index, slice):
            start, stop, step = index.indices(len(self))
            positions = range(start, stop, step)
            dirty = max(0, min(positions) if positions else start)
            self._messages[index] = [_Message(message, self._invalidate, 0) for message in value]
            self._reindex(dirty)
        else:
            dirty = index if index >= 0 else len(self) + index
            self._messages[index] = _Message(value, self._invalidate, dirty)
        self._invalidate(dirty)

    def __delitem__(self, index):
        if isinstance(index, slice):
            positions = range(*index.indices(len(self)))
            dirty = min(positions) if positions else len(self)
        else:
            dirty = index if index >= 0 else len(self) + index
        del self._messages[index]
        self._reindex(dirty)
        self._invalidate(dirty)

    def insert(self, index, value):
        index = max(0, min(index if index >= 0 else len(self) + index, len(self)))
        self._messages.insert(index, _Message(value, self._invalidate, index))
        self._reindex(index + 1)
        self._invalidate(index)

    def sync(self, messages):
        """Compatibility for plain-list callers; live chat uses tracked messages."""
        for index, message in enumerate(messages):
            if index == len(self):
                self.append(message)
            elif (self[index]['role'], self[index]['content']) != (message['role'], message['content']):
                self[index] = message
        if len(self) > len(messages):
            del self[len(messages):]

    def wrapped_lines(self, width, wrap):
        """Return a borrowed read-only layout list, with O(1) unchanged lookup."""
        width = max(1, width)
        if width != self._width:
            self._width = width
            self._dirty = 0
        if self._dirty is not None:
            start = self._dirty
            cut = self._starts[start] if start < len(self._starts) else len(self._lines)
            del self._lines[cut:]
            del self._starts[start:]
            for index in range(start, len(self)):
                self._starts.append(len(self._lines))
                self._lines.extend(self[index].wrapped(width, wrap))
            self._dirty = None
        return self._lines
