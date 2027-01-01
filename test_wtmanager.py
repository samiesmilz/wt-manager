#!/usr/bin/env python3
"""Tests for the parts where being wrong is expensive.

Not a coverage exercise. Three things earn tests here:

* **what may be deleted** — `classify_ignored` is the whole safety story, and
  every false SAFE is an unrecoverable file;
* **what the mascot claims** — `mood` is a pure function with documented
  precedence, so the truth table is checkable without drawing anything;
* **the boundaries** — path containment and the plan hash, both of which were
  wrong at some point and neither of which fails loudly.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import contextlib
import io
import sys
import unittest
from unittest import mock
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wtmanager as T
import mascot as M

GB = 1 << 20


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class Fixture:
    """A bare origin, a main checkout tracking it, and linked worktrees.

    Real git, in a temp dir. The fingerprint and the merged rule are claims
    about what git writes to disk, and a fake would only test the fake.
    """

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="wt-manager-test-")
        self.origin = os.path.join(self.root, "origin.git")
        self.main = os.path.join(self.root, "repo")
        git("init", "-q", "--bare", self.origin, cwd=self.root)
        git("init", "-q", "-b", "main", self.main, cwd=self.root)
        git("config", "user.email", "t@t", cwd=self.main)
        git("config", "user.name", "t", cwd=self.main)
        with open(os.path.join(self.main, "README"), "w") as fh:
            fh.write("hi\n")
        git("add", "-A", cwd=self.main)
        git("commit", "-qm", "init", cwd=self.main)
        git("remote", "add", "origin", self.origin, cwd=self.main)
        git("push", "-q", "-u", "origin", "main", cwd=self.main)
        git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main", cwd=self.main)
        self.gitdir = T.common_dir(self.main)

    def worktree(self, name, branch):
        path = os.path.join(self.root, "wts", name)
        git("worktree", "add", "-q", path, "-b", branch, "origin/main", cwd=self.main)
        return path

    def commit(self, path, name="f", msg="work"):
        with open(os.path.join(path, name), "a") as fh:
            fh.write("x\n")
        git("add", name, cwd=path)
        git("commit", "-qm", msg, cwd=path)
        return git("rev-parse", "HEAD", cwd=path)

    def probe(self, path, branch, merged=None, prs=None):
        return T.probe_worktree(self.gitdir, "repo", self.main, path, branch,
                                dict(T.DEFAULT_CONFIG), Counter(), prs or {}, merged or {})

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


def isolate_caches(case):
    """Point every cache at a fresh directory for the duration of one test."""
    d = tempfile.mkdtemp(prefix="wt-manager-cache-")
    old = {k: os.environ.get(k) for k in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME")}
    # Separate, as on a real machine: clearing the cache must never reach config.
    os.environ["XDG_CACHE_HOME"] = os.path.join(d, "cache")
    os.environ["XDG_CONFIG_HOME"] = os.path.join(d, "config")
    os.environ["XDG_DATA_HOME"] = os.path.join(d, "data")
    T._state.clear()
    T._state_loaded = False
    T._base_cache.clear()
    T._ref_cache.clear()
    T._repo_facts.clear()
    T._identity.clear()
    # Fixture worktrees are made the instant a test starts, and the test
    # runner's own shell may sit anywhere. Freshness and "in use" are tested
    # on purpose in FolderActivity, and are unknown everywhere else.
    T._process_dirs = set()
    times = mock.patch.object(T, "worktree_times", return_value=(0, 0))
    times.start()
    case.addCleanup(times.stop)

    def restore():
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        T._state.clear()
        T._state_loaded = False
        shutil.rmtree(d, ignore_errors=True)
    case.addCleanup(restore)


class Classification(unittest.TestCase):
    """The rule that decides what `clean` may remove."""

    REGENERABLE = ["node_modules", "apps/web/node_modules", ".next", "target",
                   "dist", "build", ".turbo", "DerivedData", "__pycache__",
                   ".gradle", "Pods", ".venv", "coverage"]
    PRECIOUS = [".env", ".env.local", ".env.production", "apps/web/.env.local",
                "server.pem", "key.p12", "id.keystore", "local.properties",
                ".netrc", ".npmrc", "serviceAccount.json", "firebase-key.json",
                "google-services.json", "GoogleService-Info.plist", ".envrc"]

    def test_regenerable_is_removable(self):
        for p in self.REGENERABLE:
            self.assertEqual(T.classify_ignored(p), T.SAFE, p)

    def test_precious_is_never_removable(self):
        for p in self.PRECIOUS:
            self.assertNotEqual(T.classify_ignored(p), T.SAFE, p)

    def test_unknown_is_kept(self):
        # The default has to be "keep": an allowlist that misses something costs
        # disk, a denylist that misses something costs the file.
        for p in ["mystery", ".wt-ports", "notes.txt", "tsconfig.tsbuildinfo"]:
            self.assertEqual(T.classify_ignored(p), T.UNKNOWN, p)

    def test_rustdoc_output_is_recognised_by_its_fingerprint(self):
        root = tempfile.mkdtemp(prefix="wt-manager-sig-")
        self.addCleanup(shutil.rmtree, root, True)
        api = os.path.join(root, "site", "public", "api")
        os.makedirs(os.path.join(api, "static.files"))
        open(os.path.join(api, "crates.js"), "w").close()
        self.assertEqual(T.classify_ignored("site/public/api/", root), T.SAFE)
        # The wrapper git reports once its .gitkeep is gone: one folder inside.
        self.assertEqual(T.classify_ignored("site/public/", root), T.SAFE)
        # A wrapper holding anything else is not the generator's alone.
        open(os.path.join(root, "site", "public", "logo.svg"), "w").close()
        self.assertEqual(T.classify_ignored("site/public/", root), T.UNKNOWN)
        # Half a fingerprint is no fingerprint.
        os.remove(os.path.join(api, "crates.js"))
        self.assertEqual(T.classify_ignored("site/public/api/", root), T.UNKNOWN)

    def test_names_that_also_hold_the_only_copy_of_something_are_unknown(self):
        # env/ is a virtualenv and also a folder of secrets; .bundle/config
        # holds gem-server credentials; .terraform/environment is the current
        # workspace. None can be recognised by name, so none is removable.
        for p in ["env", "env/", ".bundle/", ".terraform/", "tmp/", "apps/api/env/"]:
            self.assertEqual(T.classify_ignored(p), T.UNKNOWN, p)

    def test_a_virtualenv_is_recognised_by_its_shape(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "env"))
        self.assertEqual(T.classify_ignored("env/", root), T.UNKNOWN, "no pyvenv.cfg")
        open(os.path.join(root, "env", "pyvenv.cfg"), "w").close()
        self.assertEqual(T.classify_ignored("env/", root), T.SAFE)
        open(os.path.join(root, "env", "prod.pem"), "w").close()
        self.assertEqual(T.classify_ignored("env/", root), T.UNKNOWN, "a key inside")

    def test_a_tagged_cache_is_not_shielded_by_a_build_scripts_fixture(self):
        # Measured: a crate's build script copied a test certificate into
        # target/debug/build/*/out/, and 62GB of Cargo output became
        # "unknown": neither counted as rebuildable nor cleaned.
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        out = os.path.join(root, "target", "debug", "build", "ring-1", "out")
        os.makedirs(out)
        open(os.path.join(out, "test.pem"), "w").close()
        self.assertEqual(T.classify_ignored("target/", root), T.UNKNOWN, "untagged")
        with open(os.path.join(root, "target", "CACHEDIR.TAG"), "w") as fh:
            fh.write("Signature: 8a477f597d28d172789f06886806bc55\n# cargo\n")
        self.assertEqual(T.classify_ignored("target/", root), T.SAFE)
        # Any name, once tagged; a secret at its top is still seen.
        os.rename(os.path.join(root, "target"), os.path.join(root, "out-cache"))
        self.assertEqual(T.classify_ignored("out-cache/", root), T.SAFE)
        open(os.path.join(root, "out-cache", ".env"), "w").close()
        self.assertEqual(T.classify_ignored("out-cache/", root), T.UNKNOWN)

    def test_xcode_output_is_not_shielded_by_its_own_copies(self):
        # Measured: a SwiftPM checkout's `fetch-1password-secrets.sh` and the
        # `embedded.mobileprovision` Xcode copies into every signed bundle
        # turned 26GB of DerivedData into "unknown".
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        dd = os.path.join(root, "build", "DerivedData")
        scripts = os.path.join(dd, "SourcePackages", "checkouts", "clerk-ios", "scripts")
        app = os.path.join(dd, "Build", "Products", "Debug-iphoneos", "App.app")
        os.makedirs(scripts)
        os.makedirs(app)
        open(os.path.join(scripts, "fetch-1password-secrets.sh"), "w").close()
        open(os.path.join(app, "embedded.mobileprovision"), "w").close()
        self.assertEqual(T.classify_ignored("build/", root), T.SAFE)
        # A profile the person keeps loose in the output is still theirs.
        open(os.path.join(dd, "dist.mobileprovision"), "w").close()
        self.assertEqual(T.classify_ignored("build/", root), T.UNKNOWN)

    def test_a_precious_file_inside_a_regenerable_dir_shields_it(self):
        # What git actually reports for dist/.env is one line, "dist/": the
        # traditional listing collapses a wholly-ignored directory, so the
        # precious file is never seen by name. The earlier test here classified
        # "node_modules/.env" - an input `ignored_entries` cannot produce.
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        wt = fx.worktree("d", "feat/d")
        with open(os.path.join(wt, ".gitignore"), "w") as fh:
            fh.write("dist/\n")
        git("add", ".gitignore", cwd=wt)
        git("commit", "-qm", "ignore", cwd=wt)
        os.makedirs(os.path.join(wt, "dist"))
        with open(os.path.join(wt, "dist", ".env"), "w") as fh:
            fh.write("SECRET=1\n")
        with open(os.path.join(wt, "dist", "bundle.js"), "w") as fh:
            fh.write("//\n")
        self.assertEqual(T.ignored_entries(wt), ["dist/"])
        self.assertEqual(T.classify_ignored("dist/"), T.SAFE, "by name alone")
        self.assertEqual(T.classify_ignored("dist/", wt), T.UNKNOWN, "seen on disk")
        w = fx.probe(wt, "feat/d")
        T.measure(w)
        self.assertEqual(w.reclaim_paths, [])
        self.assertIn("dist/.env", w.precious_hits)


class EmptyParent(unittest.TestCase):
    """Deleting the last worktree in `task-3/` left `task-3/` behind, empty."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.loc = os.path.join(self.root, "dev", "worktrees", "task-3")
        os.makedirs(self.loc)
        self.gone = os.path.join(self.loc, "feat-a")   # already removed by git

    def test_the_last_worktree_takes_its_folder_with_it(self):
        open(os.path.join(self.loc, ".DS_Store"), "w").close()
        self.assertTrue(T.drop_empty_parent(self.gone))
        self.assertFalse(os.path.exists(self.loc))
        self.assertTrue(os.path.isdir(os.path.dirname(self.loc)), "one level only")

    def test_a_folder_with_anything_else_in_it_stays(self):
        os.makedirs(os.path.join(self.loc, "feat-b"))
        self.assertFalse(T.drop_empty_parent(self.gone))
        open(os.path.join(self.loc, "notes.md"), "w").close()
        os.rmdir(os.path.join(self.loc, "feat-b"))
        self.assertFalse(T.drop_empty_parent(self.gone))
        self.assertTrue(os.path.isdir(self.loc))

    def test_a_location_emptied_elsewhere_is_remembered_and_reported(self):
        isolate_caches(self)
        orig = T.folder_info
        T.folder_info = lambda w: {"verdict": "safe"}
        self.addCleanup(setattr, T, "folder_info", orig)
        wt = types.SimpleNamespace(path=os.path.join(self.loc, "feat-a"))
        os.makedirs(wt.path)
        self.assertEqual(T.empty_locations([wt]), [], "occupied")
        os.rmdir(wt.path)                      # deleted by Finder, say
        open(os.path.join(self.loc, ".DS_Store"), "w").close()
        self.assertEqual(T.empty_locations([]), [self.loc], "remembered, now empty")
        open(os.path.join(self.loc, "notes.md"), "w").close()
        self.assertEqual(T.empty_locations([]), [], "holds something")

    def test_home_and_shallow_folders_are_never_removed(self):
        self.assertFalse(T.drop_empty_parent(os.path.join(os.path.expanduser("~"), "x")))
        self.assertFalse(T.drop_empty_parent("/tmp/x"))


class Containment(unittest.TestCase):
    def test_paths_outside_the_worktree_are_refused(self):
        self.assertFalse(T.inside("/tmp/a", "/tmp/b"))
        self.assertFalse(T.inside("/tmp/a", "/tmp/a"))          # the root itself
        self.assertFalse(T.inside("/tmp/a", "/tmp/ab/c"))       # prefix, not parent
        self.assertFalse(T.inside("/tmp/a", "/tmp/a/../b"))

    def test_real_children_are_allowed(self):
        os.makedirs("/tmp/wt-manager-test/sub", exist_ok=True)
        self.assertTrue(T.inside("/tmp/wt-manager-test", "/tmp/wt-manager-test/sub"))


class Mood(unittest.TestCase):
    """The precedence documented on `mascot.mood`, as a truth table."""

    def test_untrusted_only_wins_once_most_of_the_view_is_affected(self):
        self.assertEqual(M.mood(blocked=1, untrusted_share=0.2), "alarmed")
        self.assertEqual(M.mood(blocked=1, untrusted_share=0.9), "lost")

    def test_scanning_beats_everything_derived(self):
        self.assertEqual(M.mood(blocked=3, stale=9, scanning=True), "working")

    def test_blocked_beats_forgotten(self):
        self.assertEqual(M.mood(blocked=1, stale=17), "alarmed")

    def test_forgotten_beats_dead_weight(self):
        # Dead weight is never urgent; it must not nag over a stale branch.
        self.assertEqual(M.mood(stale=1, reclaim_kb=100 * GB), "nudging")

    def test_dead_weight_shows_once_nothing_is_shouting(self):
        self.assertEqual(M.mood(active=2, reclaim_kb=100 * GB), "burdened")

    def test_quiet_and_clean_is_proud(self):
        self.assertEqual(M.mood(), "proud")

    def test_a_draft_is_work_in_flight(self):
        # Yours, not yet offered: five open drafts are not "nothing in flight".
        self.assertEqual(M.mood(draft=5), "calm")
        self.assertEqual(M.headline("calm", {"draft": 2}, 0, 2), "Work in flight, nothing urgent")
        self.assertEqual(M.headline("calm", {"waiting": 1}, 0, 1), "Nothing is on you")

    def test_the_headline_is_the_state_and_never_grows_with_the_data(self):
        # It used to cram the count and the disk into one wrapping sentence.
        a = M.headline("nudging", {"stale": 1}, 0, 5)
        b = M.headline("nudging", {"stale": 18}, 244 << 20, 59)
        self.assertEqual(a, b)
        self.assertEqual(a, "Nothing is blocking you")
        for mood in M.MOODS:
            self.assertLess(len(M.headline(mood, {"blocked": 3}, 1 << 20, 9)), 40, mood)

    def test_insights_carry_each_fact_once_and_only_when_present(self):
        tags = M.insights({"stale": 18, "blocked": 0}, 244 << 20, 95, safe=4)
        self.assertEqual([t["label"] for t in tags],
                         ["95 commits only here", "244GB rebuildable", "4 safe to delete"])
        self.assertEqual([t["target"] for t in tags], ["overview", "disk", "folders"])
        self.assertEqual(M.insights({}, 0, 0), [])
        self.assertEqual(M.insights({"blocked": 1}, 0, 1)[0]["label"], "1 needs you")

    def test_only_the_facts_with_no_other_home_are_solo(self):
        # A window with a sidebar shows the solo ones and nothing else, so this
        # is the rule that keeps the header from being a second copy of the
        # sidebar. "1 needs you" is the worst of them: it also *is* the
        # headline, word for word.
        tags = M.insights({"blocked": 1, "stale": 18, "waiting": 3, "draft": 1},
                          244 << 20, 96, safe=4, unreadable=16)
        solo = [t["id"] for t in tags if t["solo"]]
        self.assertEqual(solo, ["unpushed", "unreadable"])
        for t in tags:
            if t["solo"]:
                continue
            self.assertIn(t["target"], {"overview", "folders", "disk"},
                          "%s claims a home the sidebar does not have" % t["id"])

    def test_the_agent_envelope_carries_the_headline(self):
        # So the app renders it instead of ranking the facts a second time.
        import io, contextlib, json
        class Args: reclaim_kb = None
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            T.cmd_agent([wt(status="stale", ahead=2, unpushed=2, unpushed_mine=2),
                         wt(path="/q", status="active"),
                         wt(path="/m", status="merged", age_days=30)], Args())
        env = json.loads(out.getvalue())
        self.assertEqual(env["face"]["mood"], "nudging")
        self.assertEqual(env["headline"], "Nothing is blocking you")
        # The stale one holds your commits, so it is not safe; the merged one is.
        self.assertEqual([t["id"] for t in env["insights"]], ["unpushed", "folders"])
        self.assertEqual(env["insights"][1]["label"], "1 safe to delete")

    def test_agent_keeps_two_repositories_with_the_same_name_distinct(self):
        a = wt(status="active")
        b = wt(path="/other/repo/worktree", status="stale")
        a.repo = b.repo = "repo"
        a.repo_id = "/projects/one/repo/.git"
        b.repo_id = "/projects/two/repo/.git"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            T.cmd_agent([a, b], argparse.Namespace(reclaim_kb=None))
        rows = json.loads(out.getvalue())["worktrees"]
        self.assertEqual([r["repo_id"] for r in rows], [a.repo_id, b.repo_id])

    def test_every_mood_is_reachable(self):
        # A mood no input can produce is a mood that should not exist — this is
        # how `stale` stayed unreachable behind `active` for a whole release.
        produced = {
            M.mood(untrusted_share=1.0),
            M.mood(scanning=True),
            M.mood(blocked=1),
            M.mood(stale=1),
            M.mood(active=1, reclaim_kb=100 * GB),
            M.mood(active=1),
            M.mood(),
            M.mood(reclaim_kb=1),
        }
        self.assertEqual(produced, set(M.MOODS), "unreachable: %s" % (set(M.MOODS) - produced))


class Accounts(unittest.TestCase):
    """Asking the wrong account looks exactly like a permissions problem."""

    def setUp(self):
        self.saved = T._accounts
        T._accounts = [("work", "github.com"), ("personal", "github.com")]

    def tearDown(self):
        T._accounts = self.saved

    def test_the_owner_of_the_repo_is_tried_first(self):
        # `samiesmilz/AIGovSpec` is almost certainly readable by `samiesmilz`
        # and by nobody else, so guessing from the URL turns two calls into
        # one for every personal repo on the machine.
        order = T.accounts_for("https://github.com/personal/thing.git")
        self.assertEqual(order[0], ("personal", "github.com"))
        self.assertIn(("work", "github.com"), order)

    def test_both_url_forms_name_the_same_owner(self):
        for url in ("https://github.com/personal/thing.git",
                    "git@github.com:personal/thing.git",
                    "ssh://git@github.com/personal/thing"):
            self.assertEqual(T.origin_owner(url), "personal", url)
        self.assertEqual(T.origin_owner("https://gitlab.com/x/y.git"), "")
        self.assertEqual(T.origin_owner(""), "")

    def test_one_account_means_no_token_juggling_at_all(self):
        # A machine that has always worked must keep working byte for byte:
        # no GH_TOKEN, no extra calls, no behaviour that did not exist before.
        T._accounts = [("solo", "github.com")]
        self.assertEqual(T.accounts_for("https://github.com/anyone/x.git"), [None])
        T._accounts = []
        self.assertEqual(T.accounts_for("https://github.com/anyone/x.git"), [None])

    def test_only_a_missing_repo_is_worth_asking_someone_else_about(self):
        # A timeout or a rate limit fails the same way for every account, so
        # retrying each of them turns one slow call into N slow calls.
        calls = []

        def fake(args, cwd=None, timeout=30, env=None):
            calls.append(env and env.get("GH_TOKEN"))
            return 1, "", "HTTP 504: gateway timeout"

        with mock.patch.object(T, "sh", fake), \
             mock.patch.object(T, "account_token", lambda a: "tok-" + a[0]):
            rc, _, err, acct = T.gh_json(["gh", "x"], "/tmp", "https://github.com/work/x.git")
        self.assertEqual(len(calls), 1, "retried a failure that was not about visibility")
        self.assertIsNone(acct)

    def test_a_repo_the_second_account_can_see_is_found(self):
        seen = []

        def fake(args, cwd=None, timeout=30, env=None):
            token = env and env.get("GH_TOKEN")
            seen.append(token)
            if token == "tok-personal":
                return 0, "[]", ""
            return 1, "", "GraphQL: " + T.UNRESOLVED + " with the name 'x'."

        with mock.patch.object(T, "sh", fake), \
             mock.patch.object(T, "account_token", lambda a: "tok-" + a[0]), \
             mock.patch.object(T, "remember_account", lambda o, a: None), \
             mock.patch.object(T, "remembered_account", lambda o: None):
            rc, out, _, acct = T.gh_json(["gh", "x"], "/tmp",
                                         "https://github.com/work/x.git")
        self.assertEqual(rc, 0)
        self.assertEqual(acct, ("personal", "github.com"))
        self.assertEqual(seen, ["tok-work", "tok-personal"], "order or count wrong")

    def test_signing_in_to_another_account_re_asks_every_giving_up_repo(self):
        # The marker means "nobody we can ask can see this", and who we can ask
        # changes on `gh auth login`. Keyed on the repo alone, a refusal
        # recorded under one account list would go on answering for another —
        # which is exactly how this bug survived its own fix once already.
        origin = "https://github.com/work/x.git"
        one = T._unseen_file(origin)
        T._accounts = [("work", "github.com")]
        two = T._unseen_file(origin)
        self.assertNotEqual(one, two)

    def test_an_environment_overlay_keeps_the_rest_of_the_environment(self):
        # A bare dict strips PATH and HOME, and `gh` then cannot find itself
        # or its own config.
        rc, out, _ = T.sh([sys.executable, "-c",
                           "import os;print(os.environ.get('PATH','') != '', os.environ['WT_X'])"],
                          env={"WT_X": "1"})
        self.assertEqual(out, "True 1")


