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

    def swift(self, rel):
        """What SwiftPM leaves: a bare copy of a package and a clone of that."""
        self.put(rel + "/workspace-state.json")
        self.repo("state/dep", push=False); self.git("state/dep", "tag", "1.0")
        os.makedirs(f"{self.home}/{rel}/repositories"); os.makedirs(f"{self.home}/{rel}/checkouts")
        self.git(rel, "clone", "-q", "--mirror", self.home + "/state/dep", "repositories/dep")
        self.git(rel, "clone", "-q", "repositories/dep", "checkouts/dep"); self.git(rel + "/checkouts/dep", "checkout", "-q", "1.0")
        shutil.rmtree(self.home + "/state/dep")
        return f"{self.home}/{rel}", rel + "/checkouts/dep"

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
        self.swift(TASK + "/ios")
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

    def test_a_package_someone_edited_in_place_is_kept(self):
        def edit(dep): self.put(dep + "/package.json", "mine")
        def add(dep): self.put(dep + "/new.swift")
        def commit(dep): self.git(dep, "commit", "--allow-empty", "-qm", "mine")
        def tagged(dep): commit(dep); self.git(dep, "tag", "mine"); self.git(dep, "checkout", "-q", "1.0")
        def stash(dep): edit(dep); self.git(dep, "stash")
        def broken(dep): self.put(dep + "/.git/HEAD", "garbage")
        for i, change in enumerate((None, edit, add, commit, tagged, stash, broken)):
            with self.subTest(change and change.__name__):
                path, dep = self.swift(f"{TASK}{i}/ios")
                if change:
                    change(dep)
                self.age()
                self.assertEqual(wsold.again(self.home, [path], thorough=True), [] if change else [path])
                t = wsclear.Target("x", "x", "", [path])
                self.assertEqual(wsclear.clear(t, self.home, lambda: [])[0], "skipped" if change else "cleared")
                self.assertEqual(os.path.exists(f"{self.home}/{dep}"), bool(change))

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

    def test_a_link_to_another_checkouts_packages_is_not_work(self):
        self.packages(TASK + "/web")
        for n in ("a", "b", "c"):
            self.repo(f"{TASK}/{n}"); self.put(f"{TASK}/{n}/.gitignore", "node_modules/\n")
            self.git(f"{TASK}/{n}", "commit", "-qam", "ignore"); self.git(f"{TASK}/{n}", "update-ref", "refs/remotes/origin/main", "HEAD")
            os.symlink("../web/node_modules", f"{self.home}/{TASK}/{n}/node_modules")
        self.put(TASK + "/b/draft")                                     # real work beside the link
        self.git(TASK + "/c", "add", "node_modules")                    # someone means to commit it
        self.age()
        self.assertEqual([(os.path.basename(w["path"]), w["files"]) for w in self.find().work], [("b", 1), ("c", 1)])

    def test_a_folder_on_this_mac_is_not_a_server(self):
        for url in ("https://h/a.git", "ssh://h/a", "git@h:a.git", "h:a/b", "git://h/a", "HTTPS://h/a"):
            self.assertTrue(wsold.on_server(url), url)
        for url in ("backup.git", "backups/a.git", "/a", "./a", "../a", "~/a", "file:///a", "FILE:///a", "a/b:c", "ext::sh x"):
            self.assertFalse(wsold.on_server(url), url)
        rel = TASK + "/web"
        self.repo(rel, push=False); self.put(rel + "/.gitignore", "backup.git\n"); self.git(rel, "commit", "-qam", "two")
        self.git(rel, "init", "-q", "--bare", "backup.git"); self.git(rel, "remote", "add", "origin", "backup.git")
        self.git(rel, "push", "-q", "origin", "main"); self.age()
        self.assertEqual([w["commits"] for w in self.find().work], [2])

    def test_a_repository_git_cannot_read_is_named(self):
        self.repo(TASK + "/web"); self.put(TASK + "/web/.git/HEAD", "garbage"); self.age()
        self.assertIn("look yourself", wsold.say(self.find().work[0]))


