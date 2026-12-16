"""M5: agents and the inbox.

Everything runs on scratch data: a temp XDG home and `WS_SOCKET` (from
`Scratch`), a scratch tmux socket, scratch agent configs under the test's own
folder, and a stand-in agent (`WS_AGENT_CLAUDE`) instead of a real one. No
test reads or writes the owner's `~/.claude`, `~/.codex`, store or daemon.
"""
import io
import json
import os
import socket
import sqlite3
import statistics
import subprocess
import sys
import textwrap
import threading
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import wtmanager as W  # noqa: E402
import wsdaemon as D  # noqa: E402
import wsagent as A  # noqa: E402
import wshooks as H  # noqa: E402
import wsinbox as I  # noqa: E402
import wstask as T  # noqa: E402
import wstmux as X  # noqa: E402
from test_wstask import Scratch  # noqa: E402

A.bind(W)
needs_tmux = unittest.skipUnless(X.binary() is not None, "tmux is not installed")
HOOK = os.path.join(HERE, "wshook.py")

# A stand-in agent: writes its brief, then every line typed into it.
FAKE_AGENT = textwrap.dedent('''\
    #!/usr/bin/env python3
    import os, sys, time
    out = os.environ["FAKE_OUT"] + "." + os.environ.get("WS_AGENT_RUN", "x")
    open(out + ".brief", "w").write(sys.argv[1] if len(sys.argv) > 1 else "")
    if os.environ.get("FAKE_EXIT"):
        sys.exit(int(os.environ["FAKE_EXIT"]))
    for line in sys.stdin:
        with open(out + ".replies", "a") as f:
            f.write(line)
''')


def claude(event, sid="s-1", cwd="/tmp", **kw):
    return json.dumps(dict({"session_id": sid, "hook_event_name": event, "cwd": cwd}, **kw))


def hook(*args, stdin="", env=None):
    p = subprocess.run([sys.executable, HOOK, *args], input=stdin, text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=dict(os.environ, **(env or {})))
    return p.returncode, p.stdout + p.stderr


class Payloads(unittest.TestCase):
    def test_claude_events_map_to_states(self):
        self.assertEqual(A.parse_claude(json.loads(claude("Notification", message="Allow Bash?")))
                         ["state"], "waiting")
        self.assertEqual(A.parse_claude(json.loads(claude("Stop")))["state"], "done")
        self.assertEqual(A.parse_claude(json.loads(claude("UserPromptSubmit")))["state"], "working")
        self.assertEqual(A.parse_claude(json.loads(claude("SessionEnd", reason="exit")))["state"],
                         "exited")
        self.assertIsNone(A.parse_claude(json.loads(claude("SubagentStop"))))
        self.assertIsNone(A.parse_claude(json.loads(claude("Notification",
                                                            notification_type="auth_success"))))
        ev = A.parse_claude(json.loads(claude("Notification", notification_type="idle_prompt",
                                              message="Claude is waiting for your input")))
        self.assertTrue(ev["idle"])

    def test_the_event_name_can_come_from_argv(self):
        ev = A.parse_claude({"session_id": "x", "cwd": "/tmp"}, "Stop")
        self.assertEqual(ev["state"], "done")

    def test_codex_turn_complete_is_done_and_other_types_are_ignored(self):
        ev = A.parse_codex({"type": "agent-turn-complete", "thread-id": "t9", "cwd": "/tmp",
                            "last-assistant-message": "Renamed it."})
        self.assertEqual((ev["state"], ev["session_id"], ev["message"]), ("done", "t9", "Renamed it."))
        self.assertIsNone(A.parse_codex({"type": "something-else"}))
        # No thread id: the folder is the identity, and it says so.
        ev = A.parse_codex({"type": "agent-turn-complete", "cwd": "/tmp"})
        self.assertTrue(ev["session_id"].startswith("cwd:"))

    def test_malformed_payloads_raise_for_the_hook_to_swallow(self):
        for bad in ([1, 2], "x", {"hook_event_name": "Stop"}, {"session_id": "x",
                                                                 "hook_event_name": "Nope"}):
            with self.assertRaises(ValueError):
                A.parse_claude(bad)
        with self.assertRaises(ValueError):
            A.parse_codex([])

    def test_task_for_cwd_is_the_deepest_worktree_holding_it(self):
        tasks = [("outer", "/tmp/a"), ("inner", "/tmp/a/b"), ("other", "/tmp/ab")]
        self.assertEqual(A.task_for_cwd(tasks, "/tmp/a/b/c"), "inner")
        self.assertEqual(A.task_for_cwd(tasks, "/tmp/a/x"), "outer")
        self.assertIsNone(A.task_for_cwd(tasks, "/tmp/abc"))
        self.assertIsNone(A.task_for_cwd(tasks, "/var"))