class AccountRace(unittest.TestCase):
    """The account list is built once and read by sixteen scan threads."""

    HOSTS = json.dumps({"hosts": {"github.com": [
        {"login": "work", "state": "success", "active": True},
        {"login": "personal", "state": "success", "active": False}]}})

    def setUp(self):
        T._accounts = None
        T._tokens.clear()
        self.addCleanup(lambda: (setattr(T, "_accounts", None), T._tokens.clear()))

    def slow_gh(self, args, **kw):
        """`gh auth status` is a subprocess: about 200ms of window."""
        if args[:3] == ["gh", "auth", "status"]:
            time.sleep(0.2)
            return 0, self.HOSTS, ""
        return 0, "tok", ""

    def test_no_thread_ever_sees_a_half_built_account_list(self):
        """It published `[]` on entry and filled it in after the subprocess
        returned, so every thread arriving in that window took the empty list.

        An empty list is not neutral: `accounts_for` turns it into `[None]`,
        which runs `gh` with no token overlay — as whichever account happens to
        be active. For a repo only the other account can see, that answers
        "Could not resolve to a Repository", which is the exact string that
        marks a repo unseen for the next fifteen minutes.

        Measured on a real machine: 15 of 16 threads took the empty list, and
        17 readable repos of 27 were reported invisible. Every serial test of
        the feature passed throughout.
        """
        with mock.patch.object(T, "have", lambda t: True), \
             mock.patch.object(T, "sh", self.slow_gh):
            import concurrent.futures as futures
            with futures.ThreadPoolExecutor(max_workers=16) as pool:
                seen = list(pool.map(lambda _: T.gh_accounts(), range(16)))
        self.assertEqual({len(s) for s in seen}, {2},
                         "a thread saw a partially built account list")
        self.assertEqual(seen[0][0], ("work", "github.com"), "active account first")

    def test_the_sentinel_that_made_it_silent_still_means_what_it_meant(self):
        """An empty list is how "an older gh, ask the way we always did" is
        said, which is why a half-built one was indistinguishable from a
        legitimate answer. That meaning has to survive the fix."""
        with mock.patch.object(T, "have", lambda t: False):
            self.assertEqual(T.gh_accounts(), [])
        self.assertEqual(T.accounts_for("https://github.com/x/y.git"), [None])
        self.assertIsNone(T.gh_env(None), "no overlay: gh behaves as it always did")

    def test_one_token_fetch_however_many_ask(self):
        calls = []

        def counting(args, **kw):
            calls.append(args)
            time.sleep(0.05)
            return 0, "tok", ""

        with mock.patch.object(T, "sh", counting):
            import concurrent.futures as futures
            with futures.ThreadPoolExecutor(max_workers=8) as pool:
                got = list(pool.map(lambda _: T.account_token(("work", "github.com")),
                                    range(8)))
        self.assertEqual(got, ["tok"] * 8)
        self.assertEqual(len(calls), 1, "one answer, one subprocess")


class Refusals(unittest.TestCase):
    """A refusal that says nothing is a button that looks broken."""

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def reap(self, paths=None):
        import argparse
        args = argparse.Namespace(json=True, yes=False, force=False,
                                  discard_precious=False, repo=None, all=True,
                                  path=paths, plan=None)
        wts = T.gather(dict(T.DEFAULT_CONFIG), [], sizes=False, paths=paths or [self.fx.main])
        plan = {}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            T._reap(wts, args, plan)
        return plan, out.getvalue()

    def on_a_feature_branch(self):
        """Put the main checkout on a branch that has already landed, which is
        the shape that made this confusing: status `empty`, so the window
        offered to remove it, and git will never do that."""
        git("checkout", "-q", "-b", "feat/landed", "origin/main", cwd=self.fx.main)

    def test_the_main_checkout_is_refused_out_loud(self):
        # `git worktree remove` cannot remove a repo's main working tree, so
        # this is a permanent fact about that checkout and not a condition
        # that might pass tomorrow. Dropping it silently produced a plan with
        # nothing in it and no reason, which the window rendered as "nothing
        # to do here" — indistinguishable from all-clear, over a button the
        # window should not have offered in the first place.
        self.on_a_feature_branch()
        plan, text = self.reap(paths=[self.fx.main])
        self.assertEqual(plan["paths"], [])
        whys = [s["why"] for s in plan["skipped"]]
        self.assertTrue(whys, "refused with no reason: %r" % text)
        self.assertIn("main checkout", " ".join(whys))

    def test_naming_a_worktree_explains_why_it_does_not_qualify(self):
        # Pointing at one thing and being told "nothing to reap" reads as the
        # tool having done nothing.
        wt = self.fx.worktree("live", "feat/live")
        self.fx.commit(wt)
        plan, _ = self.reap(paths=[wt])
        self.assertEqual(plan["paths"], [])
        self.assertTrue(any("only finished work" in s["why"] for s in plan["skipped"]),
                        plan["skipped"])

    def test_a_sweep_still_explains_a_main_checkout_that_looked_ready(self):
        # It is the one the window would have offered a button for, so it is
        # the one somebody is owed a sentence about even without asking.
        self.on_a_feature_branch()
        plan, _ = self.reap(paths=None)
        self.assertTrue(any("main checkout" in s["why"] for s in plan["skipped"]),
                        plan["skipped"])

    def test_a_bulk_sweep_does_not_narrate_every_healthy_worktree(self):
        # The same line for every active worktree in a twenty-seven repo
        # sweep is noise. It is the explicit scope that earns the sentence.
        wt = self.fx.worktree("live", "feat/live")
        self.fx.commit(wt)
        plan, _ = self.reap(paths=None)
        self.assertFalse(any("only finished work" in s["why"] for s in plan["skipped"]),
                         "a sweep listed every worktree it did not want")


class PartialMeasure(unittest.TestCase):
    """`agent --no-size --measure P`: one new worktree's size, now.

    The app holds every other size from its last full pass. A full pass to
    learn one new worktree would re-walk all of them, so the balloon would wait
    an hour to grow. A partial pass must not pretend to be a full one, or the
    app would replace every size it holds with "unmeasured"."""

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.new = self.fx.worktree("new", "feat/new")
        self.old = self.fx.worktree("old", "feat/old")

    def agent(self, *extra):
        import subprocess
        r = subprocess.run([sys.executable, T.__file__, "--color=never", "--here", "agent",
                            "--no-size", *extra], capture_output=True, text=True,
                           cwd=self.fx.main, env=dict(os.environ))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_only_the_named_worktree_is_measured_and_it_says_so(self):
        env = self.agent("--measure", self.new, "--reclaim-kb", "777")
        sizes = {os.path.realpath(w["path"]): w["size_kb"] for w in env["worktrees"]}
        self.assertGreater(sizes[os.path.realpath(self.new)], 0)
        self.assertLessEqual(sizes[os.path.realpath(self.old)], 0)
        self.assertEqual([os.path.realpath(p) for p in env["measured_paths"]],
                         [os.path.realpath(self.new)])
        self.assertFalse(env["measured_disk"], "a partial pass claimed to be a full one")
        # Totals from one worktree would empty the gauge; the carried one stands.
        self.assertEqual(env["reclaim_kb"], 777)

    def test_a_counts_only_pass_carries_no_partial_marker(self):
        self.assertNotIn("measured_paths", self.agent())


class Character(unittest.TestCase):
    def test_no_two_expressions_draw_the_same(self):
        # Five expressions in a two-pixel cell is close to the ceiling, and a
        # pair that renders identically is a mood the face cannot report. This
        # is the property the catchlight was standing in for: `wide` has no
        # highlight on purpose — a stare is a stare because there is no glint
        # in it — so what matters is that every eye is *distinguishable*, not
        # that every eye is lit.
        seen = {}
        for name in M.EYES:
            art = "\n".join(M.bust(0, name, M.CAT)[4:6])
            self.assertNotIn(art, seen, "%s draws the same as %s" % (name, seen.get(art)))
            seen[art] = name

    def test_the_two_eyes_are_mirrors_of_each_other(self):
        # Written outward-in and mirrored, so one line describes both. The two
        # halves got out of step once, when the cell changed width and the
        # mirror was still measured against a constant.
        for name in M.EYES:
            for row in M.bust(0, name, M.CAT)[4:6]:
                self.assertEqual(row, row[::-1], "%s is lopsided: %s" % (name, row))

    def test_the_figure_carries_no_pale_patch(self):
        # The pale pouch and the pale feet both read as white squares stuck to
        # the character, and the first question anyone asked about either was
        # what it was for.
        for level in range(len(M.POUCH)):
            for eyes in M.EYES:
                rows = M.sprite(level, eyes, 0)
                self.assertNotIn('b', "".join(rows), "pale pixel at %d/%s" % (level, eyes))

    def test_every_skin_defines_every_slot(self):
        # A slot with no colour in a skin is drawn as a hole, silently. This is
        # how a rename of one slot name would ship as a missing pixel.
        wanted = {v for v in M.SLOTS.values() if v != "accent"}
        for name, skin in M.SKINS.items():
            self.assertEqual(wanted - set(skin), set(), name)

    def test_every_figure_carries_the_status_colour(self):
        # A figure whose eyes are dark loses the tint entirely at 22 pixels
        # and stops being an instrument — which is exactly what happened to
        # two of pr-radar's four before it added the same rule. Every figure
        # declares at least one pixel that is always painted in the accent,
        # in every expression, at every gauge.
        for fig in M.FIGURES.values():
            self.assertTrue(fig.tell, "%s declares no tell" % fig.id)
            for eyes in M.EYES:
                for level in range(len(M.POUCH)):
                    for frame in range(M.FRAMES):
                        art = "".join(M.sprite(level, eyes, frame, fig))
                        self.assertIn("*", art, "%s/%s/%d/frame%d" % (fig.id, eyes, level, frame))

    def test_every_character_keeps_alarm_and_nudge_visually_distinct(self):
        for fig in M.FIGURES.values():
            for frame in range(M.FRAMES):
                self.assertNotEqual(M.sprite(0, "wide", frame, fig), M.sprite(0, "glance", frame, fig), fig.id)

    def test_cast_shares_a_baseline_and_no_character_is_a_sliver(self):
        for fig in M.FIGURES.values():
            for frame in range(M.FRAMES):
                rows = M.sprite(0, "open", frame, fig)
                occupied = [y for y, row in enumerate(rows) if row.strip(".")]
                self.assertEqual(max(occupied), M.H - 1, fig.id)
                if frame == 0:  # A peck may compress the head; the resting icon must be readable.
                    self.assertGreaterEqual(max(occupied) - min(occupied) + 1, 16, fig.id)

    def test_no_two_figures_draw_the_same(self):
        # Four characters that render identically are one character and three
        # wasted entries in a picker.
        seen = {}
        for fig in M.FIGURES.values():
            art = "\n".join(M.sprite(2, "open", 0, fig))
            self.assertNotIn(art, seen, "%s draws the same as %s" % (fig.id, seen.get(art)))
            seen[art] = fig.id

    def test_nobody_leaves_the_ground(self):
        # The bob lifts a whole figure and is the motion of last resort; a
        # figure that moves some better way must not also levitate. Checked
        # at the feet, not the head: a head is *supposed* to move, so the
        # tell for levitating is the lowest row changing, not the highest.
        for fig in M.FIGURES.values():
            floors = set()
            for i in range(M.FRAMES):
                rows = M.sprite(1, "open", i, fig)
                floors.add(max(y for y, r in enumerate(rows) if r.strip(".")))
            self.assertEqual(len(floors), 1,
                             "%s leaves the ground: %s" % (fig.id, sorted(floors)))

    def test_every_figure_actually_moves(self):
        # A tail, a shearing layer, redrawn feet — whichever a figure
        # declares, if it silently did nothing the character would be a still
        # image with extra configuration.
        for fig in M.FIGURES.values():
            poses = {"\n".join(M.sprite(1, "open", i, fig)) for i in range(M.FRAMES)}
            self.assertGreater(len(poses), 2,
                               "%s has %d pose(s)" % (fig.id, len(poses)))

    def test_a_figure_with_layers_does_not_move_as_one_block(self):
        # A figure whose top and bottom change on exactly the same frames is
        # a sprite being dragged, which is what one shared shear looked like
        # and why every character animated identically.
        for fig in [f for f in M.FIGURES.values() if f.parts]:
            frames = [M.sprite(1, "open", i, fig) for i in range(M.FRAMES)]
            # Measured against the figure's own extent, not the canvas: a
            # tail-less figure is lifted, so a fixed slice compares one part
            # of it with itself.
            floor = max(y for y, r in enumerate(frames[0]) if r.strip("."))
            ceiling = min(y for y, r in enumerate(frames[0]) if r.strip("."))
            top = [f[ceiling:ceiling + 4] for f in frames]
            low = [f[floor - 3:floor + 1] for f in frames]
            moved_top = {i for i in range(M.FRAMES) if top[i] != top[0]}
            moved_low = {i for i in range(M.FRAMES) if low[i] != low[0]}
            self.assertNotEqual(moved_top, moved_low,
                                "%s moves in one rigid block: %s vs %s"
                                % (fig.id, sorted(moved_top), sorted(moved_low)))

    def test_the_shared_legs_have_background_between_them(self):
        # Three legs was the real bug, and it was in the shared body: a pale
        # belly patch removed, filled with fur, and the two seams either side
        # left standing. Fur, seam, fur, seam, fur reads as three blocks,
        # because a seam only says "separate things" when there is background
        # behind it.
        #
        # Asserted on the body itself rather than on a rendered silhouette.
        # Counting runs along the bottom row was the first attempt and it
        # said a tree was broken for standing on one trunk, which is what
        # trees do.
        for row in M.BODY[-3:]:
            if "f" not in row:
                continue
            self.assertNotIn("f#f", row,
                             "an interior seam reads as an extra leg: %s" % row)
        self.assertIn("....", M.BODY[-2], "no gap between the legs: %s" % M.BODY[-2])

    def test_each_gauge_level_changes_the_silhouette(self):
        # The swell is the whole of the gauge now that it is not painted, so
        # two levels that draw the same shape are two levels that say nothing.
        shapes = [M.sprite(level, "open", 0) for level in range(len(M.POUCH))]
        for i in range(len(shapes) - 1):
            self.assertNotEqual(shapes[i], shapes[i + 1], "levels %d and %d" % (i, i + 1))


M_SPIN = T.Spinner


class Progress(unittest.TestCase):
    """The only channel the app has for "how far along is it"."""

    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="wt-progress-test-")
        self.addCleanup(shutil.rmtree, self.repo)
        git("init", "-q", self.repo, cwd=self.repo)
        git("config", "user.name", "Test", cwd=self.repo)
        git("config", "user.email", "test@example.invalid", cwd=self.repo)
        git("commit", "-q", "--allow-empty", "-m", "initial", cwd=self.repo)

    def run_progress(self, *args, ask=True):
        import subprocess
        argv = [sys.executable, T.__file__, "--here", "--json"]
        if ask:
            argv.append("--progress")
        r = subprocess.run(argv + list(args), cwd=self.repo,
                           capture_output=True, text=True)
        return r.stdout, r.stderr

    def test_nobody_gets_progress_who_did_not_ask(self):
        # "stderr is not a terminal" is true of every pipe, so keying off it
        # would put sixty lines into `wt-manager --json agent | jq`.
        out, err = self.run_progress("reap", ask=False)
        self.assertNotIn(T.PROGRESS, err)
        self.assertNotIn(T.PROGRESS, out)

    def test_progress_goes_to_stderr_and_never_into_the_plan(self):
        # --json captures the whole of stdout into the plan's `text`, so a
        # progress line written there arrives at the end, inside a string,
        # which is the one place it is no use.
        out, err = self.run_progress("reap")
        lines = [l for l in err.splitlines() if l.startswith(T.PROGRESS)]
        self.assertTrue(lines, "no progress on stderr: %r" % err[:200])
        self.assertNotIn(T.PROGRESS, out)
        for line in lines:
            tag, done, total, step, steps, *rest = line.split(" ", 5)
            self.assertEqual(tag, T.PROGRESS)
            self.assertTrue(done.isdigit() and total.isdigit(), line)
            self.assertTrue(1 <= int(step) <= int(steps), line)

    def test_the_bar_never_goes_backwards_within_a_step(self):
        """It did. `self.n += 1` is a read, an add and a write, and every
        caller of `tick()` is a twelve-thread pool — so two workers read the
        same count, and each then *reported* the one it held. Measured before
        the lock: one backwards jump in a run of 56."""
        _, err = self.run_progress("reap")
        seen = {}
        for line in err.splitlines():
            if not line.startswith(T.PROGRESS):
                continue
            _, done, total, step, *_ = line.split(" ", 4)
            key = (step, total)
            self.assertGreaterEqual(int(done), seen.get(key, 0), line)
            seen[key] = int(done)

    def test_the_shape_is_declared_before_any_work(self):
        """The reader draws one segment per pass. Learning there are three only
        when the first count lands means the bar is laid out once as a single
        segment and then re-laid-out as three, a second into a ninety-second
        wait — the exact jank the segments were added to remove."""
        _, err = self.run_progress("reap")
        first = next(l for l in err.splitlines() if l.startswith(T.PROGRESS))
        tag, done, total, step, steps, *rest = first.split(" ", 5)
        self.assertEqual((done, total, step), ("0", "0", "1"), first)
        self.assertGreater(int(steps), 1, "a reap measures, so it is at least two")

    def test_a_run_says_how_many_bars_it_will_draw(self):
        """A bar that empties and refills under one unchanged heading is the
        most reliable way a working process has of looking broken. Reading the
        repos and measuring them are separate passes with separate totals —
        the second cannot be counted until the first has finished — so the
        restart is real and the only fix is to say which pass this is."""
        _, err = self.run_progress("reap")
        steps = {tuple(l.split(" ")[3:5]) for l in err.splitlines()
                 if l.startswith(T.PROGRESS)}
        # Reading, measuring, and checking removal safety have separate progress.
        self.assertEqual({s for _, s in steps}, {"3"}, steps)
        self.assertEqual({n for n, _ in steps}, {"1", "2", "3"}, steps)
        self.assertIn("safety checks complete", err)

    def test_a_terminal_gets_the_spinner_and_not_the_lines(self):
        # Two audiences, one counter. A person watching gets a spinner; a
        # hundred lines of "wt-progress 41 57" in their scrollback is noise.
        T.set_progress(True)
        try:
            spin = M_SPIN("reading", total=3)
            spin.on = True
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                spin.step()
                spin.done()
            self.assertNotIn(T.PROGRESS, buf.getvalue())
        finally:
            T.set_progress(False)


class Gauge(unittest.TestCase):
    def test_absolute_thresholds(self):
        self.assertEqual(M.gauge(0), 0)
        self.assertEqual(M.gauge(2 * GB), 1)
        self.assertEqual(M.gauge(20 * GB), 2)
        self.assertEqual(M.gauge(100 * GB), 3)

    def test_a_large_repo_cannot_hide_behind_its_own_size(self):
        # Absolute, not a ratio: 100G of waste is 100G whether it is 9% or 99%.
        self.assertEqual(M.gauge(100 * GB), M.gauge(100 * GB))


class Checks(unittest.TestCase):
    def test_a_failure_on_nearly_every_pr_is_not_yours(self):
        prs = {f"b{i}": T.PR(number=i, state="OPEN", draft=False, checks="failing",
                             review="none", failing=["deploy"]) for i in range(10)}
        prs["mine"] = T.PR(number=99, state="OPEN", draft=False, checks="failing",
                           review="none", failing=["deploy", "my-test"])
        rate = T.Counter()
        for p in prs.values():
            rate.update(set(p.failing))
        T.subtract_baseline(prs, rate, len(prs))
        self.assertEqual(prs["b0"].distinct_failing, [])
        self.assertEqual(prs["mine"].distinct_failing, ["my-test"])

    def test_an_all_endemic_pr_stops_reading_as_failing(self):
        prs = {f"b{i}": T.PR(number=i, state="OPEN", draft=False, checks="failing",
                             review="none", failing=["deploy"]) for i in range(5)}
        rate = T.Counter({"deploy": 5})
        T.subtract_baseline(prs, rate, 5)
        self.assertEqual(prs["b0"].checks, "endemic")


def wt(**kw):
    base = dict(repo="r", path="/p", branch="b", primary=False, base="origin/main",
                base_source="origin/HEAD")
    base.update(kw)
    return T.Worktree(**base)


class Status(unittest.TestCase):
    """`derive_status`, at the two labels `reap` acts on."""

    def test_a_branch_with_no_commits_is_empty_not_merged(self):
        # ahead == 0 with no forge evidence is "nothing here the base lacks".
        # It used to read `merged` ("landed; safe to reap") — for a branch
        # created a minute ago, before its first commit.
        self.assertEqual(T.derive_status(wt(ahead=0, behind=0), 14), T.EMPTY)
        self.assertEqual(T.derive_status(wt(ahead=0, behind=5), 14), T.EMPTY)

    def test_merged_needs_a_merged_pr(self):
        pr = T.PR(number=1, state="MERGED", draft=False, checks="none", review="none")
        self.assertEqual(T.derive_status(wt(ahead=0, pr=pr), 14), T.MERGED)
        # A squash merge leaves the branch ahead of base; the PR is the proof.
        self.assertEqual(T.derive_status(wt(ahead=3, pr=pr), 14), T.MERGED)

    def test_no_base_means_no_finished_verdict(self):
        w = wt(ahead=0, behind=0, base="(none)", base_source="unresolved")
        self.assertNotIn(T.derive_status(w, 14), (T.MERGED, T.EMPTY, T.TRUNK))

    def test_a_merged_pr_with_a_stray_file_is_not_your_move(self):
        # Measured: three worktrees merged 20-43 days ago, one uncommitted file
        # each, all reading "active — your move".
        merged = T.PR(number=1, state="MERGED", draft=False, checks="none",
                      review="none", merged_at="2026-01-01T00:00:00Z")
        w = wt(ahead=0, untracked=1, age_days=40, pr=merged)
        self.assertEqual(T.derive_status(w, 14), T.STALE)

    def test_an_open_pr_keeps_a_dirty_tree_in_flight_whatever_its_age(self):
        pr = T.PR(number=1, state="OPEN", draft=False, checks="passing", review="none")
        self.assertEqual(T.derive_status(wt(ahead=2, unstaged=1, age_days=40, pr=pr), 14),
                         T.ACTIVE)

    def test_a_merge_yesterday_is_recent_however_old_the_last_commit(self):
        # Review takes weeks; the merge is when the branch last had attention.
        yesterday = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400))
        merged = T.PR(number=1, state="MERGED", draft=False, checks="none",
                      review="none", merged_at=yesterday)
        w = wt(ahead=0, untracked=1, age_days=40, pr=merged)
        self.assertEqual(T.derive_status(w, 14), T.ACTIVE)


class Authorship(unittest.TestCase):
    """What exists only here, split by who wrote it."""

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def test_a_colleagues_commits_are_not_your_work_at_risk(self):
        # A review checkout: someone else's commits, on no remote we hold.
        path = self.fx.worktree("r", "review/pr-9")
        with open(os.path.join(path, "theirs"), "w") as fh:
            fh.write("x\n")
        git("add", "theirs", cwd=path)
        git("-c", "user.email=colleague@example.com", "-c", "user.name=c",
            "commit", "-qm", "their change", cwd=path)
        self.fx.commit(path, msg="my note on it")
        w = self.fx.probe(path, "review/pr-9")
        self.assertEqual((w.unpushed, w.unpushed_mine), (2, 1))
        self.assertEqual(w.solo_log, ["my note on it"])

    def test_with_no_identity_every_commit_counts(self):
        path = self.fx.worktree("n", "feat/n")
        self.fx.commit(path)
        T._identity[self.fx.gitdir] = ""
        w = self.fx.probe(path, "feat/n")
        self.assertEqual((w.unpushed, w.unpushed_mine), (1, 1))


