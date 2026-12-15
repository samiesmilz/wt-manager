"""The daemon: its store, its socket, its event stream, and life without it.

The engine is replaced by a tiny stand-in script so these run in well under a
second each and never read a real repo. The one place the real engine runs is
the daemon-absent CLI check, which is the promise that matters most: nothing
the terminal does depends on the daemon being up.
"""
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import wsdaemon as D  # noqa: E402

FAKE_ENGINE = textwrap.dedent('''
    import json, os, sys
    state = os.environ["FAKE_STATE"]
    if os.path.exists(state + ".fail"):
        print("boom", file=sys.stderr); sys.exit(2)
    n = open(state).read().strip() if os.path.exists(state) else "0"
    with open(state + ".calls", "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\\n")
    print("wt-progress 1 2 reading", file=sys.stderr, flush=True)
    env = {"version": 1, "generated_at": __import__("time").time(),
           "counts": {"active": int(n)}, "reclaim_kb": 7, "worktrees": [],
           "measured_disk": "--no-size" not in sys.argv}
    if "--measure" in sys.argv:
        env["measured_paths"] = [sys.argv[sys.argv.index("--measure") + 1]]
    print(json.dumps(env))
''')


def short_tmp(test):
    # A Unix socket path is capped at 104 bytes; macOS's per-user temp dir
    # alone uses half of that.
    d = tempfile.mkdtemp(prefix="ws-", dir="/tmp")
    test.addCleanup(shutil.rmtree, d, True)
    return Path(d)


class StoreMigrations(unittest.TestCase):
    def setUp(self):
        self.dir = short_tmp(self)

    def test_empty_file_becomes_current(self):
        s = D.Store(self.dir / "ws.db")
        self.addCleanup(s.close)
        self.assertEqual(s.version, len(D.MIGRATIONS))
        self.assertEqual(s.version, 5)
        for t in ("schema_migrations", "tasks", "timeline", "seen_events", "port_leases"):
            self.assertIn(t, s.tables())

    def test_a_v1_store_upgrades_and_keeps_its_rows(self):
        """The owner's live ws.db is v1: its rows must survive the v2 columns."""
        path = self.dir / "ws.db"
        with sqlite3.connect(str(path)) as db:
            db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
                       "applied_at REAL NOT NULL)")
            for stmt in D.MIGRATIONS[0].split(";"):
                if stmt.strip():
                    db.execute(stmt)
            db.execute("INSERT INTO schema_migrations VALUES (1, 0)")
            db.execute("INSERT INTO tasks (id, title, created_at, updated_at) "
                       "VALUES ('old', 'Made by hand', 1, 1)")
            db.execute("INSERT INTO timeline (at, kind) VALUES (1, 'daemon.started')")
        s = D.Store(path)
        self.addCleanup(s.close)
        self.assertEqual(s.version, 5)
        t = s.task("old")
        self.assertEqual((t["title"], t["state"], t["port"]), ("Made by hand", "active", None))
        self.assertEqual((t["session"], t["session_state"], t["windows"]), (None, "", []))
        self.assertEqual((t["pr_number"], t["pr_url"], t["pr_state"], t["pr"]), (None, "", "", {}))
        self.assertEqual(s.timeline()[0]["kind"], "daemon.started")

    def test_reopening_applies_nothing_twice(self):
        D.Store(self.dir / "ws.db").close()
        s = D.Store(self.dir / "ws.db")
        self.addCleanup(s.close)
        self.assertEqual(s.migrate(), 5)
        with sqlite3.connect(str(self.dir / "ws.db")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 5)

    def test_data_survives_reopen(self):
        s = D.Store(self.dir / "ws.db")
        s.record("daemon.started", {"pid": 1})
        self.assertTrue(s.mark_seen("pr:acme/web#431:merged"))
        self.assertFalse(s.mark_seen("pr:acme/web#431:merged"))
        s.close()
        s = D.Store(self.dir / "ws.db")
        self.addCleanup(s.close)
        self.assertEqual(s.timeline()[0]["kind"], "daemon.started")
        self.assertFalse(s.mark_seen("pr:acme/web#431:merged"))

    def test_a_newer_schema_is_refused_not_guessed_at(self):
        D.Store(self.dir / "ws.db").close()
        with sqlite3.connect(str(self.dir / "ws.db")) as db:
            db.execute("INSERT INTO schema_migrations VALUES (99, 0)")
        with self.assertRaises(RuntimeError):
            D.Store(self.dir / "ws.db")


