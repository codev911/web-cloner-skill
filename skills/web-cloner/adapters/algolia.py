"""Algolia search (also DocSearch): answers from the text of the recorded pages."""

import html
import json
import re
from urllib.parse import parse_qs, urlsplit

# If the site shows nothing or wrong links, compare the fields in `row` with a hit in a recorded answer (OUT/files/*.algolia.net/).


def detect(method, url, body):
    """Is this a search request to Algolia?"""
    return (
        method == "POST"
        and bool(re.search(r"\.algolia(net\.com|\.net)$", urlsplit(url).netloc))
        and "quer" in urlsplit(url).path
    )


def row(page):
    """One page as an Algolia hit, with the fields that DocSearch shows too."""
    title = re.split(r" [|\u2013\u2014-] ", page["title"])[0]
    return {
        "path": page["path"],
        "url": page["path"],
        "title": title,
        "description": page["description"],
        "content": page["text"][:20000],
        "type": "lvl1",
        "anchor": None,
        "hierarchy": {
            "lvl0": title,
            "lvl1": title,
            "lvl2": None,
            "lvl3": None,
            "lvl4": None,
            "lvl5": None,
            "lvl6": None,
        },
    }


def index_of(path, names):
    """The index whose name is the first part of the address, when the site splits its search like that."""
    first = path.strip("/").split("/")[0].replace("-", " ").lower()
    return next((n for n in names if n.lower() == first), None)


def answer(request, pages, names):
    """Answer one query: pages with all words, the best title first."""
    q = {k: v[0] for k, v in parse_qs(request.get("params", ""), keep_blank_values=True).items()} | {
        k: v for k, v in request.items() if k != "params"
    }
    query, page, size = str(q.get("query", "")), int(q.get("page", 0)), int(q.get("hitsPerPage", 8))
    pre, post, words = q.get("highlightPreTag", "<em>"), q.get("highlightPostTag", "</em>"), query.lower().split()
    found = []
    split = any(index_of(p["path"], names) for p in pages)
    for r in map(row, pages):
        title, text = r["title"].lower(), (r["description"] + " " + r["content"]).lower()
        if (not split or index_of(r["path"], names) == request.get("indexName")) and all(
            w in title or w in text for w in words
        ):
            found.append((title != query.lower(), -sum(w in title for w in words), len(title), r))
    found.sort(key=lambda x: x[:3])
    best: dict[str, tuple] = {}
    for f in found:  # tabs of one page share a title
        best.setdefault(f[3]["title"], f)
    found = list(best.values())
    mark = re.compile("|".join(re.escape(html.escape(w)) for w in words), re.I) if words else None

    def high(t):
        v, n = (
            mark.subn(lambda m: pre + m[0] + post, html.escape(t, quote=False))
            if mark
            else (html.escape(t, quote=False), 0)
        )
        return {"value": v, "matchLevel": "full" if n else "none", "matchedWords": words if n else []}

    def around(t):
        """Some words before and after the first match, as the service sends for a snippet."""
        at = min((i for i in (t.lower().find(w) for w in words) if i >= 0), default=0)
        a = t.rfind(" ", 0, max(0, at - 60)) + 1
        return ("..." if a else "") + t[a : at + 140].rsplit(" ", 1)[0]

    hits = []
    for *_, r in found[page * size : (page + 1) * size]:
        marks = {k: high(r[k]) for k in ("title", "description", "content")}
        marks["hierarchy"] = {k: high(v) for k, v in r["hierarchy"].items() if v}
        hits.append(
            {
                **r,
                "objectID": r["path"],
                "_highlightResult": marks,
                "_snippetResult": {**marks, "content": high(around(r["content"]))},
            }
        )
    return {
        "hits": hits,
        "nbHits": len(found),
        "page": page,
        "nbPages": -(-len(found) // size),
        "hitsPerPage": size,
        "exhaustiveNbHits": True,
        "query": query,
        "params": request.get("params", ""),
        "index": request.get("indexName"),
        "processingTimeMS": 1,
    }


def handle(method, url, body, store):
    """Answer a request with one or more queries."""
    if not detect(method, url, body) or store.find(method, url, body):  # a real recorded answer is better
        return None
    d = json.loads(body)
    names = {r.get("indexName") for r in d.get("requests", [])} - {None}
    data = (
        {"results": [answer(r, store.pages(), names) for r in d["requests"]]}
        if "requests" in d
        else answer(d, store.pages(), names)
    )
    return 200, "application/json", json.dumps(data).encode()