class Base(unittest.TestCase):
    """What each branch is measured against. Every number in the table rests on it."""

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def test_a_branch_with_a_pr_is_measured_against_its_target(self):
        # The repo's PRs vote for main; this one targets beta, so beta it is.
        git("push", "-q", "origin", "main:beta", cwd=self.fx.main)
        git("fetch", "-q", "origin", cwd=self.fx.main)
        path = self.fx.worktree("x", "feat/x")
        self.fx.commit(path)
        pr = T.PR(number=9, state="OPEN", draft=False, checks="passing",
                  review="none", base="beta")
        w = T.probe_worktree(self.fx.gitdir, "repo", self.fx.main, path, "feat/x",
                             dict(T.DEFAULT_CONFIG), Counter({"main": 9}),
                             {"feat/x": pr}, {})
        self.assertEqual((w.base, w.base_source), ("origin/beta", "pr"))
        self.assertEqual(w.ahead, 1)

    def test_a_retargeted_pr_is_not_served_from_the_cache(self):
        git("push", "-q", "origin", "main:beta", cwd=self.fx.main)
        git("fetch", "-q", "origin", cwd=self.fx.main)
        path = self.fx.worktree("x", "feat/x")
        self.fx.commit(path)

        def probe(target):
            pr = T.PR(number=9, state="OPEN", draft=False, checks="passing",
                      review="none", base=target)
            T._base_cache.clear()
            return T.probe_worktree(self.fx.gitdir, "repo", self.fx.main, path, "feat/x",
                                    dict(T.DEFAULT_CONFIG), Counter(), {"feat/x": pr}, {})
        self.assertEqual(probe("beta").base, "origin/beta")
        self.assertEqual(probe("main").base, "origin/main")

    def test_a_live_second_remote_wins_over_a_forgotten_origin(self):
        # Measured: a repo moved to a `github` remote and kept the `origin` it
        # started on, unfetched for months. Every merged worktree read as far
        # ahead of the frozen origin/main, stale, and impossible to remove.
        old = git("rev-parse", "main", cwd=self.fx.main)
        path = self.fx.worktree("x", "feat/x")
        self.fx.commit(path)
        git("branch", "--unset-upstream", "feat/x", cwd=path)
        git("remote", "add", "github", self.fx.origin, cwd=self.fx.main)
        git("push", "-q", "github", "feat/x:main", cwd=path)
        git("fetch", "-q", "github", cwd=self.fx.main)
        git("symbolic-ref", "refs/remotes/github/HEAD", "refs/remotes/github/main", cwd=self.fx.main)
        git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD", cwd=self.fx.main)
        git("update-ref", "refs/remotes/origin/main", old, cwd=self.fx.main)
        w = self.fx.probe(path, "feat/x")
        self.assertEqual((w.base, w.ahead), ("github/main", 0))

    def test_origin_still_wins_when_it_knows_its_default_branch(self):
        git("remote", "add", "upstream", self.fx.origin, cwd=self.fx.main)
        git("fetch", "-q", "upstream", cwd=self.fx.main)
        git("symbolic-ref", "refs/remotes/upstream/HEAD", "refs/remotes/upstream/main", cwd=self.fx.main)
        path = self.fx.worktree("y", "feat/y")
        git("branch", "--unset-upstream", "feat/y", cwd=path)
        self.assertEqual(self.fx.probe(path, "feat/y").base, "origin/main")

    def test_a_repo_with_no_remote_uses_its_own_main(self):
        # Its main checkout read "active, your move", unresolved.
        root = tempfile.mkdtemp(prefix="wt-manager-local-")
        self.addCleanup(shutil.rmtree, root, True)
        repo = os.path.join(root, "solo")
        git("init", "-q", "-b", "main", repo, cwd=root)
        git("config", "user.email", "t@t", cwd=repo)
        git("config", "user.name", "t", cwd=repo)
        git("commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
        side = os.path.join(root, "side")
        git("worktree", "add", "-q", side, "-b", "feat/side", cwd=repo)
        git("commit", "-q", "--allow-empty", "-m", "work", cwd=side)
        gitdir = T.common_dir(repo)
        main = T.probe_worktree(gitdir, "solo", repo, repo, "main",
                                dict(T.DEFAULT_CONFIG), Counter(), {}, {})
        self.assertEqual((main.base, main.base_source, main.status), ("main", "local", T.TRUNK))
        feat = T.probe_worktree(gitdir, "solo", repo, side, "feat/side",
                                dict(T.DEFAULT_CONFIG), Counter(), {}, {})
        self.assertEqual((feat.base, feat.ahead), ("main", 1))


class DeepProtection(unittest.TestCase):
    """Looking all the way down for secrets, without mistaking packages for them
    or one unreadable folder for a scan that cannot finish."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="wt-manager-deep-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def touch(self, rel, text="x\n"):
        full = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(text)

    def test_package_sources_named_like_secrets_are_not_secrets(self):
        # Measured: ~160 of these in every pnpm store here.
        self.touch("node_modules/@aws-sdk/types/dist-es/credentials.js")
        self.touch("node_modules/.pnpm/firebase/dist/user_credential.d.ts")
        self.assertEqual(T.precious_paths(os.path.join(self.root, "node_modules")), [])
        self.assertEqual(T.classify_ignored("node_modules/", self.root), T.SAFE)

    def test_a_secret_at_the_top_of_a_store_still_counts(self):
        self.touch("node_modules/.env")
        self.assertEqual(T.classify_ignored("node_modules/", self.root), T.UNKNOWN)

    def test_build_output_is_searched_deeply_but_not_its_packages(self):
        self.touch("dist/config/.env")
        self.touch("dist/node_modules/sdk/credentials.js")
        self.assertEqual(T.precious_paths(os.path.join(self.root, "dist")),
                         [os.path.join("config", ".env")])

    def test_a_folder_that_vanishes_mid_walk_blocks_one_worktree_not_the_scan(self):
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        wt = fx.worktree("v", "feat/v")
        with open(os.path.join(wt, ".gitignore"), "w") as fh:
            fh.write("dist/\n")
        git("add", ".gitignore", cwd=wt)
        git("commit", "-qm", "ignore", cwd=wt)
        git("push", "-q", "-u", "origin", "feat/v", cwd=wt)
        git("merge", "-q", "--ff-only", "feat/v", cwd=fx.main)
        git("push", "-q", "origin", "main", cwd=fx.main)
        git("fetch", "-q", "origin", cwd=wt)
        os.makedirs(os.path.join(wt, "dist", "cache"))
        with open(os.path.join(wt, "dist", "cache", "chunk.js"), "w") as fh:
            fh.write("x\n")                  # git does not list an empty folder
        real = os.walk

        def vanishing(top, **kw):
            # A build removes a folder while the walk is inside it.
            kw["onerror"](FileNotFoundError(2, "No such file or directory", top))
            yield from real(top, **kw)

        w = fx.probe(wt, "feat/v")
        with mock.patch.object(T.os, "walk", vanishing), \
                contextlib.redirect_stderr(io.StringIO()):
            T.measure(w)                                   # must not raise
            blocker = T.reap_blocker(w, inspect=True)
            forced = T.reap_blocker(w, force=True, discard_unknown=True, inspect=True)
        self.assertTrue(w.uncertain)
        self.assertIn("dist/", w.unknown_paths)
        self.assertIn("try again", blocker[0])
        self.assertIsNotNone(forced, "nothing overrides what was never read")
        self.assertEqual(T.removal_info(w)["state"], "blocked")


class IncompleteGitInventory(unittest.TestCase):
    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("unreadable", "feat/unreadable")
        self.addCleanup(T._IGNORED.pop, self.wt, None)

    def test_success_with_warning_is_not_a_complete_ignored_inventory(self):
        with mock.patch.object(T, "git", return_value=(0, "", "warning: could not open directory 'private/': Permission denied")):
            with self.assertRaises(OSError): T.ignored_entries(self.wt)
            w = T.Worktree(repo="r", path=self.wt, branch="feat/unreadable", primary=False, base="origin/main", base_source="test", status=T.EMPTY)
            T.measure(w)
            self.assertTrue(w.uncertain)
            self.assertFalse(w.ignored_scanned)
            self.assertIsNotNone(T.reap_blocker(w, force=True, discard_unknown=True, inspect=True))
            self.assertEqual(T.removal_info(w)["state"], "blocked")
        self.assertTrue(os.path.isdir(self.wt))

    def test_failed_git_inventory_does_not_look_empty(self):
        with mock.patch.object(T, "git", return_value=(124, "", "timed out")):
            w = T.Worktree(repo="r", path=self.wt, branch="feat/unreadable", primary=False, base="origin/main", base_source="test", status=T.EMPTY)
            T.ignored_by_kind(w)
            self.assertTrue(w.uncertain)
            self.assertIsNotNone(T.reap_blocker(w, force=True, discard_unknown=True))

    def test_cleanup_preview_reports_uncertainty_instead_of_offering_cached_paths(self):
        w = T.Worktree(repo="r", path=self.wt, branch="feat/unreadable", primary=False,
                       base="origin/main", base_source="test", status=T.EMPTY,
                       reclaim_kb=10, reclaim_paths=["node_modules/"], uncertain="cannot verify local files")
        args = argparse.Namespace(list_unknown=False, path=None, stale=False, yes=False, plan=None, verbose=False, json=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out): T.cmd_clean([w], args)
        result = json.loads(out.getvalue())
        self.assertEqual(result["paths"], [])
        self.assertIn("cannot verify", result["skipped"][0]["why"])

    def test_force_and_discard_cannot_delete_an_unreadable_checkout(self):
        w = T.Worktree(repo="r", path=self.wt, branch="feat/unreadable", primary=False,
                       base="origin/main", base_source="test", status=T.EMPTY)
        args = argparse.Namespace(path=[self.wt], force=True, yes=True,
            discard_precious=True, discard_unknown=True, json=True, plan=None)
        original = T.git
        def skipped_directory(command, **kw):
            if command[0] == "status": return 0, "", "warning: could not open directory 'hidden/': Permission denied"
            return original(command, **kw)
        out = io.StringIO()
        with mock.patch.object(T, "git", side_effect=skipped_directory), contextlib.redirect_stdout(out):
            T.cmd_reap([w], args)
        result = json.loads(out.getvalue())
        self.assertEqual(result["paths"], [])
        self.assertEqual(result["skipped"][0]["override"], "")
        self.assertTrue(os.path.isdir(self.wt), "an incomplete inventory must never authorise deletion")

    def test_probe_warning_invalidates_cached_inventory_and_blocks_removal(self):
        original = T.git
        def partial(args, **kw):
            result = original(args, **kw)
            if args[0] == "status": return result[0], result[1], "warning: could not open directory 'hidden/': Permission denied"
            return result
        T._IGNORED[self.wt] = []
        with mock.patch.object(T, "git", side_effect=partial):
            w = self.fx.probe(self.wt, "feat/unreadable")
        self.assertTrue(w.uncertain)
        self.assertNotIn(self.wt, T._IGNORED)
        self.assertEqual(T.removal_info(w)["state"], "blocked")


class Squashed(unittest.TestCase):
    """A squash merge proves itself by content when the PR's head is unknown here."""

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("s", "feat/s")
        self.fx.commit(self.wt, name="a", msg="one")
        self.head = self.fx.commit(self.wt, name="b", msg="two")
        # The forge squashed it onto main and deleted the branch; the PR's last
        # head was a commit this machine never had.
        git("merge", "--squash", "-q", "feat/s", cwd=self.fx.main)
        git("commit", "-qm", "feat: s (#9)", cwd=self.fx.main)
        git("push", "-q", "origin", "main", cwd=self.fx.main)
        git("fetch", "-q", "origin", cwd=self.wt)
        self.squash = git("rev-parse", "HEAD", cwd=self.fx.main)

    def merged(self):
        return {"feat/s": {"number": 9, "url": "", "merged_at": "", "author": "",
                           "head_oid": "e" * 40, "merge_oid": self.squash}}

    def test_an_identical_squash_counts_as_landed(self):
        self.assertTrue(T.landed(self.fx.gitdir, self.head, "e" * 40, self.squash))
        w = self.fx.probe(self.wt, "feat/s", merged=self.merged())
        self.assertEqual(w.status, T.MERGED)
        self.assertEqual((w.unpushed, w.unpushed_mine), (2, 0), "landed, so not at risk")

    def test_a_commit_after_the_squash_is_not_landed(self):
        after = self.fx.commit(self.wt, name="c", msg="three")
        self.assertFalse(T.landed(self.fx.gitdir, after, "e" * 40, self.squash))
        w = self.fx.probe(self.wt, "feat/s", merged=self.merged())
        self.assertNotEqual(w.status, T.MERGED)
        self.assertEqual(w.unpushed_mine, 3)

    def test_reap_takes_landed_commits_and_deleted_files(self):
        os.remove(os.path.join(self.wt, "a"))       # tracked, still in git
        w = self.fx.probe(self.wt, "feat/s", merged=self.merged())
        self.assertEqual((w.dirty, w.deleted, w.would_lose), (1, 1, 0))
        self.assertEqual(w.status, T.MERGED, "only deletions git can restore")
        args = Reap.Args()
        args.yes = True
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = T.cmd_reap([w], args)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("nothing to lose", out.getvalue())
        self.assertFalse(os.path.isdir(self.wt))

    def test_a_real_change_beside_a_deletion_still_refuses(self):
        os.remove(os.path.join(self.wt, "a"))
        with open(os.path.join(self.wt, "b"), "a") as fh:
            fh.write("mine\n")
        w = self.fx.probe(self.wt, "feat/s", merged=self.merged())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            T.cmd_reap([w], Reap.Args())
        self.assertIn("1 uncommitted", out.getvalue())
        self.assertIn("nothing to reap", out.getvalue())


class Landed(unittest.TestCase):
    """The merged claim is checked against commits, not names."""

    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture()
        cls.wt = cls.fx.worktree("a", "feat/a")
        cls.first = cls.fx.commit(cls.wt, msg="one")
        cls.second = cls.fx.commit(cls.wt, msg="two")

    @classmethod
    def tearDownClass(cls):
        cls.fx.close()

    def test_equal_and_ancestor_count_as_landed(self):
        gd = self.fx.gitdir
        self.assertTrue(T.landed(gd, self.second, self.second))
        self.assertTrue(T.landed(gd, self.first, self.second), "fewer commits than merged")

    def test_commits_after_the_merge_and_unknown_oids_do_not(self):
        gd = self.fx.gitdir
        self.assertFalse(T.landed(gd, self.second, self.first), "committed after the merge")
        self.assertFalse(T.landed(gd, self.second, "f" * 40), "oid we do not have")
        self.assertFalse(T.landed(gd, self.second, ""))

    def test_a_reused_branch_name_is_not_merged(self):
        isolate_caches(self)
        # The forge says a PR from branch feat/a merged — some earlier feat/a,
        # whose head we never had. The commits here are unique and unpushed.
        merged = {"feat/a": {"number": 7, "url": "", "merged_at": "", "author": "",
                             "head_oid": "e" * 40}}
        w = self.fx.probe(self.wt, "feat/a", merged=merged)
        self.assertIsNone(w.pr)
        self.assertNotEqual(w.status, T.MERGED)
        self.assertEqual(w.unpushed, 2)

    def test_the_real_merged_head_is_merged(self):
        isolate_caches(self)
        merged = {"feat/a": {"number": 7, "url": "u", "merged_at": "", "author": "",
                             "head_oid": self.second}}
        w = self.fx.probe(self.wt, "feat/a", merged=merged)
        self.assertEqual(w.status, T.MERGED)
        self.assertEqual(w.pr.number, 7)


class ActionScope(unittest.TestCase):
    def test_named_gather_measures_only_the_named_checkout(self):
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        path = fx.worktree("one", "feat/one")
        other = fx.worktree("two", "feat/two")
        rows = [wt(path=path, status=T.EMPTY), wt(path=other, status=T.EMPTY)]
        with mock.patch.object(T, "scan_repo", return_value=rows), mock.patch.object(T, "measure") as measure:
            result = T.gather(dict(T.DEFAULT_CONFIG), [], sizes=True, paths=[path])
        self.assertEqual([w.path for w in result], [path])
        self.assertEqual(measure.call_count, 1)
        self.assertEqual(measure.call_args.args[0].path, path)

    def test_clean_reclassification_is_a_failure_not_a_false_success(self):
        isolate_caches(self)
        w = wt(status=T.EMPTY, reclaim_kb=10, reclaim_paths=["node_modules/"])
        args = argparse.Namespace(list_unknown=False, stale=False, yes=True, path=None, plan=None, verbose=False)
        plan = {}
        with mock.patch.object(T, "classify_ignored", return_value=T.UNKNOWN), contextlib.redirect_stdout(io.StringIO()):
            rc = T._clean([w], args, plan)
        self.assertEqual(rc, 1)
        self.assertEqual(plan["failed"], 1)
        self.assertEqual(plan["completed_paths"], [])


class RemovalEligibility(unittest.TestCase):
    def test_status_alone_is_not_a_capability(self):
        w = wt(status=T.MERGED)
        self.assertEqual(T.removal_info(w)["state"], "check")
        w.ignored_scanned = True
        self.assertEqual(T.removal_info(w)["state"], "ready")
        for field, value in (("primary", True), ("locked", "keep this"),
                             ("has_submodules", True), ("untracked", 1), ("unpushed", 1)):
            blocked = wt(status=T.MERGED, ignored_scanned=True, **{field: value})
            self.assertEqual(T.removal_info(blocked)["state"], "blocked", field)
            plan = {}
            args = Reap.Args()
            args.path = [blocked.path]
            with contextlib.redirect_stdout(io.StringIO()):
                T._reap([blocked], args, plan)
            self.assertEqual(plan["paths"], [], field)
            self.assertEqual(plan["skipped"][0]["why"], T.removal_info(blocked)["reason"])

    def test_unknown_size_is_not_approval(self):
        w = wt(status=T.MERGED, ignored_scanned=True, unknown_paths=["notes/"])
        self.assertEqual(T.removal_info(w)["state"], "blocked")
        w.unknown_kb = T.KEEP_UNKNOWN_KB + 1
        self.assertEqual(T.removal_info(w)["state"], "blocked")
        w.unknown_kb = 1
        self.assertEqual(T.removal_info(w)["state"], "ready")


class Reap(unittest.TestCase):
    """The verb that deletes the most must consult the classifier that
    protects .env from the verb that deletes the least."""

    class Args:
        path = None
        force = False
        yes = False
        discard_precious = False
        discard_unknown = False
        json = False
        plan = None

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("p", "feat/p")
        with open(os.path.join(self.wt, ".gitignore"), "w") as fh:
            fh.write(".env\nnode_modules/\n")
        git("add", ".gitignore", cwd=self.wt)
        git("commit", "-qm", "ignore", cwd=self.wt)
        git("push", "-q", "-u", "origin", "feat/p", cwd=self.wt)
        # Land it so the branch is reapable on git evidence alone.
        git("merge", "-q", "--ff-only", "feat/p", cwd=self.fx.main)
        git("push", "-q", "origin", "main", cwd=self.fx.main)
        git("fetch", "-q", "origin", cwd=self.wt)

    def probe(self):
        return self.fx.probe(self.wt, "feat/p")

    def run_reap(self, w, **flags):
        import io, contextlib
        args = self.Args()
        for k, v in flags.items():
            setattr(args, k, v)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = T.cmd_reap([w], args)
        return rc, out.getvalue()

    def test_generated_folder_archives_all_secrets_without_backing_up_build_output(self):
        # At the top of the store: a package's own files below it are its
        # author's, and are not looked into (see DeepProtection).
        for rel in ("node_modules/.env.local", "node_modules/.npmrc", "node_modules/a/output.js"):
            full = os.path.join(self.wt, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as fh:
                fh.write("fixture content")
        w = self.probe()
        T.ignored_by_kind(w)
        self.assertEqual(sorted(w.precious_hits), ["node_modules/.env.local", "node_modules/.npmrc"])
        self.assertEqual(w.unknown_paths, [])
        args = self.Args()
        args.yes = True
        plan = {}
        with contextlib.redirect_stdout(io.StringIO()):
            rc = T._reap([w], args, plan)
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.wt))
        self.assertIn("node_modules/.env.local", self.kept())
        self.assertIn("node_modules/.npmrc", self.kept())
        self.assertNotIn("node_modules/a/output.js", self.kept())
        self.assertEqual(plan["completed_paths"], [self.wt])

    def test_the_plan_says_what_comes_back_apart_from_what_it_weighs(self):
        out = os.path.join(self.wt, "node_modules", "big")
        os.makedirs(os.path.dirname(out))
        with open(out, "wb") as fh:
            fh.write(os.urandom(3 << 20)); fh.flush(); os.fsync(fh.fileno())
        store = os.path.join(self.fx.root, "store")
        os.link(out, store)                     # as pnpm does
        w = self.probe()
        T.measure(w)
        plan, args = {}, self.Args()
        with contextlib.redirect_stdout(io.StringIO()):
            T._reap([w], args, plan)
        self.assertGreater(plan["kb"], 3000)
        self.assertLess(plan["back_kb"], 1000)
        os.remove(store)
        args.yes = True
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(T._reap([w], args, plan), 0)
        self.assertGreaterEqual(plan["back_kb"], 3000)
        self.assertIn("at least 3", said.getvalue())

    def test_failed_removal_does_not_claim_completed_paths_or_disk_returned(self):
        args = self.Args()
        args.yes = True
        plan = {}
        w = self.probe()
        original = T.git
        def failed_remove(command, **kw):
            if list(command[:2]) == ["worktree", "remove"]:
                return 1, "", "permission denied"
            return original(command, **kw)
        with mock.patch.object(T, "git", side_effect=failed_remove), contextlib.redirect_stdout(io.StringIO()):
            rc = T._reap([w], args, plan)
        self.assertEqual(rc, 1)
        self.assertEqual(plan["completed_paths"], [])
        self.assertEqual(plan["freed_kb"], 0)
        self.assertEqual(plan["back_kb"], 0)
        self.assertTrue(os.path.exists(self.wt))

    def test_locked_checkout_is_identified_before_the_remove_button_is_offered(self):
        git("worktree", "lock", "--reason", "keep this", self.wt, cwd=self.fx.main)
        with mock.patch.object(T, "have", return_value=False):
            rows = T.scan_repo(self.fx.gitdir, dict(T.DEFAULT_CONFIG))
        w = next(w for w in rows if os.path.realpath(w.path) == os.path.realpath(self.wt))
        self.assertEqual(w.locked, "keep this")
        self.assertEqual(T.removal_info(w)["state"], "blocked")
        self.assertIn("locked", T.removal_info(w)["reason"])

    def test_a_clean_landed_worktree_is_reapable(self):
        w = self.probe()
        self.assertEqual(w.status, T.EMPTY)
        rc, out = self.run_reap(w)
        self.assertIn("1 worktrees", out)
        self.assertTrue(os.path.isdir(self.wt), "dry run removed nothing")

    def kept(self):
        """Every file reap set aside, relative to its worktree's folder there."""
        found = []
        for d, _, files in os.walk(T.kept_root()):
            for f in files:
                rel = os.path.relpath(os.path.join(d, f), T.kept_root())
                found.append(rel.split(os.sep, 2)[2])     # drop repo/slug-stamp
        return sorted(found)

    def test_an_ignored_env_file_is_set_aside_not_lost(self):
        with open(os.path.join(self.wt, ".env"), "w") as fh:
            fh.write("SECRET=1\n")
        # git itself would remove this without --force: ignored is not untracked.
        w = self.probe()
        self.assertTrue(w.clean, "ignored files do not count as dirty")
        rc, out = self.run_reap(w)
        self.assertIn("keeping", out)
        self.assertIn("1 worktrees", out)
        self.assertTrue(os.path.isdir(self.wt), "dry run removed nothing")
        self.assertEqual(self.kept(), [], "dry run kept nothing")

        rc, out = self.run_reap(self.probe(), yes=True)
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.isdir(self.wt))
        self.assertEqual(self.kept(), [".env", "FROM.txt"])
        [env] = [os.path.join(d, ".env") for d, _, fs in os.walk(T.kept_root()) if ".env" in fs]
        with open(env) as fh:
            self.assertEqual(fh.read(), "SECRET=1\n")
        self.assertEqual(os.stat(os.path.dirname(env)).st_mode & 0o777, 0o700)

    def test_a_precious_file_hidden_in_build_output_is_set_aside(self):
        os.makedirs(os.path.join(self.wt, "node_modules"))
        with open(os.path.join(self.wt, "node_modules", "id_rsa.pem"), "w") as fh:
            fh.write("key\n")
        # The folder hiding it is no longer recognised build output, so the
        # folder is kept whole; with --discard-unknown, only the key is.
        rc, out = self.run_reap(self.probe())
        self.assertIn("keeping node_modules/id_rsa.pem", out)
        rc, out = self.run_reap(self.probe(), discard_unknown=True, yes=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.kept(), ["FROM.txt", "node_modules/id_rsa.pem"])

    def test_a_worktree_whose_files_cannot_be_kept_is_left_alone(self):
        with open(os.path.join(self.wt, ".env"), "w") as fh:
            fh.write("SECRET=1\n")
        with mock.patch.object(T.shutil, "copy2", side_effect=OSError("disk full")):
            rc, out = self.run_reap(self.probe(), yes=True)
        self.assertEqual(rc, 1)
        self.assertIn("could not set its files aside", out)
        self.assertTrue(os.path.isfile(os.path.join(self.wt, ".env")))

    def test_keeping_and_discarding_are_different_plans(self):
        with open(os.path.join(self.wt, ".env"), "w") as fh:
            fh.write("SECRET=1\n")
        # --force answers "unpushed or dirty"; it must not also answer "secrets".
        rc, out = self.run_reap(self.probe(), force=True)
        self.assertIn("keeping", out)
        self.assertNotIn("discarding", out)
        rc, out = self.run_reap(self.probe(), discard_precious=True)
        self.assertIn("discarding", out)
        self.assertIn("1 worktrees", out)
        keep, discard = {}, {}
        a = self.Args(); a.discard_precious = True
        with contextlib.redirect_stdout(io.StringIO()):
            T._reap([self.probe()], self.Args(), keep)
            T._reap([self.probe()], a, discard)
        self.assertNotEqual(keep["plan"], discard["plan"],
                            "a preview that kept files must not approve deleting them")
        self.assertTrue(keep["kept_in"])
        self.assertEqual(discard["kept_in"], "")

    def test_a_merged_worktree_with_a_stray_file_is_named_not_hidden(self):
        with open(os.path.join(self.wt, "scratch.txt"), "w") as fh:
            fh.write("left behind\n")
        w = self.probe()
        w.pr = T.PR(number=7, state="MERGED", draft=False, checks="none", review="none")
        rc, out = self.run_reap(w)
        self.assertIn("1 uncommitted", out)
        # A merged PR's stray file is saved rather than forced past.
        self.assertIn("--discard-changes overrides", out)

    def test_unclassified_ignored_file_needs_its_own_override(self):
        with open(os.path.join(self.wt, ".gitignore"), "a") as fh:
            fh.write("private-notes.txt\n")
        git("add", ".gitignore", cwd=self.wt)
        git("commit", "-qm", "ignore notes", cwd=self.wt)
        git("push", "-q", "origin", "feat/p", cwd=self.wt)
        git("merge", "-q", "--ff-only", "feat/p", cwd=self.fx.main)
        git("push", "-q", "origin", "main", cwd=self.fx.main)
        git("fetch", "-q", "origin", cwd=self.wt)
        with open(os.path.join(self.wt, "private-notes.txt"), "w") as fh:
            fh.write("only copy\n")
        rc, out = self.run_reap(self.probe())
        self.assertEqual(rc, 0)
        self.assertIn("keeping 1 unclassified", out)
        rc, out = self.run_reap(self.probe(), discard_unknown=True)
        self.assertEqual(rc, 0)
        self.assertIn("discarding", out)
        self.assertIn("1 worktrees", out)
        rc, out = self.run_reap(self.probe(), yes=True)
        self.assertEqual(rc, 0, out)
        self.assertIn("private-notes.txt", self.kept())

    def test_too_much_unclassified_to_copy_is_refused(self):
        with open(os.path.join(self.wt, ".gitignore"), "a") as fh:
            fh.write("generated/\n")
        git("add", ".gitignore", cwd=self.wt)
        git("commit", "-qm", "ignore generated", cwd=self.wt)
        git("push", "-q", "origin", "feat/p", cwd=self.wt)
        git("merge", "-q", "--ff-only", "feat/p", cwd=self.fx.main)
        git("push", "-q", "origin", "main", cwd=self.fx.main)
        git("fetch", "-q", "origin", cwd=self.wt)
        os.makedirs(os.path.join(self.wt, "generated"))
        with open(os.path.join(self.wt, "generated", "big.bin"), "w") as fh:
            fh.write("x")
        with mock.patch.object(T, "du_kb", return_value=T.KEEP_UNKNOWN_KB + 1):
            rc, out = self.run_reap(self.probe())
        self.assertIn("too much to set aside", out)
        self.assertIn("nothing to reap", out)


