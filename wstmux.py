"""The task supervisor's process host: tmux, on a socket of its own.

Every task gets one tmux session, `ws-<task id>`, on the tmux server named
`work-state` (`tmux -L work-state`), never the server a person's own
`tmux` talks to. A tmux server outlives whoever started it, so quitting the
app, restarting the daemon or closing a terminal leaves every shell and dev
server a task runs exactly where it was; any terminal (or SSH) can attach.

This module only speaks to tmux. It knows nothing of the task store or the
engine, so the CLI (`wstask.py`) and the daemon (`wsdaemon.py`) share it.

Targets are always written `=name`: tmux otherwise matches a session by
prefix, and `ws-demo` would find `ws-demo-2` once `ws-demo` had ended --
"kill only its own session" depends on that one character.

Stdlib only, like the engine.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Sequence

# The one place the tmux server name is written; everything else reads this.
SOCKET = "work-state"
PREFIX = "ws-"
NOT_FOUND = "tmux not found — `brew install tmux`"
# Where a launchd agent or an app finds Homebrew's tmux: they start with
# almost no PATH.
_PATH_EXTRA = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]


class TmuxMissing(Exception):
    def __init__(self) -> None:
        super().__init__(NOT_FOUND)


class TmuxError(Exception):
    pass


def socket_name() -> str:
    """`WS_TMUX_SOCKET` wins, so tests and scratch runs never meet the real
    server -- the same reason `WS_SOCKET` exists for the daemon."""
    return os.environ.get("WS_TMUX_SOCKET") or SOCKET


def binary() -> Optional[str]:
    """The tmux to run, or None. `WS_TMUX` names one explicitly (an empty or
    missing path there means "act as if tmux is not installed")."""
    if "WS_TMUX" in os.environ:
        p = os.environ["WS_TMUX"]
        return p if p and os.access(p, os.X_OK) else None
    have = [p for p in os.environ.get("PATH", "").split(":") if p]
    return shutil.which("tmux", path=":".join(have + [p for p in _PATH_EXTRA if p not in have]))


def session_name(task_id: str) -> str:
    """`ws-<id>` in the characters tmux takes without question.

    tmux refuses `.` and `:` in a session name (they separate window and
    pane in a target) and treats a leading `=` as "exact match"; task ids are
    slugs already, so this only matters for one written by hand.
    """
    return PREFIX + (re.sub(r"[^A-Za-z0-9_-]", "-", task_id).strip("-") or "task")


def window_name(text: str) -> str:
    """A window name from a command: its program's basename, tmux-safe."""
    first = (text.split() or ["sh"])[0]
    return re.sub(r"[^A-Za-z0-9_-]", "-", os.path.basename(first)).strip("-")[:24] or "sh"


