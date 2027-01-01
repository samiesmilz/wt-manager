"""The caches `ws clear` may empty, and everything it must leave alone."""
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import wsclear
import wsmemory
import wsspace


class Home(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        env = mock.patch.dict(os.environ, {"HOME": self.home, "XDG_STATE_HOME": self.home + "/state"})
        env.start(); self.addCleanup(env.stop)
        for name, value in (("FLOOR", 1), ("processes", lambda: [])):
            p = mock.patch.object(wsclear, name, value)
            p.start(); self.addCleanup(p.stop)
        which = mock.patch.object(wsclear.shutil, "which", lambda _: None)   # never this Mac's own tools
        which.start(); self.addCleanup(which.stop)

    def put(self, rel, size=8192):
        p = Path(self.home, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
        return p

    def found(self):
        return {t.id: t for t in wsclear.survey(self.home)}

    def run_cli(self, *args, **kw):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(wsclear.time, "sleep"):
            rc = wsclear.run(*args, **kw)
        return rc, out.getvalue(), err.getvalue()


class TheList(Home):
    def test_it_lists_known_caches_and_nothing_else(self):
        self.put(".npm/_cacache/a"); self.put(".npm/_npx/tool/index.js")
        self.put("Library/Caches/SomeApp/data"); self.put("Library/Caches/ms-playwright/browser")
        self.put("Documents/work.txt"); self.put(".cargo/config.toml")
        self.assertEqual(set(self.found()), {"npm"})
        self.assertEqual(self.found()["npm"].paths, [self.home + "/.npm/_cacache"])

    def test_every_place_is_inside_home_and_is_a_cache(self):
        for t in wsclear.targets(self.home):
            for p in t.paths:
                self.assertTrue(p.startswith(self.home + "/"), p)
                self.assertRegex(p, r"/(Library/Caches/.+|\.npm/_cacache|\.gradle/caches|DerivedData"
                                    r"|\.cargo/registry/(cache|src))")

    def test_a_link_is_never_offered(self):
        self.put("precious/file")
        os.makedirs(self.home + "/.npm")
        os.symlink(self.home + "/precious", self.home + "/.npm/_cacache")
        self.assertEqual(self.found(), {})

    def test_a_linked_parent_is_never_offered(self):
        self.put("elsewhere/_cacache/file")
        os.symlink(self.home + "/elsewhere", self.home + "/.npm")
        self.assertEqual(self.found(), {})

    def test_an_update_that_just_arrived_is_left_to_install(self):
        self.put("Library/Caches/com.app.ShipIt/update.zip")
        self.assertNotIn("updates", self.found())
        for p in ("Library/Caches/com.app.ShipIt/update.zip", "Library/Caches/com.app.ShipIt"):
            os.utime(Path(self.home, p), (1, 1))
        self.assertIn("updates", self.found())


class InUse(unittest.TestCase):
    def busy(self, ident, exe, args=""):
        t = next(t for t in wsclear.targets("/Users/x") if t.id == ident)
        return wsclear.busy_with(t, [(exe, args or exe)])

    def test_what_blocks_each(self):
        for ident, exe, args in (
                ("chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", ""),
                ("gradle", "/usr/bin/java", "java -cp x org.gradle.launcher.daemon.bootstrap.GradleDaemon 8.1"),
                ("docker", "/usr/local/bin/docker", "docker build -t x ."),
                ("docker", "/x/docker-buildx", "/x/docker-buildx buildx build -f D ."),
                ("npm", "node", "node /opt/homebrew/bin/npm install"), ("npm", "npm", "npm ci"),
                ("pnpm", "node", "node /x/pnpm.cjs install --frozen-lockfile"),
                ("yarn", "node", "node /x/yarn.js"), ("cargo", "/x/bin/cargo", "cargo build"),
                ("swiftpm", "/Applications/Xcode.app/Contents/MacOS/Xcode", "")):
            self.assertTrue(self.busy(ident, exe, args), (ident, args))

    def test_what_does_not(self):
        for ident, exe, args in (
                ("chrome", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", ""),
                ("npm", "npm", "npm exec some-server@latest"), ("npm", "node", "node server.js"),
                ("docker", "/x/com.docker.backend", "com.docker.backend run"),
                ("pnpm", "node", "node /x/pnpm.cjs dev")):
            self.assertEqual(self.busy(ident, exe, args), "", (ident, args))

    def test_not_knowing_counts_as_in_use(self):
        t = wsclear.targets("/Users/x")[0]
        self.assertTrue(wsclear.busy_with(t, None))


class Clearing(Home):
    def test_nothing_goes_without_yes_or_without_a_name(self):
        f = self.put(".npm/_cacache/a")
        self.assertEqual(self.run_cli(["npm"], False)[0], 0)
        self.assertEqual(self.run_cli([], True)[0], 2)
        self.assertTrue(f.exists())

    def test_it_empties_the_folder_and_keeps_it_and_its_neighbours(self):
        f, other = self.put(".npm/_cacache/deep/er/a"), self.put(".npm/_npx/tool")
        yarn = self.put("Library/Caches/Yarn/v6/p")
        rc, out, _ = self.run_cli(["npm"], True)
        self.assertEqual(rc, 0, out)
        self.assertFalse(f.exists())
        self.assertTrue(f.parents[2].is_dir() and other.exists() and yarn.exists())

    def test_links_inside_are_removed_not_followed(self):
        kept = self.put("work/only-copy")
        self.put(".npm/_cacache/sub/a")
        os.symlink(kept.parent, self.home + "/.npm/_cacache/link")
        os.symlink(kept.parent, self.home + "/.npm/_cacache/sub/link")
        os.symlink(kept, self.home + "/.npm/_cacache/file-link")
        self.assertEqual(self.run_cli(["npm"], True)[0], 0)
        self.assertEqual(os.listdir(self.home + "/.npm/_cacache"), [])
        self.assertTrue(kept.exists())

    def test_read_only_downloads_go_too(self):
        f = self.put(".cargo/registry/src/crate/lib.rs")
        os.chmod(f, 0o400); os.chmod(f.parent, 0o500)
        rc, out, _ = self.run_cli(["cargo"], True)
        self.assertFalse(f.exists(), out)

    def test_something_started_after_the_review_is_left_alone(self):
        f = self.put(".npm/_cacache/a")
        with mock.patch.object(wsclear, "processes", lambda: [("npm", "npm install")]):
            rc, out, _ = self.run_cli(["npm"], True, as_json=True)
        self.assertEqual(json.loads(out)["results"][0]["status"], "skipped")
        self.assertTrue(f.exists())

    def test_a_plan_that_changed_clears_nothing(self):
        f = self.put("Library/Caches/Google/AndroidStudio1/a")
        plan = json.loads(self.run_cli([], False, as_json=True)[1])["items"][0]["plan"]
        new = self.put("Library/Caches/Google/AndroidStudio2/a")
        self.assertEqual(self.run_cli(["androidstudio"], True, [plan])[0], 3)
        self.assertTrue(f.exists() and new.exists())
        plan = json.loads(self.run_cli([], False, as_json=True)[1])["items"][0]["plan"]
        self.assertEqual(self.run_cli(["androidstudio"], True, [plan])[0], 0)
        self.assertFalse(f.exists() or new.exists())

    def test_the_saved_report_stops_offering_what_went(self):
        self.put(".npm/_cacache/a"); self.put("Library/Caches/Yarn/p")
        path = wsspace.last_report_file(); path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"at": wsspace.time.time(), "rows": [], "disk": {"free": 1, "size": 2},
                                    "clear": [{"id": "npm", "bytes": 5}, {"id": "yarn", "bytes": 7}]}))
        self.assertEqual(wsspace.recent_clear(), {"npm": 5, "yarn": 7})
        self.assertEqual(self.found()["yarn"].bytes > 7, True)
        self.run_cli(["npm"], True)
        saved = json.loads(path.read_text())
        self.assertEqual([c["id"] for c in saved["clear"]], ["yarn"])
        self.assertGreater(saved["disk"]["free"], 1)

    def test_a_tool_that_fails_says_why(self):
        t = wsclear.Target("x", "X", "", command=["sh", "-c", "echo no daemon >&2; exit 1"])
        self.assertEqual(wsclear.clear(t, self.home, lambda: []), ("failed", "no daemon"))