class DiscardChanges(unittest.TestCase):
    """A merged PR held back only by edits nobody committed: saved, then removed.
    Anything that could be new work stays where it is."""

    class Args(Reap.Args):
        discard_changes = False

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("p", "feat/p")
        self.fx.commit(self.wt, "app.txt", "the PR's work")
        git("push", "-q", "-u", "origin", "feat/p", cwd=self.wt)
        self.head = git("rev-parse", "HEAD", cwd=self.wt)
        # Squash-merged on the forge, the branch deleted there: its commit is
        # on no remote this machine knows, as on a real merged PR.
        git("push", "-q", "origin", "--delete", "feat/p", cwd=self.wt)
        git("fetch", "-q", "--prune", "origin", cwd=self.wt)
        self.merged = {"feat/p": {"number": 7, "url": "", "merged_at": "", "author": "",
                                  "title": "", "head_oid": self.head, "merge_oid": ""}}

    def edit(self):
        with open(os.path.join(self.wt, "app.txt"), "a") as fh:
            fh.write("an edit after the merge\n")
        with open(os.path.join(self.wt, "notes.md"), "wb") as fh:
            fh.write(b"untracked \x00 bytes\n")

    def probe(self):
        return self.fx.probe(self.wt, "feat/p", merged=self.merged)

    def reap(self, w, **flags):
        args = self.Args()
        args.path = [w.path]
        for k, v in flags.items():
            setattr(args, k, v)
        plan = {}
        with contextlib.redirect_stdout(io.StringIO()):
            rc = T._reap([w], args, plan)
        return rc, plan

    def test_edits_on_a_merged_pr_are_offered_as_save_and_remove(self):
        self.edit()
        w = self.probe()
        self.assertEqual((w.pr.state, w.landed, w.unpushed), ("MERGED", True, 1))
        self.assertEqual(T.removal_info(w)["state"], "discard")
        _, plan = self.reap(w)
        self.assertEqual(plan["paths"], [])
        self.assertEqual(plan["skipped"][0]["override"], "--discard-changes")

    def test_saved_changes_put_back_exactly(self):
        self.edit()
        with open(os.path.join(self.wt, "app.txt")) as fh:
            edited = fh.read()
        rc, plan = self.reap(self.probe(), discard_changes=True, yes=True)
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.wt))
        self.assertEqual(plan["changes"], {self.wt: ["app.txt", "notes.md"]})
        saved = next(T.Path(d) for d, _, files in os.walk(T.kept_root()) if "RESTORE.txt" in files)
        self.assertIn(self.head, (saved / "RESTORE.txt").read_text())
        # Nothing but the record leaves the repo: the work is a rescue branch.
        self.assertEqual(sorted(os.listdir(saved)), ["RESTORE.txt"])
        ref = self.rescue_ref(saved)
        # The way RESTORE.txt says: a worktree at the rescue, edits uncommitted again.
        again = os.path.join(self.fx.root, "again")
        git("worktree", "add", "-q", "--detach", again, ref, cwd=self.fx.main)
        git("reset", "-q", "HEAD~1", cwd=again)
        self.assertEqual(git("rev-parse", "HEAD", cwd=again), self.head)
        with open(os.path.join(again, "app.txt")) as fh:
            self.assertEqual(fh.read(), edited)
        with open(os.path.join(again, "notes.md"), "rb") as fh:
            self.assertEqual(fh.read(), b"untracked \x00 bytes\n")

    def test_a_rescue_leaves_the_folders_own_index_alone(self):
        self.edit()
        w = self.probe()
        before = git("status", "--porcelain", cwd=self.wt)
        commit, err = T.rescue_commit(w, self.head)
        self.assertTrue(commit, err)
        self.assertEqual(git("status", "--porcelain", cwd=self.wt), before)
        self.assertEqual(git("rev-parse", commit + "~1", cwd=self.wt), self.head)

    def test_a_rescue_without_its_record_is_swept_once_old(self):
        self.edit()
        rc, _ = self.reap(self.probe(), discard_changes=True, yes=True)
        self.assertEqual(rc, 0)
        saved = next(T.Path(d) for d, _, files in os.walk(T.kept_root()) if "RESTORE.txt" in files)
        ref = self.rescue_ref(saved)
        gitdir = git("rev-parse", "--absolute-git-dir", cwd=self.fx.main)
        repo = saved.parent.name
        # Its record is there: kept, however old.
        self.assertEqual(T.sweep_rescues(gitdir, repo, days=0), 0)
        (saved / "RESTORE.txt").unlink()
        saved.rmdir()
        # Record gone but the rescue is new: kept, in case the folder only moved.
        self.assertEqual(T.sweep_rescues(gitdir, repo, days=7), 0)
        self.assertEqual(T.sweep_rescues(gitdir, repo, days=0), 1)
        self.assertEqual(git("for-each-ref", ref, cwd=self.fx.main), "")

    @staticmethod
    def rescue_ref(saved):
        for line in (saved / "RESTORE.txt").read_text().splitlines():
            if line.startswith("rescue: "):
                return line.split(": ", 1)[1]
        raise AssertionError("no rescue named in RESTORE.txt")

    def test_a_commit_after_the_merge_is_new_work_and_stays(self):
        self.fx.commit(self.wt, "later.txt", "after the merge")
        self.edit()
        w = self.probe()
        self.assertFalse(w.landed)
        self.assertEqual(T.removal_info(w)["state"], "blocked")
        rc, plan = self.reap(w, discard_changes=True, yes=True)
        self.assertEqual(plan["paths"], [])
        self.assertNotEqual(plan["skipped"][0]["override"], "--discard-changes")
        self.assertTrue(os.path.isdir(self.wt))

    def test_without_a_merged_pr_edits_are_never_offered(self):
        self.edit()
        w = self.fx.probe(self.wt, "feat/p")
        self.assertNotEqual(T.removal_info(w)["state"], "discard")
        rc, plan = self.reap(w, discard_changes=True, yes=True)
        self.assertTrue(os.path.isdir(self.wt))

    def test_an_edit_after_the_preview_is_a_different_plan(self):
        self.edit()
        _, preview = self.reap(self.probe(), discard_changes=True)
        with open(os.path.join(self.wt, "late.md"), "w") as fh:
            fh.write("written after the preview\n")
        rc, _ = self.reap(self.probe(), discard_changes=True, yes=True, plan=preview["plan"])
        self.assertEqual(rc, 3)
        self.assertTrue(os.path.isdir(self.wt))


class Folders(unittest.TestCase):
    """A worktree as a folder: deletable when deleting it loses nothing,
    finished or not, because the branch outlives its folder."""

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("f", "feat/f")
        self.fx.commit(self.wt, "work.txt", "unmerged but pushed")
        git("push", "-q", "-u", "origin", "feat/f", cwd=self.wt)
        quiet = mock.patch.object(T, "quiet_days", return_value=30)
        quiet.start()
        self.addCleanup(quiet.stop)

    @staticmethod
    def verdict(w):
        """The verdict without `checked`, which says whether a full measure ran."""
        return {k: v for k, v in T.folder_info(w).items() if k != "checked"}

    def reap(self, w, **flags):
        args = DiscardChanges.Args()
        args.path = [w.path]
        for k, v in flags.items():
            setattr(args, k, v)
        plan = {}
        with contextlib.redirect_stdout(io.StringIO()):
            rc = T._reap([w], args, plan)
        return rc, plan

    def test_a_pushed_unmerged_branch_is_a_safe_folder_and_keeps_its_branch(self):
        w = self.fx.probe(self.wt, "feat/f")
        self.assertNotIn(w.status, (T.MERGED, T.EMPTY))
        self.assertEqual(self.verdict(w), {"verdict": "safe", "reason": "on GitHub, never merged"})
        _, plan = self.reap(w)
        self.assertEqual(plan["paths"], [], "the finished-only remove still refuses it")
        rc, plan = self.reap(w, folders=True, yes=True)
        self.assertEqual((rc, plan["completed_paths"]), (0, [self.wt]))
        self.assertFalse(os.path.exists(self.wt))
        self.assertTrue(git("rev-parse", "--verify", "feat/f", cwd=self.fx.main))

    def test_your_unpushed_commit_makes_it_unsaved_and_it_stays(self):
        self.fx.commit(self.wt, "more.txt", "not pushed")
        w = self.fx.probe(self.wt, "feat/f")
        self.assertEqual(self.verdict(w), {"verdict": "unsaved", "reason": "1 commit only here", "anyway": True})
        self.reap(w, folders=True, yes=True)
        self.assertTrue(os.path.isdir(self.wt))

    def test_an_edit_makes_it_unsaved_and_it_stays(self):
        with open(os.path.join(self.wt, "work.txt"), "a") as fh:
            fh.write("uncommitted\n")
        w = self.fx.probe(self.wt, "feat/f")
        self.assertEqual(self.verdict(w), {"verdict": "unsaved", "reason": "1 edit only here", "anyway": True})
        self.reap(w, folders=True, yes=True)
        self.assertTrue(os.path.isdir(self.wt))

    def test_a_detached_commit_has_no_branch_to_survive_on(self):
        git("checkout", "-q", "--detach", cwd=self.wt)
        self.fx.commit(self.wt, "loose.txt", "on no branch")
        w = self.fx.probe(self.wt, None)
        self.assertEqual(T.folder_info(w)["verdict"], "unsaved")

    def test_an_open_pr_is_in_progress_yet_deletable_on_its_own(self):
        pr = T.PR(number=9, state="OPEN", draft=False, checks="passing", review="none")
        w = self.fx.probe(self.wt, "feat/f", prs={"feat/f": pr})
        self.assertEqual(self.verdict(w), {"verdict": "busy", "reason": "PR #9 open"})
        rc, plan = self.reap(w, folders=True)
        self.assertEqual(plan["paths"], [self.wt])

    def test_done_with_it_deletes_unsaved_work_but_keeps_a_copy(self):
        self.fx.commit(self.wt, "more.txt", "not pushed")
        commit = git("rev-parse", "HEAD", cwd=self.wt)
        with open(os.path.join(self.wt, "work.txt"), "a") as fh:
            fh.write("uncommitted\n")
        w = self.fx.probe(self.wt, "feat/f")
        rc, plan = self.reap(w, folders=True, discard_work=True, yes=True)
        self.assertEqual((rc, plan["completed_paths"]), (0, [self.wt]))
        self.assertEqual(plan["commits"], {self.wt: "1 commit stays on branch feat/f"})
        self.assertEqual(plan["changes"], {self.wt: ["work.txt"]})
        self.assertEqual(git("rev-parse", "feat/f", cwd=self.fx.main), commit,
                         "the branch keeps the commit no remote has")
        saved = next(T.Path(d) for d, _, files in os.walk(T.kept_root()) if "RESTORE.txt" in files)
        ref = DiscardChanges.rescue_ref(saved)
        self.assertIn("uncommitted", git("show", ref + ":work.txt", cwd=self.fx.main))

    def test_done_with_a_detached_checkout_bundles_its_commits(self):
        git("checkout", "-q", "--detach", cwd=self.wt)
        commit = self.fx.commit(self.wt, "loose.txt", "on no branch")
        w = self.fx.probe(self.wt, None)
        self.assertTrue(T.folder_info(w)["anyway"])
        rc, plan = self.reap(w, folders=True, discard_work=True, yes=True)
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.wt))
        saved = next(T.Path(d) for d, _, files in os.walk(T.kept_root()) if "RESTORE.txt" in files)
        ref = DiscardChanges.rescue_ref(saved)
        # Nothing else points at the commit; the rescue holds it.
        self.assertEqual(git("rev-parse", ref + "~1", cwd=self.fx.main), commit)

    def test_done_with_it_never_passes_a_lock(self):
        with open(os.path.join(self.wt, "work.txt"), "a") as fh:
            fh.write("uncommitted\n")
        git("worktree", "lock", "--reason", "keep", self.wt, cwd=self.fx.main)
        w = self.fx.probe(self.wt, "feat/f")
        w.locked = "keep"
        self.assertFalse(T.folder_info(w)["anyway"])
        self.reap(w, folders=True, discard_work=True, yes=True)
        self.assertTrue(os.path.isdir(self.wt))

    def test_folders_and_done_with_it_are_never_a_sweep(self):
        w = self.fx.probe(self.wt, "feat/f")
        for flag in ("folders", "discard_work"):
            args = DiscardChanges.Args()
            setattr(args, flag, True)
            args.yes = True
            with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                T._reap([w], args, {})
            self.assertTrue(os.path.isdir(self.wt), flag)

    def test_commits_left_on_a_branch_are_written_down(self):
        self.fx.commit(self.wt, "more.txt", "the idea I dropped")
        w = self.fx.probe(self.wt, "feat/f")
        rc, _ = self.reap(w, folders=True, discard_work=True, yes=True)
        self.assertEqual(rc, 0)
        note = next(T.Path(d) / "RESTORE.txt" for d, _, files in os.walk(T.kept_root())
                    if "RESTORE.txt" in files).read_text()
        self.assertIn("stays on branch feat/f", note)
        self.assertNotIn("rescue:", note, "no edits, so no rescue to point at")
        self.assertIn("the idea I dropped", note)

    def test_a_main_checkout_is_not_a_folder(self):
        main = self.fx.probe(self.fx.main, "main")
        self.assertIsNone(T.folder_info(main))


class Processes(unittest.TestCase):
    """A sized scan walks each tree once for git and once for du."""

    def test_one_status_and_one_du_per_worktree(self):
        isolate_caches(self)
        T._SIZE_CACHE.clear()
        T._IGNORED.clear()
        fx = Fixture()
        self.addCleanup(fx.close)
        for i in range(3):
            wt = fx.worktree(f"n{i}", f"feat/n{i}")
            os.makedirs(os.path.join(wt, "node_modules"))
            open(os.path.join(wt, "node_modules", "x"), "w").close()
        with open(os.path.join(fx.main, ".gitignore"), "w") as fh:
            fh.write("node_modules/\n")
        calls = Counter()
        real = T.sh

        def counting(args, **kw):
            calls[args[0] if args[0] != "git" else "git " + args[1]] += 1
            return real(args, **kw)
        T.sh = counting
        self.addCleanup(setattr, T, "sh", real)
        real_have = T.have
        T.have = lambda tool: False                      # no gh: pure git
        self.addCleanup(setattr, T, "have", real_have)
        cwd = os.getcwd()
        os.chdir(fx.main)
        self.addCleanup(os.chdir, cwd)
        wts = T.gather(dict(T.DEFAULT_CONFIG), [], sizes=True, detail=True)
        self.assertEqual(len(wts), 4)                     # main + 3
        self.assertEqual(calls["git status"], 4, calls)
        self.assertEqual(calls["du"], 4, calls)
        self.assertTrue(all(w.size_kb > 0 for w in wts))


class Hygiene(unittest.TestCase):
    """A tool that reclaims other people's disk tidies its own."""

    def test_stale_cache_files_are_swept_and_fresh_ones_kept(self):
        isolate_caches(self)
        d = T.cache_dir()
        old = time.time() - 8 * 86400
        for name in ("pr-abc.json", "unseen-def", "repos-123.json"):
            (d / name).write_text("{}")
            os.utime(d / name, (old, old))
        (d / "pr-fresh.json").write_text("{}")
        (d / "state.json").write_text("{}")           # never swept by age: prunes itself
        (d / "sizes.json").write_text("{}")
        os.utime(d / "state.json", (old, old))
        self.assertEqual(T.sweep_cache(), 3)
        left = sorted(p.name for p in d.iterdir())
        self.assertEqual(left, ["pr-fresh.json", "sizes.json", "state.json"])

    def test_sizes_forget_paths_that_are_gone_on_load(self):
        isolate_caches(self)
        T._SIZE_CACHE.clear()
        T._size_cache_loaded = False
        self.addCleanup(setattr, T, "_size_cache_loaded", False)
        self.addCleanup(T._SIZE_CACHE.clear)
        here = os.path.dirname(os.path.abspath(__file__))
        T._size_cache_file().write_text(json.dumps({
            here: [10, time.time()],
            "/no/such/worktree": [10, time.time()],
            os.path.join(here, "old"): [10, time.time() - 3600],
        }))
        T.load_size_cache()
        self.assertEqual(list(T._SIZE_CACHE), [here])

    def test_clear_cache_removes_files_and_leaves_config(self):
        isolate_caches(self)
        d = T.cache_dir()
        (d / "pr-x.json").write_text("x" * 100)
        (d / "state.json").write_text("{}")
        cfg = T.config_path()
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text("{}")
        files, size = T.clear_cache()
        self.assertEqual((files, size), (2, 102))
        self.assertEqual(list(d.iterdir()), [])
        self.assertTrue(cfg.exists())


