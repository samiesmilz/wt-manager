"""`ws hooks install|status|uninstall`: work-state's entries in the agents' own configs.

    Claude Code   $CLAUDE_CONFIG_DIR/settings.json, else ~/.claude/settings.json
                  hooks Notification, Stop, UserPromptSubmit, SessionEnd
    Codex         $CODEX_HOME/config.toml, else ~/.codex/config.toml
                  the top-level `notify` program

These are the owner's files, so the rules are strict:

  * merge, never overwrite: every hook already there stays, in its place;
  * show the exact diff, and write only with `--yes`;
  * back the file up (`<name>.ws-backup-<time>`) before the first byte changes;
  * idempotent: a second install changes nothing; one from a moved engine
    updates only work-state's own lines;
  * `uninstall` removes only work-state's entries (recognised by `wshook.py`
    in the command), and nothing else.

Codex's config is TOML with tables, which no stdlib reader on Python 3.9 can
round-trip. It is edited line by line: work-state's `notify` goes in the
top-level block (before the first `[table]`), under a marker comment, and is
the only line ever written or removed. Codex runs one notify program; if the
file already names another, install refuses and prints the line to merge by
hand rather than replace it.

The hook command calls `wshook.py` beside this file directly (not `ws` on
PATH, which an agent's environment may not have), with the Python that ran
the install.

Stdlib only, like the engine.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shlex
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import wsagent

MARK = "wshook.py"
CODEX_COMMENT = "# work-state: tells `ws` when a Codex turn ends (ws hooks uninstall removes this)"


def engine_dir() -> str:
    return os.path.dirname(os.path.realpath(__file__))


def hook_script() -> str:
    return os.path.join(engine_dir(), "wshook.py")


def claude_settings(override: Optional[str] = None) -> Path:
    if override:
        return Path(override).expanduser()
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(d).expanduser() if d else Path.home() / ".claude") / "settings.json"


def codex_config(override: Optional[str] = None) -> Path:
    if override:
        return Path(override).expanduser()
    d = os.environ.get("CODEX_HOME")
    return (Path(d).expanduser() if d else Path.home() / ".codex") / "config.toml"


def claude_command(event: str) -> str:
    return " ".join(shlex.quote(a) for a in (sys.executable, hook_script(), "claude", event))


def codex_argv() -> List[str]:
    return [sys.executable, hook_script(), "codex"]


# ─────────────────────────────────────────────────────────────────────────────
# Claude Code: settings.json
# ─────────────────────────────────────────────────────────────────────────────


def _indent_of(text: str) -> int:
    m = re.search(r"^\{\s*\n([ \t]+)\S", text)
    return len(m.group(1).expandtabs(4)) if m else 2


def _is_ours(h: Any) -> bool:
    return isinstance(h, dict) and MARK in str(h.get("command") or "")


def claude_merge(data: dict, install: bool) -> dict:
    """A copy of `data` with work-state's hooks added (or removed).

    Each event gets one matcher group holding only work-state's command, so
    removing it later never has to edit a group someone else wrote. A group
    of theirs that happens to contain our command (hand-merged) keeps its
    other hooks either way.
    """
    out = json.loads(json.dumps(data))
    hooks = out.get("hooks")
    if hooks is None:
        hooks = {}
    if not isinstance(hooks, dict):
        raise ValueError('"hooks" in settings.json is not an object; not touching it')
    for event in wsagent.CLAUDE_HOOKS:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise ValueError(f'"hooks.{event}" is not a list; not touching it')
        want = claude_command(event)
        kept: List[Any] = []
        found = False
        for g in groups:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list) \
                    and any(_is_ours(h) for h in g["hooks"]):
                others = [h for h in g["hooks"] if not _is_ours(h)]
                if install and not found:
                    found = True
                    mine = [dict(h, command=want) for h in g["hooks"] if _is_ours(h)][:1]
                    kept.append(dict(g, hooks=others + mine))
                elif others:
                    kept.append(dict(g, hooks=others))
            else:
                kept.append(g)
        if install and not found:
            kept.append({"hooks": [{"type": "command", "command": want, "timeout": 10}]})
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    if hooks:
        out["hooks"] = hooks
    else:
        out.pop("hooks", None)
    return out


def claude_status(data: dict) -> Dict[str, Any]:
    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    have = {}
    for event in wsagent.CLAUDE_HOOKS:
        cmds = [h.get("command") for g in (hooks.get(event) or []) if isinstance(g, dict)
                for h in (g.get("hooks") or []) if _is_ours(h)]
        have[event] = cmds[0] if cmds else None
    return have


def claude_plan(path: Path, install: bool) -> Tuple[str, str]:
    """(old text, new text) for settings.json."""
    old = path.read_text() if path.exists() else ""
    try:
        data = json.loads(old) if old.strip() else {}
    except ValueError as e:
        raise ValueError(f"{path} is not valid JSON ({e}); not touching it")
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object; not touching it")
    new_data = claude_merge(data, install)
    if new_data == data:
        return old, old
    new = json.dumps(new_data, indent=_indent_of(old) if old else 2, ensure_ascii=False) + "\n"
    return old, new


# ─────────────────────────────────────────────────────────────────────────────
# Codex: config.toml, line by line
# ─────────────────────────────────────────────────────────────────────────────

_TABLE = re.compile(r"^\s*\[")
_NOTIFY = re.compile(r"^\s*notify\s*=")


def toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def codex_line() -> str:
    return "notify = [" + ", ".join(toml_str(a) for a in codex_argv()) + "]"


def _top_level_end(lines: List[str]) -> int:
    """Index of the first table header, or len(lines)."""
    in_multi = False
    for i, line in enumerate(lines):
        s = line.strip()
        if in_multi:
            if '"""' in s or "'''" in s:
                in_multi = False
            continue
        if s.count('"""') % 2 == 1 or s.count("'''") % 2 == 1:
            in_multi = True
            continue
        if _TABLE.match(line):
            return i
    return len(lines)


