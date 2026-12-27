"""The Crawl4AI container and its key. No real container engine is used."""

import os
import stat
import unittest
from subprocess import CompletedProcess
from unittest import mock

from kit import CopyTest

import server


class Container(CopyTest):
    def setUp(self):
        super().setUp()
        self.answers: dict[str, str] = {}  # command of the engine -> its output
        self.calls: list[tuple[str, ...]] = []
        self.accepted = "right"
        for name, value in {
            "KEY_FILE": self.tmp / ".api-key",
            "run": self.run_engine,
            "call": lambda base, path, key="", **_: (200 if key == self.accepted else 401, ""),
        }.items():
            self.patch(server, name, value)

    def run_engine(self, engine, *args, env=None, data=None):
        self.calls.append(args)
        return CompletedProcess(args, 0, self.answers.get(args[0], ""), "")

    def test_existing_takes_the_running_server_and_not_a_recorder(self):
        self.answers["ps"] = (
            "recorder|docker.io/unclecode/crawl4ai:0.9.7|running\n"
            "stopped|docker.io/unclecode/crawl4ai:0.9.7|exited\n"
            "server|docker.io/unclecode/crawl4ai:0.9.7|running\n"
            "other|docker.io/library/redis:8|running\n"
        )
        ports = {"recorder": "{}", "stopped": '{"11235/tcp":[]}', "server": '{"11235/tcp":[]}'}

        def run(engine, *args, env=None, data=None):
            return CompletedProcess(args, 0, self.answers["ps"] if args[0] == "ps" else ports[args[-1]], "")

        with mock.patch.object(server, "run", run):
            self.assertEqual(server.existing("podman", {}), ("server", "running"))

    def test_no_server(self):
        self.assertIsNone(server.existing("podman", {}))

    def test_address_reads_the_published_port(self):
        self.answers["port"] = "0.0.0.0:40123\n"
        self.assertEqual(server.address("docker", "x", {}), "http://127.0.0.1:40123")

    def test_saved_key_is_used(self):
        server.save_key("right")
        self.assertEqual(server.find_key("docker", "x", "", {}), "right")
        self.assertEqual(self.calls, [])

    def test_key_of_the_container_replaces_a_wrong_one(self):
        server.save_key("wrong")
        self.answers["inspect"] = "PATH=/bin\nCRAWL4AI_API_TOKEN=right\n"
        self.assertEqual(server.find_key("docker", "x", "", {}), "right")
        self.assertEqual(server.KEY_FILE.read_text(), "right")

    def test_unknown_key_stops_without_printing_one(self):
        self.answers["inspect"] = "CRAWL4AI_API_TOKEN=not-accepted\n"
        with self.assertRaises(SystemExit) as stop:
            server.find_key("docker", "x", "", {})
        self.assertNotIn("not-accepted", str(stop.exception))

    def test_new_key_is_not_in_the_command(self):
        self.assertEqual(server.create("docker", "image", {}), "crawl4ai")
        key = server.KEY_FILE.read_text()
        self.assertEqual(len(key), 64)
        self.assertFalse([c for c in self.calls if any(key in x for x in c)])

    @unittest.skipIf(os.name == "nt", "Windows has no file modes")
    def test_only_the_user_can_read_the_key(self):
        server.KEY_FILE.write_text("old")
        server.KEY_FILE.chmod(0o644)
        server.save_key("new")
        self.assertEqual(stat.S_IMODE(server.KEY_FILE.stat().st_mode), 0o600)