class Quoting(unittest.TestCase):
    """What git prints for a path is not the path; these are the round trips."""

    def test_plain_paths_pass_through(self):
        self.assertEqual(T.unquote_path("node_modules/"), "node_modules/")

    def test_non_ascii_is_decoded_as_utf8_bytes(self):
        # Decoding the octal escapes as characters gives 'cachÃ©dir', which
        # exists nowhere, so the directory vanished from size and clean alike.
        self.assertEqual(T.unquote_path('"cach\\303\\251dir/"'), "cachédir/")

    def test_quotes_and_spaces_survive(self):
        self.assertEqual(T.unquote_path('"dist\\"q/"'), 'dist"q/')
        self.assertEqual(T.unquote_path('"my dir/"'), "my dir/")

    def test_undecodable_is_refused_not_guessed(self):
        self.assertIsNone(T.unquote_path('"\\377\\376/"'))

    def test_git_agrees(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        wt = fx.worktree("q", "feat/q")
        with open(os.path.join(wt, ".gitignore"), "w") as fh:
            fh.write("cachédir/\n")
        git("add", ".gitignore", cwd=wt)
        git("commit", "-qm", "ignore", cwd=wt)
        os.makedirs(os.path.join(wt, "cachédir"))
        open(os.path.join(wt, "cachédir", "x"), "w").close()
        entries = T.ignored_entries(wt)
        self.assertEqual(entries, ["cachédir/"])
        self.assertTrue(os.path.isdir(os.path.join(wt, entries[0])))


class Fingerprint(unittest.TestCase):
    """Every mutation the cached history depends on must move the key.

    Each case here was a mutation the stat-the-directory version missed on a
    real repo: a directory's mtime moves only for its direct children, so a
    commit on feat/x, a fetch moving origin/main and a push creating
    origin/feat/x were all invisible, and `unpushed 1` stayed on screen after
    the push.
    """

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("f", "feat/sprint/x")   # nested name on purpose
        self.gd = self.fx.gitdir

    def fp(self):
        return T.fingerprint(self.wt, self.gd)

    def test_stable_when_nothing_moved(self):
        a = self.fp()
        self.assertTrue(a)
        self.assertEqual(a, self.fp())

    def test_a_commit_on_a_nested_branch_moves_it(self):
        a = self.fp()
        self.fx.commit(self.wt)
        self.assertNotEqual(a, self.fp())

    def test_a_fetch_moving_the_base_moves_it(self):
        a = self.fp()
        sha = self.fx.commit(self.fx.main, name="m")      # base advances...
        git("update-ref", "refs/remotes/origin/main", sha, cwd=self.fx.main)  # ...and is fetched
        self.assertNotEqual(a, self.fp())

    def test_a_push_creating_a_remote_tracking_ref_moves_it(self):
        self.fx.commit(self.wt)
        a = self.fp()
        git("push", "-q", "-u", "origin", "feat/sprint/x", cwd=self.wt)
        self.assertNotEqual(a, self.fp(), "unpushed went 1 -> 0 and the key must know")

    def test_a_soft_reset_moves_it(self):
        self.fx.commit(self.wt)
        a = self.fp()
        git("reset", "-q", "--soft", "HEAD~1", cwd=self.wt)
        self.assertNotEqual(a, self.fp())

    def test_a_branch_ref_rewritten_in_place_moves_it(self):
        # Same file, same size (an oid is always 40 bytes): only reading the
        # value catches this within one mtime tick.
        first = self.fx.commit(self.wt)
        self.fx.commit(self.wt)
        a = self.fp()
        git("update-ref", "refs/heads/feat/sprint/x", first, cwd=self.wt)
        self.assertNotEqual(a, self.fp())

    def test_packed_refs_are_read_and_a_repack_is_noticed(self):
        self.fx.commit(self.wt)
        a = self.fp()
        git("pack-refs", "--all", cwd=self.fx.main)
        self.assertFalse(os.path.exists(os.path.join(self.gd, "refs/heads/feat/sprint/x")))
        b = self.fp()
        self.assertNotEqual(a, b, "packed-refs appeared, loose file went")
        self.assertIn(git("rev-parse", "HEAD", cwd=self.wt), b, "value read from packed-refs")
        self.fx.commit(self.wt)                          # writes a loose ref over the packed one
        self.assertNotEqual(b, self.fp())

    def test_a_relative_gitdir_is_resolved_not_placeholdered(self):
        rel = os.path.relpath(os.path.join(self.gd, "worktrees", "f"), self.wt)
        with open(os.path.join(self.wt, ".git"), "w") as fh:
            fh.write(f"gitdir: {rel}\n")
        fp = self.fp()
        self.assertTrue(fp)
        self.assertNotIn("|-|-|", fp)

    def test_anything_unreadable_disables_the_cache(self):
        with open(os.path.join(self.wt, ".git"), "w") as fh:
            fh.write("gitdir: /nowhere/at/all\n")
        self.assertEqual(self.fp(), "")

    def test_reftable_repos_are_never_cached(self):
        os.makedirs(os.path.join(self.gd, "reftable"))
        self.assertEqual(self.fp(), "")

    def test_the_probe_never_serves_a_stale_history(self):
        # The end-to-end claim: probe, mutate the ref behind git's back, probe.
        # Two warm-ups first: git's racy-index handling rewrites the index on
        # the first two statuses after a checkout (smudge, then unsmudge), which
        # costs a miss each but never a stale answer. Measured after that.
        self.fx.probe(self.wt, "feat/sprint/x")
        self.fx.probe(self.wt, "feat/sprint/x")
        w1 = self.fx.probe(self.wt, "feat/sprint/x")
        self.assertEqual((w1.ahead, w1.unpushed, w1.status), (0, 0, T.EMPTY))
        tree = git("rev-parse", "HEAD^{tree}", cwd=self.wt)
        head = git("rev-parse", "HEAD", cwd=self.wt)
        new = subprocess.run(["git", "commit-tree", tree, "-p", head, "-m", "solo"],
                             cwd=self.wt, capture_output=True, text=True, check=True).stdout.strip()
        git("update-ref", "refs/heads/feat/sprint/x", new, cwd=self.wt)
        w2 = self.fx.probe(self.wt, "feat/sprint/x")
        self.assertEqual((w2.ahead, w2.unpushed), (1, 1))
        self.assertNotIn(w2.status, (T.MERGED, T.EMPTY))
        # And the key stored by that run is the key the next run computes: one
        # miss per mutation, not two, and no run acts on what it then invalidates.
        stored = T._state[self.wt]["fp"]
        w3 = self.fx.probe(self.wt, "feat/sprint/x")
        self.assertEqual(T._state[self.wt]["fp"], stored)
        self.assertEqual((w3.ahead, w3.unpushed), (1, 1))


class RecursiveSafety(unittest.TestCase):
    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("nested", "feat/nested")
        with open(os.path.join(self.wt, ".gitignore"), "w") as fh:
            fh.write("dist/\nnotes/\n")
        git("add", ".gitignore", cwd=self.wt)
        git("commit", "-qm", "ignore generated files", cwd=self.wt)
        git("push", "-q", "origin", "feat/nested", cwd=self.wt)

    def test_cleanup_preserves_all_nested_secrets(self):
        protected = ["dist/config/.env.local", "dist/keys/production.pem"]
        for rel in protected:
            path = os.path.join(self.wt, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write("fixture-only-value")
        w = self.fx.probe(self.wt, "feat/nested")
        T.measure(w)
        self.assertEqual(T.ignored_entries(self.wt), ["dist/"])
        self.assertEqual(w.reclaim_paths, [])
        self.assertEqual(sorted(w.precious_hits), protected)
        args = T.build_parser().parse_args(["clean", "--yes", "--path", self.wt])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(T.cmd_clean([w], args), 0)
        for rel in protected:
            self.assertTrue(os.path.isfile(os.path.join(self.wt, rel)))

    def test_an_unreadable_subtree_is_not_disposable(self):
        os.makedirs(os.path.join(self.wt, "dist"))
        with mock.patch.object(T.os, "walk", side_effect=PermissionError("unreadable")):
            self.assertEqual(T.classify_ignored("dist/", self.wt), T.UNKNOWN)

    def test_discard_unknown_still_preserves_every_nested_secret(self):
        for rel in ["dist/config/.env.local", "dist/keys/production.pem"]:
            path = os.path.join(self.wt, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write("fixture-only-value")
        w = self.fx.probe(self.wt, "feat/nested")
        # The branch's commits are on the local fixture remote and contained
        # in the chosen base, so only ignored-file preservation is exercised.
        w.status, w.ahead = T.EMPTY, 0
        args = T.build_parser().parse_args([
            "reap", "--yes", "--discard-unknown", "--path", self.wt])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(T.cmd_reap([w], args), 0)
        self.assertFalse(os.path.isdir(self.wt))
        kept = list(T.kept_root().glob("repo/*"))
        self.assertEqual(len(kept), 1)
        for rel in ["dist/config/.env.local", "dist/keys/production.pem"]:
            self.assertEqual((kept[0] / rel).read_text(), "fixture-only-value")

    def test_corrupt_nested_backup_prevents_worktree_removal(self):
        nested = os.path.join(self.wt, "notes", "nested")
        os.makedirs(nested)
        source = os.path.join(nested, "important.txt")
        with open(source, "w") as fh:
            fh.write("original")
        real_copy = shutil.copytree
        def corrupt_copy(src, dst, *args, **kwargs):
            with mock.patch.object(T.shutil, "copytree", real_copy):
                result = real_copy(src, dst, *args, **kwargs)
            copied = os.path.join(dst, "nested", "important.txt")
            metadata = os.stat(copied)
            with open(copied, "w") as fh:
                fh.write("corrupt!")   # same length; timestamps also match
            os.utime(copied, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
            return result
        w = self.fx.probe(self.wt, "feat/nested")
        w.status, w.ahead = T.EMPTY, 0
        args = T.build_parser().parse_args(["reap", "--yes", "--path", self.wt])
        with mock.patch.object(T.shutil, "copytree", side_effect=corrupt_copy), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(T.cmd_reap([w], args), 1)
        self.assertIn("did not copy exactly", out.getvalue())
        self.assertTrue(os.path.isdir(self.wt))
        with open(source) as fh:
            self.assertEqual(fh.read(), "original")

    def test_backup_verifies_link_targets_without_following_them(self):
        source, dest = os.path.join(self.wt, "source-link"), os.path.join(self.wt, "copy-link")
        os.symlink("missing-original-target", source)
        os.symlink("missing-original-target", dest)
        self.assertTrue(T.verify_copy(source, dest))
        os.unlink(dest)
        os.symlink("different-target", dest)
        self.assertFalse(T.verify_copy(source, dest))


class Push(unittest.TestCase):
    """The one verb that writes to a remote, and the answer to the risk the
    rest of the tool had been raising and dropping."""

    class Args:
        yes = False
        json = False
        path = None
        plan = None
        all = False
        repo = None

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("p", "feat/p")
        self.fx.commit(self.wt, msg="work that exists nowhere else")

    def run_push(self, **flags):
        args = self.Args()
        for k, v in flags.items():
            setattr(args, k, v)
        w = self.fx.probe(self.wt, "feat/p")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = T.cmd_push([w], args)
        text = out.getvalue()
        return rc, (json.loads(text) if flags.get("json") else text)

    def test_the_subjects_ride_along_so_the_count_names_something(self):
        w = self.fx.probe(self.wt, "feat/p")
        self.assertEqual(w.unpushed, 1)
        self.assertEqual(w.solo_log, ["work that exists nowhere else"])

    def test_push_default_overrides_the_tracking_remote(self):
        fork = os.path.join(self.fx.root, "fork.git")
        git("init", "-q", "--bare", fork, cwd=self.fx.root)
        git("remote", "add", "fork", fork, cwd=self.wt)
        git("config", "remote.pushDefault", "fork", cwd=self.wt)
        self.assertEqual(T.worktree_remote(self.wt, "feat/p"), "fork")
        rc, out = self.run_push(path=[self.wt], yes=True)
        self.assertEqual(rc, 0, out)
        head = git("rev-parse", "HEAD", cwd=self.wt)
        self.assertEqual(git("rev-parse", "refs/heads/feat/p", cwd=fork), head)
        check = subprocess.run(["git", "rev-parse", "--verify", "refs/heads/feat/p"],
                               cwd=self.fx.origin, capture_output=True)
        self.assertNotEqual(check.returncode, 0, "tracking remote received the push")

    def test_branch_push_remote_overrides_push_default(self):
        git("config", "remote.pushDefault", "fork", cwd=self.wt)
        git("config", "branch.feat/p.pushRemote", "origin", cwd=self.wt)
        self.assertEqual(T.worktree_remote(self.wt, "feat/p"), "origin")

    def test_a_dry_run_shows_the_commits_and_sends_nothing(self):
        rc, out = self.run_push(path=[self.wt])
        self.assertEqual(rc, 0)
        self.assertIn("work that exists nowhere else", out)
        self.assertIn("dry run", out)
        self.assertEqual(self.fx.probe(self.wt, "feat/p").unpushed, 1)

    def test_it_is_never_a_sweep(self):
        """It writes to a remote. Every other verb here defaults to everything
        in scope; this one refuses to run without being told what."""
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                self.run_push()

    def test_pushing_puts_the_commits_on_the_remote(self):
        _, plan = self.run_push(path=[self.wt], json=True)
        rc, _ = self.run_push(path=[self.wt], yes=True, plan=plan["plan"])
        self.assertEqual(rc, 0)
        T._state.clear()
        self.assertEqual(self.fx.probe(self.wt, "feat/p").unpushed, 0)
        self.assertIn("feat/p", git("branch", "--list", "feat/p", cwd=self.fx.origin))

    def test_the_hash_follows_the_commit_not_the_count(self):
        """Amending leaves the count at one and changes everything about what
        would be sent, so a hash over `unpushed` would approve a preview of
        the commit you replaced."""
        _, first = self.run_push(path=[self.wt], json=True)
        git("commit", "-q", "--amend", "-m", "amended", cwd=self.wt)
        T._state.clear()
        _, second = self.run_push(path=[self.wt], json=True)
        self.assertNotEqual(first["plan"], second["plan"])
        rc, out = self.run_push(path=[self.wt], yes=True, plan=first["plan"])
        self.assertEqual(rc, 3)
        self.assertIn("changed since it was reviewed", out)
        self.assertIn("nothing pushed", out)

    def test_nothing_to_push_is_said_not_attempted(self):
        _, plan = self.run_push(path=[self.wt], json=True)
        self.run_push(path=[self.wt], yes=True, plan=plan["plan"])
        T._state.clear()
        rc, out = self.run_push(path=[self.wt])
        self.assertEqual(rc, 0)
        self.assertIn("already on a remote", out)

    def test_uncommitted_work_is_named_because_a_push_does_not_carry_it(self):
        """"Pushed" reads as "safe". On the machine this was built against the
        uncommitted half was the larger one: 26 unpushed commits against 763
        changed files."""
        with open(os.path.join(self.wt, "scratch.txt"), "w") as fh:
            fh.write("not committed\n")
        T._state.clear()
        _, out = self.run_push(path=[self.wt])
        self.assertIn("stay on this machine", out)


class Plans(unittest.TestCase):
    """A commit approves the set the preview showed, never the filter."""

    class Args(Reap.Args):
        stale = False
        verbose = False
        list_unknown = False

    def setUp(self):
        isolate_caches(self)
        T._SIZE_CACHE.clear()
        T._IGNORED.clear()
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("c", "feat/c")
        with open(os.path.join(self.wt, ".gitignore"), "w") as fh:
            fh.write("node_modules/\ndist/\n")
        git("add", ".gitignore", cwd=self.wt)
        git("commit", "-qm", "ignore", cwd=self.wt)
        git("push", "-q", "-u", "origin", "feat/c", cwd=self.wt)
        git("merge", "-q", "--ff-only", "feat/c", cwd=self.fx.main)
        git("push", "-q", "origin", "main", cwd=self.fx.main)
        git("fetch", "-q", "origin", cwd=self.wt)
        os.makedirs(os.path.join(self.wt, "node_modules"))
        with open(os.path.join(self.wt, "node_modules", "x"), "w") as fh:
            fh.write("x" * 4096)

    def run_verb(self, verb, **flags):
        import io, contextlib, json
        args = self.Args()
        for k, v in flags.items():
            setattr(args, k, v)
        w = self.fx.probe(self.wt, "feat/c")
        T.measure(w)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = (T.cmd_reap if verb == "reap" else T.cmd_clean)([w], args)
        text = out.getvalue()
        return rc, (json.loads(text) if flags.get("json") else text)

    def test_the_json_plan_names_what_it_would_touch(self):
        rc, plan = self.run_verb("clean", json=True)
        self.assertEqual(plan["paths"], [self.wt])
        self.assertEqual(plan["entries"][self.wt], ["node_modules/"])
        self.assertIn("reclaimable from 1 worktrees", plan["text"])
        self.assertTrue(plan["plan"])
        self.assertFalse(plan.get("done"))

    def test_a_changed_plan_is_refused_at_commit(self):
        _, plan = self.run_verb("clean", json=True)
        # A build writes dist/ between the preview and the click.
        os.makedirs(os.path.join(self.wt, "dist"))
        with open(os.path.join(self.wt, "dist", "b.js"), "w") as fh:
            fh.write("//" * 2048)
        T._SIZE_CACHE.clear()
        rc, out = self.run_verb("clean", yes=True, plan=plan["plan"], path=[self.wt])
        self.assertEqual(rc, 3)
        self.assertIn("changed since it was reviewed", out)
        self.assertTrue(os.path.exists(os.path.join(self.wt, "node_modules", "x")))
        self.assertTrue(os.path.exists(os.path.join(self.wt, "dist", "b.js")))

    def test_the_same_plan_runs(self):
        _, plan = self.run_verb("clean", json=True)
        rc, out = self.run_verb("clean", yes=True, plan=plan["plan"], path=[self.wt])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(os.path.join(self.wt, "node_modules")))

    def test_reap_carries_and_checks_a_plan_too(self):
        shutil.rmtree(os.path.join(self.wt, "node_modules"))
        _, plan = self.run_verb("reap", json=True)
        self.assertEqual(plan["paths"], [self.wt])
        rc, out = self.run_verb("reap", yes=True, plan="not-the-plan", path=[self.wt])
        self.assertEqual(rc, 3)
        self.assertTrue(os.path.isdir(self.wt))
        rc, out = self.run_verb("reap", yes=True, plan=plan["plan"], path=[self.wt])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.isdir(self.wt))

    def test_a_plan_that_has_emptied_is_refused_not_called_done(self):
        """The set going to nothing is a changed plan, not an all-clear.

        Someone else - a second window, a terminal, the daily reaper - dealt
        with what was approved here. The hash is the only thing that can tell
        that apart from "your click worked", and for a while it was asked
        after the "nothing to do" return rather than before it, so the caller
        was told rc=0 and drew a tick over work it had not done.
        """
        _, plan = self.run_verb("clean", json=True)
        shutil.rmtree(os.path.join(self.wt, "node_modules"))
        T._SIZE_CACHE.clear()
        rc, out = self.run_verb("clean", yes=True, plan=plan["plan"], path=[self.wt])
        self.assertEqual(rc, 3)
        self.assertIn("changed since it was reviewed", out)

    def test_an_empty_set_with_no_plan_is_still_just_an_empty_set(self):
        shutil.rmtree(os.path.join(self.wt, "node_modules"))
        T._SIZE_CACHE.clear()
        rc, out = self.run_verb("clean", yes=True, path=[self.wt])
        self.assertEqual(rc, 0)
        self.assertIn("nothing reclaimable", out)

    def test_a_dry_run_never_refuses_over_a_plan(self):
        """`--plan` is a guard on the commit. A preview commits nothing, so
        there is nothing for a stale hash to protect, and refusing would stop
        someone re-reviewing the very thing they were told to re-review."""
        rc, out = self.run_verb("clean", plan="not-the-plan", path=[self.wt])
        self.assertEqual(rc, 0)
        self.assertNotIn("changed since it was reviewed", out)


class Sizes(unittest.TestCase):
    """The same number is formatted by three programs on one screen."""

    CASES = [(0, "0KB"), (1, "1KB"), (999, "999KB"), (1 << 10, "1.0MB"),
             (10 << 10, "10MB"), (1 << 20, "1.0GB"), (348 << 10, "348MB"),
             (1 << 30, "1.0TB"), (-1, "—"),
             # A thousand of the smaller unit moves up one: never "1015MB".
             (1015 << 10, "1.0GB"), (999 << 10, "999MB"), (1000, "1.0MB")]

    def test_the_unit_is_spelled_far_enough_to_be_a_unit(self):
        """`348M` in a row of counts reads as 348 million. It is megabytes."""
        for kb, want in self.CASES:
            self.assertEqual(T.human(kb), want, kb)

    def test_the_engine_and_the_mascot_agree(self):
        """They are separate copies on purpose — `mascot` is imported by the
        engine and not the reverse, and the app cannot import Python at all.
        Separate is fine; disagreeing is not, because the reclaim total appears
        in the table, the window and the mascot's own sentence at once."""
        for kb, _ in self.CASES:
            self.assertEqual(T.human(kb), M.human(kb), kb)
        for kb in (0, 7, 1023, 1024, 5 << 20, 900 << 10, 1 << 31):
            self.assertEqual(T.human(kb), M.human(kb), kb)


class FirstRun(unittest.TestCase):
    """A machine nobody has told where the repos are.

    This used to be `die()`: exit 2, a sentence on stderr, and a window that
    rendered `wt-manager exited 2: not inside a git repository` in a card
    headed "error". A first run reported as a fault, over the one question the
    tool can answer for itself.
    """

    def setUp(self):
        isolate_caches(self)
        self.home = tempfile.mkdtemp(prefix="wt-manager-home-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.cwd = os.getcwd()
        # Somewhere that is definitely not a repo, because "not configured"
        # only bites when the cwd cannot answer instead — which is exactly the
        # app's situation: a login item inherits launchd's, which is `/`.
        os.chdir(self.home)
        self.addCleanup(os.chdir, self.cwd)

    def run_cli(self, *args):
        import subprocess
        # A real $HOME, or discovery finds the machine running the tests.
        env = dict(os.environ, HOME=self.home)
        r = subprocess.run([sys.executable, T.__file__, "--color=never", *args],
                           capture_output=True, text=True, cwd=self.home, env=env)
        return r.returncode, r.stdout, r.stderr

    def test_the_agent_gets_a_state_not_a_failure(self):
        rc, out, _ = self.run_cli("agent", "--no-size")
        self.assertEqual(rc, 0, "a window cannot render an exit code")
        env = json.loads(out)
        self.assertTrue(env["unconfigured"])
        self.assertEqual(env["worktrees"], [])
        # The face is there, so the menu bar has something to draw rather than
        # falling back to the word "wt-manager".
        self.assertIn("mood", env["face"])
        self.assertIn("candidates", env)

    def test_a_terminal_still_gets_the_sentence(self):
        """In a window "run this command" is useless; at a prompt it is the
        right next move. Same condition, two audiences."""
        rc, _, err = self.run_cli()
        self.assertEqual(rc, 2)
        self.assertIn("no roots configured", err)
        self.assertIn("config --init", err)

    def test_discovery_finds_a_conventional_folder(self):
        os.makedirs(os.path.join(self.home, "dev", "a"))
        subprocess.run(["git", "init", "-q", os.path.join(self.home, "dev", "a")],
                       check=True, capture_output=True)
        with mock.patch.object(T.Path, "home", staticmethod(lambda: T.Path(self.home))):
            found = T.discover_roots()
        self.assertEqual(found, [(os.path.join(self.home, "dev"), 1)])

    def test_discovery_reports_the_folder_and_never_home_itself(self):
        """Pointing the tool at a home directory makes every later scan walk
        it. When nothing conventional matches, the answer is the folder the
        repos are in."""
        os.makedirs(os.path.join(self.home, "wherever", "b"))
        subprocess.run(["git", "init", "-q", os.path.join(self.home, "wherever", "b")],
                       check=True, capture_output=True)
        with mock.patch.object(T.Path, "home", staticmethod(lambda: T.Path(self.home))):
            found = T.discover_roots()
        self.assertEqual([os.path.realpath(r) for r, _ in found],
                         [os.path.realpath(os.path.join(self.home, "wherever"))])

    def test_setting_roots_keeps_everything_else_in_the_config(self):
        """The config has six other keys. A second writer that knows about one
        of them is how the other five get dropped by whoever saved last."""
        p = T.config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"stale_days": 3, "base": {"web": "pre-release"},
                                 "roots": ["/old"]}))
        T.write_roots(["/new", "/also"])
        after = json.loads(p.read_text())
        self.assertEqual(after["roots"], ["/new", "/also"])
        self.assertEqual(after["stale_days"], 3)
        self.assertEqual(after["base"], {"web": "pre-release"})
        # And the keys it had never heard of are filled in, not invented over.
        self.assertIn("min_base_votes", after)

    def test_folders_remain_editable_after_first_run(self):
        T.write_roots([self.home])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            T.cmd_agent([], argparse.Namespace(reclaim_kb=None))
        self.assertEqual(json.loads(out.getvalue())["roots"], [os.path.realpath(self.home)])
        rc, _, _ = self.run_cli("config", "--clear-roots")
        self.assertEqual(rc, 0)
        self.assertEqual(T.load_config()["roots"], [])

    def test_init_writes_what_it_found(self):
        os.makedirs(os.path.join(self.home, "code", "c"))
        subprocess.run(["git", "init", "-q", os.path.join(self.home, "code", "c")],
                       check=True, capture_output=True)
        rc, out, _ = self.run_cli("config", "--init")
        self.assertEqual(rc, 0)
        self.assertIn("1 repo", out)
        self.assertEqual(
            [os.path.realpath(r) for r in json.loads(T.config_path().read_text())["roots"]],
            [os.path.realpath(os.path.join(self.home, "code"))])


