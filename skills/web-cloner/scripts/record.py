"""Runs in the container. Opens every page of a site in a browser and keeps every response as it was sent."""

import argparse
import asyncio
import fnmatch
import hashlib
import json
import mimetypes
import os
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

sys.path.insert(0, "/kit")
from pagekit import settle, visit
from playwright.async_api import async_playwright
from serve import LIVE, TELEMETRY, key, steady

OUT = Path("/out")
EXT = (
    "png jpg jpeg gif svg webp avif ico bmp mp4 webm mov m4v mp3 wav ogg woff woff2 ttf otf eot css js mjs json map txt md xml pdf zip "
    "csv webmanifest wasm glb gltf bin vtt riv lottie"
).split()
MEDIA = set("png jpg jpeg gif svg webp avif ico mp4 webm mp3 woff woff2 ttf otf pdf".split())
PASSING = (0, 408, 425, 429, 500, 502, 503, 504)  # failures that a later try can solve; 0 is no answer
UNSAFE = re.compile(r"/(log-?out|sign-?out|delete|remove|unsubscribe|cart/add|add-to-cart)\b", re.I)
ASSET = re.compile(
    r"[\"'`(=]((?:(?:https?:)?//[\w.:-]+/)?[\w@.~%+/-]*[\w@~%+)-]\.(?:"
    + "|".join(EXT)
    + r")(?:\?[\w.=&%+-]*)?)(?=[\"'`)\\])",
    re.I,
)
HTML_URL = re.compile(r"\s(?:src|href|poster|data-src|data-bg|content|xlink:href)\s*=\s*[\"']([^\"']+)[\"']", re.I)
SRCSET = re.compile(r"\s(?:srcset|data-srcset|imagesrcset)\s*=\s*[\"']([^\"']+)[\"']", re.I)
CSS_URL = re.compile(r"url\(\s*(?:&quot;|[\"'])?([^\"')&]+)|@import\s+[\"']([^\"']+)", re.I)
LINKS = "() => [...document.querySelectorAll('a[href],area[href]')].map((a) => a.href)"
# Webpack names its lazy files in a function; ask that function for all of them.
CHUNKS = """() => {
  const out = new Set();
  for (const k of Object.keys(window)) {
    if (!/^webpack(Chunk|Jsonp)/.test(k) || !Array.isArray(window[k])) continue;
    let r;
    try { window[k].push([[Symbol('x')], {}, (q) => { r = q; }]); } catch { continue; }
    for (const f of [r && r.u, r && r.miniCssF]) {
      if (!f) continue;
      const src = f.toString(), ids = new Set();
      for (const m of src.matchAll(/(?:["']([^"']+)["']|([\\w$]+))\\s*:\\s*["']/g)) ids.add(m[1] || m[2]);
      for (const m of src.matchAll(/(\\d+)\\s*===?|===?\\s*(\\d+)/g)) ids.add(Number(m[1] || m[2]));
      for (const id of ids) try { const u = f(id); if (u && !/undefined/.test(u)) out.add(new URL((r.p || '') + u, location.href).href); } catch {}
    }
  }
  return [...out];
}"""


