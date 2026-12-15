"""work-state daemon: the task store, the event stream, and a socket to reach them.

The CLI and the app have always been complete on their own: each run of
`wtmanager.py` reads git, decides every verdict and exits. That stays true.
The daemon adds what a process that exits cannot have:

  * a store for what git cannot derive (tasks, their timeline, events already
    seen) -- SQLite, versioned by a migration table;
  * a clock: it refreshes on its own schedule and pushes `envelope.changed`
    to everyone subscribed, so a window learns about a change without polling;
  * one address for every client: a Unix socket speaking line-delimited
    JSON-RPC 2.0.

It decides nothing. Envelopes come from running the engine exactly as the app
always has (`wtmanager.py --progress agent ...`) in a child process, so the
verdict and safety rules have one implementation and no daemon-only state can
leak into them. Only read-only engine calls are reachable over the socket:
`agent` accepts a fixed set of flags and nothing that deletes, stops or
pushes. When the daemon is not running nothing else changes; clients fall
back to running the engine themselves.

Stdlib only, like the engine.
"""
from __future__ import annotations

import json
import os
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import wstmux

PROTOCOL = 1

# ─────────────────────────────────────────────────────────────────────────────
# Where things live
# ─────────────────────────────────────────────────────────────────────────────


def data_dir() -> Path:
    """`~/.local/share/wt-manager`, beside `kept/`.

    The old name on purpose: the rename to work-state changed what people type,
    never where their data is.
    """
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / "wt-manager"


def default_socket_path() -> Path:
    """`WS_SOCKET` wins, so tests and a second copy never meet the real one.

    A Unix socket path is capped at 104 bytes on macOS; the default is well
    under it, and a long override fails loudly at bind rather than silently.
    """
    override = os.environ.get("WS_SOCKET")
    return Path(override) if override else data_dir() / "ws.sock"


def default_db_path() -> Path:
    return data_dir() / "ws.db"


# ─────────────────────────────────────────────────────────────────────────────
# Store
# ─────────────────────────────────────────────────────────────────────────────

# Append-only. A migration that has shipped is never edited: a machine that
# already applied it would never see the edit, and two machines would hold two
# schemas under one version number.
MIGRATIONS: List[str] = [
    # 1 -- tasks, their timeline, and events a client has already shown.
    """
    CREATE TABLE tasks (
        id            TEXT PRIMARY KEY,
        title         TEXT NOT NULL DEFAULT '',
        kind          TEXT NOT NULL DEFAULT 'feature',
        repo          TEXT NOT NULL DEFAULT '',
        branch        TEXT NOT NULL DEFAULT '',
        worktree_path TEXT,
        source        TEXT,
        created_at    REAL NOT NULL,
        updated_at    REAL NOT NULL
    );
    CREATE TABLE timeline (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id  TEXT,
        at       REAL NOT NULL,
        kind     TEXT NOT NULL,
        data     TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX timeline_task ON timeline(task_id, at);
    CREATE TABLE seen_events (
        key      TEXT PRIMARY KEY,
        seen_at  REAL NOT NULL
    );
    """,
    # 2 -- what `ws task new` records: where the task came from, its state,
    # its leased port and the dev server it started (pid + start + command,
    # the engine's process identity). One row per leased port: the primary key
    # is what makes a double allocation impossible, even between two processes.
    """
    ALTER TABLE tasks ADD COLUMN state TEXT NOT NULL DEFAULT 'active';
    ALTER TABLE tasks ADD COLUMN base TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN source_kind TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN agent TEXT;
    ALTER TABLE tasks ADD COLUMN port INTEGER;
    ALTER TABLE tasks ADD COLUMN server_pid INTEGER;
    ALTER TABLE tasks ADD COLUMN server_started TEXT;
    ALTER TABLE tasks ADD COLUMN server_command TEXT;
    ALTER TABLE tasks ADD COLUMN log_path TEXT;
    CREATE TABLE port_leases (
        port      INTEGER PRIMARY KEY,
        task_id   TEXT NOT NULL,
        leased_at REAL NOT NULL
    );
    CREATE INDEX port_leases_task ON port_leases(task_id);
    """,
    # 3 -- the task's tmux session (M4). The socket name is recorded with it,
    # so a task made against a scratch tmux server is always looked for
    # there. `session_state`: '' (none), `starting`, `running`, `vanished`
    # (gone without `done`), `ended` (ended by `done`). `windows` is a JSON
    # list of the window names the CLI made.
    """
    ALTER TABLE tasks ADD COLUMN session TEXT;
    ALTER TABLE tasks ADD COLUMN session_socket TEXT;
    ALTER TABLE tasks ADD COLUMN session_state TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN windows TEXT NOT NULL DEFAULT '[]';
    """,
    # 4 -- agent runs (M5). One row per Claude Code / Codex session work-state
    # has heard of: launched by it (`launched` = 1, with the tmux window and
    # the pid + start + command identity it started) or only observed through
    # a hook (an "untracked agent", tied to a task by its folder when it can
    # be). The queue is the rows in state `queued`, oldest first. Cost is read
    # from what the tool reports; `cost_known` = 0 means "cost unknown", and
    # no number is shown for it.
    """
    CREATE TABLE agent_sessions (
        id               TEXT PRIMARY KEY,
        tool             TEXT NOT NULL,
        session_id       TEXT,
        task_id          TEXT,
        cwd              TEXT,
        state            TEXT NOT NULL,
        launched         INTEGER NOT NULL DEFAULT 0,
        brief            TEXT,
        tmux_socket      TEXT,
        tmux_session     TEXT,
        window           TEXT,
        tmux_pane        TEXT,
        tmux_path        TEXT,
        pid              INTEGER,
        pid_started      TEXT,
        command          TEXT,
        exit_status      INTEGER,
        message          TEXT,
        transcript_path  TEXT,
        transcript_offset INTEGER NOT NULL DEFAULT 0,
        last_msg_id      TEXT,
        model            TEXT,
        tokens_in        INTEGER NOT NULL DEFAULT 0,
        tokens_out       INTEGER NOT NULL DEFAULT 0,
        tokens_cache_write INTEGER NOT NULL DEFAULT 0,
        tokens_cache_read  INTEGER NOT NULL DEFAULT 0,
        cost_usd         REAL NOT NULL DEFAULT 0,
        cost_known       INTEGER NOT NULL DEFAULT 0,
        cost_note        TEXT,
        capped           TEXT NOT NULL DEFAULT '',
        queued_at        REAL,
        started_at       REAL,
        ended_at         REAL,
        created_at       REAL NOT NULL,
        updated_at       REAL NOT NULL
    );
    CREATE INDEX agent_sessions_task ON agent_sessions(task_id);
    CREATE INDEX agent_sessions_sid ON agent_sessions(tool, session_id);
    CREATE INDEX agent_sessions_state ON agent_sessions(state, queued_at);
    """,
    # 5 -- the task's pull request (M6). `pr_number`/`pr_url` say which PR the
    # task opened or adopted; `pr_state` is OPEN | MERGED | CLOSED as last
    # read; `pr_json` is the last `ws task checks` answer (head commit, checks
    # split into yours and endemic, review state, mergeability, blockers).
    """
    ALTER TABLE tasks ADD COLUMN pr_number INTEGER;
    ALTER TABLE tasks ADD COLUMN pr_url TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN pr_state TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN pr_json TEXT NOT NULL DEFAULT '{}';
    """,
]