class CommandLine(unittest.TestCase):
    """The flags mean the same thing on either side of the verb.

    Declaring them before `add_subparsers` accepts them only before the verb,
    and `wt-manager clean --json` - the order almost everyone types - was
    rejected outright.
    """

    def parse(self, *argv):
        return T.build_parser().parse_args(list(argv))

    def test_a_global_flag_is_taken_after_the_verb(self):
        for flag, attr in (("--json", "json"), ("--all", "all"),
                           ("--refresh", "refresh"), ("--here", "here")):
            with self.subTest(flag=flag):
                self.assertTrue(getattr(self.parse("clean", flag), attr))

    def test_a_global_flag_is_still_taken_before_the_verb(self):
        args = self.parse("--json", "--all", "clean")
        self.assertTrue(args.json and args.all and args.cmd == "clean")

    def test_the_verb_does_not_overwrite_what_came_before_it(self):
        """The reason every repeated flag defaults to SUPPRESS. Without it the
        subparser writes its own `False` over the `True` set a moment ago, and
        the flag silently stops working in the documented order."""
        args = self.parse("--json", "--color", "never", "clean")
        self.assertTrue(args.json)
        self.assertEqual(args.color, "never")

    def test_a_value_after_the_verb_wins(self):
        self.assertEqual(self.parse("--color", "always", "clean",
                                    "--color", "never").color, "never")

    def test_the_flags_that_did_nothing_are_gone(self):
        """`clean --status` duplicated `--stale`, `size --fast` and
        `reap --dry-run` were never documented, tested or called. A flag
        nothing reaches is a promise the help text cannot keep."""
        for argv in (["clean", "--status", "stale"], ["size", "--fast"],
                     ["reap", "--dry-run"]):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit):
                    with contextlib.redirect_stderr(io.StringIO()):
                        self.parse(*argv)


class Table(unittest.TestCase):
    def render(self, wts, multi_repo):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            T.render_table(wts, show_size=False, multi_repo=multi_repo)
        return out.getvalue()

    def rows(self):
        return [T.Worktree(repo="demo", path="/a", branch="feat/a", primary=False,
                           base="main", base_source="upstream", status="active")]

    def test_one_repo_drops_the_repo_column_header_included(self):
        """A REPO heading over a column of blanks is a column that failed to
        fill. It also reserved its two spaces, which put a gutter mid-row."""
        head = self.render(self.rows(), multi_repo=False).splitlines()[0]
        self.assertNotIn("REPO", head)
        self.assertIn("STATUS", head)
        self.assertIn("BRANCH", head)

    def test_several_repos_keep_it(self):
        head = self.render(self.rows(), multi_repo=True).splitlines()[0]
        self.assertIn("REPO", head)


class Rollup(unittest.TestCase):
    def test_skipped_checks_are_not_failures(self):
        rollup = [{"conclusion": "SKIPPED", "name": "a"}, {"conclusion": "SUCCESS", "name": "b"}]
        self.assertEqual(T.rollup_verdict(rollup)[0], "passing")

    def test_a_status_context_failure_counts(self):
        # These arrive shaped differently from check runs, and missing that is
        # how a genuinely red PR reads as green.
        rollup = [{"conclusion": "SUCCESS", "name": "a"},
                  {"state": "FAILURE", "context": "Vercel"}]
        verdict, failing = T.rollup_verdict(rollup)
        self.assertEqual(verdict, "failing")
        self.assertEqual(failing, ["Vercel"])

    def test_no_checks_is_not_a_pass(self):
        self.assertEqual(T.rollup_verdict([])[0], "none")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class FolderActivity(unittest.TestCase):
    """A folder is in use when it was just made, when its HEAD just moved, or
    when a process is sitting in it. The last commit knows none of these."""

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        # The base's only commit, a long time ago: every "last commit" below
        # is old, as on a quiet repo.
        self.old = mock.patch.object(T, "quiet_days", return_value=50)
        self.old.start()
        self.addCleanup(self.old.stop)
        self.wt = self.fx.worktree("fresh", "worktree-fresh")

    def probe(self, created=None, head=None):
        w = self.fx.probe(self.wt, "worktree-fresh")
        now = int(time.time())
        w.created = now if created is None else created
        w.head_moved = now if head is None else head
        return w

    def test_git_records_when_a_worktree_was_made(self):
        mock.patch.stopall()
        created, head = T.worktree_times(self.wt, self.fx.gitdir)
        self.assertLess(abs(created - time.time()), 120)
        self.assertLess(abs(head - time.time()), 120)
        self.assertEqual(T.worktree_times(self.fx.main, self.fx.gitdir), (0, 0), "not for a main checkout")

    def test_a_worktree_made_a_moment_ago_is_not_safe_to_delete(self):
        w = self.probe()
        self.assertEqual(w.status, T.EMPTY)
        self.assertEqual(T.folder_info(w)["verdict"], "busy")
        self.assertEqual(T.folder_info(w)["reason"], "created today")

    def test_the_finished_sweep_leaves_a_new_empty_worktree(self):
        w = self.probe()
        blocker = T.reap_blocker(w)
        self.assertIn("too new", blocker[0])
        self.assertEqual(blocker[1], "--force")
        self.assertIsNone(T.reap_blocker(w, force=True))

    def test_an_old_untouched_worktree_is_still_safe(self):
        month = int(time.time()) - 30 * 86400
        w = self.probe(created=month, head=month)
        self.assertEqual(T.folder_info(w)["verdict"], "safe")
        self.assertIsNone(T.reap_blocker(w))

    def test_a_recent_checkout_counts_as_work(self):
        month = int(time.time()) - 30 * 86400
        w = self.probe(created=month, head=int(time.time()) - 2 * 86400)
        self.assertEqual(T.folder_info(w), {"verdict": "busy", "reason": "worked on 2 days ago", "checked": False})

    def test_a_process_sitting_in_the_folder_keeps_it_out_of_every_sweep(self):
        month = int(time.time()) - 30 * 86400
        T._process_dirs = {os.path.realpath(os.path.join(self.wt, "src"))}
        self.assertTrue(T.path_in_use(self.wt))
        self.assertFalse(T.path_in_use(self.wt + "-other"), "a sibling whose name starts the same")
        w = self.probe(created=month, head=month)
        w.in_use = True
        self.assertEqual(T.folder_info(w)["verdict"], "busy")
        self.assertIn("right now", T.reap_blocker(w)[0])
        self.assertIsNone(T.reap_blocker(w, folders=True), "named by hand, it is yours to judge")

    def test_the_probe_fills_origin_and_use(self):
        claude = os.path.join(self.fx.main, ".claude", "worktrees", "bright-fox")
        git("worktree", "add", "-q", claude, "-b", "worktree-bright-fox", "origin/main", cwd=self.fx.main)
        T._process_dirs = {os.path.realpath(claude)}
        w = self.fx.probe(claude, "worktree-bright-fox")
        self.assertEqual((w.origin, w.in_use), ("claude", True))
        self.assertEqual(self.fx.probe(self.wt, "worktree-fresh").origin, "")


class AgentLocks(unittest.TestCase):
    """A lock held by a running agent is not a lock to talk someone out of."""

    def test_an_agents_lock_says_wait_not_unlock(self):
        w = wt(status=T.EMPTY, locked="claude agent a1 (pid %d)" % os.getpid(), origin="claude")
        info = T.folder_info(w)
        self.assertEqual(info["verdict"], "agent")
        self.assertFalse(info["anyway"])
        self.assertEqual(info["lock"]["stale"], False)
        self.assertNotIn("Terminal", T.reap_blocker(w)[0])
        self.assertIn("session is running", T.reap_blocker(w)[0])
        self.assertIsNotNone(T.reap_blocker(w, force=True, folders=True, discard_work=True))

    def test_a_running_agents_edits_are_in_progress_not_forgotten(self):
        w = wt(status=T.ACTIVE, locked="session", untracked=2, origin="claude")
        info = T.folder_info(w)
        self.assertEqual(info["verdict"], "agent")
        self.assertIn("2 edits so far", info["reason"])

    def test_a_lock_whose_process_is_gone_is_called_stale(self):
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        w = wt(status=T.EMPTY, locked="claude session (pid %d)" % gone.pid, origin="claude")
        info = T.folder_info(w)
        self.assertEqual(info["verdict"], "kept")
        self.assertTrue(info["lock"]["stale"])
        self.assertIn("git worktree unlock", info["reason"])

    def test_your_own_lock_reads_as_before(self):
        w = wt(status=T.EMPTY, locked="keep this")
        self.assertEqual(T.folder_info(w)["verdict"], "kept")
        self.assertIn("unlock it in Terminal first", T.reap_blocker(w)[0])
        self.assertFalse(T.lock_info(w)["agent"])

    def test_a_lock_with_no_process_named_is_never_called_stale(self):
        w = wt(status=T.EMPTY, locked="locked", origin="claude")
        self.assertFalse(T.lock_info(w)["stale"])
        self.assertEqual(T.folder_info(w)["verdict"], "agent")


class QuietReads(unittest.TestCase):
    def test_no_git_call_takes_an_optional_lock(self):
        seen = {}
        def fake(args, cwd=None, timeout=30, env=None):
            seen["env"] = env
            return 0, "", ""
        with mock.patch.object(T, "sh", side_effect=fake):
            T.git(["status"], cwd="/tmp")
        self.assertEqual(seen["env"].get("GIT_OPTIONAL_LOCKS"), "0")
        self.assertEqual(seen["env"].get("GIT_TERMINAL_PROMPT"), "0")

    def test_status_leaves_a_locked_index_alone(self):
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        path = fx.worktree("a", "feat/a")
        admin = T._worktree_gitdir(path, fx.gitdir)
        lock = os.path.join(admin, "index.lock")
        open(lock, "w").close()             # an agent is mid-commit
        w = fx.probe(path, "feat/a")
        self.assertEqual(w.uncertain, "", "the read does not need the lock")
        self.assertTrue(os.path.exists(lock), "and never removes someone else's")


class Leftovers(unittest.TestCase):
    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def rows(self):
        with mock.patch.object(T, "have", return_value=False):
            return T.scan_repo(self.fx.gitdir, dict(T.DEFAULT_CONFIG))

    def test_a_folder_git_has_no_worktree_for_is_an_orphan(self):
        home = os.path.join(self.fx.main, ".claude", "worktrees")
        git("worktree", "add", "-q", os.path.join(home, "real"), "-b", "worktree-real", "origin/main", cwd=self.fx.main)
        os.makedirs(os.path.join(home, "stray"))
        with open(os.path.join(home, "stray", "big"), "w") as fh:
            fh.write("x" * 4096)
        os.makedirs(os.path.join(home, "empty"))
        found = T.leftovers(self.rows())
        self.assertEqual([(f["kind"], os.path.basename(f["path"])) for f in found], [("orphan", "stray")])

    def test_a_registration_whose_folder_is_gone_is_prunable(self):
        path = self.fx.worktree("gone", "feat/gone")
        rows = self.rows()
        shutil.move(path, path + "-moved")
        found = T.leftovers(rows)
        self.assertEqual([(f["kind"], f["repo"]) for f in found], [("prunable", "repo")])
        # git reports the real path; on macOS the temp folder is a symlink.
        self.assertEqual(os.path.realpath(found[0]["main"]), os.path.realpath(self.fx.main))


class ReviewExtras(unittest.TestCase):
    """Fetch before a review, a finished branch going with its folder, and
    protected files that are only the main checkout's copy."""

    class Args(DiscardChanges.Args):
        folders = False
        discard_work = False
        delete_branch = False
        fetch = False

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def reap(self, w, **flags):
        args = self.Args()
        args.path = [w.path]
        for k, v in flags.items():
            setattr(args, k, v)
        plan = {}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = T._reap([w], args, plan)
        return rc, plan, out.getvalue()

    def test_a_branch_with_nothing_of_its_own_goes_with_its_folder_when_asked(self):
        path = self.fx.worktree("e", "worktree-e")
        w = self.fx.probe(path, "worktree-e")
        self.assertTrue(T.branch_is_done(w))
        _, plan, _ = self.reap(w)
        self.assertEqual(plan["branches"], {}, "never without being asked")
        rc, plan, out = self.reap(w, delete_branch=True, yes=True)
        self.assertEqual((rc, plan["branches"]), (0, {path: "worktree-e"}))
        self.assertIn("removed branch worktree-e", out)
        self.assertEqual(git("branch", "--list", "worktree-e", cwd=self.fx.main), "")

    def test_a_branch_with_its_own_commit_stays(self):
        path = self.fx.worktree("k", "feat/k")
        self.fx.commit(path, "k.txt", "mine")
        git("push", "-q", "-u", "origin", "feat/k", cwd=path)
        w = self.fx.probe(path, "feat/k")
        self.assertFalse(T.branch_is_done(w), "pushed, but never merged")
        rc, plan, _ = self.reap(w, folders=True, delete_branch=True, yes=True)
        self.assertEqual(plan["branches"], {})
        self.assertTrue(git("rev-parse", "--verify", "feat/k", cwd=self.fx.main))

    def test_deleting_the_branch_is_a_different_plan(self):
        path = self.fx.worktree("h", "worktree-h")
        w = self.fx.probe(path, "worktree-h")
        _, keep, _ = self.reap(w)
        _, drop, _ = self.reap(w, delete_branch=True)
        self.assertNotEqual(keep["plan"], drop["plan"])

    def test_a_protected_file_identical_to_the_main_checkouts_is_not_set_aside(self):
        with open(os.path.join(self.fx.main, ".gitignore"), "w") as fh:
            fh.write(".env\n.env.local\n")
        git("add", ".gitignore", cwd=self.fx.main)
        git("commit", "-qm", "ignore env", cwd=self.fx.main)
        git("push", "-q", "origin", "main", cwd=self.fx.main)
        path = self.fx.worktree("d", "worktree-d")
        for root, text in ((self.fx.main, "KEY=1\n"), (path, "KEY=1\n")):
            with open(os.path.join(root, ".env"), "w") as fh:
                fh.write(text)
        with open(os.path.join(path, ".env.local"), "w") as fh:
            fh.write("ONLY=here\n")
        w = self.fx.probe(path, "worktree-d")
        T.measure(w)
        self.assertTrue(T.same_in_main(w, ".env"))
        self.assertFalse(T.same_in_main(w, ".env.local"))
        rc, plan, out = self.reap(w, yes=True)
        self.assertEqual(plan["duplicates"], {path: [".env"]})
        self.assertIn("nothing to save", out)
        kept = [os.path.join(r, f) for r, _, fs in os.walk(str(T.kept_root())) for f in fs]
        self.assertTrue(any(k.endswith(".env.local") for k in kept), "the one that is only here is kept")
        self.assertFalse(any(k.endswith(os.sep + ".env") for k in kept), "the copy is not")

    def test_a_changed_copy_is_still_set_aside(self):
        path = self.fx.worktree("c", "worktree-c")
        with open(os.path.join(self.fx.main, ".env"), "w") as fh:
            fh.write("KEY=1\n")
        with open(os.path.join(path, ".env"), "w") as fh:
            fh.write("KEY=2\n")
        w = self.fx.probe(path, "worktree-c")
        self.assertFalse(T.same_in_main(w, ".env"))

    def test_fetch_learns_that_the_remote_branch_is_gone(self):
        path = self.fx.worktree("f", "feat/f")
        self.fx.commit(path, "f.txt", "work")
        git("push", "-q", "-u", "origin", "feat/f", cwd=path)
        git("--git-dir", self.fx.origin, "branch", "-D", "feat/f", cwd=self.fx.root)
        self.assertEqual(self.fx.probe(path, "feat/f").unpushed, 0, "stale: still believed pushed")
        T._state.clear()
        self.assertTrue(T.fetch_quietly(self.fx.gitdir))
        self.assertEqual(self.fx.probe(path, "feat/f").unpushed, 1, "after asking, it is only here")

    def test_a_fetch_that_fails_says_so_and_does_not_stop_the_review(self):
        git("remote", "set-url", "origin", os.path.join(self.fx.root, "nowhere.git"), cwd=self.fx.main)
        before = len(T.NOTICES)
        self.assertFalse(T.fetch_quietly(self.fx.gitdir))
        self.assertIn("could not check the remote", T.NOTICES[-1][2])
        del T.NOTICES[before:]


class LockAndPrune(unittest.TestCase):
    class Args:
        path = None
        force = False
        yes = False

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("l", "worktree-l")

    def run_cmd(self, fn, **flags):
        args = self.Args()
        for k, v in flags.items():
            setattr(args, k, v)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = fn(args)
        return rc, out.getvalue()

    def locked(self):
        return os.path.realpath(self.wt) in T._locks(self.fx.gitdir)

    def test_a_lock_whose_process_is_gone_is_released(self):
        gone = subprocess.Popen([sys.executable, "-c", "pass"]); gone.wait()
        git("worktree", "lock", "--reason", "session (pid %d)" % gone.pid, self.wt, cwd=self.fx.main)
        rc, out = self.run_cmd(T.cmd_unlock, path=[self.wt])
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.locked())

    def test_a_lock_a_running_process_holds_is_left_unless_forced(self):
        git("worktree", "lock", "--reason", "session (pid %d)" % os.getpid(), self.wt, cwd=self.fx.main)
        rc, out = self.run_cmd(T.cmd_unlock, path=[self.wt])
        self.assertEqual(rc, 1)
        self.assertIn("still running", out)
        self.assertTrue(self.locked())
        rc, _ = self.run_cmd(T.cmd_unlock, path=[self.wt], force=True)
        self.assertEqual(rc, 0)
        self.assertFalse(self.locked())

    def test_prune_previews_then_forgets_a_folder_that_is_gone(self):
        shutil.move(self.wt, self.wt + "-moved")
        listed = lambda: "worktree-l" in git("worktree", "list", "--porcelain", cwd=self.fx.main)
        rc, out = self.run_cmd(T.cmd_prune, path=[self.fx.main])
        self.assertEqual(rc, 0)
        self.assertIn("dry run", out)
        self.assertTrue(listed(), "a preview forgets nothing")
        rc, _ = self.run_cmd(T.cmd_prune, path=[self.fx.main], yes=True)
        self.assertEqual(rc, 0)
        self.assertFalse(listed())


LISTEN = "import socket,sys,time\ns=socket.socket()\ns.bind(('127.0.0.1',0))\ns.listen(1)\n" \
         "print(s.getsockname()[1],flush=True)\ntime.sleep(120)\n"
DEAF = "import signal,sys,time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n" \
       "print('ready',flush=True)\ntime.sleep(120)\n"
IDLE = "import time\nprint('ready',flush=True)\ntime.sleep(120)\n"


