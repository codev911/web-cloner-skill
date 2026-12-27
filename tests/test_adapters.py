"""Adapters: made from a request without an answer, and kept only after a passed test."""

import json
from unittest import mock

from kit import SKILL, CopyTest

import adapters
from serve import key, load

ASK = "https://find.example-search.net/multi"
PATH = "/_ext/find.example-search.net/multi"
GOOD = """'Example search.'
import json
from urllib.parse import urlsplit
def detect(method, url, body):
    return method == 'POST' and urlsplit(url).netloc.endswith('.example-search.net')
def handle(method, url, body, store):
    if detect(method, url, body) and not store.find(method, url, body):
        return 200, 'application/json', json.dumps({'hits': [{'name': json.loads(body)['q']}]}).encode()
"""


class Library(CopyTest):
    def setUp(self):
        super().setUp()
        self.library = self.tmp / "library"
        self.library.mkdir()
        self.patch(adapters, "LIBRARY", self.library)
        self.record({key(ASK, "POST", b'{"q":"old"}'): ("application/json", b'{"hits":[{"name":"old"}]}')})
        self.missing = {"method": "POST", "url": ASK, "body": '{"q":"new"}'}
        self.write("report.json", {"missing": [self.missing]})

    def learn(self, code, failed=(), used=True):
        """Try to keep an adapter with this code after a test with this result."""
        [made] = adapters.adapt(self.out)
        made.write_text(code)
        self.write(
            "test-report.json", {"failed": list(failed), "missing": [], "adapters_used": [made.name] if used else []}
        )
        return adapters.learn(self.out, made, "example-search")

    def test_new_file_shows_a_real_answer(self):
        [made] = adapters.adapt(self.out)
        self.assertIn("find.example-search.net", made.read_text())
        self.assertIn('"name": "old"', made.read_text())

    def test_text_of_a_site_stays_a_comment(self):
        self.missing["body"] += "\r\nraise SystemExit('ran text of the site')"
        self.write("report.json", {"missing": [self.missing]})
        [made] = adapters.adapt(self.out)
        load(made)

    def test_unfinished_adapter_is_refused(self):
        [made] = adapters.adapt(self.out)
        self.assertEqual(adapters.learn(self.out, made, "example-search"), 1)

    def test_refused_after_a_failed_test(self):
        self.assertEqual(self.learn(GOOD, failed=["search"]), 1)

    def test_refused_when_the_test_did_not_use_it(self):
        self.assertEqual(self.learn(GOOD, used=False), 1)

    def test_refused_with_a_key(self):
        self.assertEqual(self.learn(GOOD + "TOKEN = 'abcdefghijklmnop1234'\n"), 1)

    def test_refused_with_the_name_of_the_site(self):
        self.assertEqual(self.learn(GOOD + "# for the shop\n"), 1)

    def test_kept_and_used_for_the_next_site(self):
        self.assertEqual(self.learn(GOOD), 0)
        self.assertTrue((self.library / "example-search.py").exists())
        for f in (self.out / "adapters").glob("*.py"):
            f.unlink()
        self.assertEqual(adapters.adapt(self.out), [])
        self.assertTrue((self.out / "adapters/example-search.py").exists())

    def test_answers_but_a_recorded_answer_wins(self):
        (self.out / "adapters").mkdir()
        (self.out / "adapters/example.py").write_text(GOOD)
        self.serve()
        self.assertIn(b"new", self.get(PATH, b'{"q":"new"}')[1])
        self.assertIn(b"old", self.get(PATH, b'{"q":"old"}')[1])
        self.assertEqual(self.server.RequestHandlerClass.adapters_used, {"example.py"})  # type: ignore[attr-defined]

    def test_broken_adapter_does_not_stop_the_copy(self):
        (self.out / "adapters").mkdir()
        (self.out / "adapters/broken.py").write_text("def handle(*a):\n    raise ValueError('broken')\n")
        self.serve()
        self.assertEqual(self.get(PATH, b'{"q":"new"}')[0], 404)


class Algolia(CopyTest):
    def setUp(self):
        super().setUp()
        self.adapter = load(SKILL / "adapters/algolia.py")
        page = {"description": "", "text": "Use a button to start."}
        self.pages = [
            {**page, "path": "/forms", "title": "Forms | Shop"},
            {**page, "path": "/button", "title": "Button | Shop"},
            {**page, "path": "/button/code", "title": "Button | Shop"},
            {**page, "path": "/color", "title": "Color | Shop", "text": "Red <b>"},
        ]

    def search(self, query, **more):
        return self.adapter.answer({"query": query, "indexName": "docs", **more}, self.pages, {"docs"})

    def test_best_title_first_and_each_title_once(self):
        self.assertEqual([h["path"] for h in self.search("button")["hits"]], ["/button", "/forms"])

    def test_pages_of_results(self):
        second = self.search("button", hitsPerPage=1, page=1)
        self.assertEqual(([h["path"] for h in second["hits"]], second["nbHits"], second["nbPages"]), (["/forms"], 2, 2))

    def test_marks_words_and_escapes_html(self):
        [hit] = self.search("red")["hits"]
        self.assertEqual(hit["_highlightResult"]["content"]["value"], "<em>Red</em> &lt;b&gt;")

    def test_nothing_found(self):
        self.assertEqual(self.search("zebra")["hits"], [])

    def test_detects_the_service_only(self):
        self.assertTrue(self.adapter.detect("POST", "https://x-dsn.algolia.net/1/indexes/*/queries", b""))
        self.assertFalse(self.adapter.detect("POST", "https://algolia.net.evil.test/1/indexes/*/queries", b""))

    def test_several_queries_in_one_request(self):
        store = mock.Mock(find=lambda *a: None, pages=lambda: self.pages)
        body = json.dumps({"requests": [{"indexName": "docs", "params": "query=color"}]}).encode()
        status, _, data = self.adapter.handle("POST", "https://x.algolia.net/1/indexes/*/queries", body, store)
        self.assertEqual((status, json.loads(data)["results"][0]["hits"][0]["path"]), (200, "/color"))