class Backups(Home):
    """Copies of projects in a repository of their own. A bare one in the made-up
    home plays the server."""
    URL = "https://example.com/backups.git"

    def setUp(self):
        super().setUp()
        self.git(".", "init", "-q", "--bare", "server.git")
        config = self.put("gitconfig", f'[url "{self.home}/server.git"]\n\tinsteadOf = {self.URL}\n')
        p = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": config})
        p.start(); self.addCleanup(p.stop)

    def work(self, **kw):
        self.age()
        with redirect_stderr(io.StringIO()) as self.said:
            return [(w["commits"], w["files"]) for w in wsold.find(self.home, backups=[self.URL], **kw).work]

    def save_files(self, rel, branch):
        """A commit of what is there now, made elsewhere, as a backup does."""
        shutil.copytree(f"{self.home}/{rel}", self.home + "/state/copy", ignore=shutil.ignore_patterns(".git"))
        self.git("state/copy", "init", "-q"); self.git("state/copy", "add", "-A"); self.git("state/copy", "commit", "-qm", "saved")
        self.git("state/copy", "push", "-q", self.URL, f"HEAD:refs/{branch}")
        shutil.rmtree(self.home + "/state/copy")

    def test_commits_on_a_backup_branch_or_tag_are_safe(self):
        for n, ref in (("a", "heads/a/main"), ("b", "tags/backup/b")):
            self.repo(f"{TASK}/{n}", push=False); self.put(f"{TASK}/{n}/{n}")
            self.git(f"{TASK}/{n}", "add", "."); self.git(f"{TASK}/{n}", "commit", "-qm", n)
            self.git(f"{TASK}/{n}", "push", "-q", self.URL, f"HEAD:refs/{ref}")
        self.assertEqual(self.work(), [])
        self.git(TASK + "/a", "commit", "--allow-empty", "-qm", "later")
        self.assertEqual(self.work(), [(1, 0)])

    def test_files_are_safe_only_as_they_were_saved(self):
        self.git(".", "init", "-q", TASK + "/new")
        for n in ("a", "sub/b é.txt", "c"):
            self.put(f"{TASK}/new/{n}", n)
        self.assertEqual(self.work(), [(0, 3)])
        self.save_files(TASK + "/new", "heads/new")
        self.assertEqual(self.work(), [])
        self.put(TASK + "/new/a", "edited since"); self.put(TASK + "/new/elsewhere", "c")
        self.assertEqual(self.work(), [(0, 2)])

    def test_what_a_backup_cannot_show_still_counts(self):
        rel = TASK + "/web"
        self.repo(rel); self.put(rel + "/two", "committed"); self.put(rel + "/gone", "g")
        self.git(rel, "add", "."); self.git(rel, "commit", "-qm", "two"); self.git(rel, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.put(rel + "/two", "staged"); self.git(rel, "add", "two"); self.put(rel + "/two", "edited")
        os.symlink("two", f"{self.home}/{rel}/link")
        self.save_files(rel, "heads/web")
        os.unlink(f"{self.home}/{rel}/gone")
        self.assertEqual(self.work(), [(0, 3)])

    def test_a_branch_removed_from_the_backup_no_longer_counts(self):
        self.repo(TASK + "/a", push=False); self.git(TASK + "/a", "push", "-q", self.URL, "HEAD:refs/heads/a")
        self.assertEqual(self.work(), [])
        self.git("server.git", "update-ref", "-d", "refs/heads/a")
        self.assertEqual(self.work(), [(1, 0)])

    def test_an_old_answer_is_not_trusted_for_long(self):
        self.repo(TASK + "/a", push=False); self.git(TASK + "/a", "push", "-q", self.URL, "HEAD:refs/heads/a")
        self.work()
        os.rename(self.home + "/server.git", self.home + "/away.git")
        heard = next(Path(self.home, "c/wt-manager/backups").glob("*.heard"))
        os.utime(heard)
        with redirect_stderr(io.StringIO()) as said:
            self.assertEqual(wsold.find(self.home, backups=[self.URL]).work, [])
        self.assertIn("last answer is used", said.getvalue())
        self.assertEqual(self.work(), [(1, 0)])         # `age` makes the answer 90 days old

    def test_nothing_is_asked_when_nothing_is_left(self):
        self.repo(TASK + "/web")
        self.age()
        with mock.patch.object(wsold, "saved_in", side_effect=AssertionError):
            self.assertEqual(wsold.find(self.home, backups=[self.URL]).work, [])

    def test_only_addresses_on_a_server(self):
        for url in ("https://github.com/a/b.git", "ssh://git@host/a.git", "git@github.com:a/b.git"):
            self.assertTrue(wsold.ws.is_backup_url(url), url)
        for url in ("/Volumes/x", "file:///x", "ext::sh -c x", "--upload-pack=x", "-o@h:x", "https://a b", "../x", "ssh://-oProxyCommand=x/y"):
            self.assertFalse(wsold.ws.is_backup_url(url), url)

    def test_setting_it_keeps_the_rest_and_clearing_the_cache_removes_the_copy(self):
        self.repo(TASK + "/a", push=False); self.work()
        self.assertTrue(list(Path(self.home, "c/wt-manager/backups").iterdir()))
        wsold.ws.write_roots([self.home])
        wsold.ws.write_backups([self.URL, self.URL])
        cfg = json.loads(wsold.ws.config_path().read_text())
        self.assertEqual((cfg["roots"], cfg["backups"]), ([self.home], [self.URL]))
        wsold.ws.clear_cache()
        self.assertFalse(os.path.exists(self.home + "/c/wt-manager/backups"))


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
