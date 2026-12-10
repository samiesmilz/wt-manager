"""`ws task`: from intent to a bootstrapped checkout with a leased port.

    ws task new <issue#|PR#|branch|"title"> [--serve] [--no-install] [--dry-run]
    ws task ls
    ws task done <task>

`new` turns what you meant ("#388", a PR, a branch, a sentence) into a branch
and a worktree where the repo's worktrees already live, links the env files
the main checkout has (by name; their values are never opened), runs the
repo's install step, leases a port nobody holds and nothing listens on, and
optionally starts the dev server on it. Every step is shown as a plan before
any of it happens, and recorded in the store as a task with a timeline.

`done` stops the task's server (by the identity it was started with), gives
its port back, and then *shows* the engine's ordinary delete review for the
folder. It never deletes anything itself.

Per-repo recipes live in a committed `.wt.toml`; every key is optional and an
absent file means detected defaults:

    bootstrap   = "pnpm install --frozen-lockfile"   # or a list of commands
    dev         = "pnpm dev"                          # what --serve runs, with $PORT
    ports       = "3100-3199"                         # or [3100, 3199]
    env         = [".env.local", "apps/web/.env"]     # files to link from the main checkout
    rebuildable = ["node_modules", ".next"]           # folders that rebuild themselves

The recipe is read from the commit the task starts at (`git show ref:.wt.toml`),
so the plan shown is the plan run, whichever branch it came from.

The engine is passed in (`bind`) rather than imported: `wtmanager.py` runs as
`__main__`, and importing it again would make a second copy with its own
colours and caches.

Stdlib only, like the engine.
"""
from __future__ import annotations

import errno
import json
import os
import re
import shlex
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import wsdaemon

try:                                    # Python 3.11+
    import tomllib as _tomllib          # type: ignore
except ImportError:                     # the engine's floor is 3.9
    _tomllib = None

W: Any = None    # the engine module, set by `bind`


def bind(engine: Any) -> None:
    global W
    W = engine


DEFAULT_PORTS = (3100, 3199)
RECIPE_FILE = ".wt.toml"
RECIPE_KEYS = ("bootstrap", "dev", "ports", "env", "rebuildable")
KINDS = ("feature", "review", "fix", "spike")
BRANCH_PREFIX = {"feature": "feat/", "fix": "fix/", "spike": "spike/", "review": "review/"}
SERVER_SETTLE = 2.0     # how long a started server gets to exec into its real command


class TaskError(Exception):
    """Said to the person, then exit 2. Nothing half-made is left unexplained."""


# ─────────────────────────────────────────────────────────────────────────────
# .wt.toml
# ─────────────────────────────────────────────────────────────────────────────


class RecipeError(TaskError):
    pass


_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def read_toml_subset(text: str) -> Dict[str, Any]:
    """The part of TOML a `.wt.toml` uses: top-level `key = value`.

    Values are strings ("basic" with the usual escapes, or 'literal'),
    integers, booleans, and arrays of those (which may span lines). Comments
    and blank lines are skipped. Anything else -- a [table], a date, a dotted
    key, a float -- is refused by line number rather than half-read, because
    a recipe that silently means something else runs the wrong install.

    Python 3.11 brings `tomllib` and it is used when present; this is for the
    3.9 the engine still supports.
    """
    out: Dict[str, Any] = {}
    i, n, line = 0, len(text), 1

    def err(msg: str) -> RecipeError:
        return RecipeError(f"{RECIPE_FILE} line {line}: {msg}")

    def skip_ws(allow_newlines: bool) -> None:
        nonlocal i, line
        while i < n:
            c = text[i]
            if c in " \t\r":
                i += 1
            elif c == "\n" and allow_newlines:
                i += 1
                line += 1
            elif c == "#":
                while i < n and text[i] != "\n":
                    i += 1
            else:
                break

    def value() -> Any:
        nonlocal i, line
        if i >= n:
            raise err("a value is missing")
        c = text[i]
        if c == '"':
            if text.startswith('"""', i):
                raise err("multi-line strings are not supported here")
            i += 1
            buf = []
            while True:
                if i >= n or text[i] == "\n":
                    raise err("a string is not closed")
                c = text[i]
                if c == '"':
                    i += 1
                    return "".join(buf)
                if c == "\\":
                    esc = text[i + 1:i + 2]
                    table = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "r": "\r"}
                    if esc not in table:
                        raise err(f"unsupported escape \\{esc}")
                    buf.append(table[esc])
                    i += 2
                    continue
                buf.append(c)
                i += 1
        if c == "'":
            if text.startswith("'''", i):
                raise err("multi-line strings are not supported here")
            end = text.find("'", i + 1)
            nl = text.find("\n", i + 1)
            if end < 0 or (0 <= nl < end):
                raise err("a string is not closed")
            s = text[i + 1:end]
            i = end + 1
            return s
        if c == "[":
            i += 1
            items: List[Any] = []
            while True:
                skip_ws(True)
                if i < n and text[i] == "]":
                    i += 1
                    return items
                items.append(value())
                skip_ws(True)
                if i < n and text[i] == ",":
                    i += 1
                    continue
                skip_ws(True)
                if i < n and text[i] == "]":
                    i += 1
                    return items
                raise err("an array needs a comma or a closing ]")
        m = re.compile(r"[+-]?(?:0|[1-9](?:_?\d)*)|true|false").match(text, i)
        if m:
            tok = m.group(0)
            end = m.end()
            if end < n and text[end] not in " \t\r\n,]#":
                raise err(f"cannot read the value starting {text[i:i + 12]!r}")
            i = end
            if tok in ("true", "false"):
                return tok == "true"
            return int(tok.replace("_", ""))
        raise err(f"cannot read the value starting {text[i:i + 12]!r}")

    while True:
        skip_ws(True)
        if i >= n:
            return out
        if text[i] == "[":
            raise err("tables ([section]) are not used in .wt.toml; every key is top-level")
        m = _BARE_KEY.match(text, i)
        if not m:
            raise err(f"expected a key, found {text[i:i + 12]!r}")
        key = m.group(0)
        i = m.end()
        skip_ws(False)
        if i < n and text[i] == ".":
            raise err("dotted keys are not used in .wt.toml")
        if i >= n or text[i] != "=":
            raise err(f"expected = after {key}")
        i += 1
        skip_ws(False)
        if key in out:
            raise err(f"{key} is set twice")
        out[key] = value()
        skip_ws(False)
        if i < n and text[i] not in "\n":
            raise err(f"unexpected text after the value of {key}")


