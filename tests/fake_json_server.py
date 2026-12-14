"""A fake chat app web server for the adapter tests.

A test fills in the server's ``answers`` table and reads its
``requests`` list. No test talks to a real chat app, so these tests do
not show that one still answers this way.
"""

import json
import threading
import urllib.parse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_path_query_key(method: str, url: urllib.parse.SplitResult) -> str:
    """Returns a request's key: the method, then the unquoted path and query.

    For example ``GET /channels/444/messages?limit=1``.
    """
    key = f"{method} {urllib.parse.unquote(url.path)}"
    if url.query:
        key += f"?{url.query}"
    return key


class _JsonHandler(BaseHTTPRequestHandler):
    """Answers each request from the server's ``answers`` table.

    An answer is a status and a JSON body, or bytes for a body that is
    not JSON, such as a proxy's HTML error page. None closes the
    connection with no answer. A key with no answer gets 404, and a
    request without the server's Authorization header gets 401. Each
    request's key and query go to the server's ``requests`` list.
    """

    def do_GET(self):
        """Sends the answer for the requested path."""
        self._answer("GET")

    def do_POST(self):
        """Reads the JSON body, then sends the answer for the path."""
        self.rfile.read(int(self.headers["Content-Length"]))
        self._answer("POST")

    def _answer(self, method):
        """Looks up, logs and sends the answer for one request."""
        url = urllib.parse.urlsplit(self.path)
        key = self.server.make_key(method, url)
        self.server.requests.append((key, urllib.parse.parse_qs(url.query)))
        answer = self.server.answers.get(key, (404, {}))
        if self.headers["Authorization"] != self.server.auth_header:
            answer = (401, {})
        if answer is None:
            self.close_connection = True
            return
        status, body = answer
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        """Keeps request lines out of the test output."""


@contextmanager
def serve_json(
    auth_header: str,
    make_key: Callable[
        [str, urllib.parse.SplitResult], str
    ] = make_path_query_key,
) -> Iterator[ThreadingHTTPServer]:
    """Runs a fake server on a free local port until the block ends.

    auth_header is the Authorization value a request needs, such as
    ``Bot <token>``. make_key turns a request's method and URL into its
    key in the ``answers`` table.
    """
    server = ThreadingHTTPServer(("127.0.0.1", 0), _JsonHandler)
    server.auth_header = auth_header
    server.make_key = make_key
    server.answers = {}
    server.requests = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