class AgentArgs(unittest.TestCase):
    """The socket is a read path: only `agent`'s own flags get through."""

    def test_counts_pass(self):
        self.assertEqual(D.agent_args({}), ["--no-size"])
        self.assertEqual(D.agent_args({"reclaim_kb": 12, "measure": ["/a"]}),
                         ["--no-size", "--reclaim-kb", "12", "--measure", "/a"])

    def test_disk_pass(self):
        self.assertEqual(D.agent_args({"measure_disk": True}), [])

    def test_anything_else_is_refused(self):
        for bad in (["reap", "--yes"], {"reclaim_kb": "1; rm"}, {"reclaim_kb": -1},
                    {"measure": "/a"}, {"measure": [""]}, "agent"):
            with self.assertRaises(D.RpcError, msg=bad):
                D.agent_args(bad)


class Running(unittest.TestCase):
    """A real daemon on a temp socket, driving the stand-in engine."""

    def setUp(self):
        self.dir = short_tmp(self)
        self.state = self.dir / "state"
        self.state.write_text("1")
        engine = self.dir / "engine.py"
        engine.write_text(FAKE_ENGINE)
        os.environ["FAKE_STATE"] = str(self.state)
        self.addCleanup(os.environ.pop, "FAKE_STATE", None)
        self.sock = self.dir / "ws.sock"
        self.d = D.Daemon(socket_path=self.sock, db_path=self.dir / "ws.db",
                          interval=3600, engine_cmd=[sys.executable, str(engine)],
                          version="test")
        self.d.bind()
        self.t = threading.Thread(target=self.d.serve, kwargs={"clock": False}, daemon=True)
        self.t.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.d.stop()
        self.t.join(5)

    def call(self, method, params=None):
        return D.request(method, params, path=self.sock, timeout=10)

    def subscribe(self):
        s = D.connect(self.sock, timeout=10)
        self.addCleanup(s.close)
        s.sendall(b'{"jsonrpc":"2.0","id":1,"method":"subscribe"}\n')
        f = s.makefile("rb")
        first = json.loads(f.readline())
        self.assertTrue(first["result"]["subscribed"])
        # Subscribed is only true once the server has added us; wait for that
        # rather than racing the next refresh.
        deadline = time.time() + 5
        while self.d.subscriber_count < 1 and time.time() < deadline:
            time.sleep(0.01)
        return f, first

    def events(self, f, until):
        # `inbox.changed` rides its own clock (the agent watch) and is tested
        # in test_wsagent; these tests are about the envelope.
        got = []
        while True:
            msg = json.loads(f.readline())
            if msg.get("method") == "event":
                if msg["params"]["name"] == "inbox.changed" and until != "inbox.changed":
                    continue
                got.append(msg["params"])
                if msg["params"]["name"] == until:
                    return got

    def test_ping_and_status(self):
        r = self.call("ping")
        self.assertTrue(r["pong"])
        self.assertEqual(r["protocol"], D.PROTOCOL)
        st = self.call("status")
        self.assertEqual(st["schema"], len(D.MIGRATIONS))
        self.assertEqual(st["socket"], str(self.sock))

    def test_socket_is_the_users_alone(self):
        self.assertEqual(os.stat(self.sock).st_mode & 0o077, 0)

    def test_agent_returns_the_envelope_and_forwards_progress(self):
        s = D.connect(self.sock, timeout=10)
        self.addCleanup(s.close)
        s.sendall(b'{"jsonrpc":"2.0","id":5,"method":"agent","params":{}}\n')
        f = s.makefile("rb")
        progress, result = [], None
        while result is None:
            msg = json.loads(f.readline())
            if msg.get("method") == "progress":
                progress.append(msg["params"]["line"])
            elif msg.get("id") == 5:
                result = msg["result"]
        self.assertEqual(result["counts"], {"active": 1})
        self.assertEqual(progress, ["wt-progress 1 2 reading"])
        calls = (self.dir / "state.calls").read_text().splitlines()
        self.assertEqual(calls, ["--color=never --progress agent --no-size"])

    def test_subscriber_gets_a_pushed_change(self):
        f, _ = self.subscribe()
        self.d.refresh(reason="test")
        evs = self.events(f, "refresh.done")
        self.assertEqual([e["name"] for e in evs], ["envelope.changed", "refresh.done"])
        self.assertEqual(evs[0]["data"]["counts"], {"active": 1})
        # Same answer again: no change event, only the refresh.
        self.d.refresh(reason="test")
        self.assertEqual([e["name"] for e in self.events(f, "refresh.done")], ["refresh.done"])
        # The world moved: pushed again.
        self.state.write_text("4")
        self.d.refresh(reason="test")
        evs = self.events(f, "refresh.done")
        self.assertEqual(evs[0]["name"], "envelope.changed")
        self.assertEqual(evs[0]["data"]["counts"], {"active": 4})

    def test_a_new_subscriber_gets_the_current_state_at_once(self):
        self.d.refresh(reason="test")
        _, first = self.subscribe()
        self.assertEqual(first["result"]["envelope"]["counts"], {"active": 1})

    def test_reclaim_carries_into_the_next_counts_pass(self):
        self.d.refresh(reason="test")
        self.d.refresh(reason="test")
        calls = (self.dir / "state.calls").read_text().splitlines()
        self.assertEqual(calls[-1], "--color=never --progress agent --no-size --reclaim-kb 7")

    def test_a_partial_measure_is_answered_but_not_pushed(self):
        f, _ = self.subscribe()
        r = self.call("agent", {"measure": ["/tmp/acme-web"]})
        self.assertEqual(r["measured_paths"], ["/tmp/acme-web"])
        self.assertEqual([e["name"] for e in self.events(f, "refresh.done")], ["refresh.done"])
        self.assertIsNone(self.d.last_envelope)

    def test_a_failing_engine_is_reported_not_swallowed(self):
        f, _ = self.subscribe()
        (self.dir / "state.fail").write_text("")
        with self.assertRaises(D.RpcError) as cm:
            self.call("agent")
        self.assertIn("boom", cm.exception.message)
        ev = self.events(f, "refresh.done")[-1]["data"]
        self.assertFalse(ev["ok"])

    def test_destructive_requests_are_refused(self):
        with self.assertRaises(D.RpcError):
            self.call("agent", ["reap", "--yes"])
        with self.assertRaises(D.RpcError):
            self.call("reap")
        self.assertFalse((self.dir / "state.calls").exists())

    def test_garbage_gets_an_error_and_the_connection_survives(self):
        s = D.connect(self.sock, timeout=10)
        self.addCleanup(s.close)
        s.sendall(b"not json\n" + b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        f = s.makefile("rb")
        self.assertEqual(json.loads(f.readline())["error"]["code"], -32700)
        self.assertTrue(json.loads(f.readline())["result"]["pong"])

    def test_a_closed_subscriber_is_dropped(self):
        f, _ = self.subscribe()
        f.close()
        for s in list(self.d._subs):
            s.wfile.close()
        self.d.refresh(reason="test")
        self.assertEqual(self.d.subscriber_count, 0)

    def test_a_second_daemon_is_refused(self):
        other = D.Daemon(socket_path=self.sock, db_path=self.dir / "ws2.db")
        self.addCleanup(other.store.close)
        with self.assertRaises(RuntimeError):
            other.bind()

    def test_shutdown_removes_the_socket(self):
        self.call("shutdown")
        self.t.join(5)
        self.assertFalse(self.t.is_alive())
        self.assertFalse(self.sock.exists())
        self.assertFalse(D.is_running(self.sock))


class StaleSocket(unittest.TestCase):
    def test_a_dead_daemons_socket_file_is_replaced(self):
        d = short_tmp(self)
        path = d / "ws.sock"
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(str(path))
        s.close()                           # file left behind, nobody listening
        self.assertTrue(path.exists())
        dm = D.Daemon(socket_path=path, db_path=d / "ws.db")
        dm.bind()
        t = threading.Thread(target=dm.serve, kwargs={"clock": False}, daemon=True)
        t.start()
        try:
            self.assertTrue(D.is_running(path))
        finally:
            dm.stop()
            t.join(5)


class WithoutTheDaemon(unittest.TestCase):
    """The CLI's promise: nothing depends on the daemon being up."""

    def setUp(self):
        self.dir = short_tmp(self)
        self.env = dict(os.environ, WS_SOCKET=str(self.dir / "nobody.sock"),
                        XDG_CONFIG_HOME=str(self.dir / "cfg"),
                        XDG_CACHE_HOME=str(self.dir / "cache"),
                        XDG_DATA_HOME=str(self.dir / "data"))

    def cli(self, *args):
        return subprocess.run([sys.executable, os.path.join(HERE, "wtmanager.py"),
                               "--color=never", *args],
                              capture_output=True, text=True, env=self.env, cwd=HERE)

    def test_status_says_not_running_and_exits_1(self):
        r = self.cli("daemon", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not running", r.stdout)
        r = self.cli("--json", "daemon", "status")
        self.assertEqual(json.loads(r.stdout)["running"], False)

    def test_stop_with_nothing_running_is_not_a_crash(self):
        r = self.cli("daemon", "stop")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)

    def test_agent_still_answers(self):
        r = self.cli("--here", "agent", "--no-size")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["version"], 1)
        # And it did not create a store as a side effect.
        self.assertFalse((self.dir / "data" / "wt-manager" / "ws.db").exists())


if __name__ == "__main__":
    unittest.main()