class Hook(Scratch):
    def rows(self):
        return self.store.agents()

    def test_a_waiting_hook_writes_a_row_and_a_timeline_event(self):
        t = self.new("demo")[1]["task"]
        rc, out = hook("claude", "Notification", stdin=claude(
            "Notification", cwd=t["worktree_path"] + "/src", message="Allow Bash?"))
        self.assertEqual((rc, out), (0, ""))
        [r] = self.rows()
        self.assertEqual((r["state"], r["task_id"], r["launched"], r["message"]),
                         ("waiting", t["id"], 0, "Allow Bash?"))
        kinds = [e["kind"] for e in self.store.timeline(t["id"])]
        self.assertIn("agent.waiting", kinds)

    def test_one_session_is_one_row_through_its_states(self):
        hook("claude", stdin=claude("Notification", message="?"))
        hook("claude", stdin=claude("UserPromptSubmit"))
        hook("claude", stdin=claude("Stop"))
        [r] = self.rows()
        self.assertEqual(r["state"], "done")
        # The idle reminder a minute after a turn ends does not undo `done`.
        hook("claude", stdin=claude("Notification", notification_type="idle_prompt",
                                    message="Claude is waiting for your input"))
        self.assertEqual(self.rows()[0]["state"], "done")

    def test_untracked_outside_every_task(self):
        hook("codex", json.dumps({"type": "agent-turn-complete", "thread-id": "t1",
                                  "cwd": "/var/empty", "last-assistant-message": "ok"}))
        [r] = self.rows()
        self.assertIsNone(r["task_id"])
        self.assertEqual((r["tool"], r["state"]), ("codex", "done"))

    def test_malformed_input_exits_0_and_is_logged(self):
        for args, stdin in ((["claude", "Stop"], "{not json"), (["claude"], "[]"),
                            (["nonsense"], "{}"), ([], ""), (["codex", "{oops"], "")):
            rc, out = hook(*args, stdin=stdin)
            self.assertEqual((rc, out), (0, ""), args)
        self.assertEqual(self.rows(), [])
        log = (Path(A.data_dir()) / "logs" / "hook.log").read_text()
        self.assertIn("JSONDecodeError", log)
        # `ws hook` through the engine, too, never fails the agent.
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "hook", "claude"],
                           input="garbage", text=True, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

    def test_a_store_older_than_v4_is_never_migrated_by_a_hook(self):
        self.store.close()
        path = D.default_db_path()
        path.unlink()
        with sqlite3.connect(str(path)) as db:
            db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
                       "applied_at REAL NOT NULL)")
            for v in range(3):
                for stmt in D.MIGRATIONS[v].split(";"):
                    if stmt.strip():
                        db.execute(stmt)
                db.execute("INSERT INTO schema_migrations VALUES (?, 0)", (v + 1,))
        rc, _ = hook("claude", stdin=claude("Stop"))
        self.assertEqual(rc, 0)
        with sqlite3.connect(str(path)) as db:
            self.assertEqual(db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], 3)
        self.assertIn("is v3", (Path(A.data_dir()) / "logs" / "hook.log").read_text())
        self.store = D.Store(path)

    def test_a_launched_run_is_found_by_its_env_and_a_child_session_is_not_it(self):
        t = self.new("demo")[1]["task"]
        r = self.store.add_agent({"id": "claude-run1", "tool": "claude", "task_id": t["id"],
                                  "state": "working", "launched": 1, "brief": "b"})
        hook("claude", stdin=claude("Notification", sid="S1", cwd="/var/empty", message="?"),
             env={"WS_AGENT_RUN": r["id"]})
        got = self.store.agent(r["id"])
        self.assertEqual((got["state"], got["session_id"]), ("waiting", "S1"))
        # Another session carrying the same env (an agent it started) is its own.
        hook("claude", stdin=claude("Stop", sid="S2", cwd="/var/empty"),
             env={"WS_AGENT_RUN": r["id"]})
        self.assertEqual(self.store.agent(r["id"])["state"], "waiting")
        self.assertEqual(len(self.rows()), 2)

    def test_the_hook_is_fast(self):
        # In-process: the work itself, without the interpreter's start.
        A.hook_main(["claude"], stdin=io.StringIO(claude("Stop")))     # makes the store
        times = []
        for i in range(5):
            t0 = time.perf_counter()
            A.hook_main(["claude"], stdin=io.StringIO(claude("Notification", sid=f"x{i}",
                                                             message="?")))
            times.append(time.perf_counter() - t0)
        self.assertLess(statistics.median(times), 0.1, times)
        # The whole call an agent waits for, interpreter included. Generous,
        # since a loaded machine slows every process; typically ~0.09 s.
        walls = []
        for i in range(5):
            t0 = time.perf_counter()
            hook("claude", stdin=claude("Stop", sid=f"w{i}"))
            walls.append(time.perf_counter() - t0)
        self.assertLess(statistics.median(walls), 0.5, walls)