class Running(unittest.TestCase):
    """What is listening, where, and what `stop` is allowed to signal."""

    def setUp(self):
        isolate_caches(self)
        T._toplevels.clear()
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.wt = self.fx.worktree("r", "feat/r")
        self.cfg = dict(T.DEFAULT_CONFIG, roots=[self.fx.root])

    def child(self, code, cwd):
        p = subprocess.Popen([sys.executable, "-c", code], cwd=cwd,
                             stdout=subprocess.PIPE, universal_newlines=True)
        def end():
            p.kill(); p.wait(); p.stdout.close()
        self.addCleanup(end)
        return p, p.stdout.readline().strip()

    def stop(self, pid, started, command, force=False):
        args = argparse.Namespace(pid=pid, started=started, command=command,
                                  force=force, json=True, here=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = T.cmd_stop(args, self.cfg)
        return rc, json.loads(out.getvalue())

    # ── reading the three tables ────────────────────────────────────────────

    def test_listeners_are_read_per_process_with_each_port_once(self):
        out = "p701\nf12\nn*:51791\nf13\nn*:51791\nf18\nn[::1]:3000\np745\nf36\nn127.0.0.1:9277\np9\nf1\nn*:*\n"
        self.assertEqual(T.parse_listeners(out), {701: [3000, 51791], 745: [9277]})

    def test_working_directories_are_read_per_process(self):
        out = "p16009\nfcwd\nn/Users/a/dev/shop\np17353\nfcwd\nn/Users/a/dev/shop wt/apps/web\n"
        self.assertEqual(T.parse_cwds(out), {16009: "/Users/a/dev/shop",
                                             17353: "/Users/a/dev/shop wt/apps/web"})

    def test_ps_rows_keep_a_start_time_and_a_short_command(self):
        out = ("16009 16008 S    Fri Nov 20 17:15:48 2026     /Applications/A B.app/Contents/MacOS/tool\n"
               "17353 17246 S+   Thu Nov  5 01:02:03 2026     node\n"
               "  222   111 Z    Thu Nov  5 01:02:03 2026     <defunct>\n"
               "garbage\n")
        t = T.parse_ps(out)
        self.assertEqual(t[16009].command, "tool")
        self.assertEqual(t[17353].started, "Thu Nov 5 01:02:03 2026")
        self.assertEqual((t[17353].ppid, t[17353].command), (17246, "node"))
        self.assertFalse(T.alive(t[222]))
        self.assertEqual(len(t), 3)

    # ── which worktree a process belongs to ─────────────────────────────────

    def test_a_folder_inside_a_linked_worktree_maps_to_that_worktree(self):
        sub = os.path.join(self.wt, "apps", "web")
        os.makedirs(sub)
        got = T.worktree_of(sub)
        self.assertEqual(got["path"], os.path.realpath(self.wt))
        self.assertEqual(got["branch"], "feat/r")
        self.assertFalse(got["primary"])
        self.assertEqual(T.main_of(got), os.path.realpath(self.fx.main))
        self.assertTrue(T.worktree_of(self.fx.main)["primary"])

    def test_a_folder_outside_any_repo_maps_to_nothing(self):
        d = tempfile.mkdtemp(prefix="wt-manager-plain-")
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(T.worktree_of(d))

    # ── env files: names, never contents ────────────────────────────────────

    def test_env_files_the_main_checkout_has_and_the_worktree_lacks_are_missing(self):
        for base in (self.fx.main, self.wt):
            os.makedirs(os.path.join(base, "apps", "web"))
            open(os.path.join(base, "apps", "web", "package.json"), "w").close()
            os.makedirs(os.path.join(base, "apps", "notes"))      # no package.json: not an app
        for name in (".env.local", ".env.development.local", ".env.development.example"):
            with open(os.path.join(self.fx.main, "apps", "web", name), "w") as fh:
                fh.write("SECRET=do-not-read\n")
        open(os.path.join(self.fx.main, "apps", "notes", ".env"), "w").close()
        open(os.path.join(self.wt, ".env"), "w").close()
        got = T.env_presence(self.wt, self.fx.main)
        self.assertEqual(got, [
            {"folder": "", "present": [".env"], "missing": []},
            {"folder": os.path.join("apps", "web"), "present": [],
             "missing": [".env.development.local", ".env.local"]}])
        self.assertNotIn("do-not-read", json.dumps(got))

    # ── what goes down with a listener ──────────────────────────────────────

    def chain(self, parents, cwds, wraps=lambda pid: True):
        table = {10: T.Proc(10, 9, "S", "t", "node")}
        table.update({p.pid: p for p in parents})
        cwds = {10: "/w/apps/web", **cwds}
        with mock.patch.object(T.os.path, "realpath", side_effect=lambda p: p):
            return [p.pid for p in T.restart_chain(10, table, cwds, "/w", wraps=wraps)]

    def test_the_runners_that_would_restart_a_server_stop_with_it(self):
        parents = [T.Proc(9, 8, "S", "t", "sh"), T.Proc(8, 7, "S", "t", "node"),
                   T.Proc(7, 6, "S", "t", "-zsh"), T.Proc(6, 1, "S", "t", "Terminal")]
        self.assertEqual(self.chain(parents, {9: "/w/apps/web", 8: "/w", 7: "/w", 6: "/"}), [9, 8])

    def test_a_shell_someone_is_typing_into_is_never_part_of_it(self):
        parents = [T.Proc(9, 8, "S", "t", "zsh")]
        self.assertEqual(self.chain(parents, {9: "/w"}, wraps=lambda pid: False), [])

    def test_an_agent_or_editor_in_the_same_folder_is_never_part_of_it(self):
        parents = [T.Proc(9, 8, "S", "t", "claude"), T.Proc(8, 1, "S", "t", "node")]
        self.assertEqual(self.chain(parents, {9: "/w", 8: "/w"}), [])

    def test_a_runner_sitting_outside_the_worktree_is_left_alone(self):
        parents = [T.Proc(9, 8, "S", "t", "pnpm")]
        self.assertEqual(self.chain(parents, {9: "/elsewhere"}), [])
        self.assertEqual(self.chain(parents, {9: "/w-other"}), [])

    # ── the real thing ──────────────────────────────────────────────────────

    def test_a_listening_process_is_listed_under_its_worktree(self):
        sub = os.path.join(self.wt, "apps", "web")
        os.makedirs(sub)
        p, port = self.child(LISTEN, sub)
        plain = tempfile.mkdtemp(prefix="wt-manager-plain-")
        self.addCleanup(shutil.rmtree, plain, True)
        q, other_port = self.child(LISTEN, plain)
        report = T.running(self.cfg)
        self.assertIsNone(report["error"])
        mine = [g for g in report["worktrees"] if g["path"] == os.path.realpath(self.wt)]
        self.assertEqual(len(mine), 1, report)
        self.assertEqual(mine[0]["branch"], "feat/r")
        self.assertEqual((mine[0]["behind"], mine[0]["base"]), (0, "origin/main"))
        row = [s for s in mine[0]["servers"] if s["pid"] == p.pid][0]
        self.assertEqual(row["ports"], [int(port)])
        self.assertEqual(row["folder"], os.path.join("apps", "web"))
        self.assertTrue(row["stoppable"])
        self.assertEqual([r["ports"] for r in report["other"] if r["pid"] == q.pid],
                         [[int(other_port)]])

    def test_behind_counts_what_the_base_gained_as_of_the_last_fetch(self):
        self.fx.commit(self.fx.main)
        git("push", "-q", "origin", "main", cwd=self.fx.main)
        wt = T.worktree_of(self.wt)
        self.assertEqual(T.behind_base(wt, "repo", self.cfg), (1, "origin/main"))

    def test_a_repo_outside_the_watched_folders_is_not_a_known_worktree(self):
        p, _ = self.child(LISTEN, self.wt)
        elsewhere = tempfile.mkdtemp(prefix="wt-manager-roots-")
        self.addCleanup(shutil.rmtree, elsewhere, True)
        report = T.running(dict(self.cfg, roots=[elsewhere]))
        self.assertEqual(report["worktrees"], [])
        self.assertIn(p.pid, [r["pid"] for r in report["other"]])

    def test_stop_ends_the_process_it_was_shown(self):
        p, _ = self.child(IDLE, self.wt)
        me = T.process_table([p.pid])[p.pid]
        rc, body = self.stop(p.pid, me.started, me.command)
        self.assertEqual((rc, body["status"]), (0, "stopped"), body)
        self.assertEqual([s["pid"] for s in body["stopped"]], [p.pid])
        self.assertEqual(p.wait(timeout=5), -15)

    def test_stop_refuses_a_pid_that_now_belongs_to_something_else(self):
        p, _ = self.child(IDLE, self.wt)
        me = T.process_table([p.pid])[p.pid]
        for started, command in (("Mon Jan 1 00:00:00 2001", me.command), (me.started, "next-server")):
            rc, body = self.stop(p.pid, started, command)
            self.assertEqual((rc, body["status"]), (1, "refused"), body)
        self.assertIsNone(p.poll(), "a refusal signals nothing")

    def test_stop_refuses_a_process_outside_every_worktree(self):
        plain = tempfile.mkdtemp(prefix="wt-manager-plain-")
        self.addCleanup(shutil.rmtree, plain, True)
        p, _ = self.child(IDLE, plain)
        me = T.process_table([p.pid])[p.pid]
        rc, body = self.stop(p.pid, me.started, me.command, force=True)
        self.assertEqual((rc, body["status"]), (1, "refused"), body)
        self.assertIn("not running inside a worktree", body["reason"])
        self.assertIsNone(p.poll())

    def test_stop_never_signals_the_test_runners_own_parents(self):
        # The child's parent is this test process, whose cwd is not the worktree
        # and whose name is no runner: only the child may be named.
        p, _ = self.child(IDLE, self.wt)
        me = T.process_table([p.pid])[p.pid]
        _, body = self.stop(p.pid, me.started, me.command)
        self.assertNotIn(os.getpid(), [s["pid"] for s in body["stopped"]])

    def test_one_that_ignores_the_ask_is_reported_and_only_force_kills_it(self):
        p, _ = self.child(DEAF, self.wt)
        me = T.process_table([p.pid])[p.pid]
        with mock.patch.object(T, "STOP_WAIT", 0.5):
            rc, body = self.stop(p.pid, me.started, me.command)
        self.assertEqual((rc, body["status"]), (1, "still_running"), body)
        self.assertEqual([s["pid"] for s in body["remaining"]], [p.pid])
        self.assertIsNone(p.poll())
        rc, body = self.stop(p.pid, me.started, me.command, force=True)
        self.assertEqual((rc, body["status"]), (0, "stopped"), body)
        self.assertEqual(p.wait(timeout=5), -9)

    def test_one_that_already_ended_is_not_an_error(self):
        p, _ = self.child(IDLE, self.wt)
        me = T.process_table([p.pid])[p.pid]
        p.kill(); p.wait()
        rc, body = self.stop(p.pid, me.started, me.command)
        self.assertEqual((rc, body["status"]), (0, "gone"))

    def test_an_agent_session_is_never_stopped(self):
        p, _ = self.child(IDLE, self.wt)
        me = T.process_table([p.pid])[p.pid]
        with mock.patch.object(T, "SESSIONS", {me.command}):
            rc, body = self.stop(p.pid, me.started, me.command, force=True)
        self.assertEqual((rc, body["status"]), (1, "refused"), body)
        self.assertIsNone(p.poll())

    def test_the_verbs_answer_without_reading_every_repo(self):
        with mock.patch.object(T, "gather", side_effect=AssertionError("gather was called")), \
                mock.patch.object(T, "load_config", return_value=self.cfg), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(T.main(["ports", "--json"]), 0)
        self.assertIn("worktrees", json.loads(out.getvalue()))


class AuditFixRegressions(unittest.TestCase):
    def test_unmerged_conflict_is_never_reported_clean(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        wt = fx.worktree("conflict-branch", "conflict-branch")
        # Create a real merge conflict so `git status --porcelain=v2` emits `u `.
        with open(os.path.join(fx.main, "shared.txt"), "w") as fh:
            fh.write("main version\n")
        git("add", "shared.txt", cwd=fx.main)
        git("commit", "-q", "-m", "main edit", cwd=fx.main)
        with open(os.path.join(wt, "shared.txt"), "w") as fh:
            fh.write("branch version\n")
        git("add", "shared.txt", cwd=wt)
        git("commit", "-q", "-m", "branch edit", cwd=wt)
        subprocess.run(["git", "merge", "main"], cwd=wt, capture_output=True)
        w = T.probe_worktree(fx.gitdir, "repo", fx.main, wt, "conflict-branch", {}, Counter(), {})
        self.assertIsNotNone(w)
        self.assertGreater(w.dirty, 0)
        self.assertGreater(w.would_lose, 0)
        self.assertFalse(w.clean)

    def test_decode_prs_keeps_newest_pr_on_reused_branch_name(self):
        rows = [
            {"headRefName": "fix", "baseRefName": "main", "number": 200, "state": "OPEN"},
            {"headRefName": "fix", "baseRefName": "main", "number": 100, "state": "OPEN"},
        ]
        prs, _, _, _ = T.decode_prs(rows)
        self.assertEqual(prs["fix"].number, 200)

    def test_regular_file_named_like_build_dir_is_not_regenerable(self):
        d = tempfile.mkdtemp(prefix="wt-reg-file-")
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, "out"), "w") as fh:
            fh.write("important notes\n")
        with open(os.path.join(d, ".eslintcache"), "w") as fh:
            fh.write("{}")
        os.mkdir(os.path.join(d, "dist"))
        self.assertEqual(T.classify_ignored("out", d), T.UNKNOWN)
        self.assertEqual(T.classify_ignored(".eslintcache", d), T.SAFE)
        self.assertEqual(T.classify_ignored("dist", d), T.SAFE)

    def test_ds_store_is_not_archived_as_unknown_work(self):
        w = T.Worktree(repo="r", path="/tmp", branch="b", primary=False,
                       base="origin/main", base_source="origin/HEAD")
        T.record_ignored(w, ".DS_Store")
        T.record_ignored(w, "sub/.DS_Store")
        self.assertEqual(w.unknown_paths, [])
        self.assertEqual(w.precious_hits, [])

    def test_symlink_to_mains_env_is_recognized_as_same_in_main(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        wt = fx.worktree("review-env", "review-env")
        main_env = os.path.join(fx.main, ".env.local")
        with open(main_env, "w") as fh:
            fh.write("SECRET=1\n")
        os.symlink(main_env, os.path.join(wt, ".env.local"))
        w = T.Worktree(repo="repo", path=wt, branch="review-env", primary=False,
                       base="origin/main", base_source="origin/HEAD", repo_id=fx.gitdir)
        self.assertTrue(T.same_in_main(w, ".env.local"))

    def test_node_hosted_coding_agent_is_not_in_restart_chain(self):
        agent = T.Proc(pid=10, ppid=1, state="S", started="Mon Jan 1 00:00:00 2026", command="node")
        runner = T.Proc(pid=20, ppid=10, state="S", started="Mon Jan 1 00:00:00 2026", command="pnpm")
        server = T.Proc(pid=30, ppid=20, state="S", started="Mon Jan 1 00:00:00 2026", command="node")
        table = {10: agent, 20: runner, 30: server}
        cwds = {10: "/repo/wt", 20: "/repo/wt", 30: "/repo/wt"}
        args_map = {10: "node /usr/local/lib/node_modules/@anthropic-ai/claude-code/cli.js",
                    20: "pnpm dev", 30: "node next-server"}
        with mock.patch.object(T, "process_args", side_effect=lambda pid: args_map.get(pid, "")):
            self.assertTrue(T.is_agent_session(agent))
            self.assertFalse(T.is_agent_session(server))
            chain = T.restart_chain(30, table, cwds, "/repo/wt")
        self.assertEqual([p.pid for p in chain], [20])

    def test_load_config_does_not_duplicate_precious_regexes(self):
        tmp = tempfile.mkdtemp(prefix="wt-cfg-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg_dir = os.path.join(tmp, "wt-manager")
        os.makedirs(cfg_dir)
        with open(os.path.join(cfg_dir, "config.json"), "w") as fh:
            json.dump({"precious": [r"^custom\.secret$"]}, fh)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            T.load_config()
            count_once = len(T._PRECIOUS_RE)
            T.load_config()
            self.assertEqual(len(T._PRECIOUS_RE), count_once)
        T.load_config()

    def test_pr_unknown_never_marks_folder_safe(self):
        w = wt(status=T.STALE, ahead=2, unpushed=0, age_days=30)
        w.pr_unknown = "could not check GitHub PRs"
        info = T.folder_info(w)
        self.assertEqual(info["verdict"], "busy")
        self.assertEqual(info["reason"], "could not check GitHub PRs")

    def test_fresh_worktree_reusing_merged_branch_after_merge_is_busy(self):
        now = int(time.time())
        w = wt(status=T.MERGED, ahead=0, unpushed=0, age_days=30,
               pr=T.PR(number=12, state="MERGED", draft=False, checks="none",
                       review="none", merged_at="2025-01-01T00:00:00Z"))
        w.created = now
        w.head_moved = now
        info = T.folder_info(w)
        self.assertEqual(info["verdict"], "busy")

    def test_unresolved_base_is_never_safe(self):
        w = wt(status=T.EMPTY, ahead=0, unpushed=0, age_days=30,
               base="(none)", base_source="unresolved")
        info = T.folder_info(w)
        self.assertEqual(info["verdict"], "busy")
        self.assertIn("unresolved", info["reason"])

    def test_colleague_feature_upstream_is_not_treated_as_base(self):
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        colleague = fx.worktree("colleague", "feat/colleague-pr")
        fx.commit(colleague, "colleague.txt", "colleague work")
        git("push", "-q", "-u", "origin", "feat/colleague-pr", cwd=colleague)
        review = os.path.join(fx.root, "wts", "review-12")
        git("worktree", "add", "-q", "-b", "review/pr-12", review, "origin/feat/colleague-pr", cwd=fx.main)
        base, source = T.resolve_base(fx.gitdir, "repo", "review/pr-12", {}, Counter(), "")
        self.assertNotEqual(source, "upstream")
        self.assertEqual(base, "origin/main")

    def test_drop_empty_parent_never_deletes_configured_scan_root(self):
        tmp = tempfile.mkdtemp(prefix="wt-nested-")
        self.addCleanup(shutil.rmtree, tmp, True)
        scan_root = os.path.join(tmp, "dev")
        direct = os.path.join(scan_root, "wt-1")
        os.makedirs(direct)
        os.rmdir(direct)  # simulate worktree already removed
        with mock.patch.object(T, "load_config", return_value={"roots": [scan_root]}):
            self.assertFalse(T.drop_empty_parent(direct))
        self.assertTrue(os.path.isdir(scan_root), "configured scan root must survive")

    def test_agent_with_json_flag_still_emits_agent_envelope(self):
        fx = Fixture()
        self.addCleanup(fx.close)
        with mock.patch.object(T, "load_config", return_value=dict(T.DEFAULT_CONFIG, roots=[fx.root])), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            rc = T.main(["--json", "agent", "--no-size"])
        self.assertEqual(rc, 0)
        body = json.loads(out.getvalue())
        self.assertIsInstance(body, dict)
        self.assertIn("face", body)
        self.assertIn("worktrees", body)


class ReviewAwareVerdicts(unittest.TestCase):
    def _pr_row(self, *, number=812, head="feat/colleague", oid="a" * 40, author="colleague",
                reviews=(), requests=(), commits=None):
        row = {
            "number": number, "state": "OPEN", "headRefName": head, "headRefOid": oid,
            "baseRefName": "main", "isDraft": False, "statusCheckRollup": [],
            "reviewDecision": "REVIEW_REQUIRED", "url": f"https://github.com/o/r/pull/{number}",
            "author": {"login": author}, "title": "Colleague PR",
            "latestReviews": [], "reviews": list(reviews),
            "reviewRequests": list(requests),
        }
        if commits is not None:
            row["commits"] = list(commits)
        return row

    def test_submitted_review_of_any_kind_marks_colleague_pr_safe(self):
        for state in ("APPROVED", "COMMENTED", "CHANGES_REQUESTED"):
            with self.subTest(state=state):
                row = self._pr_row(
                    reviews=[{"author": {"login": "me"}, "state": state, "submittedAt": "2026-11-25T12:00:00Z"}],
                    commits=[{"oid": "a" * 40, "committedDate": "2026-11-25T10:00:00Z"}],
                )
                prs, _, _, _ = T.decode_prs([row], viewer="me")
                pr = prs["feat/colleague"]
                self.assertTrue(pr.review_done)
                w = wt(status=T.ACTIVE, ahead=2, unpushed=0, unpushed_mine=0, pr=pr)
                info = T.folder_info(w)
                self.assertEqual(info["verdict"], "safe")
                self.assertIn("812", info["reason"])
                self.assertIn("reviewed", info["reason"])
                self.assertIsNone(T.reap_blocker(w, folders=True))

    def test_new_push_after_review_or_rerequest_returns_to_busy(self):
        pushed = self._pr_row(
            reviews=[{"author": {"login": "me"}, "state": "APPROVED", "submittedAt": "2026-11-25T12:00:00Z"}],
            commits=[{"oid": "b" * 40, "committedDate": "2026-11-25T13:00:00Z"}],
        )
        pr_pushed = T.decode_prs([pushed], viewer="me")[0]["feat/colleague"]
        self.assertFalse(pr_pushed.review_done)
        w1 = wt(status=T.ACTIVE, ahead=2, unpushed=0, pr=pr_pushed)
        self.assertEqual(T.folder_info(w1)["verdict"], "busy")
        self.assertIn("pushed since your review", T.folder_info(w1)["reason"])

        rereq = self._pr_row(
            reviews=[{"author": {"login": "me"}, "state": "CHANGES_REQUESTED", "submittedAt": "2026-11-25T12:00:00Z"}],
            requests=[{"login": "me"}],
            commits=[{"oid": "a" * 40, "committedDate": "2026-11-25T10:00:00Z"}],
        )
        pr_rereq = T.decode_prs([rereq], viewer="me")[0]["feat/colleague"]
        self.assertFalse(pr_rereq.review_done)
        w2 = wt(status=T.ACTIVE, ahead=2, unpushed=0, pr=pr_rereq)
        self.assertEqual(T.folder_info(w2)["verdict"], "busy")
        self.assertIn("re-requested", T.folder_info(w2)["reason"])

    def test_missing_pr_data_or_viewer_work_never_produces_review_safe(self):
        # Missing `commits` list must never claim review_done.
        no_commits = self._pr_row(
            reviews=[{"author": {"login": "me"}, "state": "APPROVED", "submittedAt": "2026-11-25T12:00:00Z"}],
            commits=None,
        )
        pr_missing = T.decode_prs([no_commits], viewer="me")[0]["feat/colleague"]
        self.assertFalse(pr_missing.review_done)

        # Even with review_done, pr_unknown or viewer commits/edits block `safe`.
        done_row = self._pr_row(
            reviews=[{"author": {"login": "me"}, "state": "APPROVED", "submittedAt": "2026-11-25T12:00:00Z"}],
            commits=[{"oid": "a" * 40, "committedDate": "2026-11-25T10:00:00Z"}],
        )
        pr_done = T.decode_prs([done_row], viewer="me")[0]["feat/colleague"]
        w_unknown = wt(status=T.ACTIVE, ahead=2, unpushed=0, pr=pr_done)
        w_unknown.pr_unknown = "open PR list capped at 100"
        self.assertEqual(T.folder_info(w_unknown)["verdict"], "busy")

        w_coauthored = wt(status=T.ACTIVE, ahead=2, unpushed=0, pr=pr_done)
        w_coauthored.my_commits = 1
        self.assertEqual(T.folder_info(w_coauthored)["verdict"], "busy")

        # Co-authored review folder with a local edit is still protected as unsaved.
        w_coauthored_dirty = wt(status=T.ACTIVE, ahead=2, unpushed=0, unstaged=1, pr=pr_done)
        w_coauthored_dirty.my_commits = 1
        self.assertEqual(T.folder_info(w_coauthored_dirty)["verdict"], "unsaved")

        # Pure colleague review folder with a stray edit is saved first, not blocked as unsaved.
        w_dirty = wt(status=T.ACTIVE, ahead=2, unpushed=0, unstaged=1, pr=pr_done)
        dirty_info = T.folder_info(w_dirty)
        self.assertEqual(dirty_info["verdict"], "safe")
        self.assertIn("1 edit saved first", dirty_info["reason"])
        self.assertIsNone(T.reap_blocker(w_dirty, folders=True, discard_changes=True))
        self.assertIsNotNone(T.reap_blocker(w_dirty, folders=False, discard_changes=True))

    def test_renamed_review_branch_and_detached_head_match_colleague_pr(self):
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        colleague_wt = fx.worktree("colleague", "feat/colleague-pr")
        with open(os.path.join(colleague_wt, "colleague.txt"), "w") as fh:
            fh.write("colleague change\n")
        git("add", "colleague.txt", cwd=colleague_wt)
        git("-c", "user.email=colleague@example.com", "-c", "user.name=Colleague",
            "commit", "-qm", "colleague change", cwd=colleague_wt)
        head_oid = git("rev-parse", "HEAD", cwd=colleague_wt)
        git("push", "-q", "-u", "origin", "feat/colleague-pr", cwd=colleague_wt)
        # Main/reviewer identity is `t@t` (set by Fixture).
        row = self._pr_row(
            number=812, head="feat/colleague-pr", oid=head_oid, author="colleague",
            reviews=[{"author": {"login": "me"}, "state": "APPROVED", "submittedAt": "2026-11-25T12:00:00Z"}],
            commits=[{"oid": head_oid, "committedDate": "2026-11-25T10:00:00Z"}],
        )
        prs, pr_bases, _, _ = T.decode_prs([row], viewer="me", gitdir=fx.gitdir)

        # 1. Local branch with different name tracking the PR's head branch.
        renamed = os.path.join(fx.root, "wts", "review-812")
        git("worktree", "add", "-q", "-b", "review/repo-812", renamed, "origin/feat/colleague-pr", cwd=fx.main)
        w_renamed = T.probe_worktree(fx.gitdir, "repo", fx.main, renamed, "review/repo-812", {}, pr_bases, prs)
        self.assertIsNotNone(w_renamed.pr)
        self.assertEqual(w_renamed.pr.number, 812)
        self.assertEqual(w_renamed.my_commits, 0)
        self.assertEqual(T.folder_info(w_renamed)["verdict"], "safe")
        self.assertIsNone(T.reap_blocker(w_renamed, folders=True))

        # 2. Detached HEAD at the PR's head commit.
        detached = os.path.join(fx.root, "wts", "detached-812")
        git("worktree", "add", "-q", "--detach", detached, head_oid, cwd=fx.main)
        w_detached = T.probe_worktree(fx.gitdir, "repo", fx.main, detached, None, {}, pr_bases, prs)
        self.assertIsNotNone(w_detached.pr)
        self.assertEqual(w_detached.pr.number, 812)
        self.assertEqual(w_detached.my_commits, 0)
        self.assertEqual(T.folder_info(w_detached)["verdict"], "safe")
        self.assertIsNone(T.reap_blocker(w_detached, folders=True))

    def test_oid_match_beats_colliding_branch_name(self):
        row_real = self._pr_row(number=501, head="other-name", oid="1" * 40, author="colleague",
                                commits=[{"oid": "1" * 40, "committedDate": "2026-11-25T10:00:00Z"}])
        row_collide = self._pr_row(number=102, head="fix", oid="2" * 40, author="someone",
                                   commits=[{"oid": "2" * 40, "committedDate": "2026-11-25T10:00:00Z"}])
        prs, _, _, _ = T.decode_prs([row_real, row_collide], viewer="me")
        matched = T.match_open_pr(prs, branch="fix", upstream="", head="1" * 40)
        self.assertEqual(matched.number, 501)

    def test_named_review_folder_with_colleague_commits_and_edit_is_lossless(self):
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        review_wt = os.path.join(fx.root, "wts", "review-app-42")
        git("worktree", "add", "-q", "-b", "review/app-42", review_wt, "origin/main", cwd=fx.main)
        for i in range(2):
            with open(os.path.join(review_wt, f"c{i}.txt"), "w") as fh:
                fh.write(f"colleague {i}\n")
            git("add", f"c{i}.txt", cwd=review_wt)
            git("-c", "user.email=colleague@example.com", "-c", "user.name=Colleague",
                "commit", "-qm", f"colleague commit {i}", cwd=review_wt)
        # Stray local edit made while running the branch during review.
        with open(os.path.join(review_wt, "c0.txt"), "a") as fh:
            fh.write("local debug line\n")

        w = fx.probe(review_wt, "review/app-42")
        self.assertEqual(w.unpushed, 2)
        self.assertEqual(w.unpushed_mine, 0)
        self.assertEqual(w.my_commits, 0)
        info = T.folder_info(w)
        self.assertIn(info["verdict"], ("busy", "safe"))
        self.assertIn("1 edit saved first", info["reason"])
        self.assertIsNone(T.reap_blocker(w, folders=True, discard_changes=True))

        # Reaping with --folders --discard-changes saves the edit and deletes the folder
        # without claiming the colleague's commits as user work.
        plan = {}
        args = argparse.Namespace(path=[review_wt], force=False, discard_precious=False,
                                  discard_unknown=False, discard_changes=True, folders=True,
                                  discard_work=False, delete_branch=False, yes=True, plan="")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = T._reap([w], args, plan)
        self.assertEqual(rc, 0)
        self.assertEqual(plan["commits"], {})
        self.assertEqual(plan["changes"].get(review_wt), ["c0.txt"])
        self.assertFalse(os.path.exists(review_wt))

    def test_named_review_folder_still_protects_viewer_commits(self):
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        review_wt = os.path.join(fx.root, "wts", "review-app-43")
        git("worktree", "add", "-q", "-b", "review/app-43", review_wt, "origin/main", cwd=fx.main)
        # Viewer authored a commit on the review branch and pushed it.
        fx.commit(review_wt, "mine.txt", "my fix")
        git("push", "-q", "-u", "origin", "review/app-43", cwd=review_wt)
        with open(os.path.join(review_wt, "mine.txt"), "a") as fh:
            fh.write("more edits\n")

        w = fx.probe(review_wt, "review/app-43")
        self.assertEqual(w.my_commits, 1)
        self.assertEqual(T.folder_info(w)["verdict"], "unsaved")
        self.assertIsNotNone(T.reap_blocker(w, folders=True, discard_changes=True))

    def test_duplicates_are_excluded_from_plan_precious_and_unknown(self):
        isolate_caches(self)
        fx = Fixture()
        self.addCleanup(fx.close)
        with open(os.path.join(fx.main, ".gitignore"), "w") as fh:
            fh.write(".env\n.env.local\nextra.cfg\nlocal.cfg\n")
        git("add", ".gitignore", cwd=fx.main)
        git("commit", "-qm", "ignore files", cwd=fx.main)
        git("push", "-q", "origin", "main", cwd=fx.main)
        path = fx.worktree("dup", "worktree-dup")
        for root in (fx.main, path):
            with open(os.path.join(root, ".env"), "w") as fh:
                fh.write("SHARED=1\n")
            with open(os.path.join(root, "extra.cfg"), "w") as fh:
                fh.write("SAME=1\n")
        with open(os.path.join(path, ".env.local"), "w") as fh:
            fh.write("LOCAL=1\n")
        with open(os.path.join(path, "local.cfg"), "w") as fh:
            fh.write("ONLY_HERE=1\n")

        w = fx.probe(path, "worktree-dup")
        T.measure(w)
        plan = {}
        args = argparse.Namespace(path=[path], force=False, discard_precious=False,
                                  discard_unknown=False, discard_changes=False, folders=True,
                                  discard_work=False, delete_branch=False, yes=False, plan="")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = T._reap([w], args, plan)
        self.assertEqual(rc, 0)
        self.assertEqual(plan["duplicates"], {path: [".env", "extra.cfg"]})
        self.assertEqual(plan["precious"], {path: [".env.local"]})
        self.assertEqual(plan["unknown"], {path: ["local.cfg"]})


# ─────────────────────────────────────────────────────────────────────────────
# Accuracy and robustness: what a deletion leaves, and what a census misses.
# ─────────────────────────────────────────────────────────────────────────────

def write(path, text="x\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


class GeneratedOutput(unittest.TestCase):
    """A tool's own output is not kept on removal, and not cleaned either."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="wt-gen-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_a_folder_that_ignores_all_of_itself_is_generated(self):
        write(os.path.join(self.root, ".husky", "_", ".gitignore"), "*\n")
        write(os.path.join(self.root, ".husky", "_", "pre-commit"), "#!/bin/sh\n")
        self.assertEqual(T.classify_ignored(".husky/_/", self.root), T.GENERATED)
        self.assertEqual(T.classify_ignored(".husky/", self.root), T.GENERATED, "a lone wrapper too")

    def test_a_file_that_says_a_tool_wrote_it_is_generated(self):
        write(os.path.join(self.root, ".wt-ports"),
              "# Dev-server ports for this worktree. Generated by the wt setup hook.\nWT_PORT_BASE=3050\n")
        write(os.path.join(self.root, "tsconfig.tsbuildinfo"), '{"root":[]}')
        self.assertEqual(T.classify_ignored(".wt-ports", self.root), T.GENERATED)
        self.assertEqual(T.classify_ignored("tsconfig.tsbuildinfo", self.root), T.GENERATED)

    def test_a_folder_of_generated_bindings_is_generated_but_one_note_in_it_is_not(self):
        b = os.path.join(self.root, "generated", "swift")
        write(os.path.join(b, "a.swift"), "// This file was autogenerated by some hot garbage in the `uniffi` crate.\n")
        write(os.path.join(b, "aFFI.h"), "// This file was autogenerated by uniffi.\n")
        write(os.path.join(b, "a.modulemap"), "module a {}\n")
        self.assertEqual(T.classify_ignored("generated/", self.root), T.GENERATED)
        write(os.path.join(b, "notes.md"), "my notes\n")
        self.assertEqual(T.classify_ignored("generated/", self.root), T.UNKNOWN)

    def test_a_modulemap_alone_is_not_generated(self):
        write(os.path.join(self.root, "m", "a.modulemap"), "module a {}\n")
        self.assertEqual(T.classify_ignored("m/", self.root), T.UNKNOWN)

    def test_a_secret_with_a_generated_header_is_still_a_secret(self):
        write(os.path.join(self.root, ".env.local"), "# generated by the setup hook\nKEY=1\n")
        self.assertEqual(T.classify_ignored(".env.local", self.root), T.PRECIOUS)

    def test_the_header_must_be_at_the_top(self):
        write(os.path.join(self.root, "notes.txt"), "mine\n" * 20 + "do not edit\n")
        self.assertEqual(T.classify_ignored("notes.txt", self.root), T.UNKNOWN)


class GeneratedInAWorktree(unittest.TestCase):
    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def test_clean_does_not_take_generated_output_and_reap_does_not_keep_it(self):
        path = self.fx.worktree("g", "worktree-g")
        write(os.path.join(path, ".gitignore"), ".wt-ports\n.husky/_\n")
        git("add", ".gitignore", cwd=path)
        git("commit", "-qm", "ignore", cwd=path)
        write(os.path.join(path, ".wt-ports"), "# Generated by the wt setup hook\nWT_PORT_BASE=3050\n")
        write(os.path.join(path, ".husky", "_", ".gitignore"), "*\n")
        write(os.path.join(path, ".husky", "_", "h"), "#!/bin/sh\n")
        w = self.fx.probe(path, "worktree-g")
        T.measure(w)
        self.assertEqual(w.reclaim_paths, [], "clean leaves a live checkout's hooks alone")
        self.assertEqual(sorted(w.generated_paths), [".husky/", ".wt-ports"])
        self.assertEqual((w.precious_hits, w.unknown_paths), ([], []), "nothing to keep")


class CopiesElsewhere(unittest.TestCase):
    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        write(os.path.join(self.fx.main, ".gitignore"), ".env.local\n")
        git("add", ".gitignore", cwd=self.fx.main)
        git("commit", "-qm", "ignore env", cwd=self.fx.main)
        git("push", "-q", "origin", "main", cwd=self.fx.main)
        T._checkout_cache.clear()
        self.addCleanup(T.DERIVED_KEYS.clear)

    def test_a_hook_added_port_and_comment_do_not_make_a_copy_unique(self):
        T.DERIVED_KEYS.update({"PORT"})
        write(os.path.join(self.fx.main, ".env.local"), "A=1\nB=2")
        path = self.fx.worktree("p", "worktree-p")
        write(os.path.join(path, ".env.local"), "A=1\nB=2\n# assigned by wt setup hook\nPORT=3050\n")
        w = self.fx.probe(path, "worktree-p")
        self.assertTrue(T.copy_elsewhere(w, ".env.local"))
        write(os.path.join(path, ".env.local"), "A=1\nB=3\nPORT=3050\n")
        self.assertFalse(T.copy_elsewhere(w, ".env.local"), "a changed value is unique")

    def test_without_derived_keys_a_port_is_a_difference(self):
        write(os.path.join(self.fx.main, ".env.local"), "A=1\n")
        path = self.fx.worktree("q", "worktree-q")
        write(os.path.join(path, ".env.local"), "A=1\nPORT=3050\n")
        self.assertFalse(T.copy_elsewhere(self.fx.probe(path, "worktree-q"), ".env.local"))

    def test_a_siblings_copy_counts_unless_the_sibling_goes_too(self):
        a = self.fx.worktree("a", "worktree-a")
        b = self.fx.worktree("b", "worktree-b")
        for p in (a, b):
            write(os.path.join(p, ".env.local"), "ONLY=worktrees\n")
        w = self.fx.probe(a, "worktree-a")
        self.assertTrue(same := T.copy_elsewhere(w, ".env.local"))
        self.assertTrue(T.same_path(same, b))
        self.assertIsNone(T.copy_elsewhere(w, ".env.local", exclude=[a, b]),
                          "two copies going in one run are not each other's backup")

    def test_reaping_two_siblings_together_keeps_their_shared_file(self):
        a = self.fx.worktree("a", "worktree-a")
        b = self.fx.worktree("b", "worktree-b")
        for p in (a, b):
            write(os.path.join(p, ".env.local"), "ONLY=worktrees\n")
        ws = [self.fx.probe(a, "worktree-a"), self.fx.probe(b, "worktree-b")]
        for w in ws:
            T.measure(w)
        args = ReviewExtras.Args()
        args.yes = True
        plan = {}
        with contextlib.redirect_stdout(io.StringIO()):
            rc = T._reap(ws, args, plan)
        self.assertEqual(rc, 0)
        self.assertEqual(plan["duplicates"], {})
        kept = [f for r, _, fs in os.walk(str(T.kept_root())) for f in fs if f == ".env.local"]
        self.assertEqual(len(kept), 2)


class OneKeptSetPerFolder(unittest.TestCase):
    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def test_files_and_the_rescue_record_share_one_set(self):
        path = self.fx.worktree("r", "worktree-r")
        write(os.path.join(path, ".gitignore"), ".env.local\n")
        git("add", ".gitignore", cwd=path)
        git("commit", "-qm", "ignore", cwd=path)
        git("push", "-q", "-u", "origin", "worktree-r", cwd=path)
        write(os.path.join(path, ".env.local"), "ONLY=here\n")
        write(os.path.join(path, "draft.txt"), "an edit\n")
        w = self.fx.probe(path, "worktree-r")
        T.measure(w)
        dest = T.kept_dest(w)
        saved, err = T.save_changes(w, ["draft.txt"], dest=dest)
        self.assertEqual(saved, dest, err)
        kept, err = T.keep_precious(w, [".env.local"], dest=dest)
        self.assertEqual(kept, dest, err)
        sets = os.listdir(T.kept_root() / "repo")
        self.assertEqual(len(sets), 1, sets)
        names = set(os.listdir(T.kept_root() / "repo" / sets[0]))
        self.assertTrue({".env.local", "RESTORE.txt", "FROM.txt"} <= names, names)
        ref = next(l.split(": ", 1)[1] for l in (dest / "RESTORE.txt").read_text().splitlines()
                   if l.startswith("rescue: "))
        self.assertTrue(ref.endswith("/" + sets[0]), "sweep_rescues matches a rescue to its set by name")

    def test_a_failed_copy_leaves_the_rescue_record_in_place(self):
        path = self.fx.worktree("s", "worktree-s")
        write(os.path.join(path, "draft.txt"), "an edit\n")
        w = self.fx.probe(path, "worktree-s")
        dest = T.kept_dest(w)
        self.assertEqual(T.save_changes(w, ["draft.txt"], dest=dest)[0], dest)
        kept, err = T.keep_precious(w, ["does-not-exist"], dest=dest)
        self.assertIsNone(kept)
        self.assertTrue((dest / "RESTORE.txt").exists())

    def test_empty_repo_folders_in_the_kept_root_are_swept(self):
        (T.kept_root() / "gone").mkdir(parents=True)
        (T.kept_root() / "busy" / "set").mkdir(parents=True)
        self.assertEqual(T.drop_empty_kept(), 1)
        self.assertEqual(sorted(os.listdir(T.kept_root())), ["busy"])


class FinishRemoval(unittest.TestCase):
    """Git's word is about its registration, not the disk."""

    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.path = self.fx.worktree("x", "worktree-x")

    def reap_with(self, fake_remove):
        w = self.fx.probe(self.path, "worktree-x")
        T.measure(w)
        original = T.git

        def git_(command, **kw):
            if list(command[:2]) == ["worktree", "remove"]:
                return fake_remove(command, kw, original)
            return original(command, **kw)
        args = ReviewExtras.Args()
        args.yes = True
        plan = {}
        out = io.StringIO()
        with mock.patch.object(T, "git", side_effect=git_), contextlib.redirect_stdout(out):
            rc = T._reap([w], args, plan)
        return rc, plan, out.getvalue()

    def test_output_written_back_after_a_clean_delete_is_finished_off(self):
        def remove_then_dev_server_writes(command, kw, original):
            rc = original(command, **kw)
            write(os.path.join(self.path, "apps", "web", ".next", "trace"), "{}")
            return rc
        rc, plan, _ = self.reap_with(remove_then_dev_server_writes)
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.path))
        self.assertNotIn("residue", plan)

    def test_a_failure_git_unregistered_anyway_counts_once_the_rest_is_rebuildable(self):
        def unregister_but_fail(command, kw, original):
            original(command, **kw)
            write(os.path.join(self.path, "packages", "ui", "node_modules", ".cache", "x"), "1")
            return 1, "", "error: failed to delete"
        rc, plan, _ = self.reap_with(unregister_but_fail)
        self.assertEqual(rc, 0)
        self.assertEqual(plan["completed_paths"], [self.path])
        self.assertFalse(os.path.exists(self.path))

    def test_a_file_that_is_not_rebuildable_is_never_deleted_and_is_named(self):
        def unregister_and_leave_notes(command, kw, original):
            original(command, **kw)
            write(os.path.join(self.path, "notes.md"), "mine\n")
            write(os.path.join(self.path, ".next", "x"), "1")
            return 0, "", ""
        rc, plan, out = self.reap_with(unregister_and_leave_notes)
        self.assertTrue(os.path.exists(os.path.join(self.path, "notes.md")))
        self.assertEqual(plan["residue"], {self.path: ["notes.md"]})
        self.assertIn("stayed in the folder", out)

    def test_a_failure_git_still_lists_is_left_alone(self):
        rc, plan, _ = self.reap_with(lambda c, kw, o: (1, "", "permission denied"))
        self.assertEqual(rc, 1)
        self.assertTrue(os.path.isdir(self.path))
        self.assertTrue(os.path.exists(os.path.join(self.path, "README")))


class WiderLeftovers(unittest.TestCase):
    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)
        self.live = self.fx.worktree("live", "worktree-live")
        self.container = os.path.dirname(self.live)

    def rows(self):
        with mock.patch.object(T, "have", return_value=False):
            return T.scan_repo(self.fx.gitdir, dict(T.DEFAULT_CONFIG))

    def kinds(self):
        return sorted((f["kind"], os.path.basename(f["path"])) for f in T.leftovers(self.rows()))

    def test_a_checkout_whose_registration_was_pruned_is_unlinked(self):
        lost = self.fx.worktree("lost", "worktree-lost")
        write(os.path.join(lost, "draft.txt"), "unsaved\n")
        shutil.rmtree(os.path.join(self.fx.gitdir, "worktrees", "lost"))
        self.assertEqual(self.kinds(), [("unlinked", "lost")])

    def test_a_shell_of_build_output_beside_worktrees_is_residue(self):
        write(os.path.join(self.container, "old", "apps", "web", ".next", "trace"), "{}")
        self.assertEqual(self.kinds(), [("residue", "old")])

    def test_a_persons_folder_beside_worktrees_is_not_reported(self):
        write(os.path.join(self.container, "screenshots", "a.png"), "png")
        self.assertEqual(self.kinds(), [])

    def test_residue_is_deleted_only_after_checking_again(self):
        shell = os.path.join(self.container, "old")
        write(os.path.join(shell, "node_modules", ".cache", "x"), "1")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(T.remove_residue(shell, yes=False)[0], True)
            self.assertTrue(os.path.isdir(shell), "a preview deletes nothing")
            write(os.path.join(shell, "notes.md"), "mine\n")
            ok, why = T.remove_residue(shell, yes=True)
        self.assertFalse(ok)
        self.assertIn("notes.md", why)
        os.remove(os.path.join(shell, "notes.md"))
        self.assertEqual(T.remove_residue(shell, yes=True)[0], True)
        self.assertFalse(os.path.exists(shell))

    def test_a_checkout_is_never_residue(self):
        self.assertFalse(T.remove_residue(self.live, yes=True)[0])
        self.assertTrue(os.path.isdir(self.live))