def codex_find(lines: List[str]) -> Tuple[Optional[int], bool]:
    """(index of the top-level `notify` line, is it ours)."""
    end = _top_level_end(lines)
    for i in range(end):
        if _NOTIFY.match(lines[i]):
            return i, MARK in lines[i]
    return None, False


def codex_plan(path: Path, install: bool) -> Tuple[str, str]:
    old = path.read_text() if path.exists() else ""
    lines = old.splitlines()
    idx, ours = codex_find(lines)
    if install:
        line = codex_line()
        if idx is not None and not ours:
            raise ValueError(
                f"{path} already has a notify program, and Codex runs only one:\n"
                f"    {lines[idx].strip()}\n"
                f"  To have both, make yours also run:  {' '.join(shlex.quote(a) for a in codex_argv())} "
                f"<payload>\n  (or replace the line with:  {line})")
        if idx is not None:
            if lines[idx].strip() == line:
                return old, old
            lines[idx] = line
        else:
            at = _top_level_end(lines)
            while at > 0 and not lines[at - 1].strip():
                at -= 1                 # above the blank lines before the first table
            block = [CODEX_COMMENT, line]
            if at < len(lines) and lines[at].strip():
                block.append("")        # a blank already there separates it otherwise
            if at > 0 and lines[at - 1].strip():
                block.insert(0, "")
            lines[at:at] = block
    else:
        if idx is None or not ours:
            return old, old
        del lines[idx]
        if idx > 0 and lines[idx - 1].strip() == CODEX_COMMENT:
            del lines[idx - 1]
            idx -= 1
            # The blank line the install put around the block: one of the two
            # blanks now side by side goes, as does one left at either end.
            if idx > 0 and not lines[idx - 1].strip() and (idx == len(lines)
                                                           or not lines[idx].strip()):
                del lines[idx - 1]
            elif idx == 0 and lines and not lines[0].strip():
                del lines[0]
    new = "\n".join(lines) + ("\n" if lines else "")
    return old, new


# ─────────────────────────────────────────────────────────────────────────────
# Writing
# ─────────────────────────────────────────────────────────────────────────────


def diff(path: Path, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                        fromfile=str(path), tofile=f"{path} (after)"))