class Tmux:
    """One tmux server, by socket name."""

    def __init__(self, socket: Optional[str] = None, path: Optional[str] = None):
        self.socket = socket or socket_name()
        self.path = path or binary()

    @property
    def available(self) -> bool:
        return self.path is not None

    def argv(self, *args: str) -> List[str]:
        if self.path is None:
            raise TmuxMissing()
        return [self.path, "-L", self.socket, *args]

    def run(self, *args: str, env: Optional[Dict[str, str]] = None,
            timeout: float = 10) -> subprocess.CompletedProcess:
        e = dict(env if env is not None else os.environ)
        e.pop("TMUX", None)        # inside someone's own tmux, still talk to ours
        try:
            return subprocess.run(self.argv(*args), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, env=e, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise TmuxError(f"tmux {args[0]} timed out")

    def check(self, *args: str, env: Optional[Dict[str, str]] = None) -> str:
        p = self.run(*args, env=env)
        if p.returncode != 0:
            raise TmuxError((p.stderr or p.stdout).strip() or f"tmux {args[0]} exited {p.returncode}")
        return p.stdout

    # ── reading ─────────────────────────────────────────────────────────────

    def has(self, name: str) -> bool:
        return self.available and self.run("has-session", "-t", f"={name}").returncode == 0

    _WFMT = "\t".join(("#{session_name}", "#{window_index}", "#{window_name}", "#{pane_pid}",
                       "#{pane_dead}", "#{pane_dead_status}", "#{pane_current_command}",
                       "#{session_attached}", "#{pane_dead_signal}"))

    def snapshot(self) -> Optional[Dict[str, dict]]:
        """Every session on this server with its windows, or None when tmux
        is not installed. No server running is an empty dict, not an error:
        asking never starts one."""
        if not self.available:
            return None
        p = self.run("list-windows", "-a", "-F", self._WFMT)
        if p.returncode != 0:
            err = (p.stderr or "").lower()
            if "no server running" in err or "error connecting" in err or "no such file" in err:
                return {}
            raise TmuxError((p.stderr or "").strip() or "tmux list-windows failed")
        out: Dict[str, dict] = {}
        for line in p.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 8:
                continue
            sname, idx, wname, pid, dead, status, cmd, attached = parts[:8]
            sig = parts[8] if len(parts) > 8 else ""
            s = out.setdefault(sname, {"name": sname, "attached": attached not in ("", "0"),
                                       "windows": []})
            s["windows"].append({
                "index": int(idx) if idx.isdigit() else idx, "name": wname,
                "pid": int(pid) if pid.isdigit() else None,
                "dead": dead == "1",
                "exit_status": int(status) if status.lstrip("-").isdigit() else None,
                # tmux reports a death by signal here, not as an exit status.
                "exit_signal": _signal_number(sig),
                "command": cmd})
        return out

    def pane_pid(self, session: str, window: str) -> Optional[int]:
        p = self.run("display-message", "-p", "-t", f"={session}:={window}", "#{pane_pid}")
        out = p.stdout.strip()
        return int(out) if p.returncode == 0 and out.isdigit() else None

    # ── making ──────────────────────────────────────────────────────────────

    def new_session(self, name: str, cwd: str, env: Dict[str, str],
                    vars: Dict[str, str]) -> None:
        """Detached, with one window `shell`. `vars` are set on the session,
        so every window it ever opens has them (`PORT`, `WS_TASK`)."""
        args = ["new-session", "-d", "-s", name, "-n", "shell", "-c", cwd]
        for k, v in vars.items():
            args += ["-e", f"{k}={v}"]
        self.check(*args, env=env)

    def new_window(self, session: str, window: str, cwd: str, argv: Sequence[str],
                   log: Optional[str] = None, keep: bool = True,
                   vars: Optional[Dict[str, str]] = None) -> None:
        """A detached window running `argv` (exec'd directly, no shell).

        The pipe to the log and `remain-on-exit` go in the same tmux command
        as the window: tmux runs one command list to its end before it reads
        any pane's output or reaps any child, so neither the first line of
        output nor a command that exits at once can slip past them.
        """
        args = ["new-window", "-d", "-t", f"={session}:", "-n", window, "-c", cwd]
        for k, v in (vars or {}).items():
            args += ["-e", f"{k}={v}"]
        args += ["--", *argv]
        target = f"={session}:={window}"
        if log:
            args += [";", "pipe-pane", "-t", target, "cat >> " + _sq(log)]
        if keep:
            args += [";", "set-option", "-w", "-t", target, "remain-on-exit", "on"]
        self.check(*args)

    def kill_session(self, name: str) -> bool:
        return self.available and self.run("kill-session", "-t", f"={name}").returncode == 0

    def attach_argv(self, session: str, window: Optional[str] = None) -> List[str]:
        target = f"={session}" + (f":={window}" if window else "")
        return self.argv("attach-session", "-t", target)


def _signal_number(sig: str) -> Optional[int]:
    """`#{pane_dead_signal}`: tmux 3.x writes a name (`term`), others a number."""
    sig = (sig or "").strip()
    if not sig or sig == "0":
        return None
    if sig.isdigit():
        return int(sig)
    import signal
    try:
        return int(signal.Signals["SIG" + sig.upper().replace("SIG", "")])
    except KeyError:
        return -1               # a death by a signal tmux named and Python does not know


def _sq(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def task_of(session: str) -> Optional[str]:
    """The task id a session name was made from, if it is one of ours."""
    return session[len(PREFIX):] if session.startswith(PREFIX) and len(session) > len(PREFIX) else None


def describe(snap: Optional[Dict[str, dict]], tasks: Sequence[Dict[str, Any]]) -> dict:
    """Sessions joined to tasks: what the daemon's `sessions` answers.

    `vanished`: live tasks whose recorded session is not on the server.
    `strays`: sessions no task claims -- reported, never killed.
    """
    if snap is None:
        return {"available": False, "error": NOT_FOUND, "sessions": [], "vanished": [],
                "strays": []}
    by_session = {t["session"]: t for t in tasks if t.get("session")}
    sessions = []
    for name in sorted(snap):
        s = dict(snap[name])
        t = by_session.get(name)
        s["task_id"] = t["id"] if t else None
        sessions.append(s)
    vanished = [t["id"] for t in tasks
                if t.get("session") and t.get("session_state") == "running"
                and t["session"] not in snap]
    strays = [s["name"] for s in sessions if s["task_id"] is None]
    return {"available": True, "sessions": sessions, "vanished": vanished, "strays": strays}
