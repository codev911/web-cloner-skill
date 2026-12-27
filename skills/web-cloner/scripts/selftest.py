"""Self-check of the recorder on a small site that fails at first. Runs in the container: python3 scrap.py selftest"""

import json
import subprocess
import sys
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGES = {
    "/": "<h1>Home</h1><link rel=stylesheet href=/a.css><a href=/one>1</a><a href=/busy>2</a><a href=/broken>3</a><a href=/skip/x>4</a>",
    "/one": "<h1>One</h1><a href=/two>2</a>",
    "/two": "<h1>Two</h1><a href=/three>3</a>",
    "/three": "<h1>Three</h1>",
    "/busy": "<h1>Busy</h1>",
    "/skip/x": "<h1>Skip</h1>",
    "/a.css": "h1{color:red}",
}
hits: Counter[str] = Counter()


class Site(BaseHTTPRequestHandler):
    """A small site on which some pages fail at first and one always fails."""

    def do_GET(self):
        hits[self.path] += 1
        fails = (
            self.path == "/broken"
            or (self.path == "/busy" and hits["/busy"] < 3)
            or (self.path == "/a.css" and hits["/a.css"] < 6)
        )
        body = b"later" if fails else PAGES.get(self.path, "").encode()
        self.send_response(503 if fails else 200 if body else 404)
        self.send_header("Content-Type", "text/css" if self.path.endswith("css") else "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"


def record(*args):
    """Run the recorder. Returns pages, stored responses and failures."""
    subprocess.run(
        [sys.executable, "/kit/record.py", base + "/", "--pause", "0", "--exclude", "/skip/*", *args], check=True
    )
    read = lambda n: json.loads((Path("/out") / n).read_text())
    return (
        {u.removeprefix(base): m for u, m in read("pages.json").items()},
        read("index.json")["entries"],
        read("failed.json"),
    )


pages, entries, failed = record("--depth", "1")
assert set(pages) == {"/", "/one", "/busy", "/broken"}, pages.keys()
assert pages["/busy"]["status"] == 200, "a page that failed at first is fetched again"
assert entries[base[7:] + "/a.css"]["status"] == 200, "so is a file"
assert list(failed["pages"]) == [base + "/broken"] and not failed["files"], failed
pages, _, _ = record("--depth", "2")
assert "/two" in pages and "/three" not in pages, "a larger depth continues the copy"
pages, _, _ = record()
assert pages["/three"]["depth"] == 3 and "/skip/x" not in pages, "no limit, but the excluded page stays out"
print("ok")