def parse_toml(text: str) -> Dict[str, Any]:
    """The subset reader decides what a `.wt.toml` may say, on every Python.

    `tomllib` (3.11+) reads all of TOML, tables included, so letting it decide
    would make the same file valid on one machine and an error on another.
    Where it exists it reads the file too, as a check on this reader: if the
    two ever disagree, that is a bug here, and it is refused, not guessed at.
    """
    data = read_toml_subset(text)
    if _tomllib is not None:
        try:
            check = _tomllib.loads(text)
        except _tomllib.TOMLDecodeError as e:
            raise RecipeError(f"{RECIPE_FILE}: {e}")
        if check != data:
            raise RecipeError(f"{RECIPE_FILE}: read two different ways; please report this file")
    return data


def _commands(v: Any, key: str) -> List[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(c, str) and c.strip() for c in v):
        raise RecipeError(f"{RECIPE_FILE}: {key} must be a command or a list of commands")
    return [c.strip() for c in v]


def _ports(v: Any) -> Tuple[int, int]:
    lo = hi = None
    if isinstance(v, int) and not isinstance(v, bool):
        lo = hi = v
    elif isinstance(v, str):
        m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", v)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
    elif isinstance(v, list) and len(v) == 2 and all(isinstance(x, int) and not isinstance(x, bool)
                                                     for x in v):
        lo, hi = v
    if lo is None or hi is None or not (1024 <= lo <= hi <= 65535):
        raise RecipeError(f'{RECIPE_FILE}: ports must be a range like "3100-3199" or [3100, 3199] '
                          f"within 1024-65535")
    return lo, hi


def _relpaths(v: Any, key: str) -> List[str]:
    if not isinstance(v, list) or not all(isinstance(p, str) and p.strip() for p in v):
        raise RecipeError(f"{RECIPE_FILE}: {key} must be a list of paths")
    out = []
    for p in v:
        p = p.strip().rstrip("/")
        parts = p.split("/")
        if p.startswith("/") or ".." in parts or not p:
            raise RecipeError(f"{RECIPE_FILE}: {key} entry {p!r} must be a path inside the repo")
        out.append(p)
    return out


