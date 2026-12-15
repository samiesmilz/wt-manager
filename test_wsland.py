"""M6, Land: `ws task pr|checks|merge` and `ws land`.

Every forge call goes to `fake_gh.py`, first on PATH as `gh`, which records
each argv and answers from a state file; pushes go to a local bare remote. No
real PR is opened and nothing is merged anywhere.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import wtmanager as W  # noqa: E402
import wsdaemon as D  # noqa: E402
import wsinbox as I  # noqa: E402
import wsland as L  # noqa: E402
import wstask as T  # noqa: E402
from test_wstask import Scratch, run  # noqa: E402

T.bind(W)
L.bind(W, T)

GREEN = [{"name": "unit", "conclusion": "SUCCESS"}, {"name": "lint", "conclusion": "SUCCESS"}]


class Land(Scratch):
    """A task `demo` on branch feat/demo in its own worktree, one commit
    ahead of origin/main and not pushed; a fake gh that knows the repo."""

    def setUp(self):
        super().setUp()
        bindir = self.tmp / "bin"
        bindir.mkdir()
        os.symlink(os.path.join(HERE, "fake_gh.py"), bindir / "gh")
        self.state_file = self.tmp / "gh-state.json"
        self.log_file = self.tmp / "gh-calls.jsonl"
        self._saved = {k: os.environ.get(k) for k in ("PATH", "FAKE_GH_STATE", "FAKE_GH_LOG")}
        self.addCleanup(self._restore_gh)
        os.environ["PATH"] = f"{bindir}:{os.environ['PATH']}"
        os.environ["FAKE_GH_STATE"] = str(self.state_file)
        os.environ["FAKE_GH_LOG"] = str(self.log_file)
        W._accounts = None
        # The real gh must never answer here: say so before anything runs.
        import shutil
        assert os.path.realpath(shutil.which("gh")) == os.path.join(HERE, "fake_gh.py"), \
            "fake gh is not first on PATH"
        self.gh_state({"user": "dev-fake", "remote": str(self.origin), "prs": [],
                       "repo": {"mergeCommitAllowed": True, "squashMergeAllowed": True,
                                "rebaseMergeAllowed": False,
                                "viewerDefaultMergeMethod": "SQUASH"}})
        self.wt = self.tmp / "web-demo"
        run("git", "fetch", "-q", "origin", cwd=self.main)
        run("git", "worktree", "add", "-q", "-b", "feat/demo", str(self.wt), "origin/main",
            cwd=self.main)
        (self.wt / "demo.txt").write_text("demo\n")
        self.commit("Add the demo page", cwd=self.wt)
        self.store.add_task({"id": "demo", "title": "demo", "kind": "feature", "repo": "web",
                             "branch": "feat/demo", "worktree_path": str(self.wt),
                             "source": None, "source_kind": "title", "base": "origin/main",
                             "state": "active"})

    def _restore_gh(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        W._accounts = None

    # ── helpers ──────────────────────────────────────────────────────────

    def gh_state(self, state=None, **changes):
        if state is None:
            state = json.loads(self.state_file.read_text())
        state.update(changes)
        self.state_file.write_text(json.dumps(state))
        return state

    def set_pr(self, **fields):
        st = json.loads(self.state_file.read_text())
        for pr in st["prs"]:
            if pr["headRefName"] == "feat/demo":
                pr.update(fields)
        self.gh_state(st)

    def calls(self, *prefix):
        if not self.log_file.exists():
            return []
        rows = [json.loads(line) for line in self.log_file.read_text().splitlines()]
        return [r for r in rows if r[:len(prefix)] == list(prefix)]

    def ws(self, *argv):
        """The CLI in-process, as `ws` would run it: (exit code, stdout)."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                rc = W.main(["--color=never"] + list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, buf.getvalue()

    def push(self):
        run("git", "push", "-q", "--set-upstream", "origin", "feat/demo", cwd=self.wt)

    def open_pr(self, **fields):
        """The PR already open on the fake forge, as if made elsewhere."""
        st = json.loads(self.state_file.read_text())
        st["prs"].append(dict({"number": 41, "headRefName": "feat/demo", "state": "OPEN",
                               "baseRefName": "main", "title": "demo",
                               "url": "https://github.com/acme/web/pull/41",
                               "statusCheckRollup": GREEN, "reviewDecision": "APPROVED"},
                              **fields))
        self.gh_state(st)

    def ctx(self):
        return L.context(self.store, "demo")

    def remote_head(self):
        return run("git", "--git-dir", str(self.origin), "rev-parse", "refs/heads/feat/demo")