class Recorder:
    """One recording: the queue of pages, the stored responses and what still fails."""

    def __init__(self, a):
        self.a = a
        have = (OUT / "index.json").exists()
        old = json.loads((OUT / "index.json").read_text()) if have else {}
        self.origin = old.get("origin") or a.url
        self.host = urlsplit(self.origin).netloc
        self.entries = old.get("entries", {})
        self.used = {e["file"].lower() for e in self.entries.values() if e.get("file")}
        self.pages = json.loads((OUT / "pages.json").read_text()) if have else {}
        self.state = (
            json.loads((OUT / "state.json").read_text())
            if (OUT / "state.json").exists()
            else {"scanned": [], "tried": []}
        )
        self.scanned, self.tried = set(self.state["scanned"]), set(self.state["tried"])
        if a.repair:  # stay inside the limits of the recording
            for name, v in self.state.get("options", {}).items():
                setattr(a, name, v)
        self.queue, self.next, self.doing = [], [], {}  # (address, clicks from the start)
        self.queued, self.waiting = (
            set(self.pages),
            dict(self.state.get("waiting", {})),
        )  # waiting: known, but outside the limits
        self.pending, self.jobs, self.chunks = set(), set(), set()
        self.lost = json.loads((OUT / "failed.json").read_text())["files"] if (OUT / "failed.json").exists() else {}
        self.queries, self.blocked, self.robots = Counter[str](), set(), None

    def save(self):
        self.state = {
            "options": {n: getattr(self.a, n) for n in ("depth", "max_pages", "prefix", "exclude")},
            "waiting": {**self.waiting, **self.doing, **dict(self.queue + self.next)},
            "scanned": sorted(self.scanned),
            "tried": sorted(self.tried),
        }
        for name, d in (
            ("index.json", {"origin": self.origin, "entries": self.entries}),
            ("pages.json", self.pages),
            ("state.json", self.state),
        ):
            t = OUT / (name + ".part")
            t.write_text(json.dumps(d, indent=0))
            os.replace(t, OUT / name)

    def file_for(self, k, ctype):
        """A readable, unique path: host/path, with a hash when the name is long, taken or has a query."""
        name, _, q = k.split(" ")[-2 if k.startswith("POST ") else 0].partition("?")
        parts = [re.sub(r"[^\w@.+~() -]", "_", unquote(p))[:80] for p in name.split("/") if p not in ("", ".", "..")]
        guess = (mimetypes.guess_extension(ctype.split(";")[0].strip()) or "").lstrip(".")
        if ctype.startswith("text/html") and "." not in "/".join(parts[1:])[-6:]:
            parts.append("index.html")
        elif len(parts) == 1 or "." not in parts[-1]:
            parts.append("index." + (guess or "bin"))
        stem, _, e = parts[-1].rpartition(".")
        f = "/".join(parts)
        if q or len(name.split("/")[-1]) > 80 or f.lower() in self.used or k.startswith("POST "):
            parts[-1] = f"{stem[:60]}~{hashlib.sha1(k.encode()).hexdigest()[:10]}.{e}"
            f = "/".join(parts)
        return f

    def put(self, k, status, ctype, data, headers=None, location=None):
        e = {"status": status, "type": ctype}
        if location:
            e["location"] = location
        elif data:
            f = self.file_for(k, ctype) if not self.entries.get(k, {}).get("file") else self.entries[k]["file"]
            p = OUT / "files" / f
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            except (FileExistsError, NotADirectoryError, IsADirectoryError):  # a file and a folder want the same name
                f = f"_same-name/{hashlib.sha1(k.encode()).hexdigest()[:20]}{Path(f).suffix}"
                p = OUT / "files" / f
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            self.used.add(f.lower())
            e["file"] = f
        keep = {
            h: v
            for h, v in (headers or {}).items()
            if h in ("content-disposition", "content-language", "link", "vary")
            or (
                h.startswith("x-")
                and not re.match(
                    r"x-(frame|amz|cache|served|request|content-type|xss|permitted|robots|powered|trace|github)", h
                )
            )
        }
        if keep:
            e["headers"] = {h: v.replace("\n", ", ") for h, v in keep.items() if v.isascii()}
        self.entries[k] = e

    async def on_response(self, r):
        req, u = r.request, r.url
        host = urlsplit(u).netloc
        if not u.startswith("http") or TELEMETRY.search(host) or LIVE.search(host):
            return
        method = req.method
        if method not in ("GET", "POST"):
            return
        k = key(u, method, req.post_data_buffer if method == "POST" else b"")
        old = self.entries.get(k)
        if old and (old["status"] < 300 or r.status >= 300):  # content is better than an earlier redirect or error
            return
        try:
            head = await r.all_headers()
            if 300 <= r.status < 400 and head.get("location"):
                return self.put(k, r.status, "text/html", b"", location=urljoin(u, head["location"]))
            if r.status in (206, 304):
                return self.pending.add(u)  # only a part; get the whole file later
            self.put(k, r.status, head.get("content-type", ""), await r.body(), head)
        except Exception:
            if method == "GET":
                self.pending.add(u)

    async def get(self, u, keep_errors=False):
        """Fetch one file outside a page. True when it is stored."""
        if self.origin.startswith("http://"):  # stored addresses have no scheme, and this site has no https
            u = u.replace(f"https://{self.host}/", f"http://{self.host}/", 1)
        k = key(u)
        if k in self.entries and self.entries[k]["status"] < 400:
            self.lost.pop(u, None)
            return True
        for n in range(3):
            try:
                r = await self.ctx.request.get(u, timeout=60000, max_redirects=5)
                if r.status in (429, 500, 502, 503, 504) and n < 2:
                    await asyncio.sleep(
                        int(r.headers.get("retry-after", "0"))
                        if r.headers.get("retry-after", "").isdigit()
                        else 2 * (n + 1)
                    )
                    continue
                ctype, data = r.headers.get("content-type", ""), await r.body()
                fake = ctype.startswith("text/html") and ext(u) not in (
                    "",
                    "html",
                    "htm",
                )  # a "not found" page sent as success
                if r.status in PASSING:
                    self.lost[u] = f"status {r.status}"
                else:
                    self.lost.pop(u, None)
                if r.ok and not fake:
                    self.put(k, r.status, ctype, data, r.headers)
                    return True
                if keep_errors:
                    self.put(k, r.status if not fake else 404, ctype, b"" if fake else data, r.headers)
                return False
            except Exception as e:
                self.lost[u] = str(e).splitlines()[0][:200]
                await asyncio.sleep(n)
        if keep_errors:  # no answer three times: keep that as the answer, and say so
            self.put(k, 504, "text/plain", b"")
            print("  no answer from the live address:", u[:200], flush=True)
        return False

    def want_page(self, u):
        try:
            u, frag = urldefrag(u)
            p = urlsplit(u)
        except ValueError:
            return None
        if p.scheme not in ("http", "https") or p.netloc != self.host or ext(u) in EXT or UNSAFE.search(p.path):
            return None
        path = p.path or "/"
        if not path.startswith(self.a.prefix) or any(fnmatch.fnmatch(path, x) for x in self.a.exclude):
            return None
        q = steady("x?" + p.query)[2:] if p.query else ""
        u = f"{urlsplit(self.origin).scheme}://{p.netloc}{path}" + ("?" + q if q else "")
        if self.robots and not self.robots.can_fetch("*", u):
            self.blocked.add(u)
            return None
        return u + ("#" + frag if frag.startswith(("/", "!/")) else "")  # a route kept in the fragment is a page too

    def add(self, urls, level=0, now=False):
        """Queue pages. level: clicks from the start. now: before the pages of the next level."""
        for x in urls:
            u = self.want_page(x)
            if not u or u in self.pages or u in self.queued:
                continue
            bare = u.split("?")[0]
            twin = bare[:-1] if bare.endswith("/") else bare + "/"
            if "?" not in u and (twin in self.pages or twin in self.queued):
                continue
            if "?" in u and u not in self.waiting:
                self.queries[bare] += 1
                if self.queries[bare] > 40:  # calendars and filters can make endless addresses
                    continue
            if (self.a.depth and level > self.a.depth) or (self.a.max_pages and len(self.queued) >= self.a.max_pages):
                self.waiting[u] = min(level, self.waiting.get(u, level))
                continue
            self.waiting.pop(u, None)
            self.queued.add(u)
            (self.queue if now else self.next).append((u, level))

    async def one_page(self, u, level):
        page = await self.ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)[:200]))
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
        try:
            res, m = await visit(page, u)
            m["depth"] = level
            m["status"], m["errors"] = res.status if res else 0, sorted(set(errors))
            if urldefrag(page.url)[0] != urldefrag(u)[0]:
                m["goes_to"] = page.url
                self.add([page.url], level, now=True)
            self.pages[u] = m
            if m["status"] < 400 and "goes_to" not in m:
                f = OUT / "rendered" / (re.sub(r"[^\w/.~-]", "_", u.split("://")[1].strip("/"))[:180] + ".html")
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(await page.content(), "utf8")
                m["rendered"] = str(f.relative_to(OUT))
            if m["status"] < 400:
                self.add(await page.evaluate(LINKS), level + 1)
                self.chunks.update(await page.evaluate(CHUNKS))
                await self.explore(page, level)
        except Exception as e:
            self.pages[u] = {"status": 0, "depth": level, "error": str(e).split("\n")[0][:200]}
        finally:
            await page.close()

    async def explore(self, page, level):
        """Load what appears only in dark mode, on a small screen or behind a tab or menu."""
        here = page.url
        await page.emulate_media(color_scheme="dark")
        await page.wait_for_timeout(200)
        await page.emulate_media(color_scheme="light")
        for b in (await page.query_selector_all("summary, [role=tab]:not(a), button[aria-expanded=false]"))[:25]:
            try:
                if await b.evaluate("(e) => !!e.closest('form, a')"):
                    continue
                await b.click(timeout=600)
                await page.wait_for_timeout(120)
                if page.url != here:
                    break
            except Exception:
                pass
        self.add(await page.evaluate(LINKS), level + 1)
        await page.keyboard.press("Escape")
        await page.set_viewport_size({"width": 390, "height": 800})
        await page.wait_for_timeout(300)
        await settle(page, 2500)

    async def crawl(self):
        start = time.time()

        async def work():
            while True:
                if self.queue:
                    u, level = self.queue.pop(0)
                    self.doing[u] = level
                    self.busy += 1
                    await self.one_page(u, level)
                    del self.doing[u]
                    self.busy -= 1
                    n = len(self.pages)
                    if n % 10 == 0:
                        self.save()
                        print(
                            f"  {n} pages, {len(self.queue) + len(self.next)} waiting, {len(self.entries)} files, {int(time.time() - start)} s",
                            flush=True,
                        )
                    if shutil.disk_usage(OUT).free < 5 * 2**30:
                        self.save()
                        sys.exit("STOP: less than 5 GB of disk left")
                elif not self.busy:
                    return
                else:
                    await asyncio.sleep(0.2)

        self.busy = 0
        while self.queue or self.next:  # one level after the other, so that every page gets its shortest way
            if not self.queue:
                self.queue, self.next = self.next, []
            await asyncio.gather(*(work() for _ in range(self.a.workers)))
        self.save()

    async def many(self, urls, keep_errors=False):
        gate = asyncio.Semaphore(8)

        async def one(u):
            async with gate:
                return u, await self.get(u, keep_errors)

        return await asyncio.gather(*(one(u) for u in urls))

    def scan(self):
        """Read the text files for the names of files that no page asked for yet."""
        sure, maybe = set(), defaultdict(set)
        routes: set[str] = set()
        roots = {urlsplit(p).path.split("/")[1] for p in self.pages if urlsplit(p).path.count("/") >= 1} - {""}
        route = (
            re.compile(r"[\"'`](/(?:" + "|".join(map(re.escape, sorted(roots))) + r")(?:/[\w.~%-]+)*)/?[\"'`]")
            if roots
            else None
        )
        for k, e in list(self.entries.items()):
            kind = e.get("type", "").split(";")[0]
            if k in self.scanned or not e.get("file") or not re.search(r"html|css|javascript|json|manifest", kind):
                continue
            self.scanned.add(k)
            base = self.origin if k == "404" else "https://" + k.split(" ")[-2 if k.startswith("POST ") else 0]
            if LIVE.search(urlsplit(base).netloc):
                continue
            text = (OUT / "files" / e["file"]).read_text("utf8", "replace").replace("\\/", "/").replace("\\u002F", "/")
            if "html" in kind or "css" in kind:
                for m in CSS_URL.finditer(text):
                    sure.add(join(base, m[1] or m[2]))
            if "html" in kind:
                for m in SRCSET.finditer(text):
                    sure.update(join(base, x.strip().split(" ")[0]) for x in re.split(r",\s+", m[1]))
                sure.update(j for m in HTML_URL.finditer(text) if ext(j := join(base, m[1])) in EXT)
            if "css" not in kind:
                for m in ASSET.finditer(text):
                    u = m[1]
                    if re.match(r"(https?:)?//", u):
                        full = join(base, u)
                        if ext(full) in MEDIA or urlsplit(full).netloc in self.hosts():
                            sure.add(full)
                    elif not u.startswith("."):
                        maybe[u.lstrip("/").split("/")[0] if "/" in u.lstrip("/") else "*"].add((base, u))
                    else:
                        maybe["."].add((base, u))
                if route and urlsplit(base).netloc == self.host:
                    routes.update(
                        f"{urlsplit(self.origin).scheme}://{self.host}{m[1]}"
                        for m in route.finditer(text)
                        if ext(m[1]) not in EXT
                    )
        return {u for u in sure if u and u not in self.tried}, maybe, routes

    def hosts(self):
        return {k.split(" ")[-2 if k.startswith("POST ") else 0].split("/")[0] for k in self.entries if k != "404"}

    async def discover(self):
        """Fetch files that the code names. A name without a full address is tried where such files were found before."""
        site = f"{urlsplit(self.origin).scheme}://{self.host}/"
        while True:
            sure, maybe, routes = self.scan()
            sure |= {u for u in self.pending | self.chunks if u not in self.tried}
            sure = {u for u in sure if not TELEMETRY.search(urlsplit(u).netloc) and not LIVE.search(urlsplit(u).netloc)}
            self.pending.clear()
            self.tried |= sure
            got = sum(ok for _, ok in await self.many(sorted(sure)))
            ends: dict[str, str] = {}  # end of a stored address -> the folder in front of it
            for k in self.entries:
                if " " not in k and k != "404":
                    seg = k.split("?")[0].split("/")
                    for i in range(1, len(seg)):
                        ends.setdefault("/".join(seg[i:]), "https://" + "/".join(seg[:i]) + "/")
            # Try a few names of each kind; fetch the rest only of kinds that turn out to be files of this site.
            groups, trial = {}, {}
            for group, items in maybe.items():
                near, good = defaultdict(set), None
                for b, name in items:
                    tail = re.sub(r"^(\.{0,2}/)+", "", name).split("?")[0]
                    if tail in ends:
                        good = ends[tail]
                    elif m := re.match(r"https?://[^/]+/(?:[^?]*/)?", b):
                        near[name, tail].add(m[0])
                groups[group] = (near, good)
                for (name, tail), dirs in [] if good else sorted(near.items())[:4]:
                    own = sorted(dirs, key=len)[:1]
                    for x in (
                        [site]
                        if name.startswith("/")
                        else dict.fromkeys([*own, *(urljoin(o, "../") for o in own), site])
                    ):
                        if (u := join(x, name)) and u not in self.tried:
                            trial[u] = (group, tail)
            self.tried.update(trial)
            for u, ok in await self.many(sorted(trial)):
                if ok:
                    got += 1
                    group, tail = trial[u]
                    groups[group] = (groups[group][0], u.split("?")[0].removesuffix(tail))
            rest = (
                {
                    join(site if name.startswith("/") else good, name if name.startswith("/") else tail)
                    for near, good in groups.values()
                    if good
                    for name, tail in near
                }
                - self.tried
                - {""}
            )
            self.tried |= rest
            got += sum(ok for _, ok in await self.many(sorted(rest)))
            if not self.a.depth:  # nobody knows how many clicks away these are
                self.add(routes)
            fresh = len(self.next)
            self.save()
            print(f"  files named in the code: {got} fetched, {fresh} more pages found", flush=True)
            if fresh:
                await self.crawl()
            elif not got:
                return

    async def retry(self):
        """Collect everything that failed for a passing reason and fetch it again from the start, more gently each time."""

        def failed():
            pages = {u: m for u, m in self.pages.items() if m.get("status", 0) in PASSING}
            known = {key(u) for u in pages}
            files = set(self.lost) | {
                f"https://{k}" for k, e in self.entries.items() if " " not in k and e["status"] in PASSING
            }
            return pages, sorted(u for u in files if key(u) not in known and not TELEMETRY.search(urlsplit(u).netloc))

        workers, before = self.a.workers, None
        for n in range(1 if self.a.repair else 3):
            pages, files = failed()
            if not pages and not files or (n > 1 and (len(pages), len(files)) == before):
                break
            before = len(pages), len(files)
            print(f"  try again {n + 1}: {len(pages)} pages and {len(files)} files that failed", flush=True)
            await asyncio.sleep(self.a.pause * 3**n)
            self.a.workers = max(1, self.a.workers // 2)
            for u, m in pages.items():
                del self.pages[u]
                self.queue.append((u, m.get("depth", 0)))
            await self.many(files)
            await self.crawl()
            await self.discover()
        self.a.workers = workers
        pages, files = failed()
        why = lambda u: self.lost.get(u) or f"status {self.entries[key(u)]['status']}"
        (OUT / "failed.json").write_text(
            json.dumps(
                {
                    "pages": {u: m.get("error") or f"status {m['status']}" for u, m in pages.items()},
                    "files": {u: why(u) for u in files},
                },
                indent=1,
            )
        )

    async def seeds(self):
        site = f"{urlsplit(self.origin).scheme}://{self.host}"
        r = await self.ctx.request.get(site + "/robots.txt")
        maps = [site + "/sitemap.xml", site + "/sitemap_index.xml"]
        if r.ok and "html" not in r.headers.get("content-type", ""):
            text = await r.text()
            self.robots = RobotFileParser()
            self.robots.parse(text.splitlines())
            maps += re.findall(r"(?im)^sitemap:\s*(\S+)", text)
        seen: set[str] = set()
        if self.a.depth or self.a.max_pages == 1:  # a sitemap does not say how many clicks away a page is
            maps = []
        while maps and len(seen) < 60:
            m = maps.pop(0)
            if m in seen:
                continue
            seen.add(m)
            try:
                r = await self.ctx.request.get(m)
                locs = re.findall(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", await r.text()) if r.ok else []
            except Exception:
                continue
            maps += [x for x in locs if x.split("?")[0].endswith((".xml", ".xml.gz"))]
            self.add(x for x in locs if ".xml" not in x)
        if (OUT / "seeds.txt").exists():
            self.add((OUT / "seeds.txt").read_text().split())
        await self.many(
            [f"{site}/{x}" for x in ("favicon.ico", "robots.txt", "sitemap.xml", "manifest.webmanifest", "llms.txt")]
        )
        r = await self.ctx.request.get(f"{site}/no-such-page-{int(time.time())}")
        self.put("404", 404, r.headers.get("content-type", "text/html"), await r.body())

    async def run(self):
        async with async_playwright() as p:
            b = await p.chromium.launch(args=["--no-sandbox"])
            probe = await b.new_context()
            ua = (await (await probe.new_page()).evaluate("navigator.userAgent")).replace("Headless", "")
            await probe.close()
            self.ctx = await b.new_context(
                viewport={"width": 1366, "height": 900},
                service_workers="block",
                user_agent=ua,
                ignore_https_errors=False,
            )
            self.ctx.on("response", lambda r: self.track(r))
            if self.a.repair:
                reports = [OUT / n for n in ("report.json", "test-report.json") if (OUT / n).exists()]
                urls = sorted(
                    {m["url"] for r in reports for m in json.loads(r.read_text())["missing"] if m["method"] == "GET"}
                )
                res = await self.many(urls, keep_errors=True)
                print(
                    f"repair: {sum(ok for _, ok in res)} fetched, {sum(not ok for _, ok in res)} do not exist on the live site either"
                )
                await self.discover()
            else:
                # The address may move to another host, for example to www.
                page = await self.ctx.new_page()
                for n in range(4):
                    try:
                        res = await page.goto(self.a.url, wait_until="load", timeout=60000)
                        break
                    except Exception as e:  # a short break in the network
                        if n == 3:
                            sys.exit(f"Cannot open {self.a.url}: {str(e).splitlines()[0]}")
                        await asyncio.sleep(3 * (n + 1))
                if res and res.status in (401, 403, 429, 503) and not self.pages:
                    sys.exit(
                        f"The site answered {res.status} to the browser. Stop and tell the user; do not try to get around it."
                    )
                if not self.pages:
                    self.origin, self.host = page.url.split("#")[0], urlsplit(page.url).netloc
                await page.close()
                self.add([self.origin])
                await self.seeds()
                for u, m in list(self.pages.items()):  # a failed page gets one more chance on a new run
                    if m.get("status", 0) in PASSING:
                        del self.pages[u]
                        self.queue.append((u, m.get("depth", 0)))
                for u, level in sorted(self.waiting.items(), key=lambda x: x[1]):  # left over from an earlier run
                    self.add([u], level)
                if not self.a.depth:
                    self.add(sorted(self.linked_before()))
                print(f"start: {self.host}, {len(self.queue) + len(self.next)} addresses known", flush=True)
                await self.crawl()
                await self.discover()
            await self.retry()
            while self.jobs:
                await asyncio.gather(*list(self.jobs), return_exceptions=True)
            self.save()
            await b.close()
        failed = json.loads((OUT / "failed.json").read_text())
        dead = [u for u, m in self.pages.items() if m.get("status", 0) >= 400 and u not in failed["pages"]]
        size = sum(f.stat().st_size for f in (OUT / "files").rglob("*") if f.is_file())
        print(
            f"recorded: {len(self.pages) - len(dead) - len(failed['pages'])} pages, {len(self.entries)} files, {size / 2**20:.0f} MB"
        )
        print(f"dead on the live site: {len(dead)} {dead[:5]}")
        for what in ("pages", "files"):
            print(f"still failed after 3 more tries, {what}: {len(failed[what])} {list(failed[what].items())[:5]}")
        if self.blocked:
            print(f"robots.txt does not allow: {len(self.blocked)} {sorted(self.blocked)[:5]}")
        if self.waiting:
            print(
                f"LIMITS: {len(self.waiting)} more known pages are outside depth {self.a.depth or 'unlimited'} or max pages {self.a.max_pages or 'unlimited'}"
            )
        endless = [u for u, n in self.queries.items() if n > 40]
        if endless:
            print("only 40 addresses with a query kept for:", endless[:5])

    def track(self, r):
        t = asyncio.ensure_future(self.on_response(r))
        self.jobs.add(t)
        t.add_done_callback(self.jobs.discard)

    def linked_before(self):
        """Links in stored pages, to continue a run that stopped."""
        for k, e in self.entries.items():
            if k.startswith(self.host) and e.get("type", "").startswith("text/html") and e.get("file"):
                for m in re.finditer(
                    r"<a\b[^>]*?\shref=[\"']([^\"']+)", (OUT / "files" / e["file"]).read_text("utf8", "replace")
                ):
                    yield join("https://" + k, m[1])


def ext(u):
    """The file extension in an address, in small letters."""
    name = urlsplit(u).path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def join(base, u):
    """A full web address without fragment, or an empty text when it is none."""
    try:
        u = urldefrag(urljoin(base, u.strip().replace("&amp;", "&")))[0]
        return u if u.startswith("http") and "${" not in u else ""
    except ValueError:
        return ""


def options(argv=None):
    """Read the command line."""
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?")
    ap.add_argument("--repair", action="store_true")
    ap.add_argument("--max-pages", type=int, default=0)  # 0: no limit
    ap.add_argument("--depth", type=int, default=0)  # clicks from the start, 0: no limit
    ap.add_argument("--pause", type=float, default=5)  # seconds before failed pages are tried again
    ap.add_argument("--only", action="store_true")
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--prefix", default="/")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)
    if min(args.depth, args.max_pages) < 0 or args.workers < 1:
        ap.error("--depth and --max-pages take 0 or more, --workers 1 or more")
    if args.only:
        args.max_pages = 1
    return args


if __name__ == "__main__":
    asyncio.run(Recorder(options()).run())