class Memory(unittest.TestCase):
    def test_reads_top(self):
        self.assertEqual(wsmemory.parse_top("PID  MEM\n12  8212M+\n9*   1G\n3 512K-\nload 1"),
                         {12: 8212 << 20, 9: 1 << 30, 3: 512 << 10})

    def test_names_a_person_knows(self):
        for exe, args, name in (
                ("/Applications/Brave Browser.app/Contents/Frameworks/B/Helpers/Brave Browser Helper.app/Contents/MacOS/H",
                 "", "Brave Browser"),
                ("/opt/qemu/qemu-system-aarch64", "", "Android emulator"),
                ("/usr/bin/java", "java GradleDaemon", "Gradle"), ("/usr/libexec/thing", "", "macOS"),
                ("/Applications/Docker.app/Contents/MacOS/com.docker.backend", "", "Docker"),
                ("/Library/Developer/CoreSimulator/Volumes/x/usr/libexec/foo", "", "iPhone simulators"),
                ("/opt/homebrew/bin/node", "node", "Node (servers and tools)")):
            self.assertEqual(wsmemory.label(exe, args, True), name)

    def test_a_simulator_holds_what_it_started(self):
        devices = json.dumps({"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-26-5": [
            {"udid": "A-1", "name": "One", "state": "Booted"}, {"udid": "B-2", "name": "Two", "state": "Shutdown"}]}})
        procs = {5: ("launchd_sim", "launchd_sim /Devices/A-1/data/x"), 6: ("/x/app", ""), 7: ("/y", "")}
        got = wsmemory.simulators({5: 1, 6: 10, 7: 100}, procs, {5: 1, 6: 5, 7: 1}, devices)
        self.assertEqual(got, [{"udid": "A-1", "name": "One", "system": "iOS 26.5", "bytes": 11}])

    def test_only_a_running_simulator_is_shut_down(self):
        calls = []
        def sh(args, **_):
            calls.append(args)
            return 0, '{"devices": {}}', ""
        with mock.patch.object(wsmemory.ws, "sh", sh), redirect_stdout(io.StringIO()):
            self.assertEqual(wsmemory.shut_down("A-1", True), 1)
        self.assertFalse(any("shutdown" in c for c in calls))


