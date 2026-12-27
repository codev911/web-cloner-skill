#!/usr/bin/env python3
"""Replay a recorded website. Run: python3 serve.py [port], then open http://localhost:8099

Files are sent as they were recorded. A service worker in the browser sends requests for other hosts here too,
so nothing needs the internet. Files in adapters/ answer requests that no recording can hold, such as a search:
def handle(method, url, body, store) -> (status, content_type, bytes) or None.
"""

import collections
import functools
import hashlib
import html
import json
import re
import sys
import threading
import traceback
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

# Parameters that change on every request and do not change the answer.
VOLATILE = re.compile(
    r"^(_|t|ts|timestamp|cb|cachebust(er)?|nocache|rand(om)?|utm_\w+|fbclid|gclid|x-algolia-agent)$", re.I
)
TELEMETRY = re.compile(
    r"(^|\.)(google-analytics\.com|googletagmanager\.com|doubleclick\.net|googlesyndication\.com|googleadservices\.com|"
    r"sentry\.io|segment\.(io|com)|hotjar\.(com|io)|clarity\.ms|mixpanel\.com|amplitude\.com|fullstory\.com|heapanalytics\.com|"
    r"usefathom\.com|plausible\.io|newrelic\.com|nr-data\.net|datadoghq(-browser-agent)?\.(com|eu)|bugsnag\.com|"
    r"cloudflareinsights\.com|facebook\.net|posthog\.com|statsigapi\.net|as\.atlassian\.com|consent\.trustarc\.com|ns1p\.net)$"
)
# Players and editors that stream from their own servers. They keep their real address and need the internet.
LIVE = re.compile(
    r"(^|\.)(youtube(-nocookie)?\.com|youtu\.be|vimeo\.com|codesandbox\.io|codepen\.io|stackblitz\.com|"
    r"recaptcha\.net|hcaptcha\.com|challenges\.cloudflare\.com|js\.stripe\.com|open\.spotify\.com|loom\.com)$"
)


def key(url, method="GET", body=b""):
    """The name of a request in index.json."""
    p = urlsplit(url)
    k = p.netloc.lower() + quote(unquote(p.path or "/"), safe="/:@!$&'()*+,;=~-._") + ("?" + p.query if p.query else "")
    return k if method == "GET" else f"{method} {k} {hashlib.sha1(body or b'').hexdigest()[:16]}"


def steady(k):
    """The key without parameters that change on every request."""
    path, _, q = k.partition("?")
    kept = [(a, b) for a, b in parse_qsl(q, keep_blank_values=True) if not VOLATILE.match(a)]
    return path + ("?" + urlencode(sorted(kept)) if kept else "")


class Store:
    """The recording: finds the stored response for a request."""

    def __init__(self, root):
        self.root = Path(root)
        d = json.loads((self.root / "index.json").read_text("utf8"))
        self.origin, self.entries = d["origin"], d["entries"]
        self.host = urlsplit(self.origin).netloc
        self.steady: dict[str, str] = {}
        for k in self.entries:
            if " " not in k:
                self.steady.setdefault(steady(k), k)
        self.docs = sorted(
            {k.split("/")[0] for k, e in self.entries.items() if e.get("type", "").startswith("text/html")}
            - {self.host}
        )

    def find(self, method, url, body=b""):
        if method != "GET":
            return self.entries.get(key(url, method, body))
        k = key(url)
        path = k.partition("?")[0]
        other = path[:-1] if path.endswith("/") else path + "/"
        for c in (k, self.steady.get(steady(k)), path, other):
            e = self.entries.get(c)
            # A near match that redirects to the very address that was asked for would never end.
            if e and not (c != k and e.get("location") and steady(key(e["location"])) == steady(k)):
                return e
        return None

    @functools.cached_property
    def _pages(self):
        out, seen = [], collections.Counter[str]()
        for url, m in json.loads((self.root / "pages.json").read_text("utf8")).items():
            f = self.root / "text" / m.get("rendered", "-").removeprefix("rendered/").replace(".html", ".md")
            if m.get("status") == 200 and f.is_file():
                text = f.read_text("utf8")
                top = re.search(r"^# ", text, re.M)  # the menu stands before the title
                lines = [
                    " ".join(re.sub(r"\]\([^)]*\)|[#*`\[\]|]|<!--.*?-->", " ", x).split())
                    for x in text[top.start() if top else 0 :].splitlines()
                ]
                seen.update(set(lines))
                head = (self.root / m["rendered"]).read_text("utf8") if (self.root / m["rendered"]).is_file() else ""
                about = next(
                    (
                        t
                        for t in re.findall(r"<meta\b[^>]*>", head, re.I)
                        if re.search(r"name=[\"']description[\"']", t, re.I)
                    ),
                    "",
                )
                about = re.search(r"content=(\"|')(.*?)\1", about, re.S)
                out.append(
                    {
                        "url": url,
                        "path": urlsplit(url).path,
                        "title": m["title"],
                        "description": html.unescape(about[2]) if about else "",
                        "text": lines,
                    }
                )
        for p in out:  # a line that most pages have is part of the frame, not of the page
            p["text"] = " ".join(x for x in p["text"] if x and (len(out) < 4 or seen[x] <= len(out) / 2))
        return out

    def pages(self):
        """url, path, title, description and text of every page, for adapters that search. Without menus and footers."""
        return self._pages

    def body(self, e):
        return (self.root / "files" / e["file"]).read_bytes() if e.get("file") else b""


