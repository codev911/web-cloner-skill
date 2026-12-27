"""The command line, the choice of the container engine and the files that it writes."""

import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock

from kit import SKILL, CopyTest

import monitor
import scrap
import sources


def main(*args):
    """Run the command line. Returns (exit code or message, printed text)."""
    with mock.patch("sys.argv", ["scrap.py", *map(str, args)]), contextlib.redirect_stdout(io.StringIO()) as text:
        try:
            code = scrap.main()
        except SystemExit as e:
            code = e.code
    return code, text.getvalue()


class CommandLine(CopyTest):
    def test_versions_agree(self):
        plugin = json.loads((SKILL.parent.parent / ".claude-plugin/plugin.json").read_text())
        self.assertEqual(main("--version"), (0, plugin["version"] + "\n"))

    def test_only_web_addresses(self):
        self.assertIn("Not a web address", main("all", "file:///etc/passwd", self.out)[0])

    def test_a_folder_with_other_files_is_left_alone(self):
        (self.out / "mine.txt").write_text("mine")
        self.assertIn("not from this tool", main("all", "https://shop.test", self.out)[0])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["files", "mine.txt"])

    def test_not_a_copy(self):
        self.assertIn("is not a copy", main("verify", self.out)[0])


class Engine(unittest.TestCase):
    def choose(self, working, forced=""):
        with (
            mock.patch.object(scrap, "probe", lambda name: None if name in working else "not on PATH"),
            mock.patch.dict(os.environ, {"SCRAP_CONTAINER_ENGINE": forced}),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return scrap.find_engine()

    def test_podman_first_then_docker(self):
        self.assertEqual(self.choose({"podman", "docker"}), "podman")
        self.assertEqual(self.choose({"docker"}), "docker")

    def test_forced_engine_has_no_fallback(self):
        self.assertEqual(self.choose({"podman", "docker"}, "docker"), "docker")
        for working, forced in (({"podman"}, "docker"), (set(), ""), ({"podman"}, "lxc")):
            with self.assertRaises(SystemExit):
                self.choose(working, forced)

    def command(self, engine, online):
        with mock.patch.object(scrap.subprocess, "run", return_value=CompletedProcess([], 0)) as run:
            scrap.container(engine, Path("copy"), "verify.py", ["--checks"], online)
        return run.call_args.args[0]

    def test_verify_has_no_network(self):
        self.assertIn("--network=none", self.command("podman", False))
        self.assertNotIn("--network=none", self.command("podman", True))

    @unittest.skipIf(os.name == "nt", "Windows has no user numbers")
    def test_files_belong_to_the_user(self):
        self.assertIn("0:0", self.command("podman", True))
        self.assertIn(f"{os.getuid()}:{os.getgid()}", self.command("docker", True))


class Reports(CopyTest):
    def setUp(self):
        super().setUp()
        links = (
            '<a href="https://github.com/shop/site/edit/main/a.md"> "https:\\/\\/github.com\\/react\\/react" '
            "https://github.com/features/copilot"
        )
        self.record(
            {
                "shop.test/": ("text/html", links.encode()),
                "api.bitbucket.org/2.0/repositories/team/code/src/x.ts": ("text/plain", b""),
            },
            pages={"https://shop.test/": {"status": 200}, "https://shop.test/x": {"status": 0}},
        )

    def test_monitor_counts(self):
        self.write("state.json", {"waiting": [1, 2]})
        seen = monitor.data(self.out)
        self.assertEqual((seen["pages"], seen["bad"], seen["waiting"], len(seen["files"])), (2, 1, 2, 2))

    def test_monitor_survives_a_half_written_file(self):
        (self.out / "pages.json").write_text('{"https://sh')
        self.assertEqual(monitor.data(self.out)["pages"], 0)

    def test_readme_says_how_to_open_the_copy(self):
        scrap.write_readme(self.out)
        self.assertIn(f"{scrap.PYTHON} serve.py", (self.out / "README.md").read_text("utf8"))

    def test_repositories_best_first(self):
        self.assertEqual(
            [r["url"] for r in sources.find(self.out)],
            ["https://github.com/shop/site", "https://bitbucket.org/team/code", "https://github.com/react/react"],
        )

    def test_clone_only_from_public_hosts(self):
        bad = ["file:///x/y", "https://github.com/../x", "https://example.com/a/b", "--upload-pack=x"]
        with mock.patch.object(sources, "git") as git:
            self.assertEqual(sources.clone(self.out, bad), 1)
        git.assert_not_called()
