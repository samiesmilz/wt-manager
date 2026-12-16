"""Agents: what Claude Code and Codex say through their hooks, and the runs
work-state starts, queues, caps, replies to and stops.

    ws hook claude|codex [event]        what the agent's hook runs (never fails it)
    ws agent start <task> --agent claude|codex --brief "..."
    ws agent ls [--json]                 ws agent reply <task|run> "text"
    ws agent stop <task|run> [--yes]     ws agent drain

**State comes from hooks, never from reading a terminal.** Claude Code's
`Notification` (waiting), `Stop` (turn done), `UserPromptSubmit` (working)
and `SessionEnd` (exited) hooks, and Codex's `notify` (`agent-turn-complete`,
turn done), run `ws hook`. It writes one `agent_sessions` row and a timeline
event straight into the store and pokes the daemon, which emits
`agent.changed` at once. A hook runs inside someone's agent session, so it is
small, imports little, and whatever goes wrong it exits 0 and writes a line to
`logs/hook.log`: a slow or failing hook would degrade every session.

**A run is tied to a task** by `WS_AGENT_RUN` (set in the window of an agent
work-state launched), else by its folder: the deepest task worktree holding the
hook's `cwd`. One outside every task is an untracked agent: shown, and replied
to only when its tmux pane can be identified; otherwise observe-only.

**Launching**: the agent runs in an `agent` window of the task's tmux session
with the brief as its first message (an argument, so no shell ever reads it).
Its pid, start time and command are recorded once they have settled -- the
identity `ws agent stop` checks before it signals anything.

**Queue and caps** (`ws config --agent-max-running N --agent-cost-cap-session
USD --agent-cost-cap-day USD`): a run that would exceed the concurrency cap,
or start after today's cost cap was reached, waits as `queued` and starts,
oldest first, when a slot frees. Reaching a cost cap never kills anything
mid-turn: the run is marked capped, replies to it are refused without
`--force`, nothing new starts against a reached day cap, and the inbox says so.

**Cost** is what the tool reports. Claude Code's transcript carries each
reply's token usage and model; it is priced from a small table (or the
config's `agent_prices`), and a model with no price is "cost unknown", never a
guess. Codex's notify payload carries no usage: its cost is unknown.

Stdlib only, like the engine.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

TOOLS = ("claude", "codex")
SCHEMA = 4                       # the store version this module writes
DEFAULT_MAX_RUNNING = 2

# ─────────────────────────────────────────────────────────────────────────────
# Where things live (the hook must not import the daemon module to know)
# ─────────────────────────────────────────────────────────────────────────────


# Plain strings, not pathlib: every import here is paid by every hook call.
def data_dir() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "wt-manager")


def db_path() -> str:
    return os.path.join(data_dir(), "ws.db")


def socket_path() -> str:
    return os.environ.get("WS_SOCKET") or os.path.join(data_dir(), "ws.sock")


def config_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "wt-manager", "config.json")


def read_config() -> dict:
    try:
        with open(config_path()) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def caps(cfg: Optional[dict] = None) -> Dict[str, Any]:
    """The caps in force: concurrency, and cost per run and per day (USD or None)."""
    cfg = read_config() if cfg is None else cfg

    def usd(k: str) -> Optional[float]:
        v = cfg.get(k)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None

    n = cfg.get("agent_max_running", DEFAULT_MAX_RUNNING)
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        n = DEFAULT_MAX_RUNNING
    return {"max_running": n, "session_usd": usd("agent_cost_cap_session"),
            "day_usd": usd("agent_cost_cap_day")}


def log(line: str) -> None:
    try:
        d = os.path.join(data_dir(), "logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "hook.log"), "a") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line.rstrip() + "\n")
    except OSError:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# Hook payloads
# ─────────────────────────────────────────────────────────────────────────────

# What each Claude Code hook means for the run. `SubagentStop` is a helper
# finishing inside the same turn: it says nothing about whether the owner is
# needed, so it is folded away (ignored).
CLAUDE_EVENTS = {"Notification": "waiting", "Stop": "done", "UserPromptSubmit": "working",
                 "SessionStart": "working", "SessionEnd": "exited", "SubagentStop": None,
                 "PreCompact": None}
# Hooks `ws hooks install` adds for Claude Code.
CLAUDE_HOOKS = ("Notification", "Stop", "UserPromptSubmit", "SessionEnd")


def _text(v: Any, limit: int = 500) -> str:
    return v.strip()[:limit] if isinstance(v, str) else ""


def parse_claude(payload: Any, argv_event: str = "") -> Optional[dict]:
    """A Claude Code hook's stdin JSON -> an event, or None to ignore it."""
    if not isinstance(payload, dict):
        raise ValueError("payload is not a JSON object")
    name = payload.get("hook_event_name") or argv_event
    if name not in CLAUDE_EVENTS:
        raise ValueError(f"unknown Claude Code hook {name!r}")
    state = CLAUDE_EVENTS[name]
    if state is None:
        return None
    sid = payload.get("session_id")
    if not isinstance(sid, str) or not sid:
        raise ValueError("no session_id")
    ev = {"tool": "claude", "hook": name, "state": state, "session_id": sid,
          "cwd": _text(payload.get("cwd"), 4096) or os.getcwd(),
          "transcript_path": _text(payload.get("transcript_path"), 4096),
          "message": ""}
    if name == "Notification":
        kind = payload.get("notification_type") or ""
        ev["message"] = _text(payload.get("message"))
        if kind == "auth_success":
            return None
        # "Claude is waiting for your input" also arrives a minute after a
        # turn ends. After `done` it adds nothing: the turn is over, and
        # calling it a question would put a finished agent at the top of the
        # inbox.
        ev["idle"] = kind == "idle_prompt" or "waiting for your input" in ev["message"].lower()
    if name == "SessionEnd":
        ev["message"] = _text(payload.get("reason"))
    return ev


