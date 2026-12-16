"""`ws task`: .wt.toml, port leases, task new from each source, done.

Every repo here is a disposable one under a temp dir with a local bare
"origin"; the forge is a stub, so nothing reaches the network. The task store
lives under a temp XDG_DATA_HOME, never the real one.
"""
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import wtmanager as W  # noqa: E402
import wsdaemon as D  # noqa: E402
import wstask as T  # noqa: E402

T.bind(W)


def run(*args, cwd=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="Dev", GIT_AUTHOR_EMAIL="dev@example.com",
               GIT_COMMITTER_NAME="Dev", GIT_COMMITTER_EMAIL="dev@example.com")
    p = subprocess.run(list(args), cwd=cwd, env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise AssertionError(f"{args} failed: {p.stderr}")
    return p.stdout.strip()


def reap(proc):
    proc.kill()
    proc.wait()
    if proc.stdout:
        proc.stdout.close()


def kill_tmux_server(name):
    tm = shutil.which("tmux") or "/opt/homebrew/bin/tmux"
    if os.path.exists(tm):
        subprocess.run([tm, "-L", name, "kill-server"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    # tmux leaves its socket file behind; a run of tests would leave dozens.
    sock = os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", f"tmux-{os.getuid()}", name)
    if name.startswith("ws-test-") and os.path.exists(sock):
        try:
            os.unlink(sock)
        except OSError:
            pass


def free_port_pair():
    """Two adjacent ports nothing holds right now, outside the ephemeral range
    (49152+), where the OS hands ports to outgoing connections at any moment."""
    import random
    for _ in range(200):
        p = random.randrange(20000, 29998)
        if T.bind_free(p) and T.bind_free(p + 1) and not {p, p + 1} & T.listening_ports():
            return p
    raise AssertionError("no free ports")


class Scratch(unittest.TestCase):
    """A temp XDG home (store, caches) and a repo `web` with a bare origin."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ws-task-", dir="/tmp")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._env = {k: os.environ.get(k) for k in
                     ("XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "WS_SOCKET",
                      "WS_TMUX_SOCKET", "WS_TMUX")}
        # A tmux server of this test's own: never `work-state`, never yours.
        self.tmux_socket = f"ws-test-{os.getpid()}-{self.tmp.name[-8:]}"
        os.environ.update(XDG_DATA_HOME=str(self.tmp / "data"),
                          XDG_CACHE_HOME=str(self.tmp / "cache"),
                          XDG_CONFIG_HOME=str(self.tmp / "config"),
                          WS_SOCKET=str(self.tmp / "ws.sock"),
                          WS_TMUX_SOCKET=self.tmux_socket)
        os.environ.pop("WS_TMUX", None)
        self.addCleanup(self._restore)
        # A tmux server outlives the test that started it: end it here, or
        # every run leaks one.
        self.addCleanup(kill_tmux_server, self.tmux_socket)
        W._base_cache.clear()
        W._repo_facts.clear()
        self.origin = self.tmp / "origin.git"
        run("git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.main = self.tmp / "web"
        run("git", "clone", "-q", str(self.origin), str(self.main))
        run("git", "checkout", "-q", "-b", "main", cwd=self.main)
        (self.main / ".gitignore").write_text(".env.local\napps/site/.env\n")
        (self.main / "index.html").write_text("hello\n")
        self.commit("init")
        run("git", "push", "-q", "origin", "main", cwd=self.main)
        run("git", "remote", "set-head", "origin", "main", cwd=self.main)
        self.gitdir = str((self.main / ".git").resolve())
        self.store = D.Store(D.default_db_path())
        self.addCleanup(self.store.close)

    def _restore(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def commit(self, msg, cwd=None):
        cwd = cwd or self.main
        run("git", "add", "-A", cwd=cwd)
        run("git", "commit", "-q", "--allow-empty", "-m", msg, cwd=cwd)
        return run("git", "rev-parse", "HEAD", cwd=cwd)

    def plan(self, intent, view=None, **kw):
        return T.make_plan(intent, self.gitdir, {}, view=view or (lambda *a: None), **kw)

    def new(self, intent, view=None, **kw):
        plan = self.plan(intent, view=view, **kw)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = T._do_new(plan, self.store, as_json=True)
        return rc, json.loads(out.getvalue())


# ─────────────────────────────────────────────────────────────────────────────


class TomlSubset(unittest.TestCase):
    def test_every_key_shape(self):
        got = T.read_toml_subset(
            '# recipe\n'
            'bootstrap = ["pnpm install --frozen-lockfile", \'./scripts/seed "x"\']\n'
            'dev = "pnpm dev --port $PORT"   # trailing comment\n'
            'ports = "3100-3199"\n'
            'env = [\n  ".env.local",\n  "apps/web/.env",   # comment in an array\n]\n'
            'rebuildable = []\n'
            'n = 4_100\nflag = true\nesc = "a\\"b\\\\c"\n')
        self.assertEqual(got["bootstrap"], ["pnpm install --frozen-lockfile", './scripts/seed "x"'])
        self.assertEqual(got["dev"], "pnpm dev --port $PORT")
        self.assertEqual(got["env"], [".env.local", "apps/web/.env"])
        self.assertEqual((got["rebuildable"], got["n"], got["flag"], got["esc"]),
                         ([], 4100, True, 'a"b\\c'))

    def test_what_it_cannot_read_is_refused_by_line(self):
        for text, line in (('[tool]\nx = 1\n', 1), ('a = 1\nb = 1.5\n', 2),
                           ('a = "open\n', 1), ('a.b = 1\n', 1), ('a = 1\na = 2\n', 2),
                           ('a = 1 b\n', 1), ('d = 2024-01-01\n', 1), ('a = [1 2]\n', 1), ('n = 01\n', 1), ('n = 1__2\n', 1)):
            with self.assertRaises(T.RecipeError, msg=text) as cm:
                T.read_toml_subset(text)
            self.assertIn(f"line {line}", str(cm.exception), text)

    SUBSET_SAMPLES = (
        'bootstrap = "pnpm install --frozen-lockfile"\n',
        'bootstrap = ["a", \'b "quoted"\']\nports = [3100, 3199]\ndev = "x \\"y\\""\n',
        '# only a comment\n\n',
        'ports = "3100-3199"   # trailing comment\nn = 4_100\nneg = -1\nflag = false\n',
        'env = [\n  ".env.local",   # one\n  "apps/web/.env",\n]\nrebuildable = []\n',
        'esc = "tab\\tnl\\nback\\\\slash"\nlit = \'C:\\\\raw\'\n',
        'nested = [["a"], [1, 2]]\nempty = ""\n',
    )

    def test_agrees_with_tomllib_where_both_exist(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib needs Python 3.11")
        for text in self.SUBSET_SAMPLES:
            self.assertEqual(T.read_toml_subset(text), tomllib.loads(text), text)

    def test_subset_samples_read_on_any_python(self):
        """The same samples through the fallback alone, so 3.9 exercises them too."""
        got = [T.read_toml_subset(t) for t in self.SUBSET_SAMPLES]
        self.assertEqual(got[1]["bootstrap"], ["a", 'b "quoted"'])
        self.assertEqual(got[2], {})
        self.assertEqual((got[3]["n"], got[3]["neg"], got[3]["flag"]), (4100, -1, False))
        self.assertEqual(got[5], {"esc": "tab\tnl\nback\\slash", "lit": "C:\\\\raw"})  # a literal string keeps both
        self.assertEqual(got[6], {"nested": [["a"], [1, 2]], "empty": ""})

    def test_errors_name_the_file_and_line(self):
        with self.assertRaises(T.RecipeError) as cm:
            T.parse_toml('dev = "ok"\n[tool]\n')
        self.assertIn(".wt.toml", str(cm.exception))
        self.assertIn("line 2", str(cm.exception))


class Recipe(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(T.recipe_from({"ports": "4000-4009"})["ports"], (4000, 4009))
        self.assertEqual(T.recipe_from({"ports": [4000, 4009]})["ports"], (4000, 4009))
        self.assertEqual(T.recipe_from({"bootstrap": "make"})["bootstrap"], ["make"])
        for bad in ({"boostrap": "x"}, {"ports": "9-1"}, {"ports": "80-90"}, {"dev": ["a"]},
                    {"env": ["../secrets/.env"]}, {"env": ["/etc/passwd"]}, {"env": ".env"},
                    {"bootstrap": [""]}):
            with self.assertRaises(T.RecipeError, msg=bad):
                T.recipe_from(bad)


class Detection(Scratch):
    def tree(self):
        return T.Tree(self.gitdir, "HEAD")

    def test_absent_file_means_detected_defaults(self):
        r = T.load_recipe(self.tree())
        self.assertEqual((r["from_file"], r["bootstrap"], r["bootstrap_from"], r["dev"]),
                         (False, [], "none", None))
        self.assertEqual((r["ports"], r["ports_from"]), (T.DEFAULT_PORTS, "default"))

    def test_lockfiles_and_package_dev_script(self):
        (self.main / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n")
        (self.main / "package-lock.json").write_text("{}")     # a stray second lockfile
        (self.main / "uv.lock").write_text("")
        (self.main / "package.json").write_text(json.dumps({"scripts": {"dev": "next dev"}}))
        self.commit("js")
        r = T.load_recipe(self.tree())
        self.assertEqual(r["bootstrap"], ["pnpm install --frozen-lockfile", "uv sync"])
        self.assertEqual((r["dev"], r["dev_from"]), ("pnpm dev", "package.json"))

    def test_wt_bootstrap_script_beats_detection_and_file_beats_both(self):
        (self.main / "bun.lock").write_text("")
        (self.main / ".wt").mkdir()
        (self.main / ".wt" / "bootstrap").write_text("#!/bin/sh\necho hi\n")
        os.chmod(self.main / ".wt" / "bootstrap", 0o755)
        self.commit("script")
        r = T.load_recipe(self.tree())
        self.assertEqual((r["bootstrap"], r["bootstrap_from"]), (["./.wt/bootstrap"], ".wt/bootstrap"))
        (self.main / ".wt.toml").write_text('bootstrap = "make setup"\nports = [4500, 4501]\n')
        self.commit("recipe")
        r = T.load_recipe(self.tree())
        self.assertEqual((r["bootstrap"], r["bootstrap_from"], r["ports"]),
                         (["make setup"], ".wt.toml", (4500, 4501)))

    def test_recipe_is_read_from_the_starting_commit_not_the_folder(self):
        (self.main / ".wt.toml").write_text('dev = "committed"\n')
        self.commit("recipe")
        (self.main / ".wt.toml").write_text('dev = "edited, not committed"\n')
        self.assertEqual(T.load_recipe(self.tree())["dev"], "committed")

    def test_a_broken_recipe_stops_the_plan(self):
        (self.main / ".wt.toml").write_text('boostrap = "typo"\n')
        self.commit("typo")
        run("git", "push", "-q", "origin", "main", cwd=self.main)
        with self.assertRaises(T.RecipeError):
            self.plan("anything")


class Leases(Scratch):
    def test_never_double_allocates(self):
        always = lambda port: True    # noqa: E731 -- only the store decides here
        a = T.lease(self.store, "a", (5000, 5001), always)
        b = T.lease(self.store, "b", (5000, 5001), always)
        c = T.lease(self.store, "c", (5000, 5001), always)
        self.assertEqual((a, b, c), (5000, 5001, None))

    def test_never_double_allocates_across_connections_at_once(self):
        """Two `ws task new` in parallel are two processes, two connections."""
        stores = [D.Store(D.default_db_path()) for _ in range(6)]
        for s in stores:
            self.addCleanup(s.close)
        got, barrier = [], threading.Barrier(len(stores))

        def take(i, s):
            barrier.wait()
            got.append(s.lease_port(f"t{i}", list(range(5000, 5004)),
                                    lambda port: (time.sleep(0.01) or True)))
        threads = [threading.Thread(target=take, args=(i, s)) for i, s in enumerate(stores)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        leased = [g for g in got if g is not None]
        self.assertEqual(sorted(leased), [5000, 5001, 5002, 5003])
        self.assertEqual(got.count(None), 2)

    def test_skips_a_port_an_unrelated_process_listens_on(self):
        p = free_port_pair()
        held = subprocess.Popen([sys.executable, "-c",
                                 f"import socket,time;s=socket.socket();s.bind(('127.0.0.1',{p}));"
                                 f"s.listen();print('up',flush=True);time.sleep(30)"],
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(reap, held)
        self.assertEqual(held.stdout.readline().strip(), "up")
        self.assertFalse(T.bind_free(p))
        self.assertIn(p, T.listening_ports())
        self.assertEqual(T.lease(self.store, "a", (p, p + 1)), p + 1)

    def test_release_gives_the_port_back(self):
        p = free_port_pair()
        self.assertEqual(T.lease(self.store, "a", (p, p)), p)
        self.assertIsNone(T.lease(self.store, "b", (p, p)))
        self.assertEqual(self.store.release_ports("a"), [p])
        self.assertEqual(T.lease(self.store, "b", (p, p)), p)


class NewFromTitle(Scratch):
    def test_title_makes_a_branch_from_base_where_worktrees_live(self):
        rc, out = self.new("Guest checkout keeps the address", install=False)
        self.assertEqual(rc, 0, out)
        plan, task = out["plan"], out["task"]
        self.assertEqual(plan["branch"], "feat/guest-checkout-keeps-the-address")
        self.assertEqual(plan["base"], "origin/main")
        self.assertEqual(plan["worktree"], str(self.tmp / "web-wt" / "guest-checkout-keeps-the-address"))
        self.assertTrue(os.path.isfile(os.path.join(plan["worktree"], "index.html")))
        self.assertEqual(run("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=plan["worktree"]),
                         "feat/guest-checkout-keeps-the-address")
        self.assertEqual((task["state"], task["source_kind"], task["kind"]),
                         ("active", "title", "feature"))
        self.assertIsNotNone(task["port"])
        kinds = [e["kind"] for e in self.store.timeline(task["id"])]
        self.assertIn("task.created", kinds)
        self.assertIn("port.leased", kinds)

    def test_existing_worktrees_set_the_location(self):
        run("git", "worktree", "add", "-q", "-b", "old", str(self.tmp / "elsewhere" / "old"),
            cwd=self.main)
        home = T.worktree_home(self.gitdir, str(self.main))
        self.assertEqual(home, str(self.tmp / "elsewhere"))
        # an agent tool's folder inside the main checkout does not count
        run("git", "worktree", "add", "-q", "-b", "a1", str(self.main / ".claude" / "worktrees" / "a1"),
            cwd=self.main)
        run("git", "worktree", "add", "-q", "-b", "a2", str(self.main / ".claude" / "worktrees" / "a2"),
            cwd=self.main)
        self.assertEqual(T.worktree_home(self.gitdir, str(self.main)), str(self.tmp / "elsewhere"))

    def test_same_title_twice_gets_its_own_branch_folder_and_id(self):
        _, a = self.new("demo", install=False)
        _, b = self.new("demo", install=False)
        self.assertNotEqual(a["plan"]["branch"], b["plan"]["branch"])
        self.assertNotEqual(a["plan"]["worktree"], b["plan"]["worktree"])
        self.assertNotEqual(a["task"]["id"], b["task"]["id"])
        self.assertNotEqual(a["task"]["port"], b["task"]["port"])

    def test_install_runs_with_the_port_and_a_failure_is_kept_and_said(self):
        (self.main / ".wt.toml").write_text('bootstrap = ["echo $PORT > .port", "exit 3"]\n')
        self.commit("recipe")
        run("git", "push", "-q", "origin", "main", cwd=self.main)
        rc, out = self.new("will fail")
        self.assertEqual(rc, 1)
        self.assertEqual(out["task"]["state"], "bootstrap_failed")
        wt = out["plan"]["worktree"]
        self.assertEqual(Path(wt, ".port").read_text().strip(), str(out["task"]["port"]))
        self.assertTrue(os.path.isdir(wt), "a failed install never removes the folder")


class NewFromBranch(Scratch):
    def test_a_local_branch_is_checked_out_as_is(self):
        run("git", "branch", "feat/existing", cwd=self.main)
        rc, out = self.new("feat/existing", install=False)
        self.assertEqual(rc, 0)
        self.assertEqual((out["plan"]["mode"], out["task"]["source_kind"]), ("branch", "branch"))
        self.assertEqual(run("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=out["plan"]["worktree"]),
                         "feat/existing")

    def test_a_remote_branch_is_made_local_and_tracks(self):
        run("git", "push", "-q", "origin", "main:feat/remote-only", cwd=self.main)
        rc, out = self.new("feat/remote-only", install=False)
        self.assertEqual(rc, 0)
        self.assertEqual(out["plan"]["mode"], "track")
        wt = out["plan"]["worktree"]
        self.assertEqual(run("git", "rev-parse", "--abbrev-ref", "@{upstream}", cwd=wt),
                         "origin/feat/remote-only")

    def test_a_branch_checked_out_elsewhere_is_refused_cleanly(self):
        with self.assertRaises(T.TaskError):
            self.new("main", install=False)
        self.assertEqual(self.store.tasks(), [])


class NewFromPR(Scratch):
    def push_pr(self, number, branch):
        run("git", "checkout", "-q", "-b", branch, cwd=self.main)
        (self.main / "pr.txt").write_text(f"pr {number}\n")
        oid = self.commit(f"pr {number}")
        run("git", "push", "-q", "origin", f"{branch}:{branch}",
            f"{branch}:refs/pull/{number}/head", cwd=self.main)
        run("git", "checkout", "-q", "main", cwd=self.main)
        run("git", "branch", "-q", "-D", branch, cwd=self.main)
        return oid

    def test_own_branch_pr_is_tracked_by_name(self):
        oid = self.push_pr(7, "feat/rate-limit")

        def view(kind, n, *_):
            return {"number": n, "title": "Rate limiter rewrite", "url": "https://github.com/acme/web/pull/7",
                    "headRefName": "feat/rate-limit", "headRefOid": oid,
                    "isCrossRepository": False} if kind == "pr" else None
        rc, out = self.new("#7", view=view, install=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual((out["plan"]["mode"], out["plan"]["branch"]), ("track", "feat/rate-limit"))
        self.assertEqual((out["task"]["kind"], out["task"]["source_kind"], out["task"]["title"]),
                         ("review", "pr", "Rate limiter rewrite"))
        self.assertEqual(run("git", "rev-parse", "HEAD", cwd=out["plan"]["worktree"]), oid)

    def test_fork_pr_or_branch_already_here_is_detached_at_the_head(self):
        oid = self.push_pr(8, "feat/from-fork")
        run("git", "branch", "feat/from-fork", "main", cwd=self.main)   # a local one, elsewhere

        def view(kind, n, *_):
            return {"number": n, "title": "From a fork", "headRefName": "feat/from-fork",
                    "headRefOid": oid, "isCrossRepository": True} if kind == "pr" else None
        rc, out = self.new("acme/web#8", view=view, install=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["plan"]["mode"], "detached")
        wt = out["plan"]["worktree"]
        self.assertTrue(wt.endswith("review-8"))
        self.assertEqual(run("git", "rev-parse", "HEAD", cwd=wt), oid)
        # the local branch of the same name was not moved
        self.assertNotEqual(run("git", "rev-parse", "feat/from-fork", cwd=self.main), oid)

    def test_without_the_forge_a_pr_number_is_still_found_by_its_ref(self):
        oid = self.push_pr(9, "feat/offline")
        rc, out = self.new("9", install=False)            # the stub forge knows nothing
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["plan"]["source"]["kind_of_source"], "pr")
        self.assertEqual(run("git", "rev-parse", "HEAD", cwd=out["plan"]["worktree"]), oid)


class NewFromIssue(Scratch):
    def test_issue_makes_a_fix_branch_named_for_it(self):
        def view(kind, n, *_):
            return {"number": n, "title": "Guest checkout loses the address",
                    "url": "https://github.com/acme/web/issues/388"} if kind == "issue" else None
        rc, out = self.new("#388", view=view, install=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["plan"]["branch"], "fix/388-guest-checkout-loses-the")
        self.assertEqual((out["task"]["kind"], out["task"]["source_kind"]), ("fix", "issue"))

    def test_unknown_number_offline_still_starts_and_says_so(self):
        plan = self.plan("#404")
        self.assertEqual((plan["branch"], plan["source"].get("unverified")), ("fix/404", True))


class EnvFiles(Scratch):
    def test_linked_by_name_and_never_read(self):
        secret = self.main / ".env.local"
        secret.write_text("TOKEN=fictional\n")
        (self.main / "apps" / "site").mkdir(parents=True)
        (self.main / "apps" / "site" / "package.json").write_text("{}")
        self.commit("site")
        run("git", "push", "-q", "origin", "main", cwd=self.main)
        (self.main / "apps" / "site" / ".env").write_text("KEY=fictional\n")
        (self.main / ".env.local.example").write_text("TOKEN=\n")      # a template: not linked
        for f in (secret, self.main / "apps" / "site" / ".env"):
            os.chmod(f, 0)          # any attempt to read a value would raise
        self.addCleanup(os.chmod, secret, 0o600)
        self.addCleanup(os.chmod, self.main / "apps" / "site" / ".env", 0o600)
        rc, out = self.new("env check", install=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(sorted(out["plan"]["env"]), [".env.local", "apps/site/.env"])
        wt = Path(out["plan"]["worktree"])
        self.assertTrue((wt / ".env.local").is_symlink())
        self.assertEqual(os.readlink(wt / ".env.local"), str(secret))
        self.assertTrue((wt / "apps" / "site" / ".env").is_symlink())
        self.assertFalse((wt / ".env.local.example").exists())
        events = self.store.timeline(out["task"]["id"])
        linked = [e for e in events if e["kind"] == "env.linked"][0]["data"]["names"]
        self.assertEqual(sorted(linked), [".env.local", "apps/site/.env"])
        self.assertNotIn("fictional", json.dumps(out) + json.dumps(events))

    def test_recipe_list_wins_and_missing_ones_are_named(self):
        (self.main / ".wt.toml").write_text('env = [".env.local", ".env.test"]\n')
        self.commit("recipe")
        run("git", "push", "-q", "origin", "main", cwd=self.main)
        (self.main / ".env.local").write_text("A=1\n")
        plan = self.plan("x")
        self.assertEqual((plan["env"], plan["env_missing"]), ([".env.local"], [".env.test"]))


class ServeAndDone(Scratch):
    """The CLI end to end, as a person runs it: new --serve, then done."""

    def ws(self, *args, cwd=None):
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--color=never",
                            *args], cwd=cwd or self.main, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True)
        return p.returncode, p.stdout, p.stderr

    def test_serve_answers_on_the_leased_port_and_done_frees_it(self):
        p = free_port_pair()
        (self.main / ".wt.toml").write_text(
            f'dev = "{sys.executable} -m http.server $PORT --bind 127.0.0.1"\n'
            f'ports = "{p}-{p + 1}"\n')
        self.commit("recipe")
        run("git", "push", "-q", "origin", "main", cwd=self.main)
        rc, out, err = self.ws("task", "new", "demo", "--serve", "--json")
        self.assertEqual(rc, 0, err + out)
        res = json.loads(out)
        port, task = res["result"]["port"], res["task"]
        self.assertEqual(port, p)
        self.assertTrue(res["result"]["steps"][-1]["answering"])
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
        self.assertEqual(task["server_command"], "Python" if sys.platform == "darwin"
                         else task["server_command"])
        self.assertIsNotNone(task["server_started"])

        rc, out, err = self.ws("task", "done", task["id"], "--json")
        self.assertEqual(rc, 0, err + out)
        done = json.loads(out)
        self.assertEqual(done["server"]["status"], "stopped")
        self.assertEqual(done["released"], [port])
        self.assertEqual(done["remove_with"][:4], ["ws", "reap", "--folders", "--path"])
        self.assertIn("plan", done["review"])        # the engine's dry-run plan, as JSON
        time.sleep(0.2)
        self.assertTrue(T.bind_free(port))
        self.assertTrue(os.path.isdir(task["worktree_path"]), "done never deletes")
        self.assertEqual(self.store.leases(), [])
        t = self.store.task(task["id"])
        self.assertEqual((t["state"], t["port"], t["server_pid"]), ("done", None, None))

    def test_done_leaves_a_reused_pid_alone(self):
        rc, out = self.new("no server", install=False)
        tid = out["task"]["id"]
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(reap, other)
        self.store.update_task(tid, server_pid=other.pid, server_started="Mon Jan  1 00:00:00 2024",
                               server_command="node")
        rc, out, err = self.ws("task", "done", tid, "--json")
        self.assertEqual(json.loads(out)["server"]["status"], "gone")
        self.assertIsNone(other.poll(), "a process that is not the task's server is never signalled")

    def test_dry_run_creates_nothing(self):
        rc, out, err = self.ws("task", "new", "only a plan", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("Branch", out)
        self.assertFalse((self.tmp / "web-wt").exists())
        self.assertEqual(self.store.tasks(), [])

    def test_serve_without_a_dev_command_is_refused_before_anything(self):
        rc, out, err = self.ws("task", "new", "nothing to run", "--serve")
        self.assertEqual(rc, 2)
        self.assertIn("dev", err)
        self.assertFalse((self.tmp / "web-wt").exists())


class DaemonSeesTasks(Scratch):
    def test_a_task_written_by_another_connection_is_announced(self):
        d = D.Daemon(socket_path=self.tmp / "d.sock", db_path=D.default_db_path(),
                     engine_cmd=[sys.executable, "-c", "print('{}')"])
        d.watch_interval = 0.05
        d.bind()
        th = threading.Thread(target=d.serve, kwargs={"clock": False}, daemon=True)
        th.start()
        self.addCleanup(d.stop)
        time.sleep(0.2)
        sock = D.connect(self.tmp / "d.sock", timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b'{"jsonrpc":"2.0","id":1,"method":"subscribe"}\n')
        f = sock.makefile("rb")
        json.loads(f.readline())
        self.store.add_task({"id": "demo", "title": "Demo", "repo": "web"})   # the CLI's connection
        msg = json.loads(f.readline())
        self.assertEqual(msg["params"]["name"], "task.changed")
        self.assertEqual(msg["params"]["data"]["id"], "demo")
        self.store.update_task("demo", state="done")
        msg = json.loads(f.readline())
        self.assertEqual(msg["params"]["data"]["state"], "done")
        self.assertEqual(D.request("tasks.get", {"id": "demo"}, path=self.tmp / "d.sock")["title"], "Demo")
        self.assertEqual(D.request("tasks.list", {"include_done": False}, path=self.tmp / "d.sock"), [])


class TaskReads(Scratch):
    """`ws task timeline` and `ws task diff`: read-only, for the window's Focus tabs."""

    def _task(self):
        rc, out = self.new("Saved cards", install=False)
        self.assertEqual(rc, 0, out)
        return out["task"]["id"], Path(out["plan"]["worktree"])

    def _json(self, fn, **kw):
        import argparse
        args = argparse.Namespace(json=True, **kw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fn(args)
        return rc, json.loads(buf.getvalue())

    def test_timeline_is_newest_first_with_a_line_per_event(self):
        tid, _ = self._task()
        self.store.record("agent.waiting", {"run": "r1", "tool": "claude", "message": "Which store?"}, tid)
        self.store.record("pr.merged", {"number": 7, "method": "squash"}, tid)
        self.store.record("something.new", {"x": 1}, tid)
        rc, out = self._json(T.cmd_timeline, task=tid, lines=50)
        self.assertEqual(rc, 0)
        self.assertEqual(out["task"], tid)
        kinds = [e["kind"] for e in out["events"]]
        self.assertEqual(kinds[:3], ["something.new", "pr.merged", "agent.waiting"])
        self.assertIn("task.created", kinds)
        texts = {e["kind"]: e["text"] for e in out["events"]}
        self.assertEqual(texts["pr.merged"], "PR #7 merged by squash")
        self.assertEqual(texts["agent.waiting"], "claude waiting: Which store?")
        self.assertEqual(texts["something.new"], "something.new")
        rc, out = self._json(T.cmd_timeline, task=tid, lines=1)
        self.assertEqual(len(out["events"]), 1)

    def test_timeline_text_survives_odd_rows(self):
        self.assertEqual(T.timeline_text("port.leased", None), "port :None leased")
        self.assertEqual(T.timeline_text("agent.exited", {"tool": "codex", "exit_status": 2}),
                         "codex exited (exit 2)")
        self.assertTrue(len(T.timeline_text("agent.replied", {"text": "x" * 900})) <= 200)

    def test_diff_lists_commits_and_every_kind_of_change_without_writing(self):
        tid, wt = self._task()
        (wt / "index.html").write_text("hello\nworld\n")
        self.commit("Add world", cwd=wt)
        (wt / "app.js").write_text("a\nb\n")
        self.commit("Add app", cwd=wt)
        (wt / "index.html").write_text("hello\nworld\nagain\n")   # uncommitted edit
        (wt / "new.txt").write_text("one\ntwo\nthree\n")         # untracked
        # main moves on: the task is one behind.
        (self.main / "other.txt").write_text("x\n")
        self.commit("main moves", cwd=self.main)
        run("git", "push", "-q", "origin", "main", cwd=self.main)
        run("git", "fetch", "-q", "origin", cwd=wt)
        before = run("git", "status", "--porcelain", cwd=wt)
        t = self.store.task(tid)
        d = T.task_diff(t)
        self.assertEqual(d["error"], "")
        self.assertEqual(d["base_ref"], "origin/main")
        self.assertEqual((d["ahead"], d["behind"]), (2, 1))
        self.assertEqual([c["subject"] for c in d["commits"]], ["Add app", "Add world"])
        files = {f["path"]: f for f in d["files"]}
        self.assertEqual(sorted(files), ["app.js", "index.html", "new.txt"])
        self.assertEqual((files["index.html"]["added"], files["index.html"]["removed"]), (2, 0))
        self.assertTrue(files["index.html"]["uncommitted"])
        self.assertEqual(files["app.js"]["status"], "A")
        self.assertFalse(files["app.js"]["uncommitted"])
        self.assertEqual((files["new.txt"]["status"], files["new.txt"]["added"]), ("?", 3))
        self.assertNotIn("other.txt", files)      # main's own change is not the task's
        one = T.task_diff(t, "index.html")
        self.assertIn("+again", one["patch"])
        self.assertIn("+world", one["patch"])
        self.assertIn("+three", T.task_diff(t, "new.txt")["patch"])
        self.assertIn("has no changes", T.task_diff(t, "nope.txt")["error"])
        self.assertEqual(run("git", "status", "--porcelain", cwd=wt), before)

    def test_diff_reads_names_git_would_escape(self):
        tid, wt = self._task()
        (wt / "café.txt").write_text("one\n")
        (wt / "old é.txt").write_text("".join(f"line {i}\n" for i in range(20)))
        (wt / "a\tb.txt").write_text("tab\n")
        (wt / "[id].js").write_text("page\n")
        (wt / "i.js").write_text("other\n")
        self.commit("Add odd names", cwd=wt)
        run("git", "push", "-q", "origin", "HEAD:main", cwd=wt)
        run("git", "fetch", "-q", "origin", cwd=wt)
        run("git", "mv", "old é.txt", "new é.txt", cwd=wt)
        for name in ("café.txt", "a\tb.txt", "[id].js", "i.js"):
            with open(wt / name, "a") as fh:
                fh.write(f"edit of {name[0]}\n")
        (wt / "naïve.txt").write_text("new\n")
        t = self.store.task(tid)
        files = {f["path"]: f for f in T.task_diff(t)["files"]}
        self.assertEqual(sorted(files), sorted(["café.txt", "a\tb.txt", "[id].js", "i.js",
                                                "new é.txt", "naïve.txt"]))
        self.assertEqual((files["café.txt"]["added"], files["café.txt"]["removed"]), (1, 0))
        self.assertTrue(files["café.txt"]["uncommitted"])
        self.assertTrue(files["a\tb.txt"]["uncommitted"])
        moved = files["new é.txt"]
        self.assertEqual((moved["status"], moved["from"], moved["added"], moved["binary"]),
                         ("R", "old é.txt", 0, False))
        patch = T.task_diff(t, "café.txt")["patch"]
        self.assertIn("+edit of c", patch)
        self.assertIn("a/café.txt", patch)
        self.assertIn("+edit of a", T.task_diff(t, "a\tb.txt")["patch"])
        self.assertIn("rename to", T.task_diff(t, "new é.txt")["patch"])
        self.assertIn("+new", T.task_diff(t, "naïve.txt")["patch"])
        # "[id].js" as a pattern would match i.js as well.
        self.assertNotIn("i.js b/i.js", T.task_diff(t, "[id].js")["patch"])

    def test_diff_says_why_when_it_cannot_measure(self):
        tid, wt = self._task()
        t = dict(self.store.task(tid), base="no-such-branch")
        self.assertIn("does not resolve", T.task_diff(t)["error"])
        t = dict(self.store.task(tid), worktree_path=str(self.tmp / "gone"))
        self.assertEqual(T.task_diff(t)["error"], "the task's folder is gone")

    def test_both_parse_on_the_cli(self):
        tid, _ = self._task()
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--json", "task",
                            "timeline", tid], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["task"], tid)
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--json", "task",
                            "diff", tid], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["files"], [])


if __name__ == "__main__":
    unittest.main()
