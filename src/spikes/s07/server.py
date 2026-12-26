"""Loopback-only fixture server for S07. Server-side concurrency log is
authoritative for cap verification."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs


class GovernorFixtureServer:
    def __init__(self):
        self.log = []  # {path, adapter, t_start, t_end, status}
        self.current = 0
        self.max_current = 0
        self.per_adapter_current = {}
        self.per_adapter_max = {}
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, code, body=b"{}", extra=None):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                adapter = q.get("adapter", ["?"])[0]
                ms = float(q.get("ms", ["0"])[0])
                with outer._lock:
                    outer.current += 1
                    outer.max_current = max(outer.max_current, outer.current)
                    c = outer.per_adapter_current.get(adapter, 0) + 1
                    outer.per_adapter_current[adapter] = c
                    outer.per_adapter_max[adapter] = max(
                        outer.per_adapter_max.get(adapter, 0), c)
                    entry = {"path": u.path, "adapter": adapter,
                             "t_start": time.time(), "t_end": None,
                             "status": None}
                    outer.log.append(entry)
                try:
                    if ms:
                        time.sleep(ms / 1000.0)
                    if u.path == "/work":
                        entry["status"] = 200
                        self._send(200, b'{"ok":true}')
                    elif u.path == "/throttle":
                        entry["status"] = 429
                        self._send(429, b'{"error":"throttled"}',
                                   {"Retry-After": "1"})
                    elif u.path == "/deny":
                        entry["status"] = 403
                        self._send(403, b'{"error":"denied"}')
                    elif u.path == "/redir":
                        entry["status"] = 302
                        self._send(302, b"", {"Location": "/work?adapter="
                                              + adapter})
                    elif u.path == "/page":
                        entry["status"] = 200
                        self._send(200, b"<html><body>fixture</body></html>")
                    elif u.path == "/favicon.ico":
                        entry["status"] = 200
                        self._send(200, b"\x00\x00\x01\x00")
                    elif u.path == "/big":
                        entry["status"] = 200
                        self._send(200, b"x" * (300 * 1024))
                    else:
                        entry["status"] = 404
                        self._send(404, b'{"error":"not found"}')
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    entry["t_end"] = time.time()
                    with outer._lock:
                        outer.current -= 1
                        outer.per_adapter_current[adapter] -= 1

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        self._srv = Server(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.host = f"127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._srv.serve_forever,
                                        daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._srv.shutdown()
        self._srv.server_close()

    def hits(self, path=None):
        with self._lock:
            return [e for e in self.log if path is None or e["path"] == path]

    def clear(self):
        with self._lock:
            self.log.clear()
            self.max_current = 0
            self.per_adapter_max.clear()
