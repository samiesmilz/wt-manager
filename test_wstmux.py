"""M4: tasks in tmux sessions, on a tmux server of their own.

Every test runs against a scratch tmux socket (`WS_TMUX_SOCKET`) and kills
that server in teardown; none of them ever names `work-station` or the
default server a person's own `tmux` uses. Tests that need tmux skip cleanly
when it is not installed; the no-tmux path is tested by pointing `WS_TMUX`
at nothing.
"""
import io
import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import wtmanager as W  # noqa: E402
import wsdaemon as D  # noqa: E402
import wstask as T  # noqa: E402
import wstmux as X  # noqa: E402
from test_wstask import Scratch, free_port_pair, kill_tmux_server, run  # noqa: E402

T.bind(W)
HAVE_TMUX = X.binary() is not None
needs_tmux = unittest.skipUnless(HAVE_TMUX, "tmux is not installed")


class Naming(unittest.TestCase):
    def test_session_names_are_tmux_safe_and_prefixed(self):
        self.assertEqual(X.session_name("demo"), "ws-demo")
        self.assertEqual(X.session_name("review-812-2"), "ws-review-812-2")
        self.assertEqual(X.session_name("a.b:c"), "ws-a-b-c")     # . and : split targets
        self.assertEqual(X.session_name("=x"), "ws-x")             # = means "exact" to tmux
        self.assertEqual(X.task_of("ws-demo"), "demo")
        self.assertIsNone(X.task_of("main"))

    def test_window_names_come_from_the_program(self):
        self.assertEqual(X.window_name("/usr/bin/make test"), "make")
        self.assertEqual(X.window_name("pnpm"), "pnpm")
        self.assertEqual(X.window_name(""), "sh")

    def test_the_default_socket_is_ours_and_overridable(self):
        old = os.environ.pop("WS_TMUX_SOCKET", None)
        try:
            self.assertEqual(X.socket_name(), X.SOCKET)
            self.assertEqual(X.Tmux(path="/bin/tmux").argv("ls")[:3], ["/bin/tmux", "-L", X.SOCKET])
            os.environ["WS_TMUX_SOCKET"] = "scratch"
            self.assertEqual(X.socket_name(), "scratch")
        finally:
            os.environ.pop("WS_TMUX_SOCKET", None)
            if old is not None:
                os.environ["WS_TMUX_SOCKET"] = old

    def test_describe_joins_sessions_to_tasks(self):
        snap = {"ws-demo": {"name": "ws-demo", "attached": False, "windows": []},
                "scratchpad": {"name": "scratchpad", "attached": True, "windows": []}}
        tasks = [{"id": "demo", "session": "ws-demo", "session_state": "running"},
                 {"id": "lost", "session": "ws-lost", "session_state": "running"},
                 {"id": "fin", "session": "ws-fin", "session_state": "ended"}]
        d = X.describe(snap, tasks)
        self.assertEqual([s["task_id"] for s in d["sessions"]], [None, "demo"])
        self.assertEqual(d["vanished"], ["lost"], "only a running one can vanish")
        self.assertEqual(d["strays"], ["scratchpad"])
        self.assertFalse(X.describe(None, tasks)["available"])


