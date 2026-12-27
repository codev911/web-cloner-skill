"""The local server: it must answer as the live site did, and never from outside the copy."""

from kit import CopyTest

from serve import Store, key

ASK = "https://find.test/multi"


class Replay(CopyTest):
    def setUp(self):
        super().setUp()
        self.record(
            {
                "shop.test/": ("text/html", b"<html><head></head><body>\xe9</body></html>"),
                "shop.test/a.js?v=1": ("text/javascript", b"1"),
                "cdn.test/x.png": ("image/png", b"PNG"),
                key(ASK, "POST", b'{"q":"old"}'): ("application/json", b"old answer"),
            },
            {"shop.test/old": "https://shop.test/", "shop.test/dir/": "https://shop.test/dir"},
        )
        self.serve()

    def test_page_keeps_its_bytes_and_gets_the_shim(self):
        status, page = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"/_replay/shim.js", page)
        self.assertIn(b"\xe9", page)

    def test_cache_buster_does_not_matter(self):
        self.assertEqual(self.get("/a.js?v=1&_=99")[1], b"1")

    def test_file_of_another_host(self):
        self.assertEqual(self.get("/_ext/cdn.test/x.png")[1], b"PNG")

    def test_range(self):
        self.assertEqual(self.get("/_ext/cdn.test/x.png", Range="bytes=1-"), (206, b"NG"))

    def test_redirect_stays_inside_the_copy(self):
        self.assertEqual(self.get("/old"), self.get("/"))

    def test_redirect_without_a_target_ends(self):
        self.assertEqual(self.get("/dir/")[0], 404)

    def test_nextjs_data_request_falls_back_to_the_full_page(self):
        self.assertEqual(self.get("/", RSC="1")[0], 404)
        self.assertEqual(self.missed, [])

    def test_no_files_outside_the_copy(self):
        (self.tmp / "secret.txt").write_text("secret")
        for path in ("/../../secret.txt", "/..%2f..%2fsecret.txt", "/_ext/../../secret.txt"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_only_a_new_question_is_reported(self):
        self.assertEqual(self.get("/_ext/find.test/multi", b'{"q":"old"}'), (200, b"old answer"))
        self.assertEqual(self.missed, [])
        self.assertEqual(self.get("/_ext/find.test/multi", b'{"q":"new"}')[0], 404)
        self.assertEqual([(m["method"], m["url"]) for m in self.missed], [("POST", ASK)])


class Pages(CopyTest):
    def test_text_without_the_menu_and_lines_of_most_pages(self):
        pages = {}
        for d in ("rendered", "text"):
            (self.out / d).mkdir()
        for n in "abcd":
            pages[f"https://shop.test/{n}"] = {"status": 200, "title": n, "rendered": f"rendered/{n}.html"}
            (self.out / f"rendered/{n}.html").write_text('<meta name="description" content="A &amp; B">')
            (self.out / f"text/{n}.md").write_text(f"menu\n# Title {n}\nonly {n}\nfooter")
        self.record({}, pages=pages)
        first = Store(self.out).pages()[0]
        self.assertEqual((first["path"], first["description"], first["text"]), ("/a", "A & B", "Title a only a"))
