"""Run the CHECK_CONSUMERS binary with a deterministic, loopback-only gzip fixture."""
import gzip
from http.server import BaseHTTPRequestHandler, HTTPServer
import subprocess
import sys
import tempfile
import threading


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/" or "gzip" not in self.headers.get("Accept-Encoding", ""):
            self.send_error(400)
            return
        body = gzip.compress(bytes((i * 17 + i // 113) % 256 for i in range(131072)))
        self.send_response(200)
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# Link check-zlib.c with -DCHECK_CONSUMERS -DCURL_STATICLIB, static pkg-config
# flags for libpng libarchive libcurl and -lole32. Pass wine and the absolute
# executable path, or just the absolute executable path on Windows.
if __name__ == "__main__":
    if not sys.argv[1:]:
        raise SystemExit("usage: zlib_loopback.py [wine] /absolute/path/to/checks.exe")
    with HTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as work:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            subprocess.run([*sys.argv[1:], f"http://127.0.0.1:{server.server_port}/"], cwd=work, timeout=60, check=True)
        finally:
            server.shutdown()
