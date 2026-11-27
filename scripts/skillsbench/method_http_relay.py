"""Retry one method HTTP request without replaying the method Agent or its tools.

Responses are buffered until a whole response arrives. Streaming clients receive
SSE comments while waiting, so a broken upstream stream can be retried before
any partial model output reaches the Agent. No credentials or request bodies
are written to the relay journal.
"""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time

import httpx

from .retry_policy import RETRYABLE_STATUS, retry_delay, transient_network_failure


def terminal_sse(data):
    event = None
    terminal = {'response.completed', 'response.failed', 'response.incomplete', 'error'}
    for line in data.splitlines():
        if line.startswith(b'event:'):
            event = line[6:].strip().decode(errors='replace')
        elif line.startswith(b'data:'):
            payload = line[5:].strip()
            if payload == b'[DONE]':
                return True
            try:
                value = json.loads(payload)
            except ValueError:
                continue
            if isinstance(value, dict) and (value.get('type') in terminal or event in terminal):
                return True
        elif not line.strip():
            event = None
    return False


@contextmanager
def method_relay(base_url, journal, *, transport=None):
    journal = Path(journal)
    lock = threading.Lock()
    stopped = threading.Event()
    pool = ThreadPoolExecutor()

    def record(**row):
        with lock:
            with journal.open('a') as stream:
                stream.write(json.dumps(dict(at=time.time(), **row)) + '\n')

    def upstream(method, path, headers, body, streaming):
        attempt = 0
        # Timeouts cover an individual network operation, never a Task run.
        while not stopped.is_set():
            try:
                with httpx.Client(timeout=httpx.Timeout(1800, connect=30),
                                  transport=transport, follow_redirects=False) as client:
                    response = client.request(method, base_url.rstrip('/') + path,
                                              headers=headers, content=body)
                    if response.status_code in RETRYABLE_STATUS:
                        raise httpx.HTTPStatusError('Transient method endpoint status',
                                                    request=response.request, response=response)
                    data = response.content
                    content_type = response.headers.get('content-type', '')
                    if response.status_code == 200 and streaming and 'text/event-stream' in content_type:
                        if not terminal_sse(data):
                            raise httpx.ReadError('Method SSE stream ended before a terminal event')
                    record(event='response', attempt=attempt, status=response.status_code)
                    return response.status_code, content_type, data
            except Exception as error:
                status = getattr(getattr(error, 'response', None), 'status_code', None)
                if not transient_network_failure(error):
                    raise
                attempt += 1
                record(event='retry_same_http_request', attempt=attempt, error_type=type(error).__name__, status=status)
                stopped.wait(retry_delay(attempt))
        raise RuntimeError('Method relay stopped')

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.0'

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.dispatch()

        def do_GET(self):
            self.dispatch()

        def dispatch(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            headers = {key: value for key, value in self.headers.items()
                       if key.lower() not in {'host', 'connection', 'content-length', 'accept-encoding'}}
            try:
                streaming = bool(json.loads(body).get('stream')) if body else False
            except (ValueError, AttributeError):
                streaming = False
            pending = pool.submit(upstream, self.command, self.path, headers, body, streaming)
            sent_headers = False
            try:
                while True:
                    try:
                        status, content_type, data = pending.result(timeout=15)
                        break
                    except FutureTimeout:
                        if streaming:
                            if not sent_headers:
                                self.send_response(200)
                                self.send_header('Content-Type', 'text/event-stream')
                                self.send_header('Cache-Control', 'no-cache')
                                self.end_headers()
                                sent_headers = True
                            self.wfile.write(b': method request pending\n\n')
                            self.wfile.flush()
                if not sent_headers:
                    self.send_response(status)
                    self.send_header('Content-Type', content_type or 'application/json')
                    self.end_headers()
                elif status != 200:
                    # Preserve the actual upstream error after a long wait. Never
                    # turn a permanent provider refusal into an optimization result.
                    data = b'event: error\ndata: ' + json.dumps({
                        'type': 'error', 'error': {'message': data.decode(errors='replace'),
                                                  'code': str(status)}}).encode() + b'\n\n'
                self.wfile.write(data)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                record(event='client_disconnected')
            except Exception as error:
                record(event='failed', error_type=type(error).__name__)
                if not sent_headers:
                    self.send_error(502, 'Method request relay failed')

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield 'http://127.0.0.1:' + str(server.server_port)
    finally:
        stopped.set()
        server.shutdown()
        server.server_close()
        pool.shutdown(wait=False, cancel_futures=True)

