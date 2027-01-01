"""What counts as left behind by an old project, and everything that must not."""
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import wsclear
import wsold
import wsspace

LONG_AGO = time.time() - 90 * 86400
TASK = "Documents/Codex/2026-01-02/task"
ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@a",
       "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@a",
       "GIT_AUTHOR_DATE": "2026-01-02T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-02T00:00:00Z"}     # the same ids each run


class Home(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        for p in (mock.patch.dict(os.environ, {"HOME": self.home, "XDG_STATE_HOME": self.home + "/state",
                                               "XDG_CONFIG_HOME": self.home + "/cfg", "XDG_CACHE_HOME": self.home + "/c", **ENV}),
                  mock.patch.object(wsclear, "FLOOR", 1), mock.patch.object(wsclear, "processes", lambda: []),
                  mock.patch.object(wsold, "IMAGE_FLOOR", 1), mock.patch.object(wsclear.shutil, "which", lambda _: None),
                  mock.patch.object(wsclear.ws, "load_config", lambda: {"roots": []})):
            p.start(); self.addCleanup(p.stop)

    def put(self, rel, text="x"):
        p = Path(self.home, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return str(p)

    def git(self, rel, *args):
        return subprocess.run(["git", *args], cwd=Path(self.home, rel), check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()

    def repo(self, rel, push=True):
        """A committed repository whose `origin` is a server as far as git knows."""
        self.put(rel + "/package.json", "{}"); self.put(rel + "/.gitignore", "node_modules\n.next\n")
        self.git(rel, "init", "-qb", "main"); self.git(rel, "add", "."); self.git(rel, "commit", "-qm", "one")
        if push:
            self.git(rel, "remote", "add", "origin", "https://example.com/x.git")
            self.git(rel, "update-ref", "refs/remotes/origin/main", "HEAD")
        return self.git(rel, "rev-parse", "HEAD")

    def packages(self, rel):
        self.put(rel + "/node_modules/.modules.yaml"); self.put(rel + "/node_modules/a/index.js")
        return f"{self.home}/{rel}/node_modules"

    def image(self, rel, inside="blobs/sha256/abc"):
        src = self.put("state/layer")
        Path(self.home, rel).parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(Path(self.home, rel), "w:gz") as t:
            t.add(src, inside)
        return f"{self.home}/{rel}"

    def age(self, when=LONG_AGO):
        for d, _, files in os.walk(self.home):
            for f in files:
                os.utime(os.path.join(d, f), (when, when), follow_symlinks=False)

    def find(self):
        return wsold.find(self.home)

    def both(self, paths):
        """The full search and the check before clearing must agree."""
        self.assertEqual(self.find().builds, sorted(paths))
        self.assertEqual(wsold.again(self.home, sorted(paths), thorough=True), sorted(paths))


class LeftBehind(Home):
    def test_finds_what_tools_made_in_old_projects(self):
        self.repo(TASK + "/web")
        made = [self.packages(TASK + "/web"), self.home + f"/{TASK}/web/.next", self.home + f"/{TASK}/api/.venv",
                self.home + f"/{TASK}/core/target", self.home + "/Downloads/old/node_modules",
                self.home + f"/{TASK}/.pnpm-store", self.home + f"/{TASK}/ios"]
        self.put(TASK + "/web/.next/BUILD_ID")
        self.put(TASK + "/api/.venv/pyvenv.cfg"); self.put(TASK + "/api/pyproject.toml")
        self.put(TASK + "/core/target/CACHEDIR.TAG", wsold.ws.CACHEDIR_SIGNATURE.decode())
        self.packages("Downloads/old"); self.put("Downloads/old/package.json")
        self.put(TASK + "/.pnpm-store/v10/files/a")
        for n in ("checkouts/p/.git/HEAD", "repositories/p/HEAD", "workspace-state.json"):
            self.put(TASK + "/ios/" + n)
        self.age()
        self.both(made)

    def test_a_name_alone_proves_nothing(self):
        for p in ("site/build/index.html", "site/dist/a.js", "site/vendor/a.php", "site/node_modules/mine.js",
                  "a/target/plan.md", "a/.venv/notes", "py/lib/venv/__init__.py", "x/DerivedData/keep.txt",
                  "x/.pnpm-store/notes.md", "h/.gradle/gradle.properties"):
            self.put(TASK + "/" + p); self.put("Downloads/" + p)
        self.put(TASK + "/site/package.json")
        self.age()
        self.assertEqual(self.find().builds, [])

    def test_a_project_touched_this_month_is_left_alone(self):
        self.repo(TASK + "/web"); path = self.packages(TASK + "/web")
        self.age(); self.both([path])
        self.put(TASK + "/notes.md")            # elsewhere in the same task
        self.assertEqual(self.find().builds, [])
        self.assertEqual(wsold.again(self.home, [path], thorough=True), [])

    def test_a_commit_this_month_counts_as_a_change(self):
        self.repo(TASK + "/web"); path = self.packages(TASK + "/web"); self.age()
        self.git(TASK + "/web", "commit", "--allow-empty", "-qm", "two")
        self.assertEqual(wsold.again(self.home, [path], thorough=True), [])
        self.assertEqual(self.find().builds, [])

    def test_what_git_tracks_is_never_offered(self):
        self.repo(TASK + "/web"); path = self.packages(TASK + "/web")
        self.git(TASK + "/web", "add", "-f", "node_modules/a/index.js"); self.age()
        self.assertEqual(self.find().builds, [])
        self.assertEqual(wsold.again(self.home, [path], thorough=True), [])

    def test_a_checkout_inside_is_noticed_before_clearing(self):
        self.repo(TASK + "/web"); path = self.packages(TASK + "/web")
        self.put(TASK + "/web/node_modules/fork/.git/HEAD"); self.age()
        self.assertEqual(wsold.again(self.home, [path], thorough=True), [])

    def test_someone_working_there_keeps_it(self):
        self.repo(TASK + "/web"); path = self.packages(TASK + "/web"); self.age()
        for dirs, left in (({self.home + f"/{TASK}/web"}, []), (set(), []), ({"/elsewhere"}, [path])):
            with mock.patch.object(wsold.ws, "process_dirs", lambda: dirs):
                self.assertEqual(wsold.again(self.home, [path], thorough=True), left)

    def test_a_folder_that_cannot_be_read_is_not_old(self):
        self.repo(TASK + "/web"); self.packages(TASK + "/web"); self.put(TASK + "/locked/a"); self.age()
        os.chmod(self.home + f"/{TASK}/locked", 0)
        self.addCleanup(os.chmod, self.home + f"/{TASK}/locked", 0o700)
        self.assertEqual(self.find().builds, [])

    def test_links_are_not_followed(self):
        self.put("precious/node_modules/.modules.yaml"); self.put("precious/package.json")
        os.makedirs(self.home + "/Downloads"); self.age()
        os.symlink(self.home + "/precious", self.home + "/Downloads/link")
        self.assertEqual(self.find().builds, [])

    def test_too_little_time_gives_no_answer_rather_than_half(self):
        self.put(TASK + "/a")
        with self.assertRaises(wsold.TooSlow):
            wsold.find(self.home, deadline=time.monotonic() - 1)


class Images(Home):
    def test_only_a_pushed_commit_makes_an_image_replaceable(self):
        head = self.repo(TASK + "/web")
        self.put(TASK + "/web/b"); self.git(TASK + "/web", "add", "b"); self.git(TASK + "/web", "commit", "-qm", "two")
        mine = self.git(TASK + "/web", "rev-parse", "HEAD")
        good = [self.image(f"{TASK}/out/web-{head[:9]}.tar.gz"), self.image(f"{TASK}/release-{head[:8]}/image.tar.gz")]
        self.image(f"{TASK}/out/web-{mine[:9]}.tar.gz"); self.image(f"{TASK}/out/web-latest.tar.gz")
        self.image(f"{TASK}/out/backup-{head[:9]}.tar.gz", "customers.sql")
        self.image(f"{TASK}/out/web-deadbee1.tar.gz")
        self.age()
        expect = sorted(good)
        self.assertEqual(self.find().images, expect)
        self.assertEqual(wsold.again(self.home, expect, thorough=True), expect)


class OnlyHere(Home):
    def test_counts_shared_commits_once_and_forgives_what_another_copy_saw_pushed(self):
        self.repo(TASK + "/web")
        for n in ("two", "three"):
            self.git(TASK + "/web", "commit", "--allow-empty", "-qm", n)
        self.git(TASK, "clone", "-q", "web", "copy"); self.git(TASK + "/copy", "commit", "--allow-empty", "-qm", "four")
        self.put(TASK + "/copy/new.txt"); self.repo(TASK + "/done"); self.age()
        work = self.find().work
        self.assertEqual([(w["commits"], w["files"], w["copies"]) for w in work], [(3, 1, 1)])
        self.assertEqual(wsold.say(work[0]), "3 commits and 1 uncommitted file, over 2 folders")
        self.git(TASK + "/web", "update-ref", "refs/remotes/origin/main", "HEAD")
        self.age()
        self.assertEqual([w["commits"] for w in self.find().work], [1])

    def test_a_repository_git_cannot_read_is_named(self):
        self.repo(TASK + "/web"); self.put(TASK + "/web/.git/HEAD", "garbage"); self.age()
        self.assertIn("look yourself", wsold.say(self.find().work[0]))


class Clearing(Home):
    def cli(self, *args, **kw):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()), mock.patch.object(wsclear.time, "sleep"):
            rc = wsclear.run(*args, **kw)
        return rc, out.getvalue()

    def test_from_the_list_to_the_disk(self):
        self.repo(TASK + "/web"); path = self.packages(TASK + "/web")
        os.symlink(self.put("precious"), path + "/link")
        other = self.packages(TASK + "/new"); self.put(TASK + "/new/package.json"); self.age()
        item = json.loads(self.cli([], False, as_json=True)[1])["items"][0]
        self.assertEqual((item["id"], item["paths"], item["easy"]), ("old-builds", sorted([path, other]), False))
        shutil.rmtree(other)                                            # changed since the review
        self.assertEqual(self.cli(["old-builds"], True, [item["plan"]], as_json=True)[0], 3)
        self.assertTrue(os.path.isdir(path))
        rc, out = self.cli(["old-builds"], True, as_json=True)
        self.assertEqual((rc, json.loads(out)["results"][0]["status"]), (0, "cleared"), out)
        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.exists(self.home + "/precious") and os.path.exists(self.home + f"/{TASK}/web/package.json"))

    def test_a_saved_answer_is_checked_again(self):
        self.repo(TASK + "/web"); path = self.packages(TASK + "/web"); self.age()
        f = wsspace.last_report_file(); f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"at": time.time(), "rows": [], "work": [], "clear": [
            {"id": "old-builds", "bytes": 7, "paths": [path, self.home + "/precious"]}]}))
        self.put("precious/only-copy")
        item = json.loads(self.cli([], False, as_json=True)[1])["items"][0]
        self.assertEqual(item["paths"], [path])
        self.put(TASK + "/web/src.js")                                  # work began again
        t = wsclear.old_targets([path], [])[0]
        self.assertEqual(wsclear.clear(t, self.home, lambda: [])[0], "skipped")
        self.assertTrue(os.path.isdir(path) and os.path.exists(self.home + "/precious/only-copy"))

    def test_images_are_never_ticked_for_anyone(self):
        self.assertTrue(wsclear.old_targets([], ["/x.tar"])[0].careful)


if __name__ == "__main__":
    unittest.main()