class Drafting(Land):
    def test_title_and_commits_from_the_task(self):
        d = L.draft(self.store, self.ctx())
        self.assertEqual(d["title"], "demo")
        self.assertEqual((d["head"], d["base"]), ("feat/demo", "main"))
        self.assertIn("## Commits\n\n- Add the demo page", d["body"])
        self.assertNotIn("Summary", d["body"])
        self.assertNotIn("Closes", d["body"])

    def test_issue_title_and_closes_line(self):
        self.store.update_task("demo", source_kind="issue", title="#12",
                               source="https://github.com/acme/web/issues/12")
        self.gh_state(issues={"12": {"title": "Checkout page shows the wrong total",
                                     "url": "https://github.com/acme/web/issues/12"}})
        d = L.draft(self.store, self.ctx())
        self.assertEqual(d["title"], "Checkout page shows the wrong total")
        self.assertIn("Closes #12 (https://github.com/acme/web/issues/12)", d["body"])

    def test_issue_offline_falls_back_to_the_task_title(self):
        self.store.update_task("demo", source_kind="issue", title="Fix totals", source="#12")
        d = L.draft(self.store, self.ctx())
        self.assertEqual(d["title"], "Fix totals")
        self.assertIn("Closes #12", d["body"])

    def _agent(self, rid, state, message, at, exit_status=None):
        self.store.add_agent({"id": rid, "tool": "claude", "task_id": "demo", "state": state,
                              "message": message, "exit_status": exit_status})
        with self.store._lock:
            self.store._db.execute("UPDATE agent_sessions SET updated_at = ? WHERE id = ?",
                                   (at, rid))

    def test_agent_summary_is_the_last_finished_turn(self):
        self._agent("claude-old", "done", "First pass at the page.", 100)
        self._agent("claude-new", "done", "Added the demo page and a test.", 200)
        self._agent("claude-ask", "waiting", "Should I also update the README?", 300)
        d = L.draft(self.store, self.ctx())
        self.assertIn("## Summary\n\nAdded the demo page and a test.", d["body"])
        self.assertNotIn("README", d["body"])
        self.assertEqual(d["agent_summary"]["run"], "claude-new")

    def test_no_summary_from_a_failed_run_or_another_task(self):
        self._agent("claude-bad", "exited", "Crashed halfway.", 100, exit_status=1)
        self.store.add_agent({"id": "claude-x", "tool": "claude", "task_id": "other",
                              "state": "done", "message": "Not this task."})
        d = L.draft(self.store, self.ctx())
        self.assertIsNone(d["agent_summary"])
        self.assertNotIn("Crashed", d["body"])
        self.assertNotIn("Not this task", d["body"])


class OpenPR(Land):
    def test_refused_until_pushed(self):
        rc, out = self.ws("task", "pr", "demo", "--yes")
        self.assertEqual(rc, 3)
        self.assertIn("Push first", out)
        self.assertEqual(self.calls("pr", "create"), [])

    def test_dry_run_creates_nothing(self):
        self.push()
        rc, out = self.ws("task", "pr", "demo")
        self.assertEqual(rc, 0)
        self.assertIn("dry run", out)
        self.assertIn("- Add the demo page", out)
        self.assertEqual(self.calls("pr", "create"), [])
        self.assertIsNone(self.store.task("demo")["pr_number"])

    def test_creates_and_records(self):
        self.push()
        rc, out = self.ws("task", "pr", "demo", "--yes", "--draft")
        self.assertEqual(rc, 0, out)
        (call,) = self.calls("pr", "create")
        self.assertEqual(call[call.index("--head") + 1], "feat/demo")
        self.assertEqual(call[call.index("--base") + 1], "main")
        self.assertEqual(call[call.index("--title") + 1], "demo")
        self.assertIn("--draft", call)
        t = self.store.task("demo")
        self.assertEqual((t["pr_number"], t["pr_state"]), (1, "OPEN"))
        self.assertEqual(t["pr_url"], "https://github.com/acme/web/pull/1")
        self.assertIn("pr.opened", [e["kind"] for e in self.store.timeline("demo")])

    def test_adopts_an_open_pr_instead_of_a_second(self):
        self.push()
        self.open_pr()
        rc, out = self.ws("task", "pr", "demo", "--yes")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.calls("pr", "create"), [])
        self.assertEqual(self.store.task("demo")["pr_number"], 41)
        self.assertIn("pr.adopted", [e["kind"] for e in self.store.timeline("demo")])

    def test_a_closed_pr_is_not_adopted(self):
        self.push()
        self.open_pr(state="CLOSED")
        rc, out = self.ws("task", "pr", "demo", "--yes")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.calls("pr", "create")), 1)
        self.assertEqual(self.store.task("demo")["pr_number"], 42)

    def test_auth_failure_names_the_account_and_never_switches(self):
        self.push()
        self.gh_state(fail={"pr create": "HTTP 401: Bad credentials (https://api.github.com/graphql)"})
        rc, out = self.ws("task", "pr", "demo", "--yes")
        self.assertEqual(rc, 2)
        err = self._last_die
        self.assertIn("gh acted as dev-fake on", err)
        self.assertIn("gh auth switch", err)
        self.assertEqual(self.calls("auth", "switch"), [])

    def ws(self, *argv):
        dies = []
        real = W.die

        def die(msg, code=2):
            dies.append(msg)
            raise SystemExit(code)
        W.die = die
        try:
            return super().ws(*argv)
        finally:
            W.die = real
            self._last_die = dies[-1] if dies else ""