def write(path: Path, old: str, new: str) -> Optional[Path]:
    """Back up, then replace in one rename, keeping the file's mode."""
    backup = None
    mode = 0o600
    if path.exists():
        mode = path.stat().st_mode & 0o777
        backup = path.with_name(f"{path.name}.ws-backup-{time.strftime('%Y%m%d-%H%M%S')}")
        n = 1
        while backup.exists():
            n += 1
            backup = path.with_name(f"{path.name}.ws-backup-{time.strftime('%Y%m%d-%H%M%S')}-{n}")
        backup.write_text(old)
        os.chmod(backup, mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(new)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return backup


def status(claude_path: Path, codex_path: Path) -> Dict[str, Any]:
    out: Dict[str, Any] = {"hook_script": hook_script(),
                           "hook_script_exists": os.path.exists(hook_script())}
    try:
        data = json.loads(claude_path.read_text()) if claude_path.exists() else {}
        have = claude_status(data if isinstance(data, dict) else {})
        out["claude"] = {"path": str(claude_path), "exists": claude_path.exists(),
                         "hooks": have, "installed": all(have.values()),
                         "current": all(v == claude_command(e) for e, v in have.items())}
    except (OSError, ValueError) as e:
        out["claude"] = {"path": str(claude_path), "error": str(e)}
    try:
        lines = codex_path.read_text().splitlines() if codex_path.exists() else []
        idx, ours = codex_find(lines)
        out["codex"] = {"path": str(codex_path), "exists": codex_path.exists(),
                        "installed": bool(ours), "notify": lines[idx].strip() if idx is not None else None,
                        "current": bool(ours) and lines[idx].strip() == codex_line(),
                        "other_notify": idx is not None and not ours}
    except OSError as e:
        out["codex"] = {"path": str(codex_path), "error": str(e)}
    return out


def run_cli(args) -> int:
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "hooks_cmd", None) or "status"
    cp = claude_settings(getattr(args, "claude_settings", None))
    xp = codex_config(getattr(args, "codex_config", None))
    tools = [t for t in ("claude", "codex") if not getattr(args, "only", None) or t == args.only]
    if action == "status":
        st = status(cp, xp)
        if as_json:
            print(json.dumps(st, indent=2))
            return 0
        for t in ("claude", "codex"):
            s = st[t]
            if s.get("error"):
                print(f"{t:<7} {s['path']}: {s['error']}")
            elif s.get("installed"):
                print(f"{t:<7} installed in {s['path']}" + ("" if s["current"] else
                      "  (points at another engine copy; `ws hooks install` updates it)"))
            elif s.get("other_notify"):
                print(f"{t:<7} not installed: {s['path']} has its own notify ({s['notify']})")
            else:
                print(f"{t:<7} not installed ({s['path']})")
        if not st["hook_script_exists"]:
            print(f"warning: {st['hook_script']} does not exist")
        return 0
    install = action == "install"
    results = []
    failed = False
    for t in tools:
        path = cp if t == "claude" else xp
        try:
            old, new = (claude_plan if t == "claude" else codex_plan)(path, install)
        except (OSError, ValueError) as e:
            results.append({"tool": t, "path": str(path), "error": str(e)})
            failed = True
            continue
        r: Dict[str, Any] = {"tool": t, "path": str(path), "changed": old != new,
                             "diff": diff(path, old, new)}
        if old != new and args.yes:
            r["backup"] = str(write(path, old, new) or "") or None
            r["written"] = True
        results.append(r)
    if as_json:
        print(json.dumps({"action": action, "yes": bool(args.yes), "results": results}, indent=2))
        return 1 if failed else 0
    for r in results:
        if r.get("error"):
            print(f"{r['tool']}: {r['error']}")
        elif not r["changed"]:
            print(f"{r['tool']}: {'already installed' if install else 'nothing of work-state'} "
                  f"in {r['path']}")
        else:
            print(r["diff"].rstrip())
            if r.get("written"):
                print(f"{r['tool']}: written" + (f"; backup at {r['backup']}" if r.get("backup")
                                                 else " (new file)"))
    if not args.yes and any(r.get("changed") for r in results):
        print(f"\nNothing written. `ws hooks {action} --yes` applies the diff above.")
    return 1 if failed else 0