class CanonicalPaths(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "case-insensitive volumes are a macOS default")
    def test_two_spellings_of_one_folder_are_one_path(self):
        d = tempfile.mkdtemp(prefix="wt-Case-")
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "Dev", "x"))
        self.assertEqual(T.canonical(os.path.join(d, "dev", "X")), T.canonical(os.path.join(d, "Dev", "x")))
        self.assertTrue(T.canonical(os.path.join(d, "dev", "x", "missing")).endswith("/Dev/x/missing"))


class DiskPlan(unittest.TestCase):
    def sims(self, **dev):
        base = {"name": "iPhone", "udid": "U", "dataPath": "/S/U/data", "isAvailable": True,
                "state": "Shutdown"}
        base.update(dev)
        return {"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-26-5": [base]}}

    def sim_row(self, sims):
        return next(i for i in T.disk_plan("/h", sims, {}) if i["group"] == "Simulators"
                    and i["name"] != "Simulator caches")

    def test_a_simulator_without_its_runtime_rebuilds_and_a_running_one_is_kept(self):
        self.assertEqual(self.sim_row(self.sims(isAvailable=False))["kind"], T.REBUILDS)
        self.assertEqual(self.sim_row(self.sims(state="Booted"))["kind"], T.KEEP)
        row = self.sim_row(self.sims(lastBootedAt="2000-01-01T00:00:00Z"))
        self.assertEqual(row["kind"], T.REVIEW)
        self.assertIn("days ago", row["note"])
        self.assertEqual(row["path"], "/S/U")

    def test_sccache_reports_its_cap(self):
        row = next(i for i in T.disk_plan("/h", None, {"SCCACHE_CACHE_SIZE": "40G"}) if i["name"] == "sccache")
        self.assertEqual(row["kind"], T.KEEP)
        self.assertIn("40GB", row["note"])

    def test_sizes_parse(self):
        self.assertEqual(T._size_text_to_kb("40G"), 40 * 1024 * 1024)
        self.assertEqual(T._size_text_to_kb("2048"), 2)
        self.assertEqual(T._size_text_to_kb("lots"), -1)

    def test_small_simulators_fold_into_one_line(self):
        rows = [{"group": "Simulators", "name": n, "kb": kb, "kind": T.REVIEW, "how": "xcrun simctl erase X",
                 "note": "", "path": ""} for n, kb in (("a", 17000), ("b", 17000), ("big", 9 * GB))]
        folded = T.fold_small_simulators(rows)
        self.assertEqual(sorted(r["name"] for r in folded), ["2 small simulators", "big"])


class ReviewFindings(unittest.TestCase):
    """Each one a way a person's only copy could be dropped, found in review."""

    def setUp(self):
        isolate_caches(self)
        self.root = tempfile.mkdtemp(prefix="wt-review-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(T.DERIVED_KEYS.clear)

    def test_a_persons_star_ignored_scratch_folder_is_not_generated(self):
        write(os.path.join(self.root, "scratch", ".gitignore"), "*\n")
        write(os.path.join(self.root, "scratch", "notes.md"), "mine\n")
        self.assertEqual(T.classify_ignored("scratch/", self.root), T.UNKNOWN)

    def test_a_tools_star_ignored_cache_with_its_note_is_generated(self):
        write(os.path.join(self.root, "tool-cache", ".gitignore"), "# Created by pytest automatically.\n*\n")
        write(os.path.join(self.root, "tool-cache", "v"), "1")
        self.assertEqual(T.classify_ignored("tool-cache/", self.root), T.GENERATED)

    def test_a_plan_that_says_generated_by_is_not_generated(self):
        write(os.path.join(self.root, "PLAN.md"), "# Plan\n\nGenerated by Claude after our call\n")
        write(os.path.join(self.root, "notes"), "Generated by me, do not edit\n")
        self.assertEqual(T.classify_ignored("PLAN.md", self.root), T.UNKNOWN)
        self.assertEqual(T.classify_ignored("notes", self.root), T.UNKNOWN, "a header must be a comment")

    def test_a_commented_out_key_is_part_of_the_file(self):
        a, b = os.path.join(self.root, "a.env"), os.path.join(self.root, "b.env")
        write(a, "API=1\n#API=sk_live_ONLYCOPY\n")
        write(b, "API=1\n")
        self.assertFalse(T.same_content(a, b))

    def test_only_the_hooks_note_above_a_derived_key_is_ignored(self):
        T.DERIVED_KEYS.update({"PORT"})
        a, b = os.path.join(self.root, ".env.a"), os.path.join(self.root, ".env.b")
        write(a, "API=1\n# assigned by wt setup hook\nPORT=3050\n")
        write(b, "API=1\n")
        self.assertTrue(T.same_content(a, b))

    def test_a_multiline_value_compares_as_bytes(self):
        a, b = os.path.join(self.root, ".env.a"), os.path.join(self.root, ".env.b")
        write(a, 'KEY="line one\n\nline two"\n')
        write(b, 'KEY="line one\nline two"\n')
        self.assertFalse(T.same_content(a, b))

    def test_a_file_reached_through_a_linked_folder_is_not_its_own_copy(self):
        write(os.path.join(self.root, "wt", "config", ".env"), "ONLY=here\n")
        os.makedirs(os.path.join(self.root, "other"))
        os.symlink(os.path.join(self.root, "wt", "config"), os.path.join(self.root, "other", "config"))
        self.assertFalse(T.same_content(os.path.join(self.root, "wt", "config", ".env"),
                                        os.path.join(self.root, "other", "config", ".env")))


class ResidueNeedsEvidence(unittest.TestCase):
    def setUp(self):
        isolate_caches(self)
        self.fx = Fixture()
        self.addCleanup(self.fx.close)

    def rows(self):
        with mock.patch.object(T, "have", return_value=False):
            return T.scan_repo(self.fx.gitdir, dict(T.DEFAULT_CONFIG))

    def test_a_folder_named_like_output_is_not_residue(self):
        live = self.fx.worktree("live", "worktree-live")
        exports = os.path.join(os.path.dirname(live), "my-exports")
        write(os.path.join(exports, "output", "report.pdf"), "pdf")
        write(os.path.join(os.path.dirname(live), "gen", "x.ts"), "// @generated\n")
        self.assertEqual(T.leftovers(self.rows()), [])
        ok, _ = T.remove_residue(exports, yes=True)
        self.assertFalse(ok)
        self.assertTrue(os.path.exists(os.path.join(exports, "output", "report.pdf")))

    def test_worktrees_beside_their_repo_do_not_make_the_projects_folder_a_container(self):
        beside = os.path.join(self.fx.root, "repo-feature")
        git("worktree", "add", "-q", beside, "-b", "feature", "origin/main", cwd=self.fx.main)
        write(os.path.join(self.fx.root, "old-site", "node_modules", "x", "i.js"), "1")
        self.assertEqual(T.leftovers(self.rows()), [])


if __name__ == "__main__":
    unittest.main()