class Installer(unittest.TestCase):
    def setUp(self):
        import tempfile
        import shutil
        self.dir = Path(tempfile.mkdtemp(prefix="ws-hooks-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.settings = self.dir / "claude" / "settings.json"
        self.settings.parent.mkdir()
        self.theirs = {
            "model": "opus",
            "hooks": {
                "Notification": [{"matcher": "", "hooks": [{"type": "command",
                                                            "command": "say done"}]}],
                "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                              "command": "guard-bash"}]}],
            },
            "permissions": {"allow": ["Read"]},
        }
        self.settings.write_text(json.dumps(self.theirs, indent=4) + "\n")
        self.toml = self.dir / "codex" / "config.toml"
        self.toml.parent.mkdir()
        self.toml_text = ('# my codex\nmodel = "gpt-x"\n\n[profiles.fast]\nmodel = "mini"\n'
                          '\n[mcp_servers.docs]\ncommand = "npx"\nargs = ["-y", "docs"]\n')
        self.toml.write_text(self.toml_text)

    def cli(self, *args):
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--color=never",
                            "hooks", *args, "--claude-settings", str(self.settings),
                            "--codex-config", str(self.toml)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           env=dict(os.environ, HOME=str(self.dir)))
        return p.returncode, p.stdout, p.stderr

    def test_install_shows_a_diff_and_writes_nothing_without_yes(self):
        rc, out, err = self.cli("install")
        self.assertEqual(rc, 0, err)
        self.assertIn("+", out)
        self.assertIn("wshook.py", out)
        self.assertIn("Nothing written", out)
        self.assertEqual(json.loads(self.settings.read_text()), self.theirs)
        self.assertEqual(self.toml.read_text(), self.toml_text)
        self.assertEqual(list(self.dir.glob("*/*.ws-backup-*")), [])

    def test_install_merges_backs_up_and_is_idempotent(self):
        rc, out, err = self.cli("install", "--yes")
        self.assertEqual(rc, 0, err + out)
        data = json.loads(self.settings.read_text())
        # Theirs, untouched and first; ours added.
        self.assertEqual(data["hooks"]["Notification"][0], self.theirs["hooks"]["Notification"][0])
        self.assertEqual(data["hooks"]["PreToolUse"], self.theirs["hooks"]["PreToolUse"])
        self.assertEqual(data["model"], "opus")
        self.assertEqual(data["permissions"], self.theirs["permissions"])
        for ev in ("Notification", "Stop", "UserPromptSubmit", "SessionEnd"):
            cmds = [h["command"] for g in data["hooks"][ev] for h in g["hooks"]]
            self.assertEqual(sum("wshook.py" in c for c in cmds), 1, ev)
        self.assertIn("    ", self.settings.read_text())     # their 4-space indent kept
        backups = sorted(self.dir.glob("*/*.ws-backup-*"))
        self.assertEqual(len(backups), 2)
        self.assertEqual(json.loads(backups[0].read_text()) if "json" in backups[0].name
                         else None, self.theirs if "json" in backups[0].name else None)
        text = self.toml.read_text()
        top, rest = text.split("[profiles.fast]", 1)
        self.assertIn("notify = [", top)                      # top level, before any table
        self.assertIn("# my codex\nmodel = \"gpt-x\"\n", top)
        self.assertEqual("[profiles.fast]" + rest, self.toml_text.split("\n\n", 1)[1])
        before = (self.settings.read_text(), text)
        rc, out, _ = self.cli("install", "--yes")
        self.assertIn("already installed", out)
        self.assertEqual((self.settings.read_text(), self.toml.read_text()), before)
        self.assertEqual(len(list(self.dir.glob("*/*.ws-backup-*"))), 2)

    def test_status_and_uninstall_removes_only_ours(self):
        self.cli("install", "--yes")
        rc, out, _ = self.cli("status", "--json")
        st = json.loads(out)
        self.assertTrue(st["claude"]["installed"] and st["claude"]["current"])
        self.assertTrue(st["codex"]["installed"] and st["codex"]["current"])
        rc, out, err = self.cli("uninstall", "--yes")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(self.settings.read_text()), self.theirs)
        self.assertEqual(self.toml.read_text(), self.toml_text)

    def test_codex_with_its_own_notify_is_refused_not_replaced(self):
        mine = 'notify = ["terminal-notifier"]\n' + self.toml_text
        self.toml.write_text(mine)
        rc, out, _ = self.cli("install", "--yes", "--only", "codex")
        self.assertEqual(rc, 1)
        self.assertIn("runs only one", out)
        self.assertEqual(self.toml.read_text(), mine)

    def test_a_moved_engine_updates_only_our_lines(self):
        data = H.claude_merge(self.theirs, True)
        for g in data["hooks"]["Stop"]:
            for h in g["hooks"]:
                h["command"] = "/old/place/wshook.py claude Stop"
        again = H.claude_merge(data, True)
        cmds = [h["command"] for g in again["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(cmds, [H.claude_command("Stop")])
        self.assertEqual(again["hooks"]["PreToolUse"], self.theirs["hooks"]["PreToolUse"])

    def test_no_file_yet_and_a_file_without_tables(self):
        self.settings.unlink()
        self.toml.write_text('model = "x"\n')
        old, new = H.claude_plan(self.settings, True)
        self.assertEqual(old, "")
        self.assertIn("Stop", json.loads(new)["hooks"])
        old, new = H.codex_plan(self.toml, True)
        self.assertTrue(new.startswith('model = "x"\n'))
        self.assertTrue(new.rstrip().endswith("]"))
        self.toml.write_text(new)
        self.assertEqual(H.codex_plan(self.toml, False)[1], 'model = "x"\n')

    def test_invalid_json_is_refused(self):
        self.settings.write_text("{ nope")
        rc, out, _ = self.cli("install", "--yes", "--only", "claude")
        self.assertEqual(rc, 1)
        self.assertIn("not valid JSON", out)
        self.assertEqual(self.settings.read_text(), "{ nope")


@needs_tmux
class Launch(Scratch):
    def setUp(self):
        super().setUp()
        fake = self.tmp / "fake-claude"
        fake.write_text(FAKE_AGENT)
        fake.chmod(0o755)
        self.out = str(self.tmp / "agent")
        os.environ["FAKE_OUT"] = self.out
        os.environ["WS_AGENT_CLAUDE"] = str(fake)
        self.addCleanup(os.environ.pop, "FAKE_OUT", None)
        self.addCleanup(os.environ.pop, "WS_AGENT_CLAUDE", None)
        os.environ.pop("FAKE_EXIT", None)

    def wait_for(self, path, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if os.path.exists(path) and Path(path).read_text():
                return Path(path).read_text()
            time.sleep(0.05)
        self.fail(f"{path} never appeared")

    def task(self, name="demo"):
        rc, res = self.new(name)
        return self.store.task(res["task"]["id"])

    def caps(self, **kw):
        W.write_config_keys(kw)

    def test_start_runs_the_agent_with_its_brief_and_records_its_identity(self):
        t = self.task()
        r = A.start(self.store, t, "claude", "fix the login bug; it's in `auth.py` $HOME")
        self.assertEqual(r["state"], "working", r.get("message"))
        self.assertEqual((r["tmux_session"], r["window"]), (t["session"], "agent"))
        self.assertTrue(r["pid"] and r["pid_started"] and r["command"])
        self.assertEqual(self.wait_for(f"{self.out}.{r['id']}.brief"),
                         "fix the login bug; it's in `auth.py` $HOME")
        self.assertTrue(A.identity_ok(r)[0])
        self.assertIn("agent", self.store.task(t["id"])["windows"])

    def test_reply_types_into_the_agent_literally(self):
        t = self.task()
        r = A.start(self.store, t, "claude", "go")
        self.store.update_agent(r["id"], state="waiting")
        res = A.reply(self.store, self.store.agent(r["id"]), "yes; C-c Enter 'quoted' $X")
        self.assertEqual(res["status"], "sent", res)
        self.assertEqual(self.wait_for(f"{self.out}.{r['id']}.replies"),
                         "yes; C-c Enter 'quoted' $X\n")
        self.assertEqual(self.store.agent(r["id"])["state"], "working")

    def test_reply_to_an_untracked_agent_without_a_pane_is_refused(self):
        r = self.store.add_agent({"id": "claude-x", "tool": "claude", "state": "waiting",
                                  "launched": 0})
        res = A.reply(self.store, r, "hi")
        self.assertEqual(res["status"], "refused")
        self.assertIn("observe-only", res["reason"])

    def test_stop_asks_first_and_checks_identity(self):
        t = self.task()
        r = A.start(self.store, t, "claude", "go")
        res = A.stop(self.store, r, yes=False)
        self.assertEqual(res["status"], "confirm")
        self.assertTrue(A.identity_ok(r)[0])
        # A pid whose start time no longer matches is never signalled.
        forged = dict(r, pid_started="Mon Jan  1 00:00:00 2001")
        self.assertEqual(A.stop(self.store, forged, yes=True)["status"], "gone")
        self.assertTrue(A.identity_ok(r)[0])
        res = A.stop(self.store, r, yes=True)
        self.assertEqual(res["status"], "stopped")
        self.assertFalse(A.identity_ok(r)[0])
        self.assertEqual(self.store.agent(r["id"])["state"], "stopped")

    def test_an_agent_that_exits_non_zero_is_failed(self):
        os.environ["FAKE_EXIT"] = "3"
        self.addCleanup(os.environ.pop, "FAKE_EXIT", None)
        t = self.task()
        r = A.start(self.store, t, "claude", "go")
        self.assertEqual((r["state"], r["exit_status"]), ("failed", 3))

    def test_reconcile_marks_an_ended_window(self):
        t = self.task()
        r = A.start(self.store, t, "claude", "go")
        os.kill(r["pid"], 15)
        deadline = time.time() + 5
        while time.time() < deadline and not A.reconcile(self.store):
            time.sleep(0.1)
        self.assertEqual(self.store.agent(r["id"])["state"], "failed")

    def test_queue_respects_the_cap_and_starts_oldest_first(self):
        self.caps(agent_max_running=1)
        a, b = self.task("one"), self.task("two")
        r1 = A.start(self.store, a, "claude", "first")
        r2 = A.start(self.store, b, "claude", "second")
        time.sleep(0.01)
        r3 = A.start(self.store, a, "claude", "third")
        self.assertEqual([self.store.agent(x["id"])["state"] for x in (r1, r2, r3)],
                         ["working", "queued", "queued"])
        self.assertEqual(A.drain(self.store), [])                # no slot
        # The first finishes its turn (its Stop hook): one slot, the oldest.
        hook("claude", stdin=claude("Stop", sid="S1"), env={"WS_AGENT_RUN": r1["id"]})
        deadline = time.time() + 10
        while time.time() < deadline and self.store.agent(r2["id"])["state"] in ("queued",
                                                                               "starting"):
            time.sleep(0.1)       # the hook spawned `ws agent drain`
        self.assertEqual([self.store.agent(x["id"])["state"] for x in (r1, r2, r3)],
                         ["done", "working", "queued"])
        self.assertEqual(self.wait_for(f"{self.out}.{r2['id']}.brief"), "second")

    def test_claim_never_exceeds_the_cap_under_racing_drains(self):
        t = self.task()
        for i in range(6):
            self.store.add_agent({"id": f"q{i}", "tool": "claude", "task_id": t["id"],
                                  "state": "queued", "launched": 1, "brief": "x",
                                  "queued_at": time.time() + i})
        stores = [D.Store(D.default_db_path()) for _ in range(4)]
        got = []

        def claim(s):
            while True:
                r = s.claim_queued(2)
                if r is None:
                    return
                got.append(r["id"])
        th = [threading.Thread(target=claim, args=(s,)) for s in stores]
        [x.start() for x in th]
        [x.join() for x in th]
        [s.close() for s in stores]
        self.assertEqual(sorted(got), ["q0", "q1"])

    def test_done_cancels_queued_runs(self):
        self.caps(agent_max_running=1)
        a, b = self.task("one"), self.task("two")
        A.start(self.store, a, "claude", "first")
        r2 = A.start(self.store, b, "claude", "second")
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--color=never",
                            "task", "done", b["id"], "--json"], cwd=self.main,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.store.agent(r2["id"])["state"], "stopped")

    def test_stopping_a_queued_run_asks_first(self):
        q = self.store.add_agent({"id": "q1", "tool": "claude", "state": "queued", "launched": 1,
                                  "brief": "x", "queued_at": time.time()})
        res = A.stop(self.store, q, yes=False)
        self.assertEqual((res["status"], res["state"]), ("confirm", "queued"))
        self.assertEqual(self.store.agent("q1")["state"], "queued")
        cli = [sys.executable, os.path.join(HERE, "wtmanager.py"), "--color=never", "agent", "stop", "q1"]
        p = subprocess.run(cli, cwd=self.main, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Would take claude off the queue", p.stdout)
        # The command it suggests must not stop a run that starts first.
        self.assertIn("ws agent stop q1 --yes --if-queued", p.stdout)
        self.assertEqual(self.store.agent("q1")["state"], "queued")
        p = subprocess.run(cli + ["--yes", "--if-queued", "--json"], cwd=self.main,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(json.loads(p.stdout)["status"], "cancelled", p.stderr)
        self.assertEqual(self.store.agent("q1")["state"], "stopped")

    def test_a_queued_run_that_started_meanwhile_is_not_stopped(self):
        r = A.start(self.store, self.task(), "claude", "go")
        # The sheet said "queued"; by the click the agent was running.
        self.assertEqual(A.stop(self.store, r, yes=True, if_queued=True)["status"], "refused")
        # The same, with the row read just before it changed.
        stale = dict(r, state="queued")
        self.assertEqual(A.stop(self.store, stale, yes=True)["status"], "refused")
        self.assertTrue(A.identity_ok(r)[0])
        self.assertNotEqual(self.store.agent(r["id"])["state"], "stopped")

    def test_task_new_with_agent_and_brief_launches_through_the_cli(self):
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--color=never",
                            "task", "new", "demo cli", "--agent", "claude", "--brief",
                            "say hi and stop", "--json"], cwd=self.main,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        res = json.loads(p.stdout)
        step = [s for s in res["result"]["steps"] if s["step"] == "agent"][0]
        self.assertTrue(step["ok"], step)
        self.assertEqual(self.wait_for(f"{self.out}.{step['run']}.brief"), "say hi and stop")


class Cost(Scratch):
    def transcript(self, *msgs):
        p = self.tmp / "t.jsonl"
        with open(p, "a") as fh:
            for mid, model, u in msgs:
                for _ in range(2):       # one reply, logged once per content block
                    fh.write(json.dumps({"type": "assistant", "message": {
                        "id": mid, "role": "assistant", "model": model, "usage": u,
                        "content": [{"type": "text", "text": f"reply {mid}"}]}}) + "\n")
        return str(p)

    def row(self, **kw):
        return self.store.add_agent(dict({"id": "claude-c", "tool": "claude", "state": "done",
                                          "launched": 1}, **kw))

    def test_cost_from_transcript_usage_counted_once_per_reply(self):
        path = self.transcript(("m1", "claude-opus-5-5", {"input_tokens": 1000, "output_tokens": 2000,
                                                          "cache_read_input_tokens": 10000,
                                                          "cache_creation_input_tokens": 4000}))
        r = A.refresh_cost(self.store, self.row(transcript_path=path))
        # 1000*4 + 2000*20 + 10000*0.2 + 4000*4*1.25 = 4000+40000+2000+20000 per 1e6
        self.assertAlmostEqual(r["cost_usd"], 0.066, places=6)
        self.assertEqual((r["cost_known"], r["tokens_in"], r["tokens_out"]), (1, 1000, 2000))
        self.assertEqual(r["message"], "reply m1")
        # Incremental: a new reply adds; reading again adds nothing.
        self.transcript(("m2", "claude-opus-5-5-20261201", {"input_tokens": 1000000}))
        r = A.refresh_cost(self.store, self.store.agent(r["id"]))
        r = A.refresh_cost(self.store, self.store.agent(r["id"]))
        self.assertAlmostEqual(r["cost_usd"], 4.066, places=6)

    def test_an_unpriced_model_is_cost_unknown_never_a_guess(self):
        path = self.transcript(("m1", "claude-mystery-9", {"input_tokens": 5, "output_tokens": 5}))
        r = A.refresh_cost(self.store, self.row(transcript_path=path))
        self.assertEqual(r["cost_known"], 0)
        self.assertEqual(A.cost_text(r), "cost unknown")
        self.assertIn("claude-mystery-9", r["cost_note"])
        # A price in the config makes it known.
        r2 = A.refresh_cost(self.store, self.row(id="claude-d", transcript_path=path),
                            {"agent_prices": {"claude-mystery": [1, 1]}})
        self.assertEqual(r2["cost_known"], 1)

    def test_codex_reports_nothing_so_its_cost_is_unknown_and_caps_never_fire(self):
        W.write_config_keys({"agent_cost_cap_session": 0.01})
        r = A.refresh_cost(self.store, self.row(id="codex-1", tool="codex"))
        self.assertEqual((r["cost_known"], r["capped"]), (0, ""))

    def test_session_cap_marks_capped_and_refuses_replies_without_force(self):
        W.write_config_keys({"agent_cost_cap_session": 0.05})
        path = self.transcript(("m1", "claude-opus-5-5", {"output_tokens": 10000}))   # $0.20
        r = A.refresh_cost(self.store, self.row(transcript_path=path, state="waiting"))
        self.assertIn("$0.05 per-run cost cap", r["capped"])
        self.assertEqual(self.store.agent(r["id"])["state"], "waiting")   # never killed
        res = A.reply(self.store, self.store.agent(r["id"]), "go on")
        self.assertEqual(res["status"], "refused")
        self.assertIn("--force", res["reason"])
        self.assertIn("agent.capped", [e["kind"] for e in self.store.timeline()])

    def test_day_cap_keeps_queued_runs_waiting(self):
        W.write_config_keys({"agent_cost_cap_day": 0.10})
        path = self.transcript(("m1", "claude-opus-5-5", {"output_tokens": 10000}))   # $0.20
        self.row(transcript_path=path)
        self.store.add_agent({"id": "q1", "tool": "claude", "state": "queued", "launched": 1,
                              "brief": "x", "queued_at": time.time()})
        self.assertEqual(A.drain(self.store), [])
        self.assertEqual(self.store.agent("q1")["state"], "queued")
        v = A.view(self.store)
        self.assertTrue(v["day_capped"])
        box = I.build(None, v, [])
        self.assertEqual([i["kind"] for i in box["items"] if i["rank"] == 2], ["agent.day_capped"])


def wt(branch, **kw):
    base = {"repo": "web", "repo_id": "/r/web/.git", "branch": branch, "path": f"/r/wt/{branch}",
            "status": "active", "meaning": "", "folder": None, "pr": None, "pr_unknown": "",
            "age_days": 1, "head_moved": 100}
    base.update(kw)
    return base


def pr(n, author="dev", viewer="dev", **kw):
    base = {"number": n, "state": "OPEN", "author": author, "viewer": viewer, "url":
            f"https://github.com/acme/web/pull/{n}", "distinct_failing": [], "endemic": [],
            "review": "none", "viewer_review_state": "", "review_done": False, "title": "T",
            "head_oid": "abc", "last_commit_at": ""}
    base.update(kw)
    return base


class Ranking(unittest.TestCase):
    def envelope(self):
        return {"worktrees": [
            wt("stale-thing", status="stale", age_days=30, head_moved=1),
            wt("done-thing", folder={"verdict": "safe", "reason": "merged into main"}),
            wt("unknown", pr=pr(9), pr_unknown="rate limited", folder={"verdict": "busy",
                                                                     "reason": "rate limited"}),
            wt("review-back", pr=pr(7, author="pat"),
               folder={"verdict": "busy", "reason": "pushed since your review of PR #7"}),
            wt("review-new", pr=pr(8, author="sam")),
            wt("red", pr=pr(5, distinct_failing=["unit"], endemic=["lint"])),
            wt("endemic-only", pr=pr(6, endemic=["lint"])),
            wt("changes", pr=pr(4, review="CHANGES_REQUESTED")),
        ], "leftovers": [{"kind": "residue", "path": "/r/wt/old", "repo": "web",
                          "reason": "only rebuildable output"},
                         {"kind": "orphan", "path": "/r/wt/x", "repo": "web", "reason": "?"}]}

    def agents(self):
        now = time.time()
        run = {"tool": "claude", "launched": 1, "replyable": True, "cost_text": "$0.10"}
        return {"runs": [
            dict(run, id="a-done", task_id="t1", state="done", message="Finished: tests pass",
                 updated_at=now - 5),
            dict(run, id="a-wait", task_id="t1", state="waiting", message="Allow rm?",
                 updated_at=now - 50),
            dict(run, id="a-fail", task_id="t2", state="failed", exit_status=1, updated_at=now),
            dict(run, id="a-old", task_id=None, launched=0, replyable=False, state="done",
                 cwd="/x", updated_at=now - 86400),
        ], "queued": 0, "day_capped": False}

    def test_items_follow_the_doc_table_exactly(self):
        tasks = [{"id": "t1", "state": "active", "worktree_path": "/r/wt/t1", "base": "main"},
                 {"id": "t2", "state": "active", "worktree_path": "/r/wt/t2", "base": "main"}]
        box = I.build(self.envelope(), self.agents(), tasks)
        got = [(i["rank"], i["kind"]) for i in box["items"]]
        self.assertEqual(got, [
            (1, "agent.waiting"), (2, "agent.failed"), (3, "pr.broken"), (3, "pr.broken"),
            (4, "review.back"), (4, "review.requested"), (5, "agent.finished"),
            (6, "folder.safe"), (6, "leftover.residue"), (7, "pr.unknown"),
            (8, "worktree.stale")])
        titles = " | ".join(i["title"] for i in box["items"])
        self.assertNotIn("#6", titles)            # failing repo-wide only: never "yours"
        self.assertNotIn("#9", titles)            # unknown PR state is not judged
        self.assertEqual(box["needs_you"], 7)
        self.assertEqual(box["top_rank"], 1)
        wait = box["items"][0]
        self.assertEqual(wait["action"]["label"], "Answer")
        self.assertEqual(wait["question"], "Allow rm?")
        for i in box["items"]:
            self.assertTrue(i["action"]["label"])     # one primary action each

    def test_a_finished_task_drops_its_agent_items_and_dismissed_keys_stay_gone(self):
        tasks = [{"id": "t1", "state": "done"}, {"id": "t2", "state": "active"}]
        box = I.build(None, self.agents(), tasks)
        self.assertEqual([i["run_id"] for i in box["items"]], ["a-fail"])
        key = box["items"][0]["key"]
        self.assertEqual(I.build(None, self.agents(), tasks, dismissed=[key])["items"], [])

    def test_an_unreplyable_waiting_agent_says_observe_only(self):
        a = {"runs": [{"id": "u", "tool": "codex", "task_id": None, "state": "waiting",
                       "launched": 0, "replyable": False, "cwd": "/x", "updated_at": time.time(),
                       "message": "?"}]}
        [i] = I.build(None, a, [])["items"]
        self.assertIn("observe-only", i["detail"])
        self.assertNotEqual(i["action"]["label"], "Answer")


class QuickInbox(Scratch):
    """`ws inbox --quick` with no daemon ranks against the engine's last saved answer."""

    def test_quick_uses_the_saved_envelope(self):
        cache = Path(os.environ["XDG_CACHE_HOME"]) / "wt-manager"
        cache.mkdir(parents=True, exist_ok=True)
        env = {"generated_at": time.time() - 3600, "worktrees": [],
               "leftovers": [{"kind": "residue", "path": "/r/wt/old", "repo": "web",
                              "reason": "only rebuildable output"}]}
        (cache / "last-envelope.json").write_text(json.dumps(env))
        started = time.time()
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--color=never",
                            "--json", "inbox", "--quick"], cwd=self.main,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        # Quick means no engine pass: well under a repo scan.
        self.assertLess(time.time() - started, 5)
        box = json.loads(p.stdout)
        self.assertTrue(box["engine"])
        self.assertEqual([i["kind"] for i in box["items"]], ["leftover.residue"])
        # Text form says how old the answer is.
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--color=never",
                            "inbox", "--quick"], cwd=self.main,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertIn("min ago", p.stdout)