class Checks(Land):
    def setUp(self):
        super().setUp()
        self.push()

    def read(self, **fields):
        self.open_pr(**fields)
        return L.read_checks(self.store, self.ctx())

    def test_green_and_approved_is_ready(self):
        s = self.read()
        self.assertTrue(s["ready"], s["blockers"])
        self.assertEqual(s["checks"], "passing")
        self.assertEqual(s["head"], self.remote_head())
        self.assertEqual(self.store.task("demo")["pr"]["head"], s["head"])

    def test_own_failure_blocks(self):
        s = self.read(statusCheckRollup=[{"name": "unit", "conclusion": "FAILURE"}])
        self.assertFalse(s["ready"])
        self.assertEqual(s["checks"], "failing")
        self.assertEqual(s["distinct_failing"], ["unit"])
        self.assertIn("failing: unit", s["blockers"])

    def test_endemic_failure_is_shown_and_never_blocks(self):
        # `e2e` fails on three of the repo's four open PRs: shared breakage.
        broken = [{"name": "e2e", "conclusion": "FAILURE"}]
        self.gh_state(others=[{"number": n, "headRefName": f"other-{n}", "state": "OPEN",
                               "headRefOid": f"{n:040d}", "statusCheckRollup": broken}
                              for n in (1, 2)])
        s = self.read(statusCheckRollup=GREEN + broken)
        self.assertEqual(s["endemic"], ["e2e"])
        self.assertEqual(s["distinct_failing"], [])
        self.assertEqual(s["checks"], "endemic")
        self.assertTrue(s["ready"], s["blockers"])

    def test_baseline_is_read_fresh_not_from_the_scan_cache(self):
        """The push's scan cached the open list before this PR existed (two
        PRs, under the floor). The check must not judge by that list."""
        broken = [{"name": "e2e", "conclusion": "FAILURE"}]
        self.gh_state(others=[{"number": n, "headRefName": f"other-{n}", "state": "OPEN",
                               "headRefOid": f"{n:040d}", "statusCheckRollup": broken}
                              for n in (1, 2)])
        W.fetch_prs(str(self.main), self.gitdir)              # the scan's cached read
        s = self.read(statusCheckRollup=GREEN + broken)
        self.assertEqual(s["endemic"], ["e2e"])
        self.assertTrue(s["ready"], s["blockers"])

    def test_no_baseline_read_without_a_failure(self):
        self.read()
        self.assertEqual(self.calls("pr", "list", "--limit", "100"), [])

    def test_pending_is_waiting_not_broken(self):
        s = self.read(statusCheckRollup=[{"name": "unit", "status": "IN_PROGRESS",
                                          "conclusion": None, "state": None}])
        self.assertEqual(s["checks"], "pending")
        self.assertFalse(s["ready"])
        self.assertTrue(s["waiting"])

    def test_review_and_mergeability_block(self):
        for fields, words in (({"reviewDecision": "REVIEW_REQUIRED"}, "review required"),
                              ({"reviewDecision": "CHANGES_REQUESTED"}, "changes requested"),
                              ({"mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY"},
                               "conflicts with its base"),
                              ({"mergeStateStatus": "BEHIND"}, "behind its base"),
                              ({"isDraft": True}, "it is a draft")):
            with self.subTest(fields=fields):
                self.gh_state(prs=[])
                self.store.update_task("demo", pr_number=None, pr_url="", pr_state="", pr={})
                s = self.read(**fields)
                self.assertFalse(s["ready"])
                self.assertTrue(any(words in b for b in s["blockers"]), s["blockers"])
                self.assertFalse(s["waiting"])

    def test_local_commits_not_on_the_pr_block(self):
        self.open_pr()
        (self.wt / "more.txt").write_text("x\n")
        self.commit("One more thing", cwd=self.wt)
        s = L.read_checks(self.store, self.ctx())
        self.assertFalse(s["ready"])
        self.assertIn("push or pull first", s["blockers"][-1])

    def test_cli_json_says_when_there_is_no_pr(self):
        rc, out = self.ws("task", "checks", "demo", "--json")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertEqual((d["no_pr"], d["number"], d["on_remote"], d["unpushed"]),
                         (True, None, True, 0))

    def test_cli_json(self):
        self.open_pr(statusCheckRollup=[{"name": "unit", "conclusion": "FAILURE"}])
        rc, out = self.ws("task", "checks", "demo", "--json")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertEqual((d["task"], d["number"], d["checks"]), ("demo", 41, "failing"))