SW = """const HERE = location.origin;
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (e) => {
  const r = e.request, u = new URL(r.url);
  if (r.mode === 'navigate' || !u.protocol.startsWith('http')) return;
  let to;
  if (u.origin !== HERE) to = '/_ext/' + u.host + u.pathname + u.search;
  else {
    // An embedded page of another host asks for its own files at the root.
    const from = r.referrer && new URL(r.referrer), m = from && from.origin === HERE && /^\\/_ext\\/([^/]+)/.exec(from.pathname);
    if (!m || /^\\/_(ext|replay)\\//.test(u.pathname)) return;
    to = '/_ext/' + m[1] + u.pathname + u.search;
  }
  e.respondWith((async () => {
    const headers = new Headers(r.headers);
    headers.set('X-Replay-Page', r.referrer || '');
    const res = await fetch(HERE + to, { method: r.method, headers, body: /^(GET|HEAD)$/.test(r.method) ? undefined : await r.arrayBuffer() });
    // A new Response keeps the address of the request, so relative links inside a stylesheet still work.
    return new Response([204, 205, 304].includes(res.status) ? null : res.body, { status: res.status, headers: res.headers });
  })());
});"""

SHIM = """(() => {
  const SITE = %s, DOCS = new Set(%s), sw = navigator.serviceWorker;
  if (sw && !sw.controller && !sessionStorage.getItem('_replay')) {
    sessionStorage.setItem('_replay', '1');
    sw.register('/_replay/sw.js', { scope: '/' }).then(() => sw.ready).then(() => location.reload());
  } else sessionStorage.removeItem('_replay');
  if (sw) ServiceWorkerContainer.prototype.register = () => new Promise(() => {});
  navigator.sendBeacon = () => true;
  const local = (s) => {
    try {
      const u = new URL(s, location.href), p = u.pathname + u.search + u.hash;
      return u.host === SITE ? p : DOCS.has(u.host) ? '/_ext/' + u.host + p : s;
    } catch { return s; }
  };
  const onClick = (e) => {
    const a = e.composedPath().find((n) => n.tagName === 'A' && n.href);
    if (a && new URL(a.href, location.href).host === SITE) a.href = local(a.href);
  };
  addEventListener('click', onClick, true);
  addEventListener('auxclick', onClick, true);
  addEventListener('submit', (e) => { const f = e.target; if (f.getAttribute && f.getAttribute('action')) f.setAttribute('action', local(f.getAttribute('action'))); }, true);
  const F = HTMLIFrameElement.prototype, src = Object.getOwnPropertyDescriptor(F, 'src'), set = F.setAttribute;
  Object.defineProperty(F, 'src', { ...src, set(v) { src.set.call(this, local(v)); } });
  F.setAttribute = function (n, v) { return set.call(this, n, String(n).toLowerCase() === 'src' ? local(v) : v); };
  const open = window.open;
  window.open = (u, ...r) => open.call(window, u && new URL(u, location.href).host === SITE ? local(u) : u, ...r);
  // A live connection cannot be recorded, and this copy must not talk to the real server.
  window.WebSocket = new Proxy(WebSocket, { construct: (T, [u, p]) => new T(new URL(u, location.href).host === location.host ? u : 'ws://' + location.host + '/_replay/none', p) });
})();"""

BOOT = b"""<!DOCTYPE html><meta charset="utf-8"><title>Loading</title><p id="m">Loading the offline copy...</p><script>
const s = navigator.serviceWorker, say = (t) => { document.getElementById('m').textContent = t; };
if (!s) say('This browser blocks service workers here. Open the page on http://localhost, not in a private window.');
else s.register('/_replay/sw.js', { scope: '/' }).then(() => s.ready).then(async () => {
  if (!s.controller) await new Promise((r) => s.addEventListener('controllerchange', r, { once: true }));
  document.cookie = '_replay_' + location.port + '=1; path=/; SameSite=Lax';
  location.reload();
}).catch((e) => say('The offline copy cannot start: ' + e));
</script>"""


def load(path):
    """Run a Python file as a module, without leaving a cache folder next to it."""
    mod = types.ModuleType(path.stem)
    mod.__file__ = str(path)
    exec(compile(path.read_text("utf8"), str(path), "exec"), mod.__dict__)
    return mod


