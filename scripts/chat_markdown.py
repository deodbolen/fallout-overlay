"""Small, display-only Markdown renderer; emits text and styles, never escapes."""
import re
import unicodedata
from text_entry import cells

BOLD, ITALIC, CODE, HEADING, STRIKE, LINK = 1, 2, 4, 8, 16, 32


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


def _link(text, start):
    """Recognize inline links with balanced destination parentheses; never emit OSC."""
    label_end = text.find('](', start + 1)
    if label_end < 0: return None
    depth, index = 1, label_end + 2
    destination_start = index
    while index < len(text):
        if text[index] == '\\':
            index += 2
            continue
        if text[index] == '(': depth += 1
        if text[index] == ')': depth -= 1
        if depth == 0:
            destination = text[destination_start:index]
            if not destination or any(char.isspace() for char in destination): return None
            return index + 1, text[start + 1:label_end], destination
        index += 1
    return None


def _table_cells(text):
    # Pipes inside code spans and escaped pipes are cell content, not separators.
    text = text.strip()
    if text.startswith('|'): text = text[1:]
    if text.endswith('|') and not text.endswith('\\|'): text = text[:-1]
    result, current, fence = [], [], 0
    index = 0
    while index < len(text):
        char = text[index]
        if char == '\\' and index + 1 < len(text):
            current.extend(text[index:index + 2]); index += 2; continue
        if char == '`':
            end = index + 1
            while end < len(text) and text[end] == '`': end += 1
            size = end - index
            fence = 0 if fence == size else size if not fence else fence
            current.append(text[index:end]); index = end; continue
        if char == '|' and not fence:
            result.append(''.join(current).strip()); current = []
        else: current.append(char)
        index += 1
    result.append(''.join(current).strip())
    return result


def _table(rows, alignment, width, role):
    parsed = [[_inline(cell) for cell in row] for row in rows]
    widths = [max(1, max(cells(row[col][0]) for row in parsed)) for col in range(len(alignment))]
    # Avoid illegible tiny columns: stacked cells retain headers and all content.
    if sum(min(size, 8) for size in widths) + 3 * (len(widths) - 1) > width:
        result = []
        for row in parsed[1:]:
            for col, (value, flags) in enumerate(row):
                header, header_flags = parsed[0][col]
                if not header:
                    header = 'Column ' + str(col + 1)
                    header_flags = [0] * len(header)
                text = header + ': ' + value
                styles = [flag | BOLD for flag in header_flags] + [0, 0] + flags
                result.extend(_hard_wrap(text, styles, width, role))
            result.append(DisplayLine('', role))
        if len(parsed) == 1:
            for text, flags in parsed[0]: result.extend(_hard_wrap(text, flags, width, role))
        return result
    available = width - 3 * (len(widths) - 1)
    if sum(widths) > available:
        natural = widths
        widths = [min(size, max(1, available // len(natural))) for size in natural]
        # Work is bounded by the viewport width, even for enormous cell values.
        remaining = available - sum(widths)
        while remaining:
            for col, size in enumerate(natural):
                if widths[col] < size:
                    widths[col] += 1
                    remaining -= 1
                    if not remaining: break
    result = []
    for row_index, row in enumerate(parsed):
        wrapped = [_hard_wrap(text, [flag | BOLD if row_index == 0 else flag for flag in flags], widths[col], role)
                   for col, (text, flags) in enumerate(row)]
        for line_index in range(max(map(len, wrapped))):
            text, styles = '', []
            for col, column in enumerate(wrapped):
                line = column[line_index] if line_index < len(column) else DisplayLine('', role)
                padding = widths[col] - cells(line)
                before = padding if alignment[col] == 'right' else padding // 2 if alignment[col] == 'center' else 0
                after = padding - before
                part = ' ' * before + str(line) + ' ' * after
                flags = [flag for fragment, flag in line.runs for _ in fragment]
                text += part; styles += [0] * before + flags + [0] * after
                if col < len(row) - 1: text += ' | '; styles += [0] * 3
            result.append(_display(text, styles, role))
        if row_index == 0:
            separator = '-+-'.join('-' * size for size in widths)
            result.append(_display(separator, [0] * len(separator), role))
    return result


def _inline(text):
    segments, stack = [], []
    active = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char == '\\' and index + 1 < len(text) and text[index + 1] in '\\*`#~[]|':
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
        elif text.startswith('~~', index) and text.find('~~', index + 2) > index + 2:
            end = text.find('~~', index + 2)
            visible, styles = _inline(text[index + 2:end])
            segments.extend([letter, style | active | STRIKE] for letter, style in zip(visible, styles))
            index = end + 2
        elif char == '[' and (link := _link(text, index)) is not None:
            end, label, destination = link
            visible, styles = _inline(label)
            segments.extend([letter, style | active | LINK] for letter, style in zip(visible, styles))
            segments.append([' (' + destination + ')', active | LINK])
            index = end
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
            while end < len(text) and text[end] not in '\\`*~[': end += 1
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

    Supports emphasis, links, tasks, tables, headings, lists, and fenced code.
    HTML stays literal. Code soft-wraps without removing whitespace.
    """
    width = max(1, width)
    label = {'user': 'YOU', 'assistant': 'YES MAN', 'error': 'ERROR',
             'tool': 'MCP TOOL', 'notice': 'SYSTEM'}.get(role, 'SYSTEM')
    lines = [DisplayLine(label, role, ((label, BOLD),), label=True)]
    fence = None
    source = [safe_text(raw) for raw in content.splitlines()]
    skip_until = 0
    for source_index, text in enumerate(source):
        if source_index < skip_until: continue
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
        if source_index + 1 < len(source) and '|' in text:
            headers = _table_cells(text)
            separators = _table_cells(source[source_index + 1])
            if len(headers) == len(separators) and all(re.fullmatch(r':?-{3,}:?', cell) for cell in separators):
                rows = [headers]
                end = source_index + 2
                while end < len(source) and '|' in source[end]:
                    row = _table_cells(source[end])
                    if len(row) != len(headers): break
                    rows.append(row); end += 1
                alignment = ['center' if cell.startswith(':') and cell.endswith(':') else
                             'right' if cell.endswith(':') else 'left' for cell in separators]
                lines.extend(_table(rows, alignment, width, role))
                skip_until = end
                continue
        # ASCII indicators work across VTE and limited terminal fonts.
        task = re.match(r'^(\s*(?:(?:[-+*]|\d+[.)])\s+)?)(\[[xX ]\])(?=\s|$)', text)
        if task:
            text = task[1] + ('[X]' if task[2][1].lower() == 'x' else '[ ]') + text[task.end():]
        heading = re.match(r'^ {0,3}#{1,6}[ \t]+(.*?)(?:\s+#+\s*)?$', text)
        if heading:
            text = heading[1]
        prefix_match = re.match(r'^(\s*(?:[-+*]|\d+[.)])\s+)', text)
        task_prefix = re.match(r'^(\s*(?:(?:[-+*]|\d+[.)])\s+)?\[[X ]\]\s+)', text)
        if task_prefix: prefix_match = task_prefix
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