AGENT_COLUMNS = ("id", "tool", "session_id", "task_id", "cwd", "state", "launched", "brief",
                 "tmux_socket", "tmux_session", "window", "tmux_pane", "tmux_path", "pid",
                 "pid_started", "command", "exit_status", "message", "transcript_path",
                 "transcript_offset", "last_msg_id", "model", "tokens_in", "tokens_out",
                 "tokens_cache_write", "tokens_cache_read", "cost_usd", "cost_known",
                 "cost_note", "capped", "queued_at", "started_at", "ended_at", "created_at",
                 "updated_at")
# A run in one of these holds a concurrency slot: it is starting, at work, or
# asking. `done` (its turn ended) frees the slot even while the process idles
# at its prompt; a reply that sets it working again is the owner's own act.
AGENT_BUSY = ("starting", "working", "waiting")
AGENT_LIVE = AGENT_BUSY + ("done",)

TASK_COLUMNS = ("id", "title", "kind", "repo", "branch", "worktree_path", "source",
                "created_at", "updated_at", "state", "base", "source_kind", "agent",
                "port", "server_pid", "server_started", "server_command", "log_path",
                "session", "session_socket", "session_state", "windows",
                "pr_number", "pr_url", "pr_state", "pr_json")


def _task_row(r: Any) -> dict:
    """A task as a dict. `pr_json` is handed out decoded, as `pr`."""
    t = dict(zip(TASK_COLUMNS, r))
    try:
        t["windows"] = json.loads(t.get("windows") or "[]")
    except ValueError:
        t["windows"] = []
    try:
        pr = json.loads(t.pop("pr_json", None) or "{}")
    except ValueError:
        pr = {}
    t["pr"] = pr if isinstance(pr, dict) else {}
    return t


def _pr_signature(t: dict) -> str:
    """What a client sees of a task's PR, minus when it was read: a re-read
    that found nothing new is not a change."""
    if not t.get("pr_number"):
        return ""
    pr = {k: v for k, v in (t.get("pr") or {}).items() if k != "checked_at"}
    return json.dumps([t.get("pr_number"), t.get("pr_state"), pr], sort_keys=True, default=str)


def _task_fields(fields: dict) -> dict:
    """Columns from a task dict as callers write it: lists and the `pr`
    summary are stored as JSON."""
    fields = dict(fields)
    if "pr" in fields:
        fields["pr_json"] = json.dumps(fields.pop("pr") or {}, sort_keys=True)
    if isinstance(fields.get("windows"), list):
        fields["windows"] = json.dumps(fields["windows"])
    return fields


