#!/usr/bin/env python3
"""HTTP front door for the restore drill, on port 8080.

POST /verify with header X-Drill-Key matching env DRILL_KEY stores the body in
a fresh temp dir, runs verify.py from this folder on it, and returns that
script's stdout. The key is read from the environment only; it is never written
to a file or to the log. Python stdlib only.
"""

import hmac
import os
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8080
MAX_BODY = 10 * 1024 * 1024
RUN_TIMEOUT = 30
HERE = os.path.dirname(os.path.abspath(__file__))
VERIFY = os.path.join(HERE, "verify.py")
KEY_HEADER = "X-Drill-Key"


class Handler(BaseHTTPRequestHandler):
    server_version = "drill/1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def reply(self, code, body=b"", ctype="text/plain; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        """Return the request body, or None after replying with an error."""
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            self.reply(411, "length required\n")
            return None
        if length < 0:
            self.reply(400, "bad length\n")
            return None
        if length > MAX_BODY:
            self.reply(413, "body too large\n")
            return None
        return self.rfile.read(length)

    def authorised(self):
        expected = os.environ.get("DRILL_KEY", "")
        given = self.headers.get(KEY_HEADER, "")
        if not expected or not given:
            return False
        return hmac.compare_digest(expected.encode(), given.encode())

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/verify":
            self.reply(404, "not found\n")
            return
        if not self.authorised():
            self.reply(403, "forbidden\n")
            return
        body = self.read_body()
        if body is None:
            return
        with tempfile.TemporaryDirectory() as tmp:
            dump = os.path.join(tmp, "dump.sql")
            with open(dump, "wb") as handle:
                handle.write(body)
            try:
                proc = subprocess.run(
                    [sys.executable, VERIFY, dump],
                    capture_output=True,
                    timeout=RUN_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                self.reply(504, "verify timed out\n")
                return
            except OSError as exc:
                self.reply(500, "could not run verify.py: %s\n" % exc.__class__.__name__)
                return
        out = proc.stdout
        if not out.strip():
            self.reply(500, "verify.py printed nothing\n")
            return
        self.reply(200, out)

    def do_GET(self):
        self.reply(405, "method not allowed\n")


def main():
    if not os.environ.get("DRILL_KEY"):
        sys.stderr.write("DRILL_KEY is not set; every /verify request will be 403\n")
    if not os.path.isfile(VERIFY):
        sys.stderr.write("verify.py not found next to serve.py: %s\n" % VERIFY)
        return 1
    server = ThreadingHTTPServer(("", PORT), Handler)
    sys.stderr.write("listening on port %d\n" % PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