def recipe_from(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a parsed `.wt.toml`. Unknown keys are refused, so a typo
    (`boostrap`) is an error rather than a silent fall back to detection."""
    unknown = sorted(k for k in raw if k not in RECIPE_KEYS)
    if unknown:
        raise RecipeError(f"{RECIPE_FILE}: unknown key{'s' if len(unknown) > 1 else ''} "
                          f"{', '.join(unknown)} (known: {', '.join(RECIPE_KEYS)})")
    r: Dict[str, Any] = {}
    if "bootstrap" in raw:
        r["bootstrap"] = _commands(raw["bootstrap"], "bootstrap")
    if "dev" in raw:
        if not isinstance(raw["dev"], str) or not raw["dev"].strip():
            raise RecipeError(f"{RECIPE_FILE}: dev must be one command")
        r["dev"] = raw["dev"].strip()
    if "ports" in raw:
        r["ports"] = _ports(raw["ports"])
    if "env" in raw:
        r["env"] = _relpaths(raw["env"], "env")
    if "rebuildable" in raw:
        r["rebuildable"] = _relpaths(raw["rebuildable"], "rebuildable")
    return r


class Tree:
    """Files at one commit, read through git -- or a folder, when there is
    no commit to read (an unborn repo)."""

    def __init__(self, gitdir: str, ref: str, folder: Optional[str] = None):
        self.gitdir, self.ref, self.folder = gitdir, ref, folder

    def read(self, path: str) -> Optional[str]:
        if self.ref:
            rc, out, _ = W.git(["show", f"{self.ref}:{path}"], gitdir=self.gitdir, timeout=10)
            return out if rc == 0 else None
        if self.folder:
            try:
                return (Path(self.folder) / path).read_text()
            except OSError:
                return None
        return None

    def has(self, path: str) -> bool:
        if self.ref:
            rc, _, _ = W.git(["cat-file", "-e", f"{self.ref}:{path}"], gitdir=self.gitdir, timeout=10)
            return rc == 0
        return bool(self.folder) and os.path.exists(os.path.join(self.folder, path))

    def mode(self, path: str) -> str:
        """`100755` for an executable file, `100644` for a plain one."""
        if self.ref:
            rc, out, _ = W.git(["ls-tree", self.ref, "--", path], gitdir=self.gitdir, timeout=10)
            return out.split(None, 1)[0] if rc == 0 and out else ""
        full = os.path.join(self.folder or "", path)
        if os.path.isfile(full):
            return "100755" if os.access(full, os.X_OK) else "100644"
        return ""


# Lockfile -> the install that reproduces it exactly. First match per family.
_DETECT: Sequence[Tuple[str, str]] = (
    ("pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
    ("bun.lock", "bun install"),
    ("bun.lockb", "bun install"),
    ("package-lock.json", "npm ci"),
    ("uv.lock", "uv sync"),
    ("Package.swift", "swift package resolve"),
)
_RUNNER = {"pnpm install --frozen-lockfile": "pnpm", "bun install": "bun", "npm ci": "npm"}


def load_recipe(tree: Tree) -> Dict[str, Any]:
    """The recipe for a commit: `.wt.toml`'s keys, the rest detected.

    Each answer says where it came from, so the plan can show it.
    """
    text = tree.read(RECIPE_FILE)
    r = recipe_from(parse_toml(text)) if text is not None else {}
    r["from_file"] = text is not None
    if "bootstrap" in r:
        r["bootstrap_from"] = RECIPE_FILE
    elif tree.mode(".wt/bootstrap"):
        r["bootstrap"] = ["./.wt/bootstrap" if tree.mode(".wt/bootstrap") == "100755"
                          else "sh .wt/bootstrap"]
        r["bootstrap_from"] = ".wt/bootstrap"
    else:
        found: List[str] = []
        for lock, cmd in _DETECT:
            if not tree.has(lock) or cmd in found:
                continue
            if cmd in _RUNNER and any(c in _RUNNER for c in found):
                continue        # one JavaScript package manager per repo, the first lockfile's
            found.append(cmd)
        r["bootstrap"] = found
        r["bootstrap_from"] = "detected" if found else "none"
    if "dev" in r:
        r["dev_from"] = RECIPE_FILE
    else:
        r["dev"] = None
        r["dev_from"] = "none"
        pkg = tree.read("package.json")
        if pkg:
            try:
                scripts = json.loads(pkg).get("scripts") or {}
            except (ValueError, AttributeError):
                scripts = {}
            if isinstance(scripts, dict) and isinstance(scripts.get("dev"), str):
                runner = next((_RUNNER[c] for c in r["bootstrap"] if c in _RUNNER), "npm")
                r["dev"] = f"{runner} run dev" if runner == "npm" else f"{runner} dev"
                r["dev_from"] = "package.json"
    if "ports" not in r:
        r["ports"] = DEFAULT_PORTS
        r["ports_from"] = "default"
    else:
        r["ports_from"] = RECIPE_FILE
    r.setdefault("rebuildable", [])
    return r


# ─────────────────────────────────────────────────────────────────────────────
# Port leases
# ─────────────────────────────────────────────────────────────────────────────


def listening_ports() -> set:
    """Every TCP port something on this machine listens on, as lsof sees it
    (the engine's own reader). Other users' sockets lsof cannot always see;
    `bind_free` catches those."""
    if not W.have("lsof"):
        return set()
    _, out, _ = W.sh(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fpn"], timeout=8)
    return {p for ports in W.parse_listeners(out).values() for p in ports}


def bind_free(port: int) -> bool:
    """Could a server bind this port on every address a dev server uses?

    Three probes, because macOS answers differently per address: a listener
    on 127.0.0.1 blocks a bind on 0.0.0.0, but one on ::1 blocks only `::`,
    and one on 0.0.0.0 blocks only 127.0.0.1. Probes never listen, so nothing
    can connect to them.
    """
    for fam, addr in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::"),
                      (socket.AF_INET, "127.0.0.1")):
        try:
            s = socket.socket(fam, socket.SOCK_STREAM)
        except OSError:
            continue        # no IPv6 here: nothing can listen on it either
        try:
            s.bind((addr, port))
        except OSError as e:
            if e.errno in (errno.EADDRINUSE, errno.EACCES):
                return False
        finally:
            s.close()
    return True


def lease(store: wsdaemon.Store, task_id: str, ports: Tuple[int, int],
          free: Optional[Callable[[int], bool]] = None) -> Optional[int]:
    """Lease the first port in range that no task holds and nothing uses."""
    if free is None:
        busy = listening_ports()

        def free(p: int) -> bool:
            return p not in busy and bind_free(p)
    return store.lease_port(task_id, list(range(ports[0], ports[1] + 1)), free)


# ─────────────────────────────────────────────────────────────────────────────
# From intent to a source
# ─────────────────────────────────────────────────────────────────────────────


def slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if len(s) > limit:
        s = s[:limit].rsplit("-", 1)[0] or s[:limit]
    return s or "task"


_NUMBER = re.compile(r"^(?:(?P<repo>[\w.-]+(?:/[\w.-]+)?)#|#)?(?P<n>\d+)$")
_URL = re.compile(r"^https?://[^/]+/(?P<owner>[\w.-]+)/(?P<name>[\w.-]+)/(?P<what>pull|issues)/(?P<n>\d+)")


def parse_intent(intent: str) -> Dict[str, Any]:
    """What was typed, before anything is asked of git or the forge."""
    s = intent.strip()
    m = _URL.match(s)
    if m:
        return {"number": int(m.group("n")), "repo": m.group("name"),
                "hint": "pr" if m.group("what") == "pull" else "issue"}
    m = _NUMBER.match(s)
    if m:
        repo = m.group("repo")
        return {"number": int(m.group("n")), "repo": repo.split("/")[-1] if repo else None,
                "hint": None}
    return {"text": s}


def gh_view(kind: str, number: int, main: str, origin: str) -> Optional[dict]:
    """`gh pr|issue view N` as an account that can see the repo, or None.

    None covers "no such PR", "gh is not here" and "offline" alike: the caller
    falls back to git, which can still tell a PR's head from a plain branch.
    """
    if not W.have("gh") or not W.is_forge_origin(origin):
        return None
    fields = ("number,title,url,headRefName,headRefOid,isCrossRepository,baseRefName"
              if kind == "pr" else "number,title,url")
    rc, out, _, _ = W.gh_json(["gh", kind, "view", str(number), "--json", fields],
                              main, origin, timeout=20)
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def fetch_pr_head(gitdir: str, remote: str, number: int) -> Optional[str]:
    """The PR's head commit, fetched from the forge's `pull/N/head`."""
    if not remote:
        return None
    rc, _, _ = W.git(["fetch", "--quiet", "--no-tags", remote, f"refs/pull/{number}/head"],
                     gitdir=gitdir, timeout=60)
    if rc != 0:
        return None
    rc, out, _ = W.git(["rev-parse", "--verify", "FETCH_HEAD^{commit}"], gitdir=gitdir)
    return out if rc == 0 and out else None


def has_ref(gitdir: str, ref: str) -> bool:
    """Uncached, unlike the engine's `ref_exists`: a scan reads refs once,
    but this module makes them, and a cached "no" would be stale."""
    rc, _, _ = W.git(["rev-parse", "--verify", "-q", ref + "^{commit}"], gitdir=gitdir)
    return rc == 0


def local_branch(gitdir: str, name: str) -> bool:
    return has_ref(gitdir, f"refs/heads/{name}")


def checked_out_at(gitdir: str, branch: str) -> Optional[str]:
    _, out, _ = W.git(["worktree", "list", "--porcelain"], gitdir=gitdir)
    for path, b in W.parse_worktree_list(out):
        if b == branch:
            return path
    return None


def free_branch(gitdir: str, name: str) -> str:
    n, cand = 1, name
    while local_branch(gitdir, cand):
        n += 1
        cand = f"{name}-{n}"
    return cand


def resolve_source(intent: str, gitdir: str, main: str, remote: str, origin: str,
                   kind: Optional[str], base: str,
                   view: Callable[..., Optional[dict]] = None) -> Dict[str, Any]:
    """Branch -> PR -> issue -> title, first that fits.

    Returns how to check it out: `mode` is `branch` (an existing local
    branch), `track` (a remote branch made local), `new` (a new branch from
    `start`) or `detached` (a PR head; never moves a branch that exists).
    """
    view = view or gh_view
    p = parse_intent(intent)
    if "text" in p:
        text = p["text"]
        # 1. a branch, local or on the remote
        if text and not re.search(r"\s", text):
            if local_branch(gitdir, text):
                return {"kind_of_source": "branch", "source": text, "title": text,
                        "kind": kind or "feature", "branch": text, "mode": "branch",
                        "start": text}
            if remote and has_ref(gitdir, f"refs/remotes/{remote}/{text}"):
                return {"kind_of_source": "branch", "source": f"{remote}/{text}", "title": text,
                        "kind": kind or "feature", "branch": text, "mode": "track",
                        "start": f"{remote}/{text}"}
        # 4. a title
        k = kind or "feature"
        return {"kind_of_source": "title", "source": None, "title": text, "kind": k,
                "branch": free_branch(gitdir, BRANCH_PREFIX[k] + slug(text)),
                "mode": "new", "start": base}

    n = p["number"]
    # 2. a PR
    pr = None if p["hint"] == "issue" else view("pr", n, main, origin)
    if pr is not None or p["hint"] != "issue":
        head = fetch_pr_head(gitdir, remote, n)
        if pr is not None or head:
            pr = pr or {}
            oid = head or pr.get("headRefOid") or ""
            if not oid:
                raise TaskError(f"PR #{n}: could not fetch its head commit from {remote or 'the remote'}")
            title = pr.get("title") or f"PR #{n}"
            src = {"kind_of_source": "pr", "source": pr.get("url") or f"#{n}", "number": n,
                   "title": title, "kind": kind or "review", "oid": oid}
            name = pr.get("headRefName") or ""
            if (name and not pr.get("isCrossRepository") and not local_branch(gitdir, name)
                    and has_ref(gitdir, f"refs/remotes/{remote}/{name}")):
                # Its own branch, not yet here: track it, so a fix can be pushed.
                rc, at, _ = W.git(["rev-parse", f"refs/remotes/{remote}/{name}"], gitdir=gitdir)
                if rc == 0 and at == oid:
                    return dict(src, branch=name, mode="track", start=f"{remote}/{name}")
            # A fork, a branch already here, or a stale remote ref: the head
            # commit, detached. The engine matches review checkouts by commit.
            return dict(src, branch="", mode="detached", start=oid)
    # 3. an issue
    issue = view("issue", n, main, origin)
    k = kind or "fix"
    if issue is not None:
        title = issue.get("title") or f"#{n}"
        return {"kind_of_source": "issue", "source": issue.get("url") or f"#{n}", "number": n,
                "title": title, "kind": k,
                "branch": free_branch(gitdir, f"{BRANCH_PREFIX[k]}{n}-{slug(title, 30)}"),
                "mode": "new", "start": base}
    # Offline, or no forge: still a working start, and said so.
    return {"kind_of_source": "issue", "source": f"#{n}", "number": n, "title": f"#{n}",
            "kind": k, "branch": free_branch(gitdir, f"{BRANCH_PREFIX[k]}{n}"), "mode": "new",
            "start": base, "unverified": True}


# ─────────────────────────────────────────────────────────────────────────────
# Where the worktree goes
# ─────────────────────────────────────────────────────────────────────────────


def worktree_home(gitdir: str, main: str) -> str:
    """Where this repo's worktrees already live: the folder most of its
    linked checkouts share. Folders an agent tool keeps inside the main
    checkout (`.claude/worktrees`, `.codex/...`) are that tool's, not yours,
    and are skipped. With none, `<repo>-wt/` beside the main checkout."""
    _, out, _ = W.git(["worktree", "list", "--porcelain"], gitdir=gitdir)
    votes: Dict[str, int] = {}
    m = os.path.realpath(main)
    for path, _ in W.parse_worktree_list(out)[1:]:
        real = os.path.realpath(path)
        if real.startswith(m + os.sep):
            rel = os.path.relpath(real, m)
            if any(part.startswith(".") for part in rel.split(os.sep)):
                continue
        parent = os.path.dirname(real)
        votes[parent] = votes.get(parent, 0) + 1
    if votes:
        return max(sorted(votes), key=lambda k: votes[k])
    return os.path.join(os.path.dirname(m), os.path.basename(m) + "-wt")


def worktree_path(home: str, main: str, name: str) -> str:
    # Beside the main checkout, a bare `name` would read as a repo of its own.
    if os.path.realpath(home) == os.path.dirname(os.path.realpath(main)):
        name = f"{os.path.basename(main)}-{name}"
    path, n = os.path.join(home, name), 1
    while os.path.lexists(path):
        n += 1
        path = os.path.join(home, f"{name}-{n}")
    return path


# ─────────────────────────────────────────────────────────────────────────────
# Env files: names only
# ─────────────────────────────────────────────────────────────────────────────


def env_to_link(main: str, recipe_env: Optional[List[str]]) -> Tuple[List[str], List[str]]:
    """(paths to link, paths the recipe names that the main checkout lacks).

    Without a recipe list, the engine's own env-presence check decides: every
    env file the main checkout has, in its root and its apps/packages. Only
    directory entries are looked at; no file is opened.
    """
    if recipe_env is not None:
        have = [p for p in recipe_env if os.path.isfile(os.path.join(main, p))]
        return have, [p for p in recipe_env if p not in have]
    found: List[str] = []
    for row in W.env_presence(main, None):
        for name in row["present"]:
            found.append(os.path.join(row["folder"], name) if row["folder"] else name)
    return found, []


def link_env(worktree: str, main: str, paths: List[str]) -> List[str]:
    """Symlink each into the worktree unless it already has one (a tracked
    `.env` comes with the checkout). Returns what was linked."""
    done = []
    for rel in paths:
        dst = os.path.join(worktree, rel)
        if os.path.lexists(dst):
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(os.path.join(os.path.realpath(main), rel), dst)
        done.append(rel)
    return done


# ─────────────────────────────────────────────────────────────────────────────
# Repo selection
# ─────────────────────────────────────────────────────────────────────────────


def main_checkout(gitdir: str) -> str:
    _, out, _ = W.git(["worktree", "list", "--porcelain"], gitdir=gitdir)
    rows = W.parse_worktree_list(out)
    if rows:
        return rows[0][0]
    return os.path.dirname(gitdir)


def pick_repo(name: Optional[str], cfg: dict) -> str:
    """The repo's common git dir: from a path, a name under the configured
    roots, or the folder this was run in."""
    if name:
        p = os.path.expanduser(name)
        if os.path.isdir(p):
            cd = W.common_dir(p)
            if cd:
                return cd
        roots = cfg.get("roots") or []
        repos = W.find_repos(roots) if roots else []
        names = {g: os.path.basename(main_checkout(g)) for g in repos}
        exact = [g for g, n in names.items() if n.lower() == name.lower()]
        loose = [g for g, n in names.items() if name.lower() in n.lower()]
        hits = exact or loose
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise TaskError(f"no repo named {name!r} under your roots"
                            + ("" if roots else " (none configured; pass a path)"))
        raise TaskError(f"{name!r} matches {len(hits)} repos: "
                        + ", ".join(sorted(names[g] for g in hits)))
    cd = W.common_dir(os.getcwd())
    if not cd:
        raise TaskError("not inside a git repo; pass --repo NAME or a path")
    return cd


# ─────────────────────────────────────────────────────────────────────────────
# The plan
# ─────────────────────────────────────────────────────────────────────────────


def make_plan(intent: str, gitdir: str, cfg: dict, *, kind: Optional[str] = None,
              serve: bool = False, install: bool = True, agent: Optional[str] = None,
              fetch: bool = True, view: Callable[..., Optional[dict]] = None) -> Dict[str, Any]:
    main = main_checkout(gitdir)
    repo = os.path.basename(main)
    remote = W.base_remote(gitdir)
    _, origin = W.repo_facts(gitdir)
    fetched = False
    if fetch and remote:
        fetched = W.git(["fetch", "--quiet", "--prune", remote], gitdir=gitdir, timeout=60)[0] == 0
    base, _ = W.resolve_base(gitdir, repo, None, cfg, None)
    if not base:
        rc, head, _ = W.git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=main)
        base = head if rc == 0 and head != "HEAD" else "HEAD"
    src = resolve_source(intent, gitdir, main, remote, origin, kind, base, view=view)
    at = src["start"]
    rc, _, _ = W.git(["rev-parse", "--verify", f"{at}^{{commit}}"], gitdir=gitdir)
    tree = Tree(gitdir, at if rc == 0 else "", main)
    recipe = load_recipe(tree)
    env_links, env_missing = env_to_link(main, recipe.get("env"))
    name = slug(src["branch"].split("/", 1)[-1]) if src["branch"] else \
        (f"review-{src['number']}" if src.get("number") else slug(src["title"]))
    home = worktree_home(gitdir, main)
    if serve and not recipe["dev"]:
        raise TaskError("--serve needs a dev command: add `dev = \"...\"` to .wt.toml "
                        "(no package.json dev script to detect)")
    return {
        "repo": repo, "gitdir": gitdir, "main": main, "remote": remote,
        "fetched": fetched, "base": base,
        "source": src, "title": src["title"], "kind": src["kind"],
        "branch": src["branch"], "mode": src["mode"], "start": at,
        "worktree": worktree_path(home, main, name), "name": name,
        "env": env_links, "env_missing": env_missing,
        "install": recipe["bootstrap"] if install else [],
        "install_from": recipe["bootstrap_from"] if install else "skipped",
        "ports": list(recipe["ports"]), "ports_from": recipe["ports_from"],
        "dev": recipe["dev"], "dev_from": recipe["dev_from"],
        "serve": serve, "agent": agent, "rebuildable": recipe["rebuildable"],
        "recipe_file": recipe["from_file"],
    }


def render_plan(plan: Dict[str, Any], out=None) -> None:
    out = out or sys.stdout
    C = W.C
    src = plan["source"]
    w = lambda k, v: print(f"  {C.dim}{k:<10}{C.off} {v}", file=out)  # noqa: E731
    print(f"{C.bold}New task{C.off}  {plan['title']}  {C.dim}{plan['repo']} · "
          f"{plan['kind']}{C.off}", file=out)
    fetched = "fetched just now" if plan["fetched"] else (
        "not fetched (offline?)" if plan["remote"] else "no remote")
    if plan["mode"] == "new":
        w("Branch", f"{plan['branch']} from {plan['base']}, {fetched}")
    elif plan["mode"] == "track":
        w("Branch", f"{plan['branch']} tracking {plan['start']}, {fetched}")
    elif plan["mode"] == "branch":
        w("Branch", f"{plan['branch']} (exists)")
    else:
        w("Checkout", f"PR #{src.get('number')} head {plan['start'][:9]}, detached")
    if src.get("unverified"):
        w("", f"{C.yellow}could not look #{src['number']} up; started as a plain branch{C.off}")
    w("Folder", plan["worktree"])
    if plan["env"]:
        w("Env files", f"link {', '.join(plan['env'])} {C.dim}· names only, never read{C.off}")
    else:
        w("Env files", f"{C.dim}none in the main checkout{C.off}")
    for p in plan["env_missing"]:
        w("", f"{C.yellow}{p} is in .wt.toml but not in the main checkout{C.off}")
    if plan["install"]:
        w("Install", " && ".join(plan["install"]) + f" {C.dim}({plan['install_from']}){C.off}")
    else:
        w("Install", f"{C.dim}{'skipped (--no-install)' if plan['install_from'] == 'skipped' else 'nothing detected'}{C.off}")
    lo, hi = plan["ports"]
    w("Port", f"one of {lo}-{hi}, yours until the task ends {C.dim}({plan['ports_from']}){C.off}")
    then = []
    if plan["serve"]:
        then.append(plan["dev"] + ("" if "PORT" in plan["dev"] else " with $PORT set"))
    if plan["agent"]:
        then.append(f"{plan['agent']} recorded (agents launch from M5)")
    if then:
        w("Then", ", and ".join(then))
    elif plan["dev"]:
        w("Then", f"{C.dim}nothing; --serve would run {plan['dev']}{C.off}")


# ─────────────────────────────────────────────────────────────────────────────
# Doing it
# ─────────────────────────────────────────────────────────────────────────────


def logs_dir() -> Path:
    d = wsdaemon.data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_task_id(store: wsdaemon.Store, name: str) -> str:
    n, cand = 1, name
    while store.task(cand) is not None:
        n += 1
        cand = f"{name}-{n}"
    return cand


def add_worktree(plan: Dict[str, Any]) -> None:
    g, path = plan["gitdir"], plan["worktree"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if plan["mode"] == "new":
        args = ["worktree", "add", "--no-track", "-b", plan["branch"], path, plan["start"]]
    elif plan["mode"] == "track":
        args = ["worktree", "add", "--track", "-b", plan["branch"], path, plan["start"]]
    elif plan["mode"] == "branch":
        other = checked_out_at(g, plan["branch"])
        if other:
            raise TaskError(f"{plan['branch']} is already checked out at {other}")
        args = ["worktree", "add", path, plan["branch"]]
    else:
        args = ["worktree", "add", "--detach", path, plan["start"]]
    rc, _, err = W.sh(["git", "--git-dir", g] + args, cwd=plan["main"], timeout=300)
    if rc != 0:
        raise TaskError(f"git worktree add failed: {err.strip()[-400:]}")


def run_install(cmds: List[str], cwd: str, env: Dict[str, str], log: Path,
                quiet: bool) -> Tuple[bool, str]:
    """Each command in turn, in the worktree. Stops at the first failure."""
    for cmd in cmds:
        with open(log, "a") as fh:
            fh.write(f"\n$ {cmd}\n")
            fh.flush()
            if not quiet:
                print(f"  $ {cmd}", flush=True)
            try:
                rc = subprocess.call(["/bin/sh", "-c", cmd], cwd=cwd, env=env,
                                     stdin=subprocess.DEVNULL,
                                     stdout=fh if quiet else None,
                                     stderr=subprocess.STDOUT if quiet else None)
            except OSError as e:
                return False, f"{cmd}: {e}"
        if rc != 0:
            return False, f"{cmd} exited {rc}"
    return True, ""


def start_server(cmd: str, cwd: str, env: Dict[str, str], log: Path) -> Dict[str, Any]:
    """The dev command, detached into its own session so it outlives this
    process and `done` can end its whole group. Its identity -- pid, start
    time, command -- is read back once the shell has become the command, the
    same three things `ws ports`/`ws stop` check before they signal."""
    fh = open(log, "a")
    fh.write(f"\n$ {cmd}\n")
    fh.flush()
    proc = subprocess.Popen(["/bin/sh", "-c", f"exec {cmd}"], cwd=cwd, env=env,
                            stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                            start_new_session=True)
    fh.close()
    deadline = time.time() + SERVER_SETTLE
    p = None
    while time.time() < deadline:
        p = W.process_table([proc.pid]).get(proc.pid)
        if proc.poll() is not None:
            break
        if p is not None and p.command not in W.SHELLS:
            break
        time.sleep(0.05)
    if proc.poll() is not None:
        return {"ok": False, "error": f"{cmd} exited {proc.returncode} at once; see {log}"}
    if p is None:
        return {"ok": False, "error": f"{cmd} started but could not be read back"}
    return {"ok": True, "pid": proc.pid, "started": p.started, "command": p.command}


def wait_for_port(port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for addr in ("127.0.0.1", "::1"):
            try:
                with socket.create_connection((addr, port), timeout=0.3):
                    return True
            except OSError:
                pass
        time.sleep(0.2)
    return False


def open_store() -> wsdaemon.Store:
    try:
        return wsdaemon.Store(wsdaemon.default_db_path())
    except (RuntimeError, sqlite3.Error) as e:
        raise TaskError(f"task store: {e}")


def cmd_new(args, cfg: dict) -> int:
    as_json = bool(getattr(args, "json", False))
    repo_arg = (getattr(args, "repo", None) or [None])[-1]
    p = parse_intent(args.intent)
    gitdir = pick_repo(repo_arg or p.get("repo"), cfg)
    plan = make_plan(args.intent, gitdir, cfg, kind=args.kind, serve=args.serve,
                     install=not args.no_install, agent=args.agent)
    if not as_json:
        render_plan(plan)
    if args.dry_run:
        if as_json:
            print(json.dumps({"plan": plan, "dry_run": True}, indent=2))
        return 0

    store = open_store()
    try:
        return _do_new(plan, store, as_json)
    finally:
        store.close()


def _do_new(plan: Dict[str, Any], store: wsdaemon.Store, as_json: bool) -> int:
    C = W.C
    add_worktree(plan)
    src = plan["source"]
    tid = new_task_id(store, plan["name"])
    log = logs_dir() / f"{tid}.log"
    task = store.add_task({
        "id": tid, "title": plan["title"], "kind": plan["kind"], "repo": plan["repo"],
        "branch": plan["branch"], "worktree_path": plan["worktree"],
        "source": src.get("source"), "source_kind": src["kind_of_source"],
        "base": plan["base"], "state": "bootstrapping", "agent": plan["agent"],
        "log_path": str(log)})
    store.record("task.created", {"source": src.get("source"), "branch": plan["branch"],
                                  "worktree": plan["worktree"], "mode": plan["mode"]}, tid)
    result: Dict[str, Any] = {"task": tid, "worktree": plan["worktree"], "steps": []}

    def step(name: str, ok: bool, **data: Any) -> None:
        result["steps"].append(dict(data, step=name, ok=ok))

    linked = link_env(plan["worktree"], plan["main"], plan["env"])
    if linked:
        store.record("env.linked", {"names": linked}, tid)
    step("env", True, linked=linked)

    port = lease(store, tid, tuple(plan["ports"]))
    if port is None:
        store.record("port.none", {"range": plan["ports"]}, tid)
        step("port", False, error=f"no free port in {plan['ports'][0]}-{plan['ports'][1]}")
        if not as_json:
            print(f"{C.yellow}no free port in {plan['ports'][0]}-{plan['ports'][1]}{C.off}")
    else:
        store.update_task(tid, port=port)
        store.record("port.leased", {"port": port}, tid)
        step("port", True, port=port)
        if not as_json:
            print(f"  {C.green}✓{C.off} port :{port} leased")

    env = dict(wsdaemon.child_env(), WS_TASK=tid)
    if port is not None:
        env["PORT"] = str(port)

    state = "active"
    if plan["install"]:
        ok, why = run_install(plan["install"], plan["worktree"], env, log, quiet=as_json)
        store.record("install.done" if ok else "install.failed",
                     {"commands": plan["install"], "error": why}, tid)
        step("install", ok, commands=plan["install"], error=why)
        if not ok:
            state = "bootstrap_failed"
            if not as_json:
                print(f"{C.red}install failed: {why}{C.off}  {C.dim}the task and its folder are "
                      f"kept; fix and re-run it there, or `ws task done {tid}`{C.off}")
        elif not as_json:
            print(f"  {C.green}✓{C.off} installed")

    if plan["serve"] and state == "active":
        if port is None:
            step("serve", False, error="no port to serve on")
        else:
            srv = start_server(plan["dev"], plan["worktree"], env, log)
            if srv["ok"]:
                store.update_task(tid, server_pid=srv["pid"], server_started=srv["started"],
                                  server_command=srv["command"])
                store.record("server.started", {"pid": srv["pid"], "command": plan["dev"],
                                                "port": port}, tid)
                up = wait_for_port(port, 15)
                step("serve", True, pid=srv["pid"], port=port, answering=up)
                if not as_json:
                    print(f"  {C.green}✓{C.off} {plan['dev']} on http://localhost:{port}"
                          + ("" if up else f" {C.yellow}(not answering yet; see {log}){C.off}"))
            else:
                store.record("server.failed", {"error": srv["error"]}, tid)
                step("serve", False, error=srv["error"])
                if not as_json:
                    print(f"{C.red}{srv['error']}{C.off}")
    store.update_task(tid, state=state)
    result["state"] = state
    result["port"] = port
    if as_json:
        print(json.dumps({"plan": plan, "result": result, "task": store.task(tid)}, indent=2))
    else:
        print(f"{C.bold}{tid}{C.off} ready in {plan['worktree']}"
              f"  {C.dim}· ws task done {tid} when finished{C.off}")
    return 0 if state == "active" and all(s["ok"] for s in result["steps"]) else 1


# ─────────────────────────────────────────────────────────────────────────────
# ls / done
# ─────────────────────────────────────────────────────────────────────────────


def find_task(store: wsdaemon.Store, ref: str) -> dict:
    t = store.task(ref)
    if t:
        return t
    real = os.path.realpath(os.path.expanduser(ref))
    hits = [t for t in store.tasks() if t["worktree_path"]
            and (os.path.realpath(t["worktree_path"]) == real or t["branch"] == ref)]
    live = [t for t in hits if t["state"] != "done"] or hits
    if len(live) == 1:
        return live[0]
    if not live:
        raise TaskError(f"no task {ref!r}; `ws task ls` lists them")
    raise TaskError(f"{ref!r} names {len(live)} tasks: {', '.join(t['id'] for t in live)}")


def server_state(t: dict) -> str:
    """`running` only when the recorded identity still matches."""
    if not t.get("server_pid"):
        return "none"
    p = W.process_table([t["server_pid"]]).get(t["server_pid"])
    if not W.alive(p):
        return "gone"
    if p.started != t["server_started"] or p.command != t["server_command"]:
        return "gone"      # the pid has been reused by something else
    return "running"


def stop_server(t: dict) -> Dict[str, Any]:
    """End the server `new` started -- its whole process group -- after
    checking it is still the one that was started. Not escalated to SIGKILL:
    what does not exit is reported, as `ws stop` does."""
    st = server_state(t)
    if st != "running":
        return {"status": st}
    pid = t["server_pid"]
    p = W.process_table([pid]).get(pid)
    if W.is_agent_session(p):
        return {"status": "refused", "reason": f"{p.command} ({pid}) is an agent session"}
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return {"status": "gone"}
    except PermissionError:
        return {"status": "refused", "reason": f"not permitted to signal {p.command} ({pid})"}
    deadline = time.time() + W.STOP_WAIT
    while time.time() < deadline:
        if server_state(t) != "running":
            return {"status": "stopped", "pid": pid, "command": p.command}
        time.sleep(0.15)
    return {"status": "still_running", "pid": pid, "command": p.command,
            "reason": f"did not exit when asked; `ws stop --pid {pid} --started '{p.started}' "
                      f"--command {p.command} --force` ends it"}


def cmd_ls(args) -> int:
    store = open_store()
    try:
        tasks = store.tasks(include_done=bool(getattr(args, "all", False)))
    finally:
        store.close()
    for t in tasks:
        t["server"] = server_state(t)
    if getattr(args, "json", False):
        print(json.dumps(tasks, indent=2))
        return 0
    C = W.C
    if not tasks:
        print(f"{C.dim}No tasks yet. `ws task new \"what you're doing\"` starts one.{C.off}")
        return 0
    for t in tasks:
        port = f":{t['port']}" if t["port"] else ""
        srv = {"running": f"{C.green}serving{C.off}", "gone": f"{C.dim}server gone{C.off}"}.get(
            t["server"], "")
        print(f"{C.bold}{t['id']:<24}{C.off} {t['state']:<10} {port:<6} {srv} "
              f"{C.dim}{t['repo']} · {t['branch'] or 'detached'} · {t['worktree_path']}{C.off}")
    return 0


def cmd_done(args) -> int:
    as_json = bool(getattr(args, "json", False))
    C = W.C
    store = open_store()
    try:
        t = find_task(store, args.task)
        stopped = stop_server(t)
        released = store.release_ports(t["id"])
        store.update_task(t["id"], state="done", server_pid=None, port=None)
        store.record("task.done", {"server": stopped, "released": released}, t["id"])
    finally:
        store.close()

    # The engine's own delete review, for this one folder. A dry run: it
    # shows what removal would keep and lose, and deletes nothing.
    review: Any = None
    path = t["worktree_path"]
    if path and os.path.isdir(path):
        engine = os.path.join(os.path.dirname(os.path.realpath(__file__)), "wtmanager.py")
        cmd = [sys.executable, engine, "--color=" + ("never" if as_json else "auto"),
               "reap", "--folders", "--path", path] + (["--json"] if as_json else [])
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              env=wsdaemon.child_env())
        if as_json:
            try:
                review = json.loads(proc.stdout)
            except ValueError:
                review = {"error": (proc.stderr or proc.stdout).strip()[-400:]}
        else:
            review = proc.stdout

    if as_json:
        print(json.dumps({"task": t["id"], "server": stopped, "released": released,
                          "review": review,
                          "remove_with": ["ws", "reap", "--folders", "--path", path, "--yes"]
                          if path and os.path.isdir(path) else None}, indent=2))
        return 0 if stopped["status"] in ("stopped", "none", "gone") else 1
    s = stopped["status"]
    if s == "stopped":
        print(f"{C.green}stopped{C.off} {stopped['command']} ({stopped['pid']})")
    elif s in ("refused", "still_running"):
        print(f"{C.yellow}{s}{C.off} {C.dim}{stopped['reason']}{C.off}")
    if released:
        print(f"released port{'s' if len(released) > 1 else ''} "
              + ", ".join(f":{p}" for p in released))
    print(f"{C.bold}{t['id']}{C.off} is done.")
    if review is not None:
        print(f"\n{C.bold}Delete review{C.off} {C.dim}(nothing has been deleted){C.off}")
        print(review.rstrip())
        print(f"\n{C.dim}To remove it:{C.off} ws reap --folders --path {shlex.quote(path)} --yes")
    elif path:
        print(f"{C.dim}{path} is already gone.{C.off}")
    return 0 if s in ("stopped", "none", "gone") else 1


def run(args, cfg: dict) -> int:
    try:
        if args.task_cmd == "new":
            return cmd_new(args, cfg)
        if args.task_cmd == "done":
            return cmd_done(args)
        return cmd_ls(args)
    except TaskError as e:
        W.die(str(e))
        return 2
