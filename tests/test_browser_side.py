"""Plain functions of the scripts that run in the container. The recorder itself: scrap.py selftest."""

import contextlib
import io
import unittest

import kit  # noqa: F401  (sets the path)

import record
import verify

PAGE = {"text": 1000, "images": 5, "controls": 9, "svg": 0, "links": 20, "color": "white", "broken": [], "errors": []}


class Record(unittest.TestCase):
    def test_join(self):
        self.assertEqual(record.join("https://a.test/x/", "../y?a=1&amp;b=2#top"), "https://a.test/y?a=1&b=2")
        for bad in ("mailto:me@a.test", "javascript:void 0", "/${id}", "https://[broken"):
            self.assertEqual(record.join("https://a.test/", bad), "", bad)

    def test_ext(self):
        self.assertEqual([record.ext(u) for u in ("https://a.test/x.PNG?v=1", "https://a.test/v1.2/x")], ["png", ""])

    def test_options(self):
        self.assertEqual(record.options(["https://a.test", "--only"]).max_pages, 1)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            record.options(["https://a.test", "--depth", "-1"])


class Verify(unittest.TestCase):
    def test_small_differences_are_allowed(self):
        self.assertEqual(verify.differences(PAGE, {**PAGE, "text": 1030, "links": 22}), [])

    def test_real_differences_are_named(self):
        copy = {**PAGE, "text": 500, "controls": 2, "color": "black", "broken": ["a.png"], "errors": ["x is undefined"]}
        self.assertEqual(len(verify.differences(PAGE, copy)), 5)

    def test_errors_of_the_live_site_do_not_count(self):
        self.assertEqual(verify.differences({**PAGE, "errors": ["old"]}, {**PAGE, "errors": ["old"]}), [])