def parse_codex(payload: Any) -> Optional[dict]:
    """Codex's `notify` JSON (its last argument) -> an event, or None."""
    if not isinstance(payload, dict):
        raise ValueError("payload is not a JSON object")
    if payload.get("type") != "agent-turn-complete":
        return None
    sid = payload.get("thread-id") or payload.get("thread_id") or payload.get("session-id") \
        or payload.get("session_id")
    cwd = _text(payload.get("cwd"), 4096) or os.getcwd()
    # Older Codex builds carry no thread id: one session per folder is the
    # closest honest identity, and it is said to be one.
    if not isinstance(sid, str) or not sid:
        sid = "cwd:" + os.path.realpath(cwd)
    return {"tool": "codex", "hook": "notify", "state": "done", "session_id": sid, "cwd": cwd,
            "transcript_path": "", "message": _text(payload.get("last-assistant-message")),
            "usage": payload.get("usage") if isinstance(payload.get("usage"), dict) else None}


def read_payload(tool: str, args: List[str], stdin) -> Tuple[Any, str]:
    """(payload, argv event). Codex passes JSON as its last argument; Claude
    Code on stdin. Either is accepted from either place."""
    event = ""
    raw = ""
    for a in args:
        if a.lstrip().startswith("{"):
            raw = a
        elif not event:
            event = a
    if not raw and stdin is not None and not stdin.isatty():
        raw = stdin.read(4 * 1024 * 1024)
    return json.loads(raw), event


# ─────────────────────────────────────────────────────────────────────────────
# Hook -> store
# ─────────────────────────────────────────────────────────────────────────────


def _connect_for_hook() -> Optional[sqlite3.Connection]:
    """The store, as it is. Never a migration from inside someone's agent:
    a store older than v4 belongs to an older work-state that would refuse
    it afterwards. A missing store is made by the ordinary path."""
    p = db_path()
    if not os.path.exists(p):
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import wsdaemon
        wsdaemon.Store(wsdaemon.Path(p)).close()
    db = sqlite3.connect(p, timeout=3, isolation_level=None)
    db.execute("PRAGMA busy_timeout=3000")
    v = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] or 0
    if v < SCHEMA:
        db.close()
        log(f"store {p} is v{v}; a newer ws upgrades it (`ws task ls`). hook ignored")
        return None
    return db


def task_for_cwd(tasks: List[Tuple[str, str]], cwd: str) -> Optional[str]:
    """The task whose worktree holds `cwd`, the deepest one if they nest."""
    real = os.path.realpath(cwd or "")
    best, depth = None, -1
    for tid, wt in tasks:
        if not wt:
            continue
        w = os.path.realpath(wt)
        if (real == w or real.startswith(w.rstrip(os.sep) + os.sep)) and len(w) > depth:
            best, depth = tid, len(w)
    return best


def new_run_id(tool: str) -> str:
    return f"{tool}-{os.urandom(5).hex()}"


