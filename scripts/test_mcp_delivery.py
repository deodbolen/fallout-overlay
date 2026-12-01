"""MCP content/wire boundaries and real local-socket reads, without GTK/MCP."""
from copy import deepcopy
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest

from embedded_client import request
from mcp_delivery import (MCP_CONTENT_LIMIT, MCP_FRAME_LIMIT, DELIVERY_ERROR,
                          checked_outcome, encode_poll_response, read_response)
import yes_man


def result_at_size(size, char='x', ollama=False):
    payload = {'status': 'success', 'untrusted': True,
               'result': {'content': [{'type': 'text', 'text': ''}]}}
    empty = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    payload['result']['content'][0]['text'] = char * (size - len(empty.encode('utf-8')))
    content = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    if len(content.encode('utf-8')) != size:
        raise AssertionError('Fixture size mismatch.')
    identity = {'tool_name': 'mcp_' + 'a' * 52} if ollama else {'tool_call_id': 'call_1'}
    return {'ok': True, 'tool_message': {'role': 'tool', 'content': content, **identity}}


class McpDeliveryTests(unittest.TestCase):
    def round_trip(self, outcome):
        before = deepcopy(outcome)
        checked = checked_outcome(outcome)
        self.assertEqual(checked, before)
        frame = encode_poll_response({'done': True, 'outcome': checked})
        self.assertLessEqual(len(frame) - 1, MCP_FRAME_LIMIT)
        returned = read_response(io.BytesIO(frame), MCP_FRAME_LIMIT)
        self.assertEqual(returned, {'done': True, 'outcome': before})
        self.assertEqual(outcome, before)
        return frame

    def test_small_result(self):
        self.round_trip(result_at_size(1024))

    def test_content_just_below_and_exactly_at_limit(self):
        for size in (MCP_CONTENT_LIMIT - 1, MCP_CONTENT_LIMIT):
            for ollama in (False, True):
                with self.subTest(size=size, ollama=ollama):
                    self.round_trip(result_at_size(size, ollama=ollama))

    def test_content_over_limit_is_rejected_without_mutation(self):
        outcome = result_at_size(MCP_CONTENT_LIMIT + 1)
        before = deepcopy(outcome)
        self.assertEqual(checked_outcome(outcome), {'ok': False, 'error': DELIVERY_ERROR})
        self.assertEqual(outcome, before)

    def test_maximum_content_with_sixfold_ascii_escaping(self):
        outcome = result_at_size(MCP_CONTENT_LIMIT, char='\x7f')
        frame = self.round_trip(outcome)
        self.assertGreater(len(frame), 6 * MCP_CONTENT_LIMIT - 1024)

    def test_unicode_quotes_and_backslashes_are_not_changed(self):
        content = json.dumps({'status': 'success', 'untrusted': True, 'result': {
            'content': [{'type': 'text', 'text': ('é😀 "quoted" \\ path\n' * 10000)}]}}, ensure_ascii=False)
        self.round_trip({'ok': True, 'tool_message': {
            'role': 'tool', 'tool_call_id': 'call_unicode', 'content': content}})

    def test_wire_limit_includes_poll_envelope(self):
        empty = {'done': True, 'outcome': {'ok': False, 'error': ''}}
        overhead = len(encode_poll_response(empty)) - 1
        for size in (MCP_FRAME_LIMIT - 1, MCP_FRAME_LIMIT):
            with self.subTest(size=size):
                response = {'done': True, 'outcome': {'ok': False, 'error': 'x' * (size - overhead)}}
                frame = encode_poll_response(response)
                self.assertEqual(len(frame) - 1, size)
                self.assertEqual(read_response(io.BytesIO(frame), MCP_FRAME_LIMIT), response)
        oversized = {'done': True, 'outcome': {'ok': False, 'error': 'x' * (MCP_FRAME_LIMIT + 1 - overhead)}}
        with self.assertRaisesRegex(ValueError, 'oversized'):
            encode_poll_response(oversized)
        raw = json.dumps(oversized, separators=(',', ':')).encode() + b'\n'
        with self.assertRaisesRegex(ValueError, 'byte limit'):
            read_response(io.BytesIO(raw), MCP_FRAME_LIMIT)

    def test_invalid_or_unserializable_outcomes(self):
        cases = [None, [], {'ok': 'yes'}, {'ok': True}, {'ok': False, 'error': object()},
                 {'ok': True, 'tool_message': {'role': 'tool', 'tool_call_id': 'x', 'content': {'bad': set()}}},
                 {'ok': True, 'tool_message': {'role': 'tool', 'tool_call_id': 'x', 'content': '{broken'}},
                 {'ok': True, 'tool_message': {'role': 'tool', 'tool_call_id': 'x', 'content': '{"x":NaN}'}},
                 {'ok': True, 'tool_message': {'role': 'tool', 'tool_call_id': 'x', 'content': '{"x":1e999}'}}]
        for value in cases:
            with self.subTest(kind=type(value).__name__):
                self.assertEqual(checked_outcome(value), {'ok': False, 'error': DELIVERY_ERROR})
        for value in ({'done': float('nan')}, {'done': object()}):
            with self.assertRaisesRegex(ValueError, 'Invalid or oversized'):
                encode_poll_response(value)

    def test_incomplete_frames_rejected(self):
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            read_response(io.BytesIO(b'{"done":true}'), MCP_FRAME_LIMIT)

    def test_real_formatter_result_exceeds_old_cap_and_is_preserved(self):
        message = yes_man.format_mcp_tool_result({
            'status': 'success', 'invocation_id': 'test', 'call_index': 0,
            'model_tool_name': 'mcp_' + 'a' * 52, 'tool_call_id': 'call_1',
            'result': {'content': [{'type': 'text', 'text': 'Episode data: ' + 'x' * (128 * 1024)}]}},
            'OpenAI compatible')
        outcome = {'ok': True, 'tool_message': message}
        self.assertGreater(len(json.dumps(outcome).encode('utf-8')), 60000)
        self.round_trip(outcome)

    def test_sanitized_failures_still_round_trip(self):
        self.round_trip({'ok': False, 'error': DELIVERY_ERROR})

    def test_real_socket_client_accepts_large_mcp_result_only_for_polling(self):
        outcome = result_at_size(MCP_CONTENT_LIMIT, char='\x7f')
        frame = encode_poll_response({'done': True, 'outcome': checked_outcome(outcome)})
        with tempfile.TemporaryDirectory(prefix='mcp-', dir='/tmp') as folder:
            path = str(Path(folder) / 'host.sock')
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(path)
                listener.listen(1)
                errors = []
                def serve():
                    try:
                        with listener.accept()[0] as connection:
                            connection.settimeout(5)
                            with connection.makefile('rb') as stream:
                                received = json.loads(stream.readline(65537))
                            self.assertEqual(received['command'], 'mcp_response_poll')
                            connection.sendall(frame)
                    except Exception as error:
                        errors.append(error)
                worker = threading.Thread(target=serve, daemon=True)
                worker.start()
                actual = request('mcp_response_poll', request_id='test', socket_path=path, timeout=5)
                worker.join(5)
                self.assertFalse(worker.is_alive())
                self.assertFalse(errors)
                self.assertEqual(actual['outcome'], outcome)
        with self.assertRaisesRegex(ValueError, 'byte limit'):
            read_response(io.BytesIO(frame), 65536)


if __name__ == '__main__':
    unittest.main()