@needs_tmux
class DedicatedSocket(Scratch):
    def test_sessions_on_one_socket_are_invisible_on_another(self):
        mine = X.Tmux()
        self.assertEqual(mine.socket, self.tmux_socket)
        mine.new_session("ws-iso", str(self.main), dict(os.environ), {})
        self.assertTrue(mine.has("ws-iso"))
        other = X.Tmux(socket=self.tmux_socket + "-other")
        self.addCleanup(kill_tmux_server, other.socket)
        self.assertFalse(other.has("ws-iso"))
        self.assertEqual(other.snapshot(), {}, "asking an absent server is an answer, and starts none")
        self.assertFalse(os.path.exists(f"/tmp/tmux-{os.getuid()}/{other.socket}")
                         and other.run("ls").returncode == 0)

    def test_exact_targets_never_match_by_prefix(self):
        tm = X.Tmux()
        tm.new_session("ws-demo-2", str(self.main), dict(os.environ), {})
        self.assertFalse(tm.has("ws-demo"), "tmux would match ws-demo-2 by prefix without =")
        self.assertFalse(tm.kill_session("ws-demo"))
        self.assertTrue(tm.has("ws-demo-2"))

    def test_a_window_logs_its_first_line_and_stays_after_exiting(self):
        tm = X.Tmux()
        tm.new_session("ws-log", str(self.main), dict(os.environ), {"WS_TASK": "log"})
        log = self.tmp / "w.log"
        tm.new_window("ws-log", "quick", str(self.main),
                      ["/bin/sh", "-c", 'echo "first $WS_TASK"; exit 3'], log=str(log), keep=True)
        deadline = time.time() + 5
        while time.time() < deadline:
            w = [w for w in tm.snapshot()["ws-log"]["windows"] if w["name"] == "quick"]
            if w and w[0]["dead"]:
                break
            time.sleep(0.05)
        self.assertTrue(w[0]["dead"])
        self.assertEqual(w[0]["exit_status"], 3)
        time.sleep(0.2)
        self.assertIn("first log", log.read_text())


class Cli(Scratch):
    def ws(self, *args, env=None):
        p = subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"), "--color=never",
                            *args], cwd=self.main, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, env=dict(os.environ, **(env or {})))
        return p.returncode, p.stdout, p.stderr

    def recipe(self):
        p = free_port_pair()
        (self.main / ".wt.toml").write_text(
            f'dev = "{sys.executable} -m http.server $PORT --bind 127.0.0.1"\n'
            f'ports = "{p}-{p + 1}"\n')
        self.commit("recipe")
        run("git", "push", "-q", "origin", "main", cwd=self.main)
        return p


