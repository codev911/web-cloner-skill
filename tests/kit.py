"""What the tests share: the path to the scripts, and a small recorded copy."""

import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent.parent / "skills/web-cloner"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SKILL / "scripts"))
# The recorder and the verifier run in a container that has Playwright. Their plain functions need only the name.
sys.modules.setdefault("playwright", mock.MagicMock())
sys.modules.setdefault("playwright.async_api", mock.MagicMock())

import serve  # noqa: E402


class CopyTest(unittest.TestCase):
    """A test with an empty folder for a copy."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "copy"
        (self.out / "files").mkdir(parents=True)

    def patch(self, module, name, value):
        """Replace a name in a module until the test ends."""
        change = mock.patch.object(module, name, value)
        change.start()
        self.addCleanup(change.stop)

    def write(self, name, value):
        """Write one of the JSON files of the copy."""
        (self.out / name).write_text(json.dumps(value), "utf8")

    def record(self, entries, redirects=None, pages=None):
        """Store responses: {key: (type, bytes)} and {key: location}."""
        index = {}
        for i, (k, (ctype, data)) in enumerate(entries.items()):
            (self.out / "files" / str(i)).write_bytes(data)
            index[k] = {"status": 200, "type": ctype, "file": str(i)}
        for k, to in (redirects or {}).items():
            index[k] = {"status": 301, "type": "text/html", "location": to}
        self.write("index.json", {"origin": "https://shop.test/", "entries": index})
        self.write("pages.json", pages or {})

    def serve(self):
        """Start the copy. Requests without a recording are added to self.missed."""
        self.missed: list[dict] = []
        self.server = serve.start(self.out, 0, self.missed.append)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path, data=None, **head):
        """(status, bytes) from the running copy."""
        address = f"http://127.0.0.1:{self.server.server_port}{path}"
        try:
            with urllib.request.urlopen(urllib.request.Request(address, data, head)) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()