class Merge(Land):
    def setUp(self):
        super().setUp()
        self.push()

    def test_refused_when_not_green(self):
        self.open_pr(statusCheckRollup=[{"name": "unit", "conclusion": "FAILURE"}])
        rc, out = self.ws("task", "merge", "demo", "--yes")
        self.assertEqual(rc, 3)
        self.assertIn("not merging: failing: unit", out)
        self.assertEqual(self.calls("pr", "merge"), [])

    def test_refused_when_review_missing(self):
        self.open_pr(reviewDecision="REVIEW_REQUIRED")
        rc, out = self.ws("task", "merge", "demo", "--yes")
        self.assertEqual(rc, 3)
        self.assertIn("review required", out)
        self.assertEqual(self.calls("pr", "merge"), [])

    def test_refused_while_checks_run(self):
        self.open_pr(statusCheckRollup=[{"name": "unit", "state": "PENDING"}])
        rc, out = self.ws("task", "merge", "demo", "--yes")
        self.assertEqual(rc, 3)
        self.assertEqual(self.calls("pr", "merge"), [])

    def test_dry_run_shows_and_merges_nothing(self):
        self.open_pr()
        rc, out = self.ws("task", "merge", "demo")
        self.assertEqual(rc, 0, out)
        self.assertIn("by squash (the repo default)", out)
        self.assertIn(self.remote_head()[:12], out)
        self.assertEqual(self.calls("pr", "merge"), [])

    def test_merges_at_the_head_that_was_read(self):
        self.open_pr()
        head = self.remote_head()
        rc, out = self.ws("task", "merge", "demo", "--yes")
        self.assertEqual(rc, 0, out)
        (call,) = self.calls("pr", "merge")
        self.assertEqual(call[:3], ["pr", "merge", "41"])
        self.assertEqual(call[call.index("--match-head-commit") + 1], head)
        self.assertIn("--squash", call)
        for never in ("--admin", "--auto", "--delete-branch"):
            self.assertNotIn(never, call)
        t = self.store.task("demo")
        self.assertEqual(t["pr_state"], "MERGED")
        kinds = [e["kind"] for e in self.store.timeline("demo")]
        self.assertIn("pr.merged", kinds)
        # The cleanup offer is a dry run: the folder is still there.
        self.assertIn("Cleanup offer", out)
        self.assertIn("nothing has been deleted", out)
        self.assertTrue(self.wt.is_dir())

    def test_head_moved_since_the_check_is_refused_by_the_forge(self):
        """A push lands between the read and the merge: GitHub, told the old
        head with --match-head-commit, refuses. Nothing merges."""
        self.open_pr()
        real = L.read_checks

        def read_then_push(store, ctx, number=None):
            s = real(store, ctx, number)
            (self.wt / "late.txt").write_text("late\n")
            self.commit("A late push", cwd=self.wt)
            self.push()
            return s
        L.read_checks = read_then_push
        try:
            with self.assertRaises(L.LandError) as e:
                L.merge(self.store, self.ctx(), override=None, sha=None, yes=True,
                        say=lambda _l: None)
        finally:
            L.read_checks = real
        self.assertIn("Head branch was modified", str(e.exception))
        st = json.loads(self.state_file.read_text())
        self.assertEqual(st["prs"][0]["state"], "OPEN")

    def test_sha_you_were_shown_must_still_be_the_head(self):
        self.open_pr()
        shown = self.remote_head()
        (self.wt / "late.txt").write_text("late\n")
        self.commit("A late push", cwd=self.wt)
        self.push()
        rc, out = self.ws("task", "merge", "demo", "--yes", "--sha", shown[:12])
        self.assertEqual(rc, 3)
        self.assertIn("head moved since you looked", out)
        self.assertEqual(self.calls("pr", "merge"), [])

    def test_method_selection(self):
        self.open_pr()
        ctx = self.ctx()
        self.assertEqual(L.merge_method(ctx, None)[0], "squash")
        self.assertEqual(L.merge_method(ctx, "merge")[0], "merge")
        with self.assertRaises(L.Refused) as e:
            L.merge_method(ctx, "rebase")
        self.assertIn("does not allow --rebase", str(e.exception))
        self.gh_state(repo={"mergeCommitAllowed": False, "squashMergeAllowed": False,
                            "rebaseMergeAllowed": True, "viewerDefaultMergeMethod": "MERGE"})
        self.assertEqual(L.merge_method(ctx, None)[0], "rebase")
        self.gh_state(repo={"mergeCommitAllowed": False, "squashMergeAllowed": False,
                            "rebaseMergeAllowed": False})
        with self.assertRaises(L.Refused):
            L.merge_method(ctx, None)

    def test_override_flag_reaches_gh(self):
        self.open_pr()
        rc, out = self.ws("task", "merge", "demo", "--yes", "--merge")
        self.assertEqual(rc, 0, out)
        self.assertIn("--merge", self.calls("pr", "merge")[0])