def apply_event(db: sqlite3.Connection, ev: dict, env: Dict[str, str]) -> Optional[dict]:
    """Write one hook event. Returns {id, state, changed, task_id} or None."""
    now = time.time()
    run = env.get("WS_AGENT_RUN") or ""
    db.execute("BEGIN IMMEDIATE")
    try:
        row = None
        cols = "id, state, session_id, task_id, launched, tmux_pane"
        if run:
            r = db.execute(f"SELECT {cols} FROM agent_sessions WHERE id = ?", (run,)).fetchone()
            # A launched run is one session; a second session reporting the
            # same run id (an agent the first one started) is its own agent.
            if r and (not r[2] or r[2] == ev["session_id"]):
                row = r
        if row is None:
            row = db.execute(f"SELECT {cols} FROM agent_sessions WHERE tool = ? AND "
                             f"session_id = ? ORDER BY created_at DESC LIMIT 1",
                             (ev["tool"], ev["session_id"])).fetchone()
        state = ev["state"]
        if row is not None:
            rid, cur, _, task_id, launched, pane = row
            if ev.get("idle") and cur in ("done", "exited", "failed", "stopped"):
                db.execute("COMMIT")
                return {"id": rid, "state": cur, "changed": False, "task_id": task_id}
            if cur in ("exited", "failed", "stopped") and state != "exited":
                state_note = cur        # a late hook from a run already over
            else:
                state_note = None
            fields = {"session_id": ev["session_id"], "updated_at": now}
            if state_note is None:
                fields["state"] = state
            if ev.get("transcript_path"):
                fields["transcript_path"] = ev["transcript_path"]
            if ev.get("message") or state == "working":
                fields["message"] = ev.get("message") or ""
            if state == "exited":
                fields["ended_at"] = now
            if not launched and not pane and env.get("TMUX_PANE"):
                fields["tmux_pane"] = env["TMUX_PANE"]
                fields["tmux_path"] = (env.get("TMUX") or "").split(",")[0]
            db.execute(f"UPDATE agent_sessions SET {', '.join(f'{k} = ?' for k in fields)} "
                       f"WHERE id = ?", list(fields.values()) + [rid])
            changed = state_note is None and cur != state
        else:
            tasks = db.execute("SELECT id, worktree_path FROM tasks WHERE state != 'done'").fetchall()
            task_id = task_for_cwd(tasks, ev["cwd"])
            rid = new_run_id(ev["tool"])
            fields = {"id": rid, "tool": ev["tool"], "session_id": ev["session_id"],
                      "task_id": task_id, "cwd": ev["cwd"], "state": state, "launched": 0,
                      "message": ev.get("message") or "",
                      "transcript_path": ev.get("transcript_path") or None,
                      "tmux_pane": env.get("TMUX_PANE") or None,
                      "tmux_path": (env.get("TMUX") or "").split(",")[0] or None,
                      "started_at": now, "created_at": now, "updated_at": now}
            db.execute(f"INSERT INTO agent_sessions ({', '.join(fields)}) VALUES "
                       f"({', '.join('?' for _ in fields)})", list(fields.values()))
            changed = True
        if changed:
            db.execute("INSERT INTO timeline (task_id, at, kind, data) VALUES (?, ?, ?, ?)",
                       (task_id, now, f"agent.{state}",
                        json.dumps({"run": rid, "tool": ev["tool"], "hook": ev["hook"],
                                    "message": (ev.get("message") or "")[:200]})))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return {"id": rid, "state": state, "changed": changed, "task_id": task_id}


def poke(timeout: float = 0.25) -> bool:
    """Tell a running daemon to look now. Fire and forget: a daemon that is
    down or slow costs nothing but the poke."""
    import socket
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(socket_path())
        s.sendall(b'{"jsonrpc":"2.0","id":1,"method":"agent.poke"}\n')
        return True
    except OSError:
        return False
    finally:
        s.close()