def make_handler(store, on_miss=None):
    """Make the request handler for one store. on_miss gets each request that has no recording."""
    adapters = {f.name: load(f) for f in sorted((store.root / "adapters").glob("*.py"))}
    used: set[str] = set()

    def adapted(*ask):
        for name, a in adapters.items():
            try:
                made = a.handle(*ask, store)
            except Exception:
                print(f"adapter {name} failed:", traceback.format_exc(limit=-2), flush=True)
                continue
            if made:
                used.add(name)
                return made

    shim = (SHIM % (json.dumps(store.host), json.dumps(store.docs))).encode()
    frame = re.compile(
        r"(<iframe\b[^>]*?\ssrc=[\"'])(?:https?:)?//("
        + "|".join(map(re.escape, store.docs or ["-"]))
        + r")(?=[/\"'?])",
        re.I,
    )

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        adapters_used = used

        def reply(self, status, ctype, data=b"", extra=()):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(data)
                except ConnectionError:  # the browser left the page
                    self.close_connection = True

        def address(self, url):
            u = urlsplit(url)
            tail = (u.path or "/") + ("?" + u.query if u.query else "") + ("#" + u.fragment if u.fragment else "")
            return tail if u.netloc == store.host else f"/_ext/{u.netloc}{tail}" if u.netloc in store.docs else url

        def handle_any(self):
            method = "GET" if self.command == "HEAD" else self.command
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            p = urlsplit(self.path)
            if p.path == "/_replay/sw.js":
                return self.reply(
                    200,
                    "text/javascript",
                    SW.encode(),
                    [("Service-Worker-Allowed", "/"), ("Cache-Control", "no-cache")],
                )
            if p.path == "/_replay/shim.js":
                return self.reply(200, "text/javascript", shim)
            if p.path.startswith("/_replay/"):
                return self.reply(404, "text/plain")
            m = re.match(r"/_ext/([A-Za-z0-9.:-]+)(/.*)?$", self.path)
            host, tail = (m[1], m[2] or "/") if m else (store.host, self.path)
            url = f"https://{host}{tail}"
            page = self.headers.get("Sec-Fetch-Dest") in ("document", "iframe")
            if self.headers.get(
                "Sec-Fetch-Dest"
            ) == "document" and f"_replay_{self.connection.getsockname()[1]}=1" not in (
                self.headers.get("Cookie") or ""
            ):
                return self.reply(200, "text/html; charset=utf-8", BOOT, [("Cache-Control", "no-store")])
            if method == "GET" and self.headers.get("RSC") == "1":
                # Next.js asks for the difference with the page it is on, so no recording is complete, and an incomplete
                # one stops its router. Without an answer it opens the full page, which is recorded.
                return self.reply(404, "text/plain", b"open the full page")
            made = adapted(method, url, body)
            if made:
                return self.reply(*made)
            e = store.find(method, url, body)
            if not e:
                if TELEMETRY.search(host):
                    return self.reply(200, "text/javascript")
                if on_miss:
                    on_miss(
                        {
                            "method": method,
                            "url": url,
                            "page": self.headers.get("X-Replay-Page") or self.headers.get("Referer") or "",
                            "body": body.decode("utf8", "replace")[:4000],
                        }
                    )
                else:
                    print("not recorded:", method, url, flush=True)
                e = store.entries.get("404") if page else None
                if not e:
                    return self.reply(404, "text/plain", b"not recorded")
            status, ctype, data = e["status"], e.get("type") or "application/octet-stream", store.body(e)
            extra = [(k, v) for k, v in e.get("headers", {}).items()] + [
                ("Accept-Ranges", "bytes"),
                ("Cache-Control", "no-cache"),
            ]
            if e.get("location"):
                return self.reply(status, ctype, b"", extra + [("Location", self.address(e["location"]))])
            if ctype.startswith("text/html") and (page or not self.headers.get("Sec-Fetch-Dest")):
                text = data.decode("latin-1")  # keeps every byte, whatever the page's encoding
                text = re.sub(r"<meta\b[^>]*http-equiv=[\"']?content-security-policy[^>]*>", "", text, flags=re.I)
                text = frame.sub(r"\1/_ext/\2", text)
                tag = '<script src="/_replay/shim.js"></script>'
                at = (
                    re.search(r"<head\b[^>]*>", text, re.I)
                    or re.search(r"<html\b[^>]*>", text, re.I)
                    or re.match(r"\s*<!doctype[^>]*>", text, re.I)
                )
                data = (text[: at.end()] + tag + text[at.end() :] if at else tag + text).encode("latin-1")
            total, part = len(data), re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
            if part and status == 200 and int(part[1]) < total:  # browsers seek in video with ranges
                a, b = int(part[1]), min(int(part[2] or total - 1), total - 1)
                return self.reply(206, ctype, data[a : b + 1], extra + [("Content-Range", f"bytes {a}-{b}/{total}")])
            self.reply(status, ctype, data, extra)

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = handle_any

        def log_message(self, *a):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    """A local server that starts at once."""

    def server_bind(self):
        """Without the search for the name of this computer, which can take half a minute on macOS."""
        TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", self.socket.getsockname()[1]


def start(root, port=0, on_miss=None):
    """Start in the background; returns the server. Its port is server.server_port."""
    s = Server(("127.0.0.1", port), make_handler(Store(root), on_miss))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    server = Server(("127.0.0.1", port), make_handler(Store(Path(__file__).resolve().parent)))
    print(f"Open http://localhost:{port}  (stop with Ctrl+C)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
