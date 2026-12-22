"""Offline OpenAI-compatible test fixture. It never echoes, logs or stores prompts."""

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

MODEL = 'offline-test-model'
WINDOW = 131072
USAGE = None
CONTINUOUS_USAGE = False
ANSWER = 'Synthetic reply. No inference service was contacted.'


def stream_deltas(messages):
    yield {'role': 'assistant'}
    for i in range(0, len(ANSWER), 10):
        yield {'content': ANSWER[i : i + 10]}
    yield {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, value):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())

    def do_GET(self):
        if self.path == '/v1/models':
            self.send(
                {
                    'object': 'list',
                    'data': [
                        {'id': MODEL, 'object': 'model', 'created': 1, 'owned_by': 'local', 'max_model_len': WINDOW}
                    ],
                }
            )
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != '/v1/chat/completions':
            return self.send_error(404)
        length = int(self.headers.get('Content-Length', 0))
        if not 0 < length <= 2**20:
            return self.send_error(413)
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            return self.send_error(400)
        if not isinstance(body, dict) or body.get('model') != MODEL:
            return self.send_error(400)
        base = {'id': 'chatcmpl-' + uuid4().hex, 'created': int(time.time()), 'model': MODEL}
        if not body.get('stream'):
            message = {'role': 'assistant', 'content': ANSWER}
            return self.send(
                {
                    **base,
                    'object': 'chat.completion',
                    'choices': [{'index': 0, 'message': message, 'finish_reason': 'stop'}],
                }
            )
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        options = body.get('stream_options') or {}
        for count, delta in enumerate(stream_deltas(body.get('messages') or [])):
            choice = {'index': 0, 'delta': delta, 'finish_reason': None if delta else 'stop'}
            chunk = {**base, 'object': 'chat.completion.chunk', 'choices': [choice]}
            if CONTINUOUS_USAGE and options.get('include_usage') and options.get('continuous_usage_stats'):
                chunk['usage'] = {'prompt_tokens': 100, 'completion_tokens': count * 3}
            self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
            self.wfile.flush()
        if USAGE:
            chunk = {**base, 'object': 'chat.completion.chunk', 'choices': [], 'usage': USAGE}
            self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
        self.wfile.write(b'data: [DONE]\n\n')


if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