class Store:
    """The SQLite file. One connection, used under one lock.

    sqlite3 objects may not cross threads by default, and the daemon answers
    each client on its own thread. A single serialised connection is simpler
    than a pool and far faster than the traffic it will ever see.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False,
                                   isolation_level=None)
        # The CLI writes tasks with the daemon up or down; two connections
        # meet here, and a writer waits its turn instead of failing.
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self.migrate()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @property
    def version(self) -> int:
        with self._lock:
            return self._version()

    def _version(self) -> int:
        self._db.execute("CREATE TABLE IF NOT EXISTS schema_migrations ("
                         "version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)")
        row = self._db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return row[0] or 0

    def migrate(self) -> int:
        """Apply every migration this file has and the database does not.

        Each one is a transaction with its version row, so a crash midway
        leaves the previous version intact rather than half of the next. A
        database newer than this code is refused: guessing at a schema this
        code has never seen is how rows get dropped.
        """
        with self._lock:
            have = self._version()
            if have > len(MIGRATIONS):
                raise RuntimeError(f"{self.path} is schema v{have}; this work-state "
                                   f"knows up to v{len(MIGRATIONS)}. Update work-state.")
            for v in range(have + 1, len(MIGRATIONS) + 1):
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in MIGRATIONS[v - 1].split(";"):
                        if stmt.strip():
                            self._db.execute(stmt)
                    self._db.execute("INSERT INTO schema_migrations VALUES (?, ?)",
                                     (v, time.time()))
                    self._db.execute("COMMIT")
                except BaseException:
                    self._db.execute("ROLLBACK")
                    raise
            return self._version()

    def tables(self) -> List[str]:
        with self._lock:
            return [r[0] for r in self._db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]

    def record(self, kind: str, data: Optional[dict] = None,
               task_id: Optional[str] = None) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO timeline (task_id, at, kind, data) VALUES (?, ?, ?, ?)",
                (task_id, time.time(), kind, json.dumps(data or {})))
            return int(cur.lastrowid)

    def timeline(self, task_id: Optional[str] = None, limit: int = 100) -> List[dict]:
        with self._lock:
            if task_id is None:
                rows = self._db.execute("SELECT id, task_id, at, kind, data FROM timeline "
                                        "ORDER BY id DESC LIMIT ?", (limit,))
            else:
                rows = self._db.execute("SELECT id, task_id, at, kind, data FROM timeline "
                                        "WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                                        (task_id, limit))
            return [{"id": r[0], "task_id": r[1], "at": r[2], "kind": r[3],
                     "data": json.loads(r[4])} for r in rows]

    def tasks(self, include_done: bool = True) -> List[dict]:
        with self._lock:
            where = "" if include_done else "WHERE state != 'done' "
            rows = self._db.execute(f"SELECT {', '.join(TASK_COLUMNS)} FROM tasks "
                                    f"{where}ORDER BY updated_at DESC")
            return [_task_row(r) for r in rows]

    def task(self, task_id: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute(f"SELECT {', '.join(TASK_COLUMNS)} FROM tasks WHERE id = ?",
                                 (task_id,)).fetchone()
            return _task_row(r) if r else None

    def add_task(self, row: dict) -> dict:
        """Insert one task. Its id must be new; created/updated are stamped here."""
        now = time.time()
        row = _task_fields(dict(row, created_at=now, updated_at=now))
        cols = [c for c in TASK_COLUMNS if c in row]
        with self._lock:
            self._db.execute(f"INSERT INTO tasks ({', '.join(cols)}) VALUES "
                             f"({', '.join('?' for _ in cols)})", [row[c] for c in cols])
        return self.task(row["id"]) or row

    def update_task(self, task_id: str, **fields: Any) -> Optional[dict]:
        fields = _task_fields(fields)
        bad = [k for k in fields if k not in TASK_COLUMNS or k in ("id", "created_at")]
        if bad:
            raise ValueError(f"not a task column: {', '.join(bad)}")
        fields["updated_at"] = time.time()
        with self._lock:
            self._db.execute(f"UPDATE tasks SET {', '.join(f'{k} = ?' for k in fields)} "
                             f"WHERE id = ?", list(fields.values()) + [task_id])
        return self.task(task_id)

    def mark_session(self, task_id: str, state: str, only_from: str) -> bool:
        """Move a task's session_state only if it is still `only_from`.

        One conditional UPDATE, so the daemon marking a session `vanished`
        cannot overwrite the `ended` that `ws task done` wrote a moment
        earlier from another connection. True when the row changed.
        """
        with self._lock:
            cur = self._db.execute("UPDATE tasks SET session_state = ?, updated_at = ? "
                                   "WHERE id = ? AND session_state = ?",
                                   (state, time.time(), task_id, only_from))
            return cur.rowcount == 1

    def changes(self) -> int:
        """SQLite's `data_version`: moves when another connection commits.

        That is how the daemon notices a task the CLI wrote while it was busy
        with something else, without the CLI having to reach the socket.
        """
        with self._lock:
            return int(self._db.execute("PRAGMA data_version").fetchone()[0])

    # ── port leases ─────────────────────────────────────────────────────────

    def lease_port(self, task_id: str, candidates: List[int],
                   free: Callable[[int], bool]) -> Optional[int]:
        """The first candidate nobody holds and nothing listens on, now leased.

        One write transaction from the read of what is leased to the insert,
        so two `ws task new` at once cannot both take the same port; the
        primary key is the second wall. `free` is asked only about ports no
        lease holds -- it is the slow half (lsof, a bind).
        """
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                held = {r[0] for r in self._db.execute("SELECT port FROM port_leases")}
                for port in candidates:
                    if port in held or not free(port):
                        continue
                    self._db.execute("INSERT INTO port_leases VALUES (?, ?, ?)",
                                     (port, task_id, time.time()))
                    self._db.execute("COMMIT")
                    return port
                self._db.execute("COMMIT")
                return None
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def release_ports(self, task_id: str) -> List[int]:
        with self._lock:
            ports = [r[0] for r in self._db.execute(
                "SELECT port FROM port_leases WHERE task_id = ? ORDER BY port", (task_id,))]
            self._db.execute("DELETE FROM port_leases WHERE task_id = ?", (task_id,))
            return ports

    def leases(self) -> List[dict]:
        with self._lock:
            return [{"port": r[0], "task_id": r[1], "leased_at": r[2]} for r in
                    self._db.execute("SELECT port, task_id, leased_at FROM port_leases ORDER BY port")]

    # ── agent runs ──────────────────────────────────────────────────────────

    def agents(self, include_ended: bool = True) -> List[dict]:
        with self._lock:
            where = "" if include_ended else \
                f"WHERE state IN ({', '.join(repr(s) for s in AGENT_LIVE + ('queued',))}) "
            rows = self._db.execute(f"SELECT {', '.join(AGENT_COLUMNS)} FROM agent_sessions "
                                    f"{where}ORDER BY updated_at DESC")
            return [dict(zip(AGENT_COLUMNS, r)) for r in rows]

    def agent(self, run_id: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute(f"SELECT {', '.join(AGENT_COLUMNS)} FROM agent_sessions "
                                 f"WHERE id = ?", (run_id,)).fetchone()
            return dict(zip(AGENT_COLUMNS, r)) if r else None

    def add_agent(self, row: dict) -> dict:
        now = time.time()
        row = dict(row, created_at=now, updated_at=now)
        cols = [c for c in AGENT_COLUMNS if c in row]
        with self._lock:
            self._db.execute(f"INSERT INTO agent_sessions ({', '.join(cols)}) VALUES "
                             f"({', '.join('?' for _ in cols)})", [row[c] for c in cols])
        return self.agent(row["id"]) or row

    def update_agent(self, run_id: str, only_from: Optional[tuple] = None,
                     **fields: Any) -> bool:
        """Change one run. With `only_from`, only while its state is one of
        those -- one conditional write, so a hook and the daemon racing over
        the same row cannot undo each other. True when the row changed."""
        bad = [k for k in fields if k not in AGENT_COLUMNS or k in ("id", "created_at")]
        if bad:
            raise ValueError(f"not an agent column: {', '.join(bad)}")
        fields["updated_at"] = time.time()
        sql = f"UPDATE agent_sessions SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?"
        args = list(fields.values()) + [run_id]
        if only_from:
            sql += f" AND state IN ({', '.join('?' for _ in only_from)})"
            args += list(only_from)
        with self._lock:
            return self._db.execute(sql, args).rowcount == 1

    def claim_queued(self, max_busy: int) -> Optional[dict]:
        """The oldest queued run, moved to `starting`, if a slot is free.

        Counting the busy runs and taking the next one is one write
        transaction, so two drains at once (the CLI's and the daemon's) can
        never start more than the cap between them.
        """
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                busy = self._db.execute(
                    f"SELECT COUNT(*) FROM agent_sessions WHERE launched = 1 AND state IN "
                    f"({', '.join('?' for _ in AGENT_BUSY)})", AGENT_BUSY).fetchone()[0]
                row = None
                if busy < max_busy:
                    row = self._db.execute(
                        "SELECT id FROM agent_sessions WHERE state = 'queued' "
                        "ORDER BY queued_at, created_at LIMIT 1").fetchone()
                    if row:
                        self._db.execute("UPDATE agent_sessions SET state = 'starting', "
                                         "updated_at = ? WHERE id = ?", (time.time(), row[0]))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return self.agent(row[0]) if row else None

    def busy_agents(self) -> int:
        with self._lock:
            return self._db.execute(
                f"SELECT COUNT(*) FROM agent_sessions WHERE launched = 1 AND state IN "
                f"({', '.join('?' for _ in AGENT_BUSY)})", AGENT_BUSY).fetchone()[0]

    def seen_keys(self, prefix: str = "") -> List[str]:
        """Keys marked seen, the prefix taken off."""
        with self._lock:
            return [r[0][len(prefix):] for r in self._db.execute(
                "SELECT key FROM seen_events WHERE key LIKE ?", (prefix + "%",))]

    def mark_seen(self, key: str) -> bool:
        """True the first time a key is seen, False after."""
        with self._lock:
            cur = self._db.execute("INSERT OR IGNORE INTO seen_events VALUES (?, ?)",
                                   (key, time.time()))
            return cur.rowcount == 1


# ─────────────────────────────────────────────────────────────────────────────
# Running the engine
# ─────────────────────────────────────────────────────────────────────────────

ENGINE = Path(__file__).resolve().parent / "wtmanager.py"

# The child's PATH, as the app builds it: a launchd agent starts with almost
# none, and an engine that cannot find git reports an empty machine -- the most
# misleading answer it has.
_PATH_EXTRA = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin"]


def child_env() -> Dict[str, str]:
    env = dict(os.environ)
    have = [p for p in env.get("PATH", "").split(":") if p]
    # Missing directories go in front; ones the caller already has keep their
    # place, so a PATH that chose its own `gh` or `git` first is honoured
    # (a launchd PATH has none of /opt/homebrew/bin, /usr/local/bin).
    env["PATH"] = ":".join([p for p in _PATH_EXTRA if p not in have] + have)
    env.pop("WS_SOCKET", None)
    return env


def agent_args(params: Any) -> List[str]:
    """The `agent` flags a client may ask for, and nothing else.

    The socket is a read path. Passing a client's argv straight to the engine
    would make it a way to run `reap --yes` with nobody looking at the plan.
    """
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise RpcError(-32602, "params must be an object")
    out: List[str] = []
    if params.get("measure_disk"):
        return out
    out.append("--no-size")
    rk = params.get("reclaim_kb")
    if rk is not None:
        if not isinstance(rk, int) or isinstance(rk, bool) or rk < 0:
            raise RpcError(-32602, "reclaim_kb must be a non-negative integer")
        if rk:
            out += ["--reclaim-kb", str(rk)]
    measure = params.get("measure") or []
    if not isinstance(measure, list) or not all(isinstance(p, str) and p for p in measure):
        raise RpcError(-32602, "measure must be a list of paths")
    for p in measure:
        out += ["--measure", p]
    return out


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def run_engine(cmd: List[str], args: List[str], timeout: float,
               on_progress: Optional[Callable[[str], None]] = None) -> dict:
    """One engine run; its stdout is the envelope.

    stderr is read line by line so `wt-progress` lines can be forwarded while
    they are still progress. Both streams are drained at once: reading one to
    its end first deadlocks the moment the other fills its pipe buffer.
    """
    proc = subprocess.Popen(cmd + ["--color=never", "--progress", "agent"] + args,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, env=child_env(), text=True)
    err_lines: List[str] = []

    def drain_err() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            err_lines.append(line)
            if on_progress and line.startswith("wt-progress "):
                try:
                    on_progress(line.rstrip("\n"))
                except Exception:
                    pass

    t = threading.Thread(target=drain_err, daemon=True)
    t.start()
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RpcError(-32001, f"engine timed out after {int(timeout)}s")
    t.join(5)
    if proc.returncode != 0 or not out.strip():
        tail = "".join(err_lines[-5:]).strip()
        raise RpcError(-32002, f"engine exited {proc.returncode}: {tail[:300]}")
    try:
        return json.loads(out)
    except ValueError as e:
        raise RpcError(-32003, f"engine printed something that is not an envelope: {e}")


def _comparable(env: dict) -> str:
    """The envelope minus its timestamp: what "changed" is judged on."""
    return json.dumps({k: v for k, v in env.items() if k != "generated_at"}, sort_keys=True)


# ─────────────────────────────────────────────────────────────────────────────
# The daemon
# ─────────────────────────────────────────────────────────────────────────────


class Subscriber:
    def __init__(self, wfile):
        self.wfile = wfile
        self.alive = True
        self.lock = threading.Lock()

    def send(self, obj: dict) -> bool:
        line = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        with self.lock:
            if not self.alive:
                return False
            try:
                self.wfile.write(line)
                self.wfile.flush()
                return True
            except (OSError, ValueError):
                self.alive = False
                return False


class Daemon:
    """Owns the store, the engine lock, the subscriber list and the clock."""

    def __init__(self, socket_path: Optional[Path] = None, db_path: Optional[Path] = None,
                 interval: float = 60.0, disk_interval: float = 3600.0,
                 engine_cmd: Optional[List[str]] = None, version: str = "0"):
        self.socket_path = Path(socket_path or default_socket_path())
        self.store = Store(Path(db_path or default_db_path()))
        self.interval = interval
        self.disk_interval = disk_interval
        self.engine_cmd = engine_cmd or [sys.executable, str(ENGINE)]
        self.version = version
        self.started_at = time.time()
        self._engine_lock = threading.Lock()   # one engine run at a time, as the app does
        self._subs: List[Subscriber] = []
        self._subs_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.last_envelope: Optional[dict] = None
        self._last_key: Optional[str] = None
        self.last_reclaim_kb = 0
        self.last_refresh: Optional[dict] = None
        self.watch_interval = 1.0
        self._task_seen: Dict[str, float] = {}
        self._pr_seen: Dict[str, str] = {}
        self._pr_child: Optional[subprocess.Popen] = None
        self.session_interval = 2.0
        self._session_seen: Dict[str, str] = {}
        self.last_sessions: Optional[dict] = None
        self._agents_lock = threading.Lock()
        self._agent_seen: Dict[str, float] = {}
        self.last_agents: Optional[dict] = None
        self.last_inbox: Optional[dict] = None
        self._inbox_key: Optional[str] = None
        self._drain: Optional[subprocess.Popen] = None
        self.server: Optional[socketserver.ThreadingUnixStreamServer] = None

    # ── events ──────────────────────────────────────────────────────────────

    def emit(self, name: str, data: Any) -> int:
        """Push one event to every subscriber; returns how many got it."""
        msg = {"jsonrpc": "2.0", "method": "event", "params": {"name": name, "data": data}}
        with self._subs_lock:
            subs = list(self._subs)
        delivered = 0
        for s in subs:
            if s.send(msg):
                delivered += 1
            else:
                self._drop(s)
        return delivered

    def _drop(self, s: Subscriber) -> None:
        with self._subs_lock:
            if s in self._subs:
                self._subs.remove(s)

    @property
    def subscriber_count(self) -> int:
        with self._subs_lock:
            return len(self._subs)

    # ── refresh ─────────────────────────────────────────────────────────────

    def refresh(self, params: Optional[dict] = None,
                on_progress: Optional[Callable[[str], None]] = None,
                reason: str = "request") -> dict:
        """Run the engine, remember the answer, tell subscribers if it changed."""
        params = dict(params or {})
        measure_disk = bool(params.get("measure_disk"))
        if not measure_disk and "reclaim_kb" not in params and self.last_reclaim_kb:
            params["reclaim_kb"] = self.last_reclaim_kb
        args = agent_args(params)
        started = time.time()
        with self._engine_lock:
            try:
                env = run_engine(self.engine_cmd, args,
                                 timeout=900 if measure_disk else 180,
                                 on_progress=on_progress)
            except RpcError as e:
                self.last_refresh = {"ok": False, "reason": reason, "at": time.time(),
                                     "error": e.message}
                failed = dict(self.last_refresh, code=e.code)
            else:
                failed = None
                # A partial measure (`--measure`) describes a few worktrees'
                # sizes, not the machine: it is answered to the asker but
                # neither remembered nor pushed, or every subscriber would see
                # the gauge empty.
                partial = "measured_paths" in env
                rk = env.get("reclaim_kb") or 0
                if rk > 0 and not partial:
                    self.last_reclaim_kb = rk
                changed = False
                if not partial:
                    key = _comparable(env)
                    changed = key != self._last_key
                    self._last_key = key
                    self.last_envelope = env
                self.last_refresh = {"ok": True, "reason": reason, "at": time.time(),
                                     "ms": int((time.time() - started) * 1000),
                                     "measured_disk": bool(env.get("measured_disk")),
                                     "changed": changed}
                done = dict(self.last_refresh)
        if failed is not None:
            self.emit("refresh.done", {k: v for k, v in failed.items() if k != "code"})
            raise RpcError(failed["code"], failed["error"])
        if changed:
            self.emit("envelope.changed", env)
            try:
                self.check_inbox()
            except Exception:
                pass
        self.emit("refresh.done", done)
        return env

    def _clock(self) -> None:
        """Counts every `interval`, disk every `disk_interval`. First tick at once."""
        next_disk = time.time() + self.disk_interval
        while not self._stop.is_set():
            disk = time.time() >= next_disk
            try:
                self.refresh({"measure_disk": disk}, reason="disk" if disk else "schedule")
            except RpcError:
                pass   # already reported as refresh.done ok=false
            except Exception as e:   # the clock must outlive one bad tick
                self.emit("refresh.done", {"ok": False, "reason": "schedule",
                                           "at": time.time(), "error": repr(e)})
            if disk:
                next_disk = time.time() + self.disk_interval
            try:
                self.refresh_prs()
            except Exception:
                pass
            self._wake.wait(self.interval)
            self._wake.clear()

    # ── tasks ───────────────────────────────────────────────────────────────

    def check_tasks(self) -> int:
        """Emit `task.changed` for every task row that differs from last look.

        The CLI writes tasks straight into the store (it must work with the
        daemon off), so the daemon learns of them by watching the file, not by
        being told. Returns how many events went out.
        """
        rows = {t["id"]: t for t in self.store.tasks()}
        sent = 0
        prs_moved = False
        for tid, t in rows.items():
            if self._task_seen.get(tid) != t["updated_at"]:
                self.emit("task.changed", t)
                sent += 1
            sig = _pr_signature(t)
            if sig and self._pr_seen.get(tid) != sig:
                self.emit("pr.changed", {"task_id": tid, "path": t.get("worktree_path") or "",
                                         "number": t.get("pr_number"),
                                         "url": t.get("pr_url") or "",
                                         "state": t.get("pr_state") or "", "pr": t.get("pr") or {}})
                prs_moved = True
                sent += 1
        for tid in set(self._task_seen) - set(rows):
            self.emit("task.changed", {"id": tid, "deleted": True})
            sent += 1
        self._task_seen = {tid: t["updated_at"] for tid, t in rows.items()}
        self._pr_seen = {tid: _pr_signature(t) for tid, t in rows.items() if _pr_signature(t)}
        if prs_moved:
            try:
                self.check_inbox()       # a task PR that broke is a rank-3 item
            except Exception:
                pass
        return sent

    def refresh_prs(self) -> bool:
        """Re-read every live task's open PR (`ws task checks --all`), in a
        child, as every engine read is. Its writes to the store come back
        through the watch as `task.changed` and `pr.changed`. One child at a
        time; a task without an open PR costs nothing."""
        if not any(t.get("pr_number") and t.get("pr_state") in ("", "OPEN")
                   for t in self.store.tasks(include_done=False)):
            return False
        if self._pr_child is not None and self._pr_child.poll() is None:
            return False
        try:
            self._pr_child = subprocess.Popen(
                self.engine_cmd + ["--color=never", "task", "checks", "--all", "--json"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=child_env(), start_new_session=True)
        except OSError:
            self._pr_child = None
            return False
        return True

    def _watch_tasks(self) -> None:
        """Look at `data_version` every second; read rows only when it moved.

        Agent rows are written the same way (by `ws hook`, from inside an
        agent), so this is also the backstop for a poke that never arrived.
        """
        self._task_seen = {t["id"]: t["updated_at"] for t in self.store.tasks()}
        self._pr_seen = {t["id"]: _pr_signature(t) for t in self.store.tasks() if _pr_signature(t)}
        self._agent_seen = {a["id"]: a["updated_at"] for a in self.store.agents()}
        last = self.store.changes()
        while not self._stop.wait(self.watch_interval):
            try:
                now = self.store.changes()
                if now != last:
                    last = now
                    self.check_tasks()
                    self.check_agents()
            except Exception:
                pass   # a locked or closing store costs one look, not the watcher

    # ── agents and the inbox ───────────────────────────────────────────────

    def check_agents(self, snaps: Optional[Dict[str, Optional[dict]]] = None) -> int:
        """Reconcile ended windows, refresh cost, emit `agent.changed` for
        every run row that moved, start queued runs a slot has opened for,
        and re-rank the inbox. Serialised: a poke and the watchers can call
        it at once."""
        import wsagent
        with self._agents_lock:
            wsagent.reconcile(self.store, snaps)
            view = wsagent.view(self.store, include_ended=True)
            self.last_agents = view
            sent = 0
            seen = {}
            for r in view["runs"]:
                seen[r["id"]] = r["updated_at"]
                if self._agent_seen.get(r["id"]) != r["updated_at"]:
                    self.emit("agent.changed", r)
                    sent += 1
            self._agent_seen = seen
            if view["queued"] and view["busy"] < view["caps"]["max_running"] \
                    and not view["day_capped"]:
                self._start_drain()
        self.check_inbox()
        return sent

    def _start_drain(self) -> None:
        """Queued runs start in a child (`ws agent drain`): launching needs
        the engine's process table, and the daemon runs the engine, it does
        not import it. One child at a time; it claims rows atomically."""
        if self._drain is not None and self._drain.poll() is None:
            return
        try:
            self._drain = subprocess.Popen(
                self.engine_cmd + ["--color=never", "agent", "drain", "--quiet"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=dict(child_env(), WS_SOCKET=str(self.socket_path)), start_new_session=True)
        except OSError:
            self._drain = None

    def inbox(self) -> dict:
        import wsagent
        import wsinbox
        view = self.last_agents
        if view is None:
            view = wsagent.view(self.store, include_ended=True)
        tasks = self.store.tasks(include_done=False)
        return wsinbox.build(self.last_envelope, view, tasks, self.store.seen_keys("inbox:"))

    def check_inbox(self) -> bool:
        """Emit `inbox.changed` when the ranked list differs (time aside)."""
        box = self.inbox()
        key = json.dumps({k: v for k, v in box.items() if k != "generated_at"},
                         sort_keys=True, default=str)
        self.last_inbox = box
        if key == self._inbox_key:
            return False
        self._inbox_key = key
        self.emit("inbox.changed", box)
        return True

    # ── tmux sessions ───────────────────────────────────────────────────────

    def sessions(self) -> dict:
        """Every session on the tmux servers tasks use, joined to its task.

        Polled, not pushed by tmux hooks. A hook is a command baked into a
        tmux server that calls back into this socket: sessions made while the
        daemon was down would carry none, a restarted daemon would inherit
        hooks pointing at whatever socket the last one had, and a hook that
        fails does so silently inside tmux. One `list-windows -a` every two
        seconds costs a few milliseconds and is right after any restart.
        """
        tasks = [t for t in self.store.tasks(include_done=False)]
        sockets = [wstmux.socket_name()]
        for t in tasks:
            sock = t.get("session_socket")
            if sock and sock not in sockets:
                sockets.append(sock)
        out: dict = {"available": True, "sockets": sockets, "sessions": [], "vanished": [],
                     "strays": []}
        for sock in sockets:
            tm = wstmux.Tmux(socket=sock)
            try:
                snap = tm.snapshot()
            except wstmux.TmuxError as e:
                out.setdefault("errors", []).append(f"{sock}: {e}")
                continue
            mine = [t for t in tasks if (t.get("session_socket") or wstmux.SOCKET) == sock]
            d = wstmux.describe(snap, mine)
            if not d["available"]:
                out.update(available=False, error=d["error"])
                break
            for sess in d["sessions"]:
                sess["socket"] = sock
            out["sessions"] += d["sessions"]
            out["vanished"] += d["vanished"]
            out["strays"] += [f"{sock}:{n}" for n in d["strays"]]
        return out

    def check_sessions(self) -> int:
        """Reconcile, then emit `session.changed` for what moved.

        A task whose session is gone without `done` is marked `vanished`
        (only from `running`, in one conditional write, so a `done` that has
        just written `ended` is never overwritten). A session no task claims
        is reported, never killed: it may be someone's work.
        """
        snap = self.sessions()
        self.last_sessions = snap
        try:
            self.check_agents()      # an agent window that ended shows within one look
        except Exception:
            pass
        sent = 0
        marked = False
        for tid in snap["vanished"]:
            if self.store.mark_session(tid, "vanished", only_from="running"):
                self.store.record("session.vanished", {"by": "daemon"}, tid)
                marked = True
        if marked:
            self.check_tasks()
        now: Dict[str, str] = {}
        rows: Dict[str, dict] = {}
        for sess in snap["sessions"]:
            key = f"{sess['socket']}:{sess['name']}"
            rows[key] = sess
            now[key] = json.dumps({"task": sess["task_id"], "windows": [
                (w["name"], w["dead"], w["command"]) for w in sess["windows"]]}, sort_keys=True)
        for key, sig in now.items():
            if self._session_seen.get(key) != sig:
                self.emit("session.changed", dict(rows[key], alive=True))
                sent += 1
        for key in set(self._session_seen) - set(now):
            sock, name = key.split(":", 1)
            self.emit("session.changed", {"name": name, "socket": sock, "alive": False,
                                          "task_id": wstmux.task_of(name), "windows": []})
            sent += 1
        self._session_seen = now
        return sent

    def _watch_sessions(self) -> None:
        """The first look is the reconcile on start; then every interval."""
        while not self._stop.is_set():
            try:
                self.check_sessions()
            except Exception:
                pass   # one bad look costs one look
            if self._stop.wait(self.session_interval):
                break

    # ── RPC ─────────────────────────────────────────────────────────────────

    def status(self) -> dict:
        return {"protocol": PROTOCOL, "version": self.version, "pid": os.getpid(),
                "socket": str(self.socket_path), "db": str(self.store.path),
                "schema": self.store.version, "started_at": self.started_at,
                "subscribers": self.subscriber_count, "interval": self.interval,
                "last_refresh": self.last_refresh}

    def call(self, method: str, params: Any, notify: Callable[[dict], None]) -> Any:
        if method == "ping":
            return {"pong": True, "protocol": PROTOCOL, "version": self.version}
        if method == "status":
            return self.status()
        if method == "agent":
            def fwd(line: str) -> None:
                notify({"jsonrpc": "2.0", "method": "progress", "params": {"line": line}})
            if params is not None and not isinstance(params, dict):
                raise RpcError(-32602, "params must be an object")
            return self.refresh(params, on_progress=fwd, reason="request")
        if method == "envelope":
            return self.last_envelope
        if method == "refresh":
            self._wake.set()
            return {"scheduled": True}
        if method == "tasks.list":
            p = params if isinstance(params, dict) else {}
            return self.store.tasks(include_done=bool(p.get("include_done", True)))
        if method == "tasks.get":
            p = params if isinstance(params, dict) else {}
            if not isinstance(p.get("id"), str):
                raise RpcError(-32602, "id must be a task id")
            t = self.store.task(p["id"])
            if t is None:
                raise RpcError(-32004, f"no task {p['id']}")
            return t
        if method == "leases":
            return self.store.leases()
        if method == "sessions":
            return self.sessions()
        if method == "agent.poke":
            # From `ws hook`: a row just changed. Answered after the events
            # are out, so "waiting" reaches subscribers before the 1 s watch.
            return {"sent": self.check_agents()}
        if method == "agents":
            if self.last_agents is None:
                self.check_agents()
            return self.last_agents
        if method == "inbox":
            p = params if isinstance(params, dict) else {}
            if p.get("refresh_agents") or self.last_agents is None:
                self.check_agents()
            return self.last_inbox or self.inbox()
        if method == "inbox.dismiss":
            p = params if isinstance(params, dict) else {}
            if not isinstance(p.get("key"), str) or not p["key"]:
                raise RpcError(-32602, "key must be an inbox item key")
            self.store.mark_seen("inbox:" + p["key"])
            self.check_inbox()
            return {"dismissed": p["key"]}
        if method == "timeline":
            p = params if isinstance(params, dict) else {}
            return self.store.timeline(p.get("task_id"), int(p.get("limit", 100)))
        if method == "shutdown":
            threading.Thread(target=self.stop, daemon=True).start()
            return {"stopping": True}
        raise RpcError(-32601, f"no such method: {method}")

    # ── lifecycle ───────────────────────────────────────────────────────────

    def bind(self) -> None:
        path = self.socket_path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        if path.exists() or path.is_symlink():
            if is_running(path):
                raise RuntimeError(f"a daemon is already listening on {path}")
            path.unlink()   # left behind by one that died
        daemon = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):  # noqa: D401 -- one connection, many requests
                daemon._serve(self.rfile, self.wfile)

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True

        old = os.umask(0o077)       # the socket is the user's alone
        try:
            self.server = Server(str(path), Handler)
        finally:
            os.umask(old)

    def _serve(self, rfile, wfile) -> None:
        sub: Optional[Subscriber] = None
        out = Subscriber(wfile)    # every write on this connection goes through one lock
        try:
            for raw in rfile:
                if self._stop.is_set():
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict) or not isinstance(req.get("method"), str):
                        raise RpcError(-32600, "invalid request")
                except ValueError:
                    out.send({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "parse error"}})
                    continue
                except RpcError as e:
                    out.send({"jsonrpc": "2.0", "id": None,
                              "error": {"code": e.code, "message": e.message}})
                    continue
                rid = req.get("id")
                if req["method"] == "subscribe":
                    if sub is None:
                        sub = out
                        with self._subs_lock:
                            self._subs.append(sub)
                    # The current state rides along, so a new subscriber does
                    # not wait a whole interval to draw something.
                    out.send({"jsonrpc": "2.0", "id": rid,
                              "result": {"subscribed": True, "envelope": self.last_envelope}})
                    continue
                try:
                    result = self.call(req["method"], req.get("params"), out.send)
                    out.send({"jsonrpc": "2.0", "id": rid, "result": result})
                except RpcError as e:
                    out.send({"jsonrpc": "2.0", "id": rid,
                              "error": {"code": e.code, "message": e.message}})
                except Exception as e:
                    out.send({"jsonrpc": "2.0", "id": rid,
                              "error": {"code": -32603, "message": repr(e)}})
                if not out.alive:
                    break
        finally:
            if sub is not None:
                sub.alive = False
                self._drop(sub)

    def serve(self, clock: bool = True) -> None:
        """Bind, start the clock, answer until `stop`."""
        if self.server is None:
            self.bind()
        self.store.record("daemon.started", {"pid": os.getpid(), "version": self.version})
        if clock:
            threading.Thread(target=self._clock, name="ws-clock", daemon=True).start()
        threading.Thread(target=self._watch_tasks, name="ws-tasks", daemon=True).start()
        threading.Thread(target=self._watch_sessions, name="ws-sessions", daemon=True).start()
        assert self.server is not None
        try:
            self.server.serve_forever(poll_interval=0.2)
        finally:
            self._cleanup()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self.server is not None:
            self.server.shutdown()

    def _cleanup(self) -> None:
        with self._subs_lock:
            for s in self._subs:
                s.alive = False
            self._subs.clear()
        if self.server is not None:
            self.server.server_close()
        try:
            if self.socket_path.exists():
                self.socket_path.unlink()
        except OSError:
            pass
        try:
            self.store.record("daemon.stopped", {"pid": os.getpid()})
        except Exception:
            pass
        self.store.close()


# ─────────────────────────────────────────────────────────────────────────────
# Client
# ─────────────────────────────────────────────────────────────────────────────


def connect(path: Optional[Path] = None, timeout: float = 2.0) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(path or default_socket_path()))
    except OSError:
        s.close()
        raise
    return s


def request(method: str, params: Any = None, path: Optional[Path] = None,
            timeout: float = 5.0) -> Any:
    """One call; notifications on the way to the answer are skipped."""
    with connect(path, timeout) as s:
        s.sendall((json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                               "params": params}) + "\n").encode())
        f = s.makefile("rb")
        for raw in f:
            msg = json.loads(raw)
            if msg.get("id") == 1:
                if "error" in msg:
                    raise RpcError(msg["error"].get("code", -1), msg["error"].get("message", ""))
                return msg.get("result")
        raise ConnectionError("the daemon closed the connection without answering")


def is_running(path: Optional[Path] = None) -> bool:
    try:
        request("ping", path=path, timeout=1.0)
        return True
    except (OSError, ConnectionError, ValueError, RpcError):
        return False