class LandWalk(Land):
    def test_the_whole_walk(self):
        # 1. A dry run pushes nothing and opens nothing.
        rc, out = self.ws("land", "demo")
        self.assertEqual(rc, 0, out)
        self.assertIn("1 commit", out)
        self.assertIn("would open: demo", out)
        self.assertNotEqual(run("git", "--git-dir", str(self.origin), "branch", "--list",
                                "feat/demo"), "feat/demo")
        self.assertEqual(self.calls("pr", "create"), [])

        # 2. --yes pushes (the engine's push) and opens the PR, then stops:
        #    its checks have not been read, so nothing merges.
        rc, out = self.ws("land", "demo", "--yes")
        self.assertEqual(rc, 0, out)
        head = self.remote_head()
        self.assertEqual(head, run("git", "rev-parse", "HEAD", cwd=self.wt))
        self.assertEqual(len(self.calls("pr", "create")), 1)
        self.assertIn("Run `ws land demo` again", out)
        self.assertEqual(self.calls("pr", "merge"), [])

        # 3. Checks still running: it says so and stops.
        self.set_pr(statusCheckRollup=[{"name": "unit", "state": "PENDING"}],
                    reviewDecision="APPROVED")
        rc, out = self.ws("land", "demo", "--yes")
        self.assertEqual(rc, 0, out)
        self.assertIn("still running: unit", out)
        self.assertEqual(self.calls("pr", "merge"), [])

        # 4. Green: a dry run shows exactly what would merge.
        self.set_pr(statusCheckRollup=GREEN)
        rc, out = self.ws("land", "demo")
        self.assertIn(f"ws land demo --yes --sha {head[:12]}", out)
        self.assertEqual(self.calls("pr", "merge"), [])

        # 5. And merges it, then offers the cleanup as a dry run.
        rc, out = self.ws("land", "demo", "--yes", "--sha", head[:12])
        self.assertEqual(rc, 0, out)
        (call,) = self.calls("pr", "merge")
        self.assertEqual(call[call.index("--match-head-commit") + 1], head)
        self.assertIn("Cleanup offer", out)
        self.assertTrue(self.wt.is_dir())

        # 6. Resumable: again, only the cleanup offer is left.
        rc, out = self.ws("land", "demo", "--yes")
        self.assertEqual(rc, 0, out)
        self.assertIn("is merged", out)
        self.assertEqual(len(self.calls("pr", "merge")), 1)
        self.assertEqual(len(self.calls("pr", "create")), 1)

    def test_blocked_by_review_exits_3(self):
        self.push()
        self.open_pr(reviewDecision="CHANGES_REQUESTED")
        rc, out = self.ws("land", "demo", "--yes")
        self.assertEqual(rc, 3)
        self.assertIn("changes requested", out)
        self.assertEqual(self.calls("pr", "merge"), [])

    def test_json(self):
        rc, out = self.ws("land", "demo", "--json")
        d = json.loads(out)
        self.assertEqual([s["step"] for s in d["steps"]], ["push", "pr"])
        self.assertEqual(d["stopped_at"], "pr")
        self.assertEqual(d["steps"][1]["draft"]["title"], "demo")


