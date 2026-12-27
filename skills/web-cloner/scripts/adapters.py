"""Find, create and keep adapters: small files that answer requests which depend on what a visitor types.

An adapter has a first line that says what it is for, and two functions:
  detect(method, url, body) -> bool                  is this request mine? Uses the kind of service, never one site's name
  handle(method, url, body, store) -> (status, content_type, bytes) or None
"""

import ast
import json
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from serve import load

LIBRARY = Path(__file__).resolve().parent.parent / "adapters"
SECRET = re.compile(
    r"(?i)(api[_-]?key|token|secret|authorization|password)[\"']?\s*[:=]\s*[\"'][\w./+-]{12,}|eyJ[\w-]{20,}\."
)


def purpose(path):
    """The first line of the docstring of an adapter."""
    return (ast.get_docstring(ast.parse(path.read_text("utf8"))) or "no description").splitlines()[0]


def show():
    """List the adapters of the skill."""
    for f in sorted(LIBRARY.glob("*.py")):
        print(f"{f.stem:20} {purpose(f)}")


def unanswered(out):
    """Requests without a recording, from the last verify and the last test."""
    found = {}
    for name in ("report.json", "test-report.json"):
        if (out / name).exists():
            for m in json.loads((out / name).read_text("utf8"))["missing"]:
                found[m["method"], m["url"], m["body"]] = m
    return list(found.values())


def shape(x, depth=0):
    """A short picture of a JSON value: enough to copy its form."""
    if isinstance(x, dict):
        return {k: shape(v, depth + 1) for k, v in list(x.items())[:40]} if depth < 7 else "{...}"
    if isinstance(x, list):
        return [shape(x[0], depth + 1), f"... {len(x)} in all"] if x else []
    return x[:120] + "..." if isinstance(x, str) and len(x) > 120 else x


def sample(out, method, url):
    """A recorded answer of the same address, whatever the question was."""
    entries = json.loads((out / "index.json").read_text("utf8"))["entries"]
    p = urlsplit(url)
    for k, e in entries.items():
        same = k.startswith(f"{method} {p.netloc}{p.path}") if method != "GET" else k.split("?")[0] == p.netloc + p.path
        if same and e.get("file") and e["status"] < 400:
            text = (out / "files" / e["file"]).read_text("utf8", "replace")
            try:
                return e["file"], json.dumps(shape(json.loads(text)), indent=1, ensure_ascii=False)[:6000]
            except ValueError:
                return e["file"], text[:1500]
    return None, "No answer of this address was recorded. Do the action once on the live site and look at its answer."


SKELETON = '''"""TODO one line: which kind of service this answers, for example "Typesense search"."""
import json
import re
from urllib.parse import parse_qs, urlsplit

# The request that had no recording:
#   {method} {url}
#   body: {body}
#
# The form of a real answer (OUT/files/{file}). Return the same fields:
{answer}


def detect(method, url, body):
    # TODO recognise the service by its host, path or body, not by the name of this site.
    return method == {method!r} and urlsplit(url).netloc == {host!r}


def handle(method, url, body, store):
    if not detect(method, url, body) or store.find(method, url, body):
        return None  # not mine, or the real answer was recorded
    # TODO build the answer from the copy: store.pages() gives url, title and text of every page.
    raise NotImplementedError("write this adapter")
'''


def adapt(out):
    """Use an adapter from the library for each unanswered request, or write a file to fill in. Returns what is left to write."""
    todo, mine = unanswered(out), out / "adapters"
    left: list[Path] = []
    mine.mkdir(exist_ok=True)
    if not todo:
        print("adapt: every request has an answer")
        return left
    have = {f.name: load(f) for f in sorted(mine.glob("*.py"))}
    fresh = set()  # copied in this call, so not tried yet
    library = {f: load(f) for f in sorted(LIBRARY.glob("*.py"))}
    for m in todo:
        ask = (m["method"], m["url"], m["body"].encode())
        used = next((n for n, a in have.items() if a.detect(*ask)), None)
        if used in fresh:
            continue
        if used:
            print(f"  {m['method']} {m['url'][:90]}\n    has {mine / used}, but it gave no answer: correct it")
            left.append(mine / used)
            continue
        found = next((f for f, a in library.items() if a.detect(*ask)), None)
        if found:
            shutil.copyfile(found, mine / found.name)
            have[found.name] = library[found]
            fresh.add(found.name)
            print(f"  {m['method']} {m['url'][:90]}\n    library adapter '{found.stem}' ({purpose(found)})")
            continue
        if m["method"] == "GET" and "?" not in m["url"]:
            print(f"  GET {m['url'][:120]}\n    a plain file: use repair, not an adapter")
            continue
        host = urlsplit(m["url"]).netloc
        f = mine / (re.sub(r"\W+", "-", host + urlsplit(m["url"]).path).strip("-")[:60] + ".py")
        if not f.exists():
            file, answer = sample(out, m["method"], m["url"])
            f.write_text(
                SKELETON.format(
                    method=m["method"],
                    url=m["url"][:300],
                    body=" ".join(m["body"][:600].split()),
                    file=file,
                    host=host,
                    answer="\n".join("#   " + x for x in answer.splitlines()),
                ),
                "utf8",
            )
        have[f.name] = load(f)
        left.append(f)
        print(f"  {m['method']} {m['url'][:90]}\n    no adapter in the library. Write {f}")
    print("adapt: " + (f"{len(set(left))} to write, then run test and learn" if left else "done, now run test again"))
    return left


def learn(out, path, name):
    """Keep a proven adapter in the skill, so that the next site with this service works at once."""
    f, text = Path(path).resolve(), Path(path).read_text("utf8")
    report = out / "test-report.json"
    site = urlsplit(json.loads((out / "index.json").read_text("utf8"))["origin"]).netloc
    brand = max(site.split(":")[0].split(".")[:-1] or [site], key=len)
    wrong = []
    if f.parent != (out / "adapters").resolve():
        wrong.append(f"it must be in {out / 'adapters'}, where test uses it")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", name):
        wrong.append("the name takes small letters, digits and hyphens, for example typesense")
    if not report.exists() or json.loads(report.read_text())["failed"] or json.loads(report.read_text())["missing"]:
        wrong.append("the last test did not pass")
    elif report.stat().st_mtime < f.stat().st_mtime:
        wrong.append("it changed after the last test: run test again")
    elif f.name not in json.loads(report.read_text()).get("adapters_used", []):
        wrong.append("the last test never used it: add a check that does")
    if "TODO" in text or "NotImplementedError" in text:
        wrong.append("a TODO is left")
    if SECRET.search(text):
        wrong.append("it holds something like a key or a password")
    if brand.lower() in text.lower():
        wrong.append(
            f"it names this site ({brand}): recognise the service instead, and remove the comments with the sample"
        )
    mod = load(f)
    if not all(callable(getattr(mod, x, None)) for x in ("detect", "handle")):
        wrong.append("detect or handle is missing")
    elif mod.detect("GET", "https://example.com/about", b"") or mod.detect(
        "POST", "https://example.com/contact", b"a=1"
    ):
        wrong.append("detect says yes to requests that have nothing to do with it")
    to = LIBRARY / f"{name}.py"
    if to.exists() and to.read_text("utf8") == text:
        print(f"learn: '{name}' is already in the library")
        return 0
    if to.exists():
        wrong.append(f"the library has another '{name}': merge the two by hand into {to}, or choose another name")
    if wrong:
        print("learn: not kept", *wrong, sep="\n  - ")
        return 1
    shutil.copyfile(f, to)
    print(f"learn: kept as '{name}': {purpose(to)}")
    return 0
