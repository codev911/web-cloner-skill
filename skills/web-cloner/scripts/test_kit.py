"""Self-check of the parts that need no browser: python3 test_kit.py"""
import json, sys, tempfile, urllib.error, urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
import adapters, monitor, scrap, serve, sources

with tempfile.TemporaryDirectory() as tmp:
    out, library = Path(tmp) / "copy", Path(tmp) / "library"
    (out / "files").mkdir(parents=True)
    library.mkdir()
    adapters.LIBRARY = library
    ask = "https://find.example-search.net/multi"
    entries = {"shop.test/": ("text/html", b"<html><head></head><body>\xe9</body></html>"), "shop.test/a.js?v=1": ("text/javascript", b"1"),
               "cdn.test/x.png": ("image/png", b"PNG"), serve.key(ask, "POST", b'{"q":"old"}'): ("application/json", b'{"hits":[{"name":"old"}]}')}
    index = {}
    for i, (k, (ctype, data)) in enumerate(entries.items()):
        (out / "files" / str(i)).write_bytes(data)
        index[k] = {"status": 200, "type": ctype, "file": str(i)}
    index["shop.test/old"] = {"status": 301, "type": "text/html", "location": "https://shop.test/"}
    index["shop.test/dir/"] = {"status": 301, "type": "text/html", "location": "https://shop.test/dir"}
    (out / "index.json").write_text(json.dumps({"origin": "https://shop.test/", "entries": index}))
    (out / "pages.json").write_text("{}")

    def get(path, data=None, **head):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + path, data, head)) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    missed = []
    server = serve.start(out, 0, missed.append)
    base = f"http://127.0.0.1:{server.server_port}"
    status, page = get("/")
    assert status == 200 and b"/_replay/shim.js" in page and b"\xe9" in page, "a page keeps its bytes and gets the shim"
    assert get("/a.js?v=1&_=99")[1] == b"1", "a cache-buster does not matter"
    assert get("/_ext/cdn.test/x.png")[1] == b"PNG", "a file of another host"
    assert get("/_ext/cdn.test/x.png", Range="bytes=1-")[1] == b"NG", "a range"
    assert get("/old")[1] == page, "a redirect stays inside the copy"
    assert get("/", RSC="1")[0] == 404 and not missed, "Next.js is sent to the full page"
    assert get("/dir/")[0] == 404, "a redirect to an address without a recording ends"
    assert get("/../../secret.txt")[0] == 404, "no files outside the recording"
    assert get("/_ext/find.example-search.net/multi", b'{"q":"old"}')[0] == 200, "a recorded question"
    missed.clear()
    assert get("/_ext/find.example-search.net/multi", b'{"q":"new"}')[0] == 404 and len(missed) == 1, "an unknown question is reported"

    missed[0]["body"] += "\r\nraise SystemExit('text of a site must stay a comment')"
    (out / "report.json").write_text(json.dumps({"missing": missed}))
    [made] = adapters.adapt(out)
    assert "find.example-search.net" in made.read_text() and '"name": "old"' in made.read_text(), "the file shows the form of a real answer"
    assert adapters.learn(out, made, "example-search") == 1, "an unfinished adapter is refused"
    good = """'Example search.'
import json
from urllib.parse import urlsplit
def detect(method, url, body):
    return method == 'POST' and urlsplit(url).netloc.endswith('.example-search.net')
def handle(method, url, body, store):
    if detect(method, url, body) and not store.find(method, url, body):
        return 200, 'application/json', json.dumps({'hits': [{'name': json.loads(body)['q']}]}).encode()
"""
    made.write_text(good)
    server = serve.start(out, 0, missed.append)
    base = f"http://127.0.0.1:{server.server_port}"
    assert b"new" in get("/_ext/find.example-search.net/multi", b'{"q":"new"}')[1], "the adapter answers"
    assert b"old" in get("/_ext/find.example-search.net/multi", b'{"q":"old"}')[1], "a real recorded answer wins"
    used = sorted(server.RequestHandlerClass.adapters_used)
    test = out / "test-report.json"
    test.write_text(json.dumps({"failed": ["search"], "missing": [], "adapters_used": used}))
    assert adapters.learn(out, made, "example-search") == 1, "a failed test keeps nothing"
    test.write_text(json.dumps({"failed": [], "missing": [], "adapters_used": used}))
    for bad in ("TOKEN = 'abcdefghijklmnop1234'\n", "# for the shop\n"):
        made.write_text(good + bad)
        test.touch()
        assert adapters.learn(out, made, "example-search") == 1, "a key or the name of the site is refused"
    made.write_text(good)
    test.touch()
    assert adapters.learn(out, made, "example-search") == 0 and (library / "example-search.py").exists(), "a proven adapter is kept"
    made.unlink()
    (out / "report.json").write_text(json.dumps({"missing": [missed[0], {**missed[0], "body": "{}"}]}))
    assert adapters.adapt(out) == [] and (out / "adapters/example-search.py").exists(), "the next site gets it from the library"

with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp)
    (out / "files").mkdir()
    (out / "files/a").write_text('<a href="https://github.com/shop/site/edit/main/a.md"> "https:\\/\\/github.com\\/react\\/react" https://github.com/features/copilot')
    entries = {"shop.test/": {"status": 200, "type": "text/html", "file": "a"}, "api.bitbucket.org/2.0/repositories/team/code/src/x.ts": {"status": 200, "type": "text/plain"}}
    (out / "index.json").write_text(json.dumps({"origin": "https://shop.test/", "entries": entries}))
    (out / "pages.json").write_text(json.dumps({"https://shop.test/": {"status": 200}, "https://shop.test/x": {"status": 0}}))
    seen = monitor.data(out)
    assert (seen["pages"], seen["bad"], seen["files"][0][2]) == (2, 1, "a"), seen
    scrap.write_readme(out)
    assert f"{scrap.PYTHON} serve.py" in (out / "README.md").read_text("utf8")
    names = [r["url"] for r in sources.find(out)]
    assert names == ["https://github.com/shop/site", "https://bitbucket.org/team/code", "https://github.com/react/react"], names
    assert sources.clone(out, ["file:///x/y", "https://github.com/../x", "https://example.com/a/b"]) == 1 and not (out / "source").exists(), "only public hosts"
print("ok")