class Suggestions(unittest.TestCase):
    NOW = 1_800_000_000

    def row(self, name, parts=(), **kw):
        return dict({"name": name, "bytes": 9 * 10 ** 9, "parts": dict(parts), "shown_parts": [], "paths": ["/p"]}, **kw)

    def test_old_dated_work_and_things_left_behind(self):
        rows = [self.row("Codex folders in Documents", [("2020-01-02", 2 * 10 ** 9), ("2027-01-14", 10 ** 9)]),
                self.row("Your temporary folder", shown_parts=[("4 × build.*", 3 * 10 ** 9), ("2 × x.*", 9 * 10 ** 9)])]
        got = {s["id"]: s["bytes"] for s in wsspace.suggest(rows, "/nowhere", self.NOW, None)}
        self.assertEqual(got, {"codex": 2 * 10 ** 9, "temp:build.": 3 * 10 ** 9})

    def test_how_long_the_disk_lasts(self):
        day = 86400
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "h"); g = 10 ** 9
            p.write_text("\n".join(json.dumps({"at": self.NOW - n * day, "free": f * g}) for n, f in ((10, 120), (5, 110))))
            self.assertEqual(wsspace.days_left(p, self.NOW, 100 * g), 50)
            self.assertIsNone(wsspace.days_left(p, self.NOW, 120 * g), "not filling")
            self.assertIsNone(wsspace.days_left(p, self.NOW - 8 * day, 100 * g), "too short a record")


if __name__ == "__main__":
    unittest.main()