def spawn_drain() -> None:
    """Start queued runs in a process of their own: launching waits for the
    agent to settle, which a hook must never do."""
    import subprocess
    engine = os.path.join(os.path.dirname(os.path.realpath(__file__)), "wtmanager.py")
    try:
        subprocess.Popen([sys.executable, engine, "agent", "drain", "--quiet"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError as e:
        log(f"drain not started: {e}")


def hook_main(argv: List[str], stdin=None, env: Optional[Dict[str, str]] = None) -> int:
    """`ws hook <tool> [event] [payload]`. Always 0."""
    env = dict(os.environ if env is None else env)
    try:
        tool = argv[0] if argv else ""
        if tool not in TOOLS:
            raise ValueError(f"ws hook: tool must be one of {', '.join(TOOLS)}, not {tool!r}")
        payload, event = read_payload(tool, argv[1:], stdin if stdin is not None else sys.stdin)
        ev = parse_claude(payload, event) if tool == "claude" else parse_codex(payload)
        if ev is None:
            return 0
        db = _connect_for_hook()
        if db is None:
            return 0
        try:
            res = apply_event(db, ev, env)
            queued = 0
            if res and res["state"] in ("done", "exited"):
                queued = db.execute("SELECT COUNT(*) FROM agent_sessions WHERE state = 'queued'"
                                    ).fetchone()[0]
        finally:
            db.close()
        if res and res["changed"]:
            poke()
        if queued:
            spawn_drain()
    except Exception as e:      # noqa: BLE001 -- the agent must never see a failure
        log(f"hook {' '.join(argv[:2])}: {type(e).__name__}: {e}")
    return 0


# ─────────────────────────────────────────────────────────────────────────────
# Cost, from what the tool reports
# ─────────────────────────────────────────────────────────────────────────────

# USD per million tokens: input, output, cache read. Cache writes are priced
# at 1.25x input (5-minute) and 2x input (1-hour), Anthropic's published
# multipliers. Longest prefix wins, so dated or suffixed model names match.
# A model not here is "cost unknown" unless `agent_prices` in the config names
# it: a wrong price shown as fact is worse than none.
PRICES: Dict[str, Tuple[float, float, float]] = {
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-fable-5-1": (10.0, 50.0, 1.0),
    "claude-fable-5": (10.0, 50.0, 1.0),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-opus-4-8": (5.0, 25.0, 0.50),
    "claude-opus-4-7": (5.0, 25.0, 0.50),
    "claude-opus-4-6": (5.0, 25.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-sonnet-4-6": (3.0, 15.0, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-haiku-4-5": (1.0, 5.0, 0.10),
}


def price_for(model: str, extra: Optional[dict] = None) -> Optional[Tuple[float, float, float]]:
    table: Dict[str, Tuple[float, float, float]] = dict(PRICES)
    for k, v in (extra or {}).items():
        if isinstance(k, str) and isinstance(v, (list, tuple)) and len(v) >= 2 \
                and all(isinstance(x, (int, float)) for x in v):
            table[k] = (float(v[0]), float(v[1]), float(v[2]) if len(v) > 2 else float(v[0]) * 0.1)
    m = (model or "").lower()
    hits = [k for k in table if m.startswith(k)]
    return table[max(hits, key=len)] if hits else None


def usage_cost(model: str, u: dict, extra: Optional[dict] = None
               ) -> Tuple[Dict[str, int], Optional[float]]:
    """Tokens by kind and their cost (None when the model has no price)."""
    def n(k: str) -> int:
        v = u.get(k)
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
    cw = n("cache_creation_input_tokens")
    split = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    cw1h = split.get("ephemeral_1h_input_tokens") or 0
    cw1h = cw1h if isinstance(cw1h, int) and cw1h > 0 else 0
    tok = {"in": n("input_tokens"), "out": n("output_tokens"), "cache_write": cw,
           "cache_read": n("cache_read_input_tokens")}
    p = price_for(model, extra)
    if p is None:
        return tok, None
    pin, pout, pread = p
    cost = (tok["in"] * pin + tok["out"] * pout + tok["cache_read"] * pread
            + (cw - min(cw1h, cw)) * pin * 1.25 + min(cw1h, cw) * pin * 2.0) / 1e6
    return tok, cost


def read_transcript(path: str, offset: int, last_id: str
                    ) -> Tuple[List[dict], int, str, str]:
    """New assistant usages since `offset`: ([{model, usage}], new offset,
    last message id, last assistant text). Only whole lines are read; one
    reply logged as several lines (one per content block, same id and usage)
    is counted once."""
    out: List[dict] = []
    text = ""
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except OSError:
        return out, offset, last_id, text
    end = data.rfind(b"\n")
    if end < 0:
        return out, offset, last_id, text
    for line in data[:end].splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for block in msg.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                text = block["text"]
        mid = msg.get("id") or rec.get("uuid") or ""
        if mid and mid == last_id:
            continue
        if isinstance(msg.get("usage"), dict):
            out.append({"model": msg.get("model") or "", "usage": msg["usage"]})
            last_id = mid
    return out, offset + end + 1, last_id, text


def refresh_cost(store: Any, row: dict, cfg: Optional[dict] = None) -> dict:
    """Read what is new in the run's transcript; update tokens and cost.

    Incremental (an offset is kept), so calling it on every look is cheap.
    Then the per-run cap: reaching it marks the run capped and records it.
    """
    cfg = read_config() if cfg is None else cfg
    path = row.get("transcript_path") or ""
    fields: Dict[str, Any] = {}
    if row.get("tool") == "claude" and path and os.path.exists(path):
        size = os.path.getsize(path)
        if size > (row.get("transcript_offset") or 0):
            usages, off, last, text = read_transcript(path, row.get("transcript_offset") or 0,
                                                      row.get("last_msg_id") or "")
            cost = row.get("cost_usd") or 0.0
            tk = {k: row.get(f"tokens_{k}") or 0 for k in ("in", "out", "cache_write", "cache_read")}
            model = row.get("model") or ""
            unpriced = ""
            for u in usages:
                t, c = usage_cost(u["model"], u["usage"], cfg.get("agent_prices"))
                for k in tk:
                    tk[k] += t[k]
                model = u["model"] or model
                if c is None:
                    known = False
                    unpriced = u["model"] or "an unnamed model"
                else:
                    cost += c
            # Known only while every reply so far had a price; one unpriced
            # reply makes the whole run "cost unknown" for good.
            seen = any(tk.values())
            fields.update(transcript_offset=off, last_msg_id=last, model=model or None,
                          tokens_in=tk["in"], tokens_out=tk["out"],
                          tokens_cache_write=tk["cache_write"], tokens_cache_read=tk["cache_read"],
                          cost_usd=round(cost, 6),
                          cost_known=int(seen and not unpriced and not row.get("cost_note")))
            if unpriced:
                fields["cost_note"] = f"no price for {unpriced}"
            if text and row.get("state") in ("done", "exited"):
                fields["message"] = text.strip()[:500]
    if fields:
        store.update_agent(row["id"], **fields)
        row = dict(row, **fields)
    cap = caps(cfg)["session_usd"]
    if cap and row.get("cost_known") and (row.get("cost_usd") or 0) >= cap and not row.get("capped"):
        reason = f"reached the ${cap:g} per-run cost cap (${row['cost_usd']:.2f})"
        store.update_agent(row["id"], capped=reason)
        store.record("agent.capped", {"run": row["id"], "reason": reason}, row.get("task_id"))
        row = dict(row, capped=reason)
    return row


def day_start(now: Optional[float] = None) -> float:
    t = time.localtime(now or time.time())
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def spend_today(rows: List[dict]) -> Dict[str, Any]:
    """Known cost of runs active today, and how many runs' cost is unknown."""
    since = day_start()
    today = [r for r in rows if (r.get("updated_at") or 0) >= since
             and (r.get("tokens_in") or r.get("tokens_out") or r.get("state") != "queued")]
    usd = sum(r.get("cost_usd") or 0 for r in today if r.get("cost_known"))
    unknown = sum(1 for r in today if not r.get("cost_known") and r.get("state") != "queued")
    return {"usd": round(usd, 4), "unknown": unknown}


def cost_text(r: dict) -> str:
    if r.get("cost_known"):
        return f"${(r.get('cost_usd') or 0):.2f}"
    return "cost unknown"


# ─────────────────────────────────────────────────────────────────────────────
# Reconcile: launched runs whose process ended
# ─────────────────────────────────────────────────────────────────────────────


def reconcile(store: Any, snaps: Optional[Dict[str, Optional[dict]]] = None) -> List[str]:
    """Mark launched runs whose window has ended `exited` or `failed`.

    The window was made with remain-on-exit, so tmux keeps the exit status: a
    dead pane is a definite answer, and no terminal output is read. A run
    whose whole session is gone (killed, a reboot) has ended with no status.
    Returns the ids that changed.
    """
    import wstmux
    snaps = {} if snaps is None else snaps
    changed = []
    for r in store.agents(include_ended=False):
        if not r["launched"] or r["state"] == "queued" or not r.get("tmux_session"):
            continue
        if r["state"] == "starting" and time.time() - (r.get("updated_at") or 0) < 10:
            continue            # still being made; its window may not exist yet
        sock = r.get("tmux_socket") or wstmux.SOCKET
        if sock not in snaps:
            try:
                snaps[sock] = wstmux.Tmux(socket=sock).snapshot()
            except wstmux.TmuxError:
                snaps[sock] = None
        snap = snaps[sock]
        if snap is None:
            continue            # tmux unreadable: unknown, so nothing is decided
        ses = snap.get(r["tmux_session"])
        win = next((w for w in (ses or {}).get("windows", []) if w["name"] == r["window"]), None)
        if win is not None and not win["dead"]:
            continue
        code = win.get("exit_status") if win else None
        sig = win.get("exit_signal") if win else None
        state = "failed" if code not in (None, 0) or sig else "exited"
        msg = f"killed by signal {sig}" if sig else (f"exited {code}" if code else "")
        if store.update_agent(r["id"], only_from=("starting", "working", "waiting", "done"),
                              state=state, exit_status=code if not sig else 128 + max(sig, 0),
                              ended_at=time.time(), **({"message": msg} if msg else {})):
            store.record(f"agent.{state}", {"run": r["id"], "exit_status": code, "signal": sig,
                                            "window_gone": win is None}, r.get("task_id"))
            changed.append(r["id"])
    return changed


# ─────────────────────────────────────────────────────────────────────────────
# Launch, queue, stop, reply  (CLI side: these need the engine, `W`)
# ─────────────────────────────────────────────────────────────────────────────

W: Any = None


def bind(engine: Any) -> None:
    global W
    W = engine
    import wstask
    wstask.bind(engine)


class AgentError(Exception):
    pass


def agent_binary(tool: str) -> Optional[str]:
    """`WS_AGENT_CLAUDE` / `WS_AGENT_CODEX` name one explicitly (tests use a
    stand-in; a wrapper can add flags); else the tool on PATH."""
    import shutil
    o = os.environ.get(f"WS_AGENT_{tool.upper()}")
    if o:
        return o if os.access(o, os.X_OK) else None
    extra = [os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    have = [p for p in os.environ.get("PATH", "").split(":") if p]
    return shutil.which(tool, path=":".join(have + [p for p in extra if p not in have]))


def start(store: Any, task: dict, tool: str, brief: str, cfg: Optional[dict] = None) -> dict:
    """Start a run in the task's session now, or queue it. Returns the row."""
    if tool not in TOOLS:
        raise AgentError(f"--agent must be one of {', '.join(TOOLS)}")
    if task.get("state") == "done":
        raise AgentError(f"{task['id']} is done; start a new task")
    if not (brief or "").strip():
        raise AgentError("a brief is needed: --brief \"what to do\"")
    if agent_binary(tool) is None:
        raise AgentError(f"{tool} not found on PATH (or WS_AGENT_{tool.upper()} is not executable)")
    now = time.time()
    row = store.add_agent({"id": new_run_id(tool), "tool": tool, "task_id": task["id"],
                           "cwd": task.get("worktree_path"), "state": "queued", "launched": 1,
                           "brief": brief, "queued_at": now})
    store.record("agent.queued", {"run": row["id"], "tool": tool, "brief": brief[:500]},
                 task["id"])
    drain(store, cfg)
    return store.agent(row["id"]) or row


def drain(store: Any, cfg: Optional[dict] = None) -> List[dict]:
    """Start queued runs while a slot is free and today's cap allows."""
    cfg = read_config() if cfg is None else cfg
    reconcile(store)
    c = caps(cfg)
    out = []
    while True:
        if c["day_usd"] is not None:
            rows = [refresh_cost(store, r, cfg) for r in store.agents()]
            if spend_today(rows)["usd"] >= c["day_usd"]:
                break
        row = store.claim_queued(c["max_running"])
        if row is None:
            break
        out.append(launch_now(store, row))
    return out


def launch_now(store: Any, row: dict) -> dict:
    """The claimed run (state `starting`) into an `agent` window."""
    import wstask
    import wstmux
    t = store.task(row["task_id"]) if row.get("task_id") else None

    def fail(why: str) -> dict:
        store.update_agent(row["id"], state="failed", message=why, ended_at=time.time())
        store.record("agent.failed", {"run": row["id"], "error": why}, row.get("task_id"))
        return dict(store.agent(row["id"]) or row)

    if t is None or t.get("state") == "done":
        return fail("its task is gone or done")
    binary = agent_binary(row["tool"])
    if binary is None:
        return fail(f"{row['tool']} not found")
    try:
        tmux, name, _ = wstask.ensure_session(store, t)
    except (wstask.TaskError, wstmux.TmuxMissing) as e:
        return fail(str(e))
    have = {w["name"] for w in ((tmux.snapshot() or {}).get(name) or {}).get("windows", [])}
    win, n = "agent", 1
    while win in have:
        n += 1
        win = f"agent-{n}"
    vars = {"WS_TASK": t["id"], "WS_AGENT_RUN": row["id"]}
    if t.get("port"):
        vars["PORT"] = str(t["port"])
    try:
        tmux.new_window(name, win, t["worktree_path"], [binary, row["brief"]], keep=True,
                        vars=vars)
    except wstmux.TmuxError as e:
        return fail(f"tmux: {e}")
    t = store.task(t["id"]) or t
    store.update_task(t["id"], windows=list(t.get("windows") or []) + [win], agent=row["tool"])
    store.update_agent(row["id"], tmux_socket=tmux.socket, tmux_session=name, window=win,
                       started_at=time.time())
    pid = tmux.pane_pid(name, win)
    p = wstask.settle(pid) if pid else None
    if p is None:
        snap = (tmux.snapshot() or {}).get(name) or {}
        w = next((w for w in snap.get("windows", []) if w["name"] == win), None)
        code = w.get("exit_status") if w else None
        store.update_agent(row["id"], state="failed", exit_status=code, ended_at=time.time(),
                           message=f"{row['tool']} exited at once"
                                   + ("" if code is None else f" ({code})"))
        store.record("agent.failed", {"run": row["id"], "exit_status": code}, t["id"])
        return dict(store.agent(row["id"]) or row)
    # `starting` -> `working` unless a hook already moved it on.
    store.update_agent(row["id"], pid=pid, pid_started=p.started, command=p.command)
    store.update_agent(row["id"], only_from=("starting",), state="working")
    store.record("window.added", {"window": win, "command": row["tool"]}, t["id"])
    store.record("agent.started", {"run": row["id"], "tool": row["tool"], "pid": pid,
                                   "window": win}, t["id"])
    return dict(store.agent(row["id"]) or row)


def find_run(store: Any, ref: str, want_live: bool = True) -> dict:
    """A run by id, or the newest live run of a task (id, branch or path)."""
    r = store.agent(ref)
    if r:
        return r
    import wstask
    t = wstask.find_task(store, ref)
    runs = [r for r in store.agents() if r.get("task_id") == t["id"]]
    live = [r for r in runs if r["state"] in ("queued", "starting", "working", "waiting", "done")]
    pick = live or ([] if want_live else runs)
    if not pick:
        raise AgentError(f"{t['id']} has no {'live ' if want_live else ''}agent run")
    # Waiting first: that is the one a reply is for.
    pick.sort(key=lambda r: (r["state"] != "waiting", -(r.get("updated_at") or 0)))
    return pick[0]


def identity_ok(r: dict) -> Tuple[bool, str]:
    """Is the process recorded for this run still that process?"""
    pid = r.get("pid")
    if not pid:
        return False, "no process was recorded for it"
    p = W.process_table([pid]).get(pid)
    if not W.alive(p):
        return False, f"its process {pid} has ended"
    if p.started != r.get("pid_started") or p.command != r.get("command"):
        return False, f"pid {pid} is now {p.command}, not the {r.get('command')} that was started"
    return True, ""


def uncommitted(path: Optional[str]) -> int:
    if not path or not os.path.isdir(path):
        return 0
    rc, out, _ = W.sh(["git", "-C", path, "status", "--porcelain"], timeout=10)
    return len([l for l in out.splitlines() if l.strip()]) if rc == 0 else 0


def stop(store: Any, r: dict, yes: bool, if_queued: bool = False) -> dict:
    """End a run work-state started -- only after its identity still matches.

    Either kind is shown first and ended only with `yes`: a queued run as
    itself, a live one with what is uncommitted in its folder. `if_queued` is
    the answer to a preview that said "queued": should the run have started
    since, it is refused, because nobody agreed to stop a working agent.
    """
    import signal
    started = {"status": "refused", "run": r["id"],
               "reason": "it left the queue meanwhile, so it was not stopped"}
    if r["state"] == "queued":
        if not yes:
            return {"status": "confirm", "run": r["id"], "tool": r["tool"], "pid": None,
                    "command": "", "window": "", "uncommitted": 0, "state": "queued"}
        if not store.update_agent(r["id"], only_from=("queued",), state="stopped",
                                  ended_at=time.time()):
            return started
        store.record("agent.stopped", {"run": r["id"], "was": "queued"}, r.get("task_id"))
        return {"status": "cancelled", "run": r["id"]}
    if if_queued:
        return started
    if not r.get("launched"):
        return {"status": "refused", "run": r["id"],
                "reason": "started outside work-state: observe-only, stop it where it runs"}
    if r["state"] not in ("starting", "working", "waiting", "done"):
        return {"status": r["state"], "run": r["id"], "reason": "already ended"}
    ok, why = identity_ok(r)
    if not ok:
        reconcile(store)
        return {"status": "gone", "run": r["id"], "reason": why}
    t = store.task(r["task_id"]) if r.get("task_id") else None
    dirty = uncommitted((t or {}).get("worktree_path"))
    plan = {"run": r["id"], "tool": r["tool"], "pid": r["pid"], "command": r["command"],
            "window": f"{r.get('tmux_session')}:{r.get('window')}", "uncommitted": dirty,
            "state": r["state"]}
    if not yes:
        return dict(plan, status="confirm")
    try:
        os.killpg(r["pid"], signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        return dict(plan, status="refused", reason=f"not permitted to signal {r['pid']}")
    deadline = time.time() + 5
    while time.time() < deadline and identity_ok(r)[0]:
        time.sleep(0.1)
    still = identity_ok(r)[0]
    if not still:
        store.update_agent(r["id"], state="stopped", ended_at=time.time())
        store.record("agent.stopped", {"run": r["id"], "pid": r["pid"], "uncommitted": dirty},
                     r.get("task_id"))
    return dict(plan, status="still_running" if still else "stopped")


def reply_target(r: dict) -> Tuple[Optional[List[str]], str]:
    """(tmux argv prefix + target, reason). None when the run cannot be
    reached: only a pane work-state made, or one a hook named and that still
    runs an agent, is ever typed into."""
    import wstmux
    tm = wstmux.binary()
    if tm is None:
        return None, wstmux.NOT_FOUND
    if r.get("launched"):
        if r["state"] not in ("starting", "working", "waiting", "done"):
            return None, f"it has {r['state']}"
        ok, why = identity_ok(r)
        if not ok:
            return None, why
        return [tm, "-L", r.get("tmux_socket") or wstmux.SOCKET, "send-keys", "-t",
                f"={r['tmux_session']}:={r['window']}"], ""
    pane, path = r.get("tmux_pane"), r.get("tmux_path")
    if not pane or not path:
        return None, "started outside work-state and not in a tmux pane it can see: observe-only"
    import subprocess
    p = subprocess.run([tm, "-S", path, "display-message", "-p", "-t", pane,
                        "#{pane_current_command}"], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, timeout=5)
    cmd = p.stdout.strip()
    if p.returncode != 0:
        return None, "its tmux pane is gone"
    if cmd not in ("claude", "codex", "node", "bun") and not cmd.startswith("claude"):
        return None, f"its tmux pane now runs {cmd or 'nothing'}, not the agent"
    return [tm, "-S", path, "send-keys", "-t", pane], ""


def reply(store: Any, r: dict, text: str, force: bool = False) -> dict:
    """Type `text` into the agent and press Enter. Literal (`-l`): nothing in
    the text is read as a tmux key name."""
    import subprocess
    if not text:
        raise AgentError("nothing to send")
    if r.get("capped") and not force:
        return {"status": "refused", "run": r["id"],
                "reason": f"{r['capped']}; --force sends it anyway"}
    argv, why = reply_target(r)
    if argv is None:
        return {"status": "refused", "run": r["id"], "reason": why}
    for extra in (["-l", text], ["Enter"]):
        p = subprocess.run(argv + extra, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, timeout=5)
        if p.returncode != 0:
            return {"status": "failed", "run": r["id"], "reason": p.stderr.strip()[-300:]}
    store.update_agent(r["id"], only_from=("waiting", "done"), state="working", message="")
    store.record("agent.replied", {"run": r["id"], "text": text[:500]}, r.get("task_id"))
    return {"status": "sent", "run": r["id"]}


# ─────────────────────────────────────────────────────────────────────────────
# Views
# ─────────────────────────────────────────────────────────────────────────────


def view(store: Any, include_ended: bool = False, cfg: Optional[dict] = None) -> dict:
    """Runs with fresh cost, the caps, today's spend. What `ws agent ls`
    prints and the inbox reads."""
    cfg = read_config() if cfg is None else cfg
    reconcile(store)
    rows = [refresh_cost(store, r, cfg) for r in store.agents(include_ended=True)]
    shown = rows if include_ended else [r for r in rows if r["state"] in
                                        ("queued", "starting", "working", "waiting", "done")
                                        or (r.get("ended_at") or 0) > time.time() - 86400]
    for r in shown:
        r["cost_text"] = cost_text(r)
        r["replyable"] = bool(r.get("launched") or (r.get("tmux_pane") and r.get("tmux_path")))
    c = caps(cfg)
    spend = spend_today(rows)
    return {"runs": shown, "caps": c, "busy": store.busy_agents(),
            "queued": sum(1 for r in rows if r["state"] == "queued"), "today": spend,
            "day_capped": bool(c["day_usd"] is not None and spend["usd"] >= c["day_usd"])}


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────


def _out(obj: Any, as_json: bool, text: str) -> None:
    print(json.dumps(obj, indent=2) if as_json else text)


def run_cli(args, cfg: dict) -> int:
    import wstask
    import wstmux
    as_json = bool(getattr(args, "json", False))
    C = W.C
    try:
        store = wstask.open_store()
    except wstask.TaskError as e:
        W.die(str(e))
        return 2
    try:
        cmd = getattr(args, "agent_cmd", None) or "ls"
        if cmd == "start":
            t = wstask.find_task(store, args.task)
            r = start(store, t, args.tool, args.brief, cfg)
            if r["state"] == "queued":
                c = caps(cfg)
                why = "today's cost cap is reached" if view(store, cfg=cfg)["day_capped"] \
                    else f"{store.busy_agents()} of {c['max_running']} agent slots are busy"
                _out(dict(r, reason=why), as_json,
                     f"{C.yellow}queued{C.off} {r['id']} for {t['id']} {C.dim}({why}; starts "
                     f"when one frees){C.off}")
                return 0
            if r["state"] == "failed":
                _out(r, as_json, f"{C.red}failed{C.off} {r['id']}: {r.get('message')}")
                return 1
            _out(r, as_json, f"{C.green}started{C.off} {r['tool']} in {r['tmux_session']}:"
                             f"{r['window']} {C.dim}· ws task attach {t['id']} {r['window']}"
                             f" · ws agent reply {t['id']} \"...\"{C.off}")
            return 0
        if cmd == "drain":
            out = drain(store, cfg)
            if not getattr(args, "quiet", False):
                _out(out, as_json, "\n".join(f"started {r['id']} ({r['state']})" for r in out)
                     or "nothing to start")
            return 0
        if cmd == "stop":
            r = find_run(store, args.run)
            res = stop(store, r, bool(args.yes), bool(getattr(args, "if_queued", False)))
            if as_json:
                print(json.dumps(res, indent=2))
            elif res["status"] == "confirm" and res["state"] == "queued":
                print(f"Would take {res['tool']} off the queue. It has not started.")
                print(f"{C.dim}ws agent stop {args.run} --yes --if-queued{C.off}")
            elif res["status"] == "confirm":
                print(f"Would stop {res['tool']} ({res['command']}, pid {res['pid']}) in "
                      f"{res['window']}, {res['state']}.")
                if res["uncommitted"]:
                    print(f"{C.yellow}{res['uncommitted']} uncommitted change"
                          f"{'s' if res['uncommitted'] != 1 else ''} in its folder stay where "
                          f"they are.{C.off}")
                print(f"{C.dim}ws agent stop {args.run} --yes{C.off}")
            else:
                print(f"{res['status']} {res['run']}" + (f" {C.dim}{res['reason']}{C.off}"
                                                         if res.get("reason") else ""))
            if res["status"] in ("stopped", "cancelled"):
                drain(store, cfg)
            return 0 if res["status"] in ("stopped", "cancelled", "confirm") else 1
        if cmd == "reply":
            r = find_run(store, args.run)
            res = reply(store, r, " ".join(args.text), bool(getattr(args, "force", False)))
            _out(res, as_json, f"{res['status']} {res['run']}" +
                 (f" {C.dim}{res['reason']}{C.off}" if res.get("reason") else ""))
            return 0 if res["status"] == "sent" else 1
        v = view(store, include_ended=bool(getattr(args, "all", False)), cfg=cfg)
        if as_json:
            print(json.dumps(v, indent=2))
            return 0
        c = v["caps"]
        head = f"{v['busy']} of {c['max_running']} agent slots busy"
        if v["queued"]:
            head += f", {v['queued']} queued"
        spend = f"today ${v['today']['usd']:.2f}"
        if v["today"]["unknown"]:
            spend += f" + {v['today']['unknown']} run{'s' if v['today']['unknown'] != 1 else ''} cost unknown"
        if c["day_usd"]:
            spend += f" of ${c['day_usd']:g}"
        print(f"{C.dim}{head} · {spend}{C.off}")
        if not v["runs"]:
            print(f"{C.dim}No agents yet. `ws agent start <task> --agent claude --brief \"...\"`{C.off}")
        for r in v["runs"]:
            where = r.get("task_id") or f"untracked · {r.get('cwd')}"
            msg = (r.get("message") or "").splitlines()[0][:70] if r.get("message") else ""
            cap = f" {C.yellow}capped{C.off}" if r.get("capped") else ""
            print(f"{C.bold}{r['id']:<18}{C.off} {r['tool']:<6} {r['state']:<9} "
                  f"{r['cost_text']:<13}{cap} {where} {C.dim}{msg}{C.off}")
        return 0
    except (AgentError, wstask.TaskError, wstmux.TmuxMissing) as e:
        W.die(str(e))
        return 2
    finally:
        store.close()