class DaemonEvents(Scratch):
    def setUp(self):
        super().setUp()
        self.d = D.Daemon(socket_path=D.default_socket_path(), db_path=D.default_db_path(),
                          engine_cmd=[sys.executable, "-c", "print('{}')"])
        self.d.watch_interval = 1.0
        self.d.session_interval = 30
        self.d.bind()
        th = threading.Thread(target=self.d.serve, kwargs={"clock": False}, daemon=True)
        th.start()
        self.addCleanup(th.join, 5)
        self.addCleanup(self.d.stop)

    def subscribe(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(D.default_socket_path()))
        s.sendall(b'{"jsonrpc":"2.0","id":1,"method":"subscribe"}\n')
        f = s.makefile("rb")
        json.loads(f.readline())
        events = []

        def read():
            for raw in f:
                msg = json.loads(raw)
                if msg.get("method") == "event":
                    events.append((time.perf_counter(), msg["params"]["name"], msg["params"]["data"]))
        threading.Thread(target=read, daemon=True).start()
        self.addCleanup(s.close)
        return events

    def test_agent_waiting_reaches_subscribers_within_2_seconds(self):
        events = self.subscribe()
        time.sleep(0.3)
        t0 = time.perf_counter()
        rc, _ = hook("claude", stdin=claude("Notification", message="Allow git push?"))
        self.assertEqual(rc, 0)
        deadline = time.time() + 3
        got = None
        while time.time() < deadline and got is None:
            got = next((e for e in events if e[1] == "agent.changed"
                        and e[2]["state"] == "waiting"), None)
            time.sleep(0.01)
        self.assertIsNotNone(got, events)
        self.assertLess(got[0] - t0, 2.0)
        # The poke makes it immediate, not the 1 s watch.
        self.assertLess(got[0] - t0, 0.9)
        time.sleep(0.2)
        box = [e for e in events if e[1] == "inbox.changed"]
        self.assertTrue(box)
        self.assertEqual(box[-1][2]["items"][0]["kind"], "agent.waiting")
        res = D.request("inbox")
        self.assertEqual(res["needs_you"], 1)
        D.request("inbox.dismiss", {"key": res["items"][0]["key"]})
        self.assertEqual(D.request("inbox")["items"], [])

    def test_without_a_poke_the_watch_still_delivers(self):
        events = self.subscribe()
        time.sleep(0.3)
        t0 = time.perf_counter()
        hook("claude", stdin=claude("Stop"), env={"WS_SOCKET": "/nonexistent/sock"})
        deadline = time.time() + 3
        while time.time() < deadline and not any(e[1] == "agent.changed" for e in events):
            time.sleep(0.02)
        got = [e for e in events if e[1] == "agent.changed"]
        self.assertTrue(got)
        self.assertLess(got[0][0] - t0, 2.0)


if __name__ == "__main__":
    unittest.main()
