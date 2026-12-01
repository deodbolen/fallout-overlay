"""Small, display-only Markdown renderer; emits text and styles, never escapes."""
import re
import unicodedata
from text_entry import cells

BOLD, ITALIC, CODE, HEADING = 1, 2, 4, 8


class DisplayLine(str):
    def __new__(cls, text, role, runs=(), label=False):
        line = super().__new__(cls, text)
        line.role, line.runs, line.label = role, tuple(runs), label
        return line


def safe_text(text):
    """Keep Unicode text, replacing terminal controls and bidi override controls."""
    return ''.join('?' if unicodedata.category(char) in ('Cc', 'Cs') or
                   '\u202a' <= char <= '\u202e' or '\u2066' <= char <= '\u2069' else char
                   for char in text.expandtabs(4))


def _inline(text):
    segments, stack = [], []
    active = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char == '\\' and index + 1 < len(text) and text[index + 1] in '\\*`#':
            segments.append([text[index + 1], active])
            index += 2
        elif char == '`':
            count = len(text[index:]) - len(text[index:].lstrip('`'))
            delimiter = '`' * count
            end = text.find(delimiter, index + count)
            if end < 0:
                segments.append([delimiter, active]); index += count
            else:
                segments.append([text[index + count:end], active | CODE]); index = end + count
        elif char == '*':
            end = index
            while end < len(text) and text[end] == '*': end += 1
            remaining = end - index
            closes = index > 0 and not text[index - 1].isspace()
            opens = end < len(text) and not text[end].isspace()
            while remaining:
                if closes and stack and remaining >= stack[-1][0]:
                    size, position, flag = stack.pop()
                    segments[position][0] = ''
                    active &= ~flag
                    remaining -= size
                elif opens:
                    size = 2 if remaining >= 2 else 1
                    flag = BOLD if size == 2 else ITALIC
                    if active & flag:
                        segments.append(['*' * remaining, active]); break
                    stack.append((size, len(segments), flag))
                    segments.append(['*' * size, active])
                    active |= flag
                    remaining -= size
                else:
                    segments.append(['*' * remaining, active]); break
            index = end
        else:
            end = index + 1
            while end < len(text) and text[end] not in '\\`*': end += 1
            segments.append([text[index:end], active]); index = end
    # Unmatched markers stay literal and must not style the rest of the line.
    for _, position, flag in stack:
        for segment in segments[position:]: segment[1] &= ~flag
    visible = ''.join(segment[0] for segment in segments)
    flags = [style for segment, style in segments for _ in segment]
    return visible, flags


def _display(text, flags, role):
    runs = []
    start = 0
    for index in range(1, len(text) + 1):
        if index == len(text) or flags[index] != flags[start]:
            runs.append((text[start:index], flags[start]))
            start = index
    return DisplayLine(text, role, runs)


def _hard_wrap(text, flags, width, role):
    start, columns = 0, 0
    lines = []
    for index, char in enumerate(text):
        size = cells(char)
        if columns and columns + size > width:
            lines.append(_display(text[start:index], flags[start:index], role))
            start, columns = index, 0
        columns += size
    lines.append(_display(text[start:], flags[start:], role))
    return lines


def render_message(role, content, width, wrap):
    """Render one message at visible-cell width; source content is never mutated.

    Supports emphasis, inline code, ATX headings, lists, and fenced code blocks.
    Links/HTML are literal text. Code lines soft-wrap without removing whitespace.
    """
    width = max(1, width)
    label = {'user': 'YOU', 'assistant': 'YES MAN', 'error': 'ERROR',
             'tool': 'MCP TOOL', 'notice': 'SYSTEM'}.get(role, 'SYSTEM')
    lines = [DisplayLine(label, role, ((label, BOLD),), label=True)]
    fence = None
    for raw in content.splitlines():
        text = safe_text(raw)
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', text)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1] and not marker[2].strip():
                fence = None
            else:
                lines.extend(_hard_wrap(text, [CODE] * len(text), width, role))
            continue
        if marker:
            fence = (marker[1][0], len(marker[1]))
            continue
        heading = re.match(r'^ {0,3}#{1,6}[ \t]+(.*?)(?:\s+#+\s*)?$', text)
        if heading:
            text = heading[1]
        prefix_match = re.match(r'^(\s*(?:[-+*]|\d+[.)])\s+)', text)
        prefix = prefix_match[1] if prefix_match else re.match(r'^\s*', text)[0]
        body, flags = _inline(text[len(prefix):])
        if heading: flags = [flag | HEADING | BOLD for flag in flags]
        if cells(prefix) >= width:
            lines.extend(_hard_wrap(prefix + body, [0] * len(prefix) + flags, width, role))
            continue
        cursor = 0
        for index, part in enumerate(wrap(body, width - cells(prefix))):
            start = body.find(part, cursor)
            if start < 0: raise ValueError('Invalid wrapped display line.')
            padding = prefix if index == 0 else ' ' * cells(prefix)
            lines.append(_display(padding + part, [0] * len(padding) + flags[start:start + len(part)], role))
            cursor = start + len(part)
    lines.append(DisplayLine('', role))
    return lines