class EngineReads(Land):
    def test_viewer_for_with_one_gh_account(self):
        """Regression: `viewer_for` named a helper that did not exist, so with
        no account to try by token (zero or one signed in) every open-PR read
        died with NameError and the repo read as "could not check"."""
        W._viewer_cache.clear()
        self.assertEqual(W.viewer_for("git@github.com:acme/web.git", str(self.main)), "dev-fake")
        prs, _, _, total = W.fetch_prs(str(self.main), self.gitdir, ttl=0)
        self.assertEqual(total, 0)


class Feeds(Land):
    """Task PRs reach the inbox and the daemon's events."""

    def summary(self, **fields):
        self.push()
        self.open_pr(**fields)
        L.read_checks(self.store, self.ctx())
        return self.store.task("demo")

    def test_broken_task_pr_is_rank_3(self):
        t = self.summary(statusCheckRollup=[{"name": "unit", "conclusion": "FAILURE"}])
        box = I.build(None, None, [t])
        (it,) = [i for i in box["items"] if i["kind"] == "pr.broken"]
        self.assertEqual(it["rank"], 3)
        self.assertEqual(it["title"], "PR #41: unit failing")
        self.assertEqual(it["task_id"], "demo")

    def test_endemic_only_and_green_are_not_items(self):
        t = self.summary()
        self.assertEqual(I.build(None, None, [t])["items"], [])
        t["pr"] = dict(t["pr"], endemic=["e2e"], failing=["e2e"], distinct_failing=[])
        self.assertEqual(I.build(None, None, [t])["items"], [])

    def test_conflict_is_rank_3(self):
        t = self.summary(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        (it,) = I.build(None, None, [t])["items"]
        self.assertIn("conflicts with its base", it["title"])

    def test_not_twice_when_the_engine_has_it(self):
        t = self.summary(statusCheckRollup=[{"name": "unit", "conclusion": "FAILURE"}])
        env = {"worktrees": [{"repo": "web", "branch": "feat/demo", "path": str(self.wt),
                              "pr": {"state": "OPEN", "number": 41, "viewer": "dev-fake",
                                     "author": "dev-fake", "distinct_failing": ["unit"],
                                     "url": "https://github.com/acme/web/pull/41"}}]}
        items = [i for i in I.build(env, None, [t])["items"] if i["kind"] == "pr.broken"]
        self.assertEqual(len(items), 1)

    def test_daemon_emits_pr_changed(self):
        d = D.Daemon(socket_path=self.tmp / "d.sock", db_path=D.default_db_path())
        self.addCleanup(d.store.close)
        got = []
        d.emit = lambda name, data: got.append((name, data)) or 1
        d.check_tasks()
        got.clear()
        self.summary(statusCheckRollup=[{"name": "unit", "conclusion": "FAILURE"}])
        d.check_tasks()
        prs = [data for name, data in got if name == "pr.changed"]
        self.assertEqual(len(prs), 1)
        self.assertEqual((prs[0]["task_id"], prs[0]["number"]), ("demo", 41))
        self.assertEqual(prs[0]["pr"]["distinct_failing"], ["unit"])
        self.assertIn("inbox.changed", [name for name, _ in got])
        # Read again with nothing new: no event.
        got.clear()
        L.read_checks(self.store, self.ctx())
        d.check_tasks()
        self.assertEqual([n for n, _ in got if n == "pr.changed"], [])

    def test_daemon_refresh_runs_checks_in_a_child(self):
        d = D.Daemon(socket_path=self.tmp / "d.sock", db_path=D.default_db_path())
        self.addCleanup(d.store.close)
        self.assertFalse(d.refresh_prs())          # no task PR yet: nothing to read
        self.summary()
        self.set_pr(statusCheckRollup=[{"name": "unit", "conclusion": "FAILURE"}])
        self.assertTrue(d.refresh_prs())
        d._pr_child.wait(timeout=60)
        self.assertEqual(self.store.task("demo")["pr"]["distinct_failing"], ["unit"])


if __name__ == "__main__":
    unittest.main()
