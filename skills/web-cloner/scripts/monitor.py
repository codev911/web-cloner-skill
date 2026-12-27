"""Live view of a running copy; only reads the output folder.  python3 monitor.py OUT [LOG] [PORT]"""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from serve import Server

PAGE = """<!doctype html><html lang=en><meta charset=utf-8><title>web-cloner monitor</title>
<style>body{font:14px system-ui;margin:24px;color-scheme:light dark}pre,td{font-family:monospace;font-size:12px}
td{padding:2px 12px 2px 0;word-break:break-all}input{padding:6px;width:320px}</style>
<h1>web-cloner monitor</h1><p id=sum role=status></p><pre id=log></pre>
<label>Filter <input id=q placeholder="e.g. button or .js"></label>
<table><thead><tr><th>Saved<th>Bytes<th>File</thead><tbody id=rows></tbody></table>
<script>
let d;
function draw(){
  sum.textContent=`${d.pages} pages, ${d.waiting} waiting, ${d.bad} failed, ${d.files.length} files, ${(d.bytes/2**20).toFixed(0)} MB. Last file ${d.idle} s ago.`;
  log.textContent=d.log;
  const hit=d.files.filter(f=>f[2].includes(q.value)).slice(0,500);
  rows.replaceChildren(...hit.map(f=>{const r=document.createElement('tr');
    for(const c of [new Date(f[0]*1000).toLocaleTimeString(),f[1],f[2]]) r.insertCell().textContent=c; return r}));
}
const sum=document.getElementById('sum'),log=document.getElementById('log'),q=document.getElementById('q'),rows=document.getElementById('rows');
q.oninput=()=>d&&draw();
async function tick(){try{d=await(await fetch('data')).json();draw()}catch(e){sum.textContent='No data: '+e}setTimeout(tick,2000)}
tick();
</script></html>"""


def load(f):
    """Read a JSON file, or {} when it cannot be read now."""
    try:
        return json.loads(f.read_text("utf8"))
    except (OSError, ValueError):  # not there yet, or being written right now
        return {}


def data(out, log=None):
    """What the page shows: counts, the newest files and the end of the log."""
    files, root = [], out / "files"
    for d, _, names in os.walk(root):
        for n in names:
            p = Path(d, n)
            try:
                s = p.stat()
            except FileNotFoundError:
                continue
            files.append((s.st_mtime, s.st_size, p.relative_to(root).as_posix()))
    files.sort(reverse=True)
    pages = load(out / "pages.json")
    tail = log.read_text("utf8", "replace").splitlines()[-8:] if log and log.is_file() else []
    return {
        "pages": len(pages),
        "bad": sum(not 0 < p.get("status", 0) < 400 for p in pages.values()),
        "waiting": len(load(out / "state.json").get("waiting", [])),
        "files": files,
        "bytes": sum(f[1] for f in files),
        "idle": int(time.time() - files[0][0]) if files else 0,
        "log": "\n".join(tail),
    }


if __name__ == "__main__":
    if len(sys.argv) < 2 or not Path(sys.argv[1]).is_dir():
        sys.exit(__doc__)
    out, log = Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None

    class H(BaseHTTPRequestHandler):
        """Sends the page, and its data on /data."""

        def do_GET(self):
            js = self.path == "/data"
            body = (json.dumps(data(out, log)) if js else PAGE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if js else "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    port = int(sys.argv[3]) if len(sys.argv) > 3 else 8098
    print(f"http://localhost:{port}", flush=True)
    Server(("127.0.0.1", port), H).serve_forever()