@needs_tmux
class ServeInTmux(Cli):
    def test_the_server_runs_in_the_tasks_server_window_with_its_identity(self):
        self.recipe()
        rc, out, err = self.ws("task", "new", "demo", "--serve", "--json")
        self.assertEqual(rc, 0, err + out)
        res = json.loads(out)
        task, port = res["task"], res["result"]["port"]
        self.assertEqual((task["session"], task["session_socket"], task["session_state"]),
                         ("ws-demo", self.tmux_socket, "running"))
        self.assertEqual(task["windows"], ["shell", "server"])
        snap = X.Tmux().snapshot()
        wins = {w["name"]: w for w in snap["ws-demo"]["windows"]}
        self.assertEqual(wins["server"]["pid"], task["server_pid"], "the pane is the server")
        # The identity is the process as it settled, not a launcher it passed through.
        p = W.process_table([task["server_pid"]])[task["server_pid"]]
        self.assertEqual((p.command, p.started), (task["server_command"], task["server_started"]))
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
        kinds = [e["kind"] for e in reversed(self.store.timeline(task["id"]))]
        for k in ("session.started", "window.added", "server.started"):
            self.assertIn(k, kinds)
        # Its cwd is the worktree, and PORT/WS_TASK reach the shell window too.
        rc, out, _ = self.ws("task", "sh", "demo", "--", "sh", "-c", 'echo "$WS_TASK:$PORT" > env.txt')
        self.assertEqual(rc, 0, out)
        deadline = time.time() + 5
        envf = os.path.join(task["worktree_path"], "env.txt")
        while time.time() < deadline and not os.path.exists(envf):
            time.sleep(0.05)
        self.assertEqual(Path(envf).read_text().strip(), f"demo:{port}")
        # The log has the server's own output, through pipe-pane.
        with socket.create_connection(("127.0.0.1", port), timeout=2) as c:
            c.sendall(b"GET / HTTP/1.0\r\n\r\n")
            c.recv(100)
        time.sleep(0.5)
        rc, out, _ = self.ws("task", "logs", "demo")
        self.assertIn("Serving HTTP", out)
        rc, out, _ = self.ws("task", "ls", "--json")
        row = json.loads(out)[0]
        self.assertEqual((row["server"], row["session_alive"]), ("running", True))

        rc, out, err = self.ws("task", "done", "demo", "--json")
        self.assertEqual(rc, 0, err + out)
        done = json.loads(out)
        self.assertEqual(done["server"]["status"], "stopped")
        self.assertEqual(done["session"]["status"], "ended")
        self.assertFalse(X.Tmux().has("ws-demo"))
        self.assertEqual(self.store.task("demo")["session_state"], "ended")

    def test_done_kills_only_its_own_session(self):
        rc, out, err = self.ws("task", "new", "demo", "--no-install", "--json")
        self.assertEqual(rc, 0, err)
        rc, out, err = self.ws("task", "new", "demo", "--no-install", "--json")   # demo-2
        self.assertEqual(json.loads(out)["task"]["session"], "ws-demo-2")
        tm = X.Tmux()
        tm.new_session("scratchpad", str(self.tmp), dict(os.environ), {})      # someone's own
        rc, out, err = self.ws("task", "done", "demo", "--json")
        self.assertEqual(json.loads(out)["session"]["status"], "ended", err)
        self.assertFalse(tm.has("ws-demo"))
        self.assertTrue(tm.has("ws-demo-2"))
        self.assertTrue(tm.has("scratchpad"))

    def test_done_keeps_a_session_still_running_something_unless_told(self):
        rc, out, err = self.ws("task", "new", "busy", "--no-install", "--json")
        rc, out, err = self.ws("task", "sh", "busy", "--", "sleep", "60")
        self.assertEqual(rc, 0, err)
        time.sleep(0.3)
        rc, out, err = self.ws("task", "done", "busy", "--json")
        ses = json.loads(out)["session"]
        self.assertEqual(ses["status"], "kept")
        self.assertEqual(ses["busy"], ["sleep (sleep)"])
        self.assertTrue(X.Tmux().has("ws-busy"))
        rc, out, err = self.ws("task", "done", "busy", "--kill-session", "--json")
        self.assertEqual(json.loads(out)["session"]["status"], "ended")
        self.assertFalse(X.Tmux().has("ws-busy"))

    def test_a_reused_server_pid_keeps_the_session(self):
        """A server whose identity no longer matches is not signalled, and its
        session is not hung up around that decision either."""
        rc, out, err = self.ws("task", "new", "odd", "--no-install", "--json")
        self.store.update_task("odd", server_pid=os.getpid(), server_started="Mon Jan  1 00:00:00 2024",
                               server_command="node")
        X.Tmux().new_window("ws-odd", "server", str(self.main), ["sleep", "60"])
        time.sleep(0.2)
        rc, out, err = self.ws("task", "done", "odd", "--json")
        res = json.loads(out)
        self.assertEqual(res["server"]["status"], "gone")
        self.assertEqual(res["session"]["status"], "kept", "the live server window counts as busy")

    def test_attach_and_open_name_the_dedicated_socket_and_remake_a_lost_session(self):
        rc, out, err = self.ws("task", "new", "demo", "--no-install", "--json")
        rc, out, _ = self.ws("task", "attach", "demo", "--print")
        self.assertIn(f"'-L' '{self.tmux_socket}' 'attach-session' '-t' '=ws-demo'", out)
        X.Tmux().kill_session("ws-demo")
        rc, out, err = self.ws("task", "open", "demo", "--print", "--json",
                               "--terminal", "dev.warp.Warp-Stable")
        res = json.loads(out)
        self.assertTrue(res["remade"])
        self.assertTrue(X.Tmux().has("ws-demo"))
        self.assertEqual(res["terminal"], "com.apple.Terminal")
        self.assertIn("Warp", res["note"])
        self.assertTrue(res["command"].startswith("unset TMUX; "))
        kinds = [e["kind"] for e in self.store.timeline("demo")]
        self.assertIn("session.remade", kinds)

    def test_the_attach_command_survives_zsh(self):
        """zsh expands a bare `=word` to a command's path; the target is
        `=ws-<task>`, so an unquoted one fails in the default macOS shell."""
        zsh = "/bin/zsh"
        if not os.path.exists(zsh):
            self.skipTest("no zsh")
        rc, out, err = self.ws("task", "new", "demo", "--no-install", "--json")
        rc, out, _ = self.ws("task", "open", "demo", "--print", "--json")
        cmd = json.loads(out)["command"].replace("attach-session", "has-session")
        p = subprocess.run([zsh, "-f", "-c", cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_the_terminal_script_quotes_what_it_runs(self):
        s = T.open_script('tmux attach -t "=ws-a" \\ x')
        self.assertIn('do script "tmux attach -t \\"=ws-a\\" \\\\ x"', s)

    def test_running_page_names_the_task_and_shows_a_session_without_servers(self):
        rc, out, err = self.ws("task", "new", "quiet", "--no-install", "--json")
        wt = json.loads(out)["task"]["worktree_path"]
        rc, out, err = self.ws("--json", "ports", "--here")
        rows = {w["path"]: w for w in json.loads(out)["worktrees"]}
        row = rows[os.path.realpath(wt)] if os.path.realpath(wt) in rows else rows[wt]
        self.assertEqual(row["servers"], [])
        self.assertEqual((row["task"]["id"], row["task"]["session_alive"]), ("quiet", True))


class NoTmux(Cli):
    """`WS_TMUX` pointing at nothing is a machine without tmux."""

    def test_new_still_works_without_serve_and_says_so(self):
        rc, out, err = self.ws("task", "new", "plain", "--no-install", env={"WS_TMUX": ""})
        self.assertEqual(rc, 0, err + out)
        self.assertIn("tmux not found — `brew install tmux`", out)
        t = self.store.task("plain")
        self.assertEqual((t["session"], t["session_state"]), (None, ""))

    def test_serve_is_refused_before_anything_never_run_unmanaged(self):
        self.recipe()
        rc, out, err = self.ws("task", "new", "srv", "--serve", env={"WS_TMUX": ""})
        self.assertEqual(rc, 2)
        self.assertIn("tmux not found — `brew install tmux`", err)
        self.assertFalse((self.tmp / "web-wt").exists())
        self.assertEqual(self.store.tasks(), [])

    def test_session_commands_say_how_to_get_tmux(self):
        self.ws("task", "new", "plain", "--no-install", env={"WS_TMUX": ""})
        for args in (("attach", "plain"), ("open", "plain", "--print"), ("sh", "plain", "--", "ls")):
            rc, out, err = self.ws("task", *args, env={"WS_TMUX": ""})
            self.assertEqual(rc, 2, args)
            self.assertIn("brew install tmux", err, args)
        rc, out, err = self.ws("task", "done", "plain", "--json", env={"WS_TMUX": ""})
        self.assertEqual(rc, 0, err)


@needs_tmux
class DaemonSessions(Scratch):
    def daemon(self):
        d = D.Daemon(socket_path=self.tmp / "d.sock", db_path=D.default_db_path(),
                     engine_cmd=[sys.executable, "-c", "print('{}')"])
        d.watch_interval = 0.05
        d.session_interval = 0.1
        return d

    def test_reconcile_marks_vanished_sessions_and_never_kills_strays(self):
        tm = X.Tmux()
        tm.new_session("ws-alive", str(self.main), dict(os.environ), {})
        tm.new_session("someones-own", str(self.main), dict(os.environ), {})
        for tid in ("alive", "lost"):
            self.store.add_task({"id": tid, "title": tid, "repo": "web",
                                 "worktree_path": str(self.main), "session": f"ws-{tid}",
                                 "session_socket": self.tmux_socket, "session_state": "running"})
        self.store.add_task({"id": "fin", "title": "fin", "repo": "web", "session": "ws-fin",
                             "session_socket": self.tmux_socket, "session_state": "ended"})
        d = self.daemon()
        self.addCleanup(d.store.close)
        d.check_sessions()                        # what `serve` does first: the reconcile
        self.assertEqual(self.store.task("lost")["session_state"], "vanished")
        self.assertEqual(self.store.task("alive")["session_state"], "running")
        self.assertEqual(self.store.task("fin")["session_state"], "ended")
        self.assertTrue(tm.has("someones-own"), "a stray is reported, never killed")
        s = d.sessions()
        self.assertEqual(s["strays"], [f"{self.tmux_socket}:someones-own"])
        self.assertEqual({x["name"]: x["task_id"] for x in s["sessions"]},
                         {"ws-alive": "alive", "someones-own": None})
        self.assertIn("session.vanished", [e["kind"] for e in self.store.timeline("lost")])

    def test_vanished_never_overwrites_a_done_that_ended_it(self):
        self.store.add_task({"id": "x", "title": "x", "repo": "web", "session": "ws-x",
                             "session_socket": self.tmux_socket, "session_state": "running"})
        self.store.update_task("x", session_state="ended")      # `done`, from its connection
        self.assertFalse(self.store.mark_session("x", "vanished", only_from="running"))
        self.assertEqual(self.store.task("x")["session_state"], "ended")

    def test_sessions_method_and_session_changed_events(self):
        tm = X.Tmux()
        d = self.daemon()
        d.bind()
        th = threading.Thread(target=d.serve, kwargs={"clock": False}, daemon=True)
        th.start()
        self.addCleanup(d.stop)
        time.sleep(0.3)
        sock = D.connect(self.tmp / "d.sock", timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b'{"jsonrpc":"2.0","id":1,"method":"subscribe"}\n')
        f = sock.makefile("rb")
        json.loads(f.readline())

        def next_session_event():
            while True:
                msg = json.loads(f.readline())
                if msg.get("params", {}).get("name") == "session.changed":
                    return msg["params"]["data"]

        self.store.add_task({"id": "demo", "title": "Demo", "repo": "web",
                             "worktree_path": str(self.main), "session": "ws-demo",
                             "session_socket": self.tmux_socket, "session_state": "starting"})
        tm.new_session("ws-demo", str(self.main), dict(os.environ), {})
        self.store.update_task("demo", session_state="running")
        ev = next_session_event()
        self.assertEqual((ev["name"], ev["task_id"], ev["alive"]), ("ws-demo", "demo", True))
        tm.new_window("ws-demo", "server", str(self.main), ["sleep", "30"])
        ev = next_session_event()
        self.assertEqual([w["name"] for w in ev["windows"]], ["shell", "server"])
        got = D.request("sessions", path=self.tmp / "d.sock")
        self.assertTrue(got["available"])
        self.assertEqual([s["name"] for s in got["sessions"]], ["ws-demo"])
        tm.kill_session("ws-demo")
        ev = next_session_event()
        self.assertEqual((ev["name"], ev["alive"]), ("ws-demo", False))
        deadline = time.time() + 3
        while time.time() < deadline and self.store.task("demo")["session_state"] != "vanished":
            time.sleep(0.05)
        self.assertEqual(self.store.task("demo")["session_state"], "vanished")

    def test_sessions_survive_the_daemon_and_the_cli_that_made_them(self):
        """Principle 5 at the smallest scale: the process that started a
        session exits, a daemon comes and goes, the session is still there."""
        p = subprocess.run([sys.executable, "-c",
                            "import wstmux, os; wstmux.Tmux().new_session('ws-keep', '/tmp', "
                            "dict(os.environ), {})"], cwd=HERE)
        self.assertEqual(p.returncode, 0)
        d = self.daemon()
        d.bind()
        th = threading.Thread(target=d.serve, kwargs={"clock": False}, daemon=True)
        th.start()
        time.sleep(0.3)
        d.stop()
        th.join(5)
        self.assertTrue(X.Tmux().has("ws-keep"))


if __name__ == "__main__":
    unittest.main()
