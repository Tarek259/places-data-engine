"""Loopback-only synthetic fixture server. Server-side log is authoritative
for attempt/header accounting."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import fixtures


class FixtureServer:
    def __init__(self):
        self.log = []  # {method, path, headers, t}
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # silence
                pass

            def _record(self):
                with outer._lock:
                    outer.log.append({
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "t": time.time(),
                    })

            def _send(self, code, body=b"", ctype="application/json", extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self):
                self._record()
                p = self.path
                try:
                    if p == "/places.json":
                        self._send(200, fixtures.json_payload())
                    elif p == "/places.html":
                        self._send(200, fixtures.html_payload(), "text/html; charset=utf-8")
                    elif p == "/places-js.html":
                        self._send(200, fixtures.js_html_payload(), "text/html; charset=utf-8")
                    elif p == "/redirect/1":
                        self._send(302, b"", extra={"Location": "/redirect/2"})
                    elif p == "/redirect/2":
                        self._send(302, b"", extra={"Location": "/places.json"})
                    elif p == "/deny":
                        self._send(403, b'{"error":"denied"}')
                    elif p == "/throttle":
                        self._send(429, b'{"error":"throttled"}',
                                   extra={"Retry-After": "7"})
                    elif p == "/gzip.json":
                        self._send(200, fixtures.gzip_payload(),
                                   extra={"Content-Encoding": "gzip"})
                    elif p == "/gzip-bomb":
                        self._send(200, fixtures.gzip_bomb_payload(),
                                   extra={"Content-Encoding": "gzip"})
                    elif p == "/oversized":
                        self._send(200, fixtures.OVERSIZED, "application/octet-stream")
                    elif p == "/slow-drip":
                        body = fixtures.json_payload()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        for i in range(0, len(body), 1024):
                            self.wfile.write(body[i:i + 1024])
                            self.wfile.flush()
                            time.sleep(0.25)
                    elif p == "/truncated":
                        body = fixtures.json_payload()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body) + 5000))
                        self.end_headers()
                        self.wfile.write(body[:1000])
                        self.wfile.flush()
                        self.close_connection = True
                        import socket as _s
                        try:
                            self.connection.shutdown(_s.SHUT_RDWR)
                        except OSError:
                            pass
                        self.connection.close()
                    else:
                        self._send(404, b'{"error":"not found"}')
                except (BrokenPipeError, ConnectionResetError):
                    pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass  # client aborts (cap/cancel fixtures) are expected

        self._srv = Server(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._srv.shutdown()
        self._srv.server_close()

    def hits(self, path):
        with self._lock:
            return [e for e in self.log if e["path"] == path]

    def clear(self):
        with self._lock:
            self.log.clear()
