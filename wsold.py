"""What old projects outside the watched folders left behind.

Agent tasks in ~/Documents/Codex, and projects in Downloads, Documents or on
the Desktop, each keep their own installed packages and build output long after
the work ended. This finds the parts a tool can make again, and says which
repositories hold work that is nowhere else. It only reads.

A name proves nothing: a website's `build` folder may be the website. A folder
counts only when a tool's own marks are in it, git does not track any of it,
and nothing in its project changed for a month. What is not recognised is not
mentioned.
"""
from __future__ import annotations

import os
import re
import subprocess
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import wtmanager as ws

QUIET = 30 * 86400              # a project untouched for this long is old
IMAGE_FLOOR = 50_000_000
TASKS = os.path.join("Documents", "Codex")
PLACES = (TASKS, "Downloads", "Documents", "Desktop")
PYTHON_LISTS = {"requirements.txt", "pyproject.toml", "setup.py", "Pipfile", "uv.lock", "poetry.lock"}


def kind_of(path: str, names: Set[str], beside: Set[str]) -> str:
    """What made this folder, from what is in it (`names`) and next to it."""
    name = os.path.basename(path)
    if name == "node_modules" and "package.json" in beside:
        if names & {".modules.yaml", ".package-lock.json", ".yarn-integrity", ".yarn-state.yml", ".bin"}:
            return "packages"
    if name == ".next" and "package.json" in beside:
        if names & {"BUILD_ID", "build-manifest.json", "cache", "dev"}:
            return "build"
    if name.startswith((".venv", "venv")) and "pyvenv.cfg" in names and beside & PYTHON_LISTS:
        return "packages"
    if name == ".pnpm-store" and names and all(re.fullmatch(r"v\d+|\.DS_Store", n) for n in names):
        return "packages"
    if names >= {"checkouts", "repositories", "workspace-state.json"}:      # Swift packages, in any folder
        return "sources"
    if name == ".build" and "Package.swift" in beside and "workspace-state.json" in names:
        return "sources"
    if name == "DerivedData" and names & {"Build", "ModuleCache.noindex", "info.plist"}:
        return "build"
    if name == "Pods" and "Podfile.lock" in beside and "Manifest.lock" in names:
        return "packages"
    if name == ".gradle" and names & {"buildOutputCleanup", "vcs-1"} and \
            beside & {"gradlew", "settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts"}:
        return "build"
    if "CACHEDIR.TAG" in names and ws.cache_tagged(path):
        return "sources"            # the tool's own word; its downloads may be git clones
    return ""


@dataclass
class Found:
    builds: List[str] = field(default_factory=list)
    images: List[str] = field(default_factory=list)
    work: List[dict] = field(default_factory=list)      # {path, commits, files, copies, unclear}


@dataclass
class _Walk:
    builds: List[Tuple[str, str]] = field(default_factory=list)     # (path, project)
    images: List[Tuple[str, str]] = field(default_factory=list)
    repos: List[Tuple[str, str]] = field(default_factory=list)
    newest: Dict[str, float] = field(default_factory=dict)          # project -> last change


def is_task(path: str, tasks: str) -> bool:
    """~/Documents/Codex/<date>/<task>: one project, whatever is in it."""
    return os.path.dirname(os.path.dirname(path)) == tasks


class TooSlow(Exception):
    """The time allowed ran out; half an answer could call something old that is not."""


def walk(top: str, tasks: str, project: str = "", skip: Iterable[str] = (), deadline: Optional[float] = None) -> _Walk:
    """One pass over file names. Recognised folders are not entered.

    A project is an agent's task, else the outermost repository, else the
    folder that holds a recognised one. Only files date it: clearing one
    folder touches its parent, and that is not work."""
    out, skipped = _Walk(), set(skip)

    def enter(path: str, beside: Optional[Set[str]], owner: str) -> float:
        if deadline is not None and time.monotonic() > deadline:
            raise TooSlow
        try:
            with os.scandir(path) as it:
                entries = list(it)
        except OSError:
            # What cannot be read cannot be called old.
            return time.time()
        names = {e.name for e in entries}
        if beside is not None and kind_of(path, names, beside):
            out.builds.append((path, owner or os.path.dirname(path)))
            return 0.0
        if not owner and (is_task(path, tasks) or ".git" in names):
            owner = path
        newest, mine = 0.0, len(out.builds)
        if ".git" in names:
            out.repos.append((path, owner))
            newest = _last_commit_here(path)
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name != ".git" and e.path not in skipped:
                        newest = max(newest, enter(e.path, names, owner))
                elif e.name != ".DS_Store":
                    st = e.stat(follow_symlinks=False)
                    newest = max(newest, st.st_mtime)
                    if IMAGE.search(e.name) and st.st_blocks * 512 >= IMAGE_FLOOR:
                        out.images.append((e.path, owner or path))
            except OSError:
                newest = time.time()
        if owner == path or any(p == path for _, p in out.builds[mine:]):
            out.newest[path] = newest
        elif any(p == path for _, p in out.images):
            out.newest[path] = newest
        return newest

    enter(top, None, project)
    return out


def _last_commit_here(repo: str) -> float:
    """When HEAD last moved: a commit, a checkout, a pull."""
    _, out, _ = ws.git(["rev-parse", "--git-path", "logs/HEAD"], cwd=repo)
    try:
        return os.stat(os.path.join(repo, out)).st_mtime if out else 0.0
    except OSError:
        return 0.0


# ── Release images ──────────────────────────────────────────────────────────

IMAGE = re.compile(r"\.(tar|tar\.gz|tgz)$", re.I)
COMMIT = re.compile(r"(?<![0-9a-z])(?=[0-9a-f]*\d)[0-9a-f]{7,40}(?![0-9a-z])")


def is_image(path: str) -> bool:
    """A container image as `docker save` or buildx writes it. Reads only the
    first names in the archive."""
    try:
        with tarfile.open(path, "r|*") as t:
            for _, m in zip(range(4), t):
                if re.match(r"(\./)?(blobs(/sha256)?(/|$)|oci-layout$|[0-9a-f]{64}(/|\.json$))", m.name):
                    return True
    except (OSError, EOFError, tarfile.TarError):
        pass
    return False


def commit_in(path: str, project: str) -> str:
    """The commit an image is named after: in its own name, or else in the
    nearest folder's inside the project."""
    while True:
        names = COMMIT.findall(os.path.basename(path))
        if names:
            return names[-1]
        path = os.path.dirname(path)
        if path == project or len(path) < len(project):
            return ""


def pushed(commit: str, repos: Sequence[str]) -> bool:
    """Whether a copy on a server had this commit when we last heard from it."""
    for repo in repos:
        rc, full, _ = ws.git(["rev-parse", "--verify", "--quiet", commit + "^{commit}"], cwd=repo)
        if rc:
            continue
        for name, url in remotes(repo).items():
            if on_server(url) and ws.git(["for-each-ref", "--count=1", "--contains", full, f"refs/remotes/{name}/"],
                                         cwd=repo)[1]:
                return True
    return False


# ── Work that is nowhere else ───────────────────────────────────────────────

def remotes(repo: str) -> Dict[str, str]:
    _, out, _ = ws.git(["config", "--get-regexp", r"^remote\..*\.url$"], cwd=repo)
    return {m.group(1): m.group(2) for m in re.finditer(r"^remote\.(.+)\.url (.+)$", out, re.M)}


def on_server(url: str) -> bool:
    return not url.startswith(("/", ".", "~", "file:"))


def _lines(repo: str, args: Sequence[str], given: Iterable[str] = (), timeout: int = 60) -> Optional[List[str]]:
    """What git answers, line by line, or None when it could not."""
    try:
        p = subprocess.run(["git", *args], cwd=repo, input="\n".join(given) + "\n", stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, errors="replace", timeout=timeout,
                           env={**os.environ, **ws.GIT_ENV})
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.splitlines() if p.returncode == 0 else None


def not_sent(repo: str) -> Optional[Set[str]]:
    """Commits here that this copy never saw on a server."""
    known = [f"--remotes={name}" for name, url in remotes(repo).items() if on_server(url)]
    # A linked worktree shares its branches with the main checkout.
    mine = ["HEAD"] if os.path.isfile(os.path.join(repo, ".git")) else ["HEAD", "--branches"]
    got = _lines(repo, ["rev-list", *mine, *(["--not", *known] if known else []), "--"])
    return None if got is None else set(got)


def sent_from(repo: str, commits: Set[str]) -> Set[str]:
    """Which of these another copy of the project knows to be on a server."""
    known = [f"--remotes={name}" for name, url in remotes(repo).items() if on_server(url)]
    if not known or not commits:
        return set()
    here = {line.split()[0] for line in _lines(repo, ["cat-file", "--batch-check"], commits) or []
            if line.endswith(tuple("0123456789")) and " commit " in line}
    if not here:
        return set()
    left = _lines(repo, ["rev-list", "--stdin", "--not", *known], here)
    return here - set(left) if left is not None else set()


def work_in(repos: Sequence[str], others: Sequence[str], pool: ThreadPoolExecutor) -> List[dict]:
    """Work that is only on this Mac. Copies of one project often hold the
    same commits, so those are counted once and shown as one."""
    alone = dict(zip(repos, pool.map(not_sent, repos)))
    every = set().union(*(c for c in alone.values() if c)) if alone else set()
    copies = {os.path.realpath(p) for p in [*repos, *others]}
    copies |= {os.path.realpath(u) for r in repos for u in remotes(r).values() if u.startswith("/") and os.path.isdir(u)}
    sent = set().union(*pool.map(lambda r: sent_from(r, every), copies)) if copies else set()
    status = dict(zip(repos, pool.map(lambda r: _lines(r, ["status", "--porcelain", "--untracked-files=all"]), repos)))

    groups: List[dict] = []
    for repo in repos:
        has_head = ws.git(["rev-parse", "--verify", "--quiet", "HEAD"], cwd=repo)[0] == 0
        unclear = status[repo] is None or (has_head and alone[repo] is None)
        commits, files = (alone[repo] or set()) - sent, len(status[repo] or [])
        if not (commits or files or unclear):
            continue
        new = {"path": repo, "most": len(commits), "ids": commits, "files": files, "copies": 0, "unclear": unclear}
        for g in [g for g in groups if g["ids"] & commits]:
            groups.remove(g)
            lead = g if g["most"] > new["most"] else new
            new = {"path": lead["path"], "most": lead["most"], "ids": g["ids"] | new["ids"],
                   "files": g["files"] + new["files"], "copies": g["copies"] + new["copies"] + 1,
                   "unclear": g["unclear"] or new["unclear"]}
        groups.append(new)
    return sorted(({"path": g["path"], "commits": len(g["ids"]), "files": g["files"], "copies": g["copies"],
                    "unclear": g["unclear"]} for g in groups), key=lambda w: (-w["commits"], -w["files"], w["path"]))


def say(w: dict) -> str:
    """"3 commits and 2 uncommitted files, over 4 folders"."""
    def n(count: int, one: str) -> str:
        return f"{count} {one}{'s' if count != 1 else ''}"
    parts = ([n(w["commits"], "commit")] if w["commits"] else []) + \
            ([n(w["files"], "uncommitted file")] if w["files"] else [])
    text = " and ".join(parts) or "git could not read it, so look yourself"
    return text + (f", over {w['copies'] + 1} folders" if w["copies"] else "")


# ── Together ────────────────────────────────────────────────────────────────

def tracked(path: str) -> bool:
    """Whether git holds any of it. Not knowing counts as yes."""
    parent = os.path.dirname(path)
    rc, _, err = ws.git(["rev-parse", "--show-toplevel"], cwd=parent)
    if rc:
        return "not a git repository" not in err
    rc, out, _ = ws.git(["ls-files", "--", path], cwd=parent)
    return rc != 0 or bool(out)


def holds_repo(path: str) -> bool:
    """Someone's checkout inside what should only be a tool's output."""
    for _, dirs, files in os.walk(path):
        if ".git" in dirs or ".git" in files:
            return True
    return False


def find(home: str, now: Optional[float] = None, others: Sequence[str] = (), deadline: Optional[float] = None) -> Found:
    """`others` are repositories elsewhere that may know a commit was pushed.
    Raises TooSlow when the time runs out while reading folders."""
    now = time.time() if now is None else now
    tasks = os.path.join(home, TASKS)
    tops = [os.path.join(home, p) for p in PLACES]
    tops = [p for p in tops if os.path.isdir(p) and not os.path.islink(p)]
    out = Found()
    with ThreadPoolExecutor(max_workers=6) as pool:
        walks = list(pool.map(lambda p: walk(p, tasks, skip=[t for t in tops if t != p], deadline=deadline), tops))

        def quiet(w: _Walk, project: str) -> bool:
            return now - w.newest.get(project, now) > QUIET

        repos = [r for w in walks for r, project in w.repos if quiet(w, project)]
        builds = [p for w in walks for p, project in w.builds if quiet(w, project)]
        out.builds = sorted(p for p, held in zip(builds, pool.map(tracked, builds)) if not held)

        images = [(p, project) for w in walks for p, project in w.images if quiet(w, project)]
        oks = pool.map(lambda i: image_ok(*i, repos), images)
        out.images = sorted(p for (p, _), ok in zip(images, oks) if ok)
        out.work = work_in(repos, others, pool)
    return out


def image_ok(path: str, project: str, repos: Sequence[str]) -> bool:
    commit = commit_in(path, project)
    near = [r for r in repos if (r + os.sep).startswith(project + os.sep)]
    return bool(commit) and not tracked(path) and pushed(commit, near) and is_image(path)


def again(home: str, paths: Sequence[str], now: Optional[float] = None, thorough: bool = False) -> List[str]:
    """Which of these may still go. A quick look asks whether each is still
    what it was; a thorough one asks everything `find` did, and looks for a
    repository inside."""
    now = time.time() if now is None else now
    tasks = os.path.join(home, TASKS)

    def same(path: str) -> bool:
        if os.path.realpath(path) != path:
            return False
        if os.path.isfile(path):
            return bool(IMAGE.search(path))
        try:
            return bool(kind_of(path, set(os.listdir(path)), set(os.listdir(os.path.dirname(path)))))
        except OSError:
            return False

    left = [p for p in paths if same(p)]
    if not thorough:
        return left
    ws._process_dirs = None             # who works where, as of now
    projects = {p: project_of(p, home) for p in left}
    with ThreadPoolExecutor(max_workers=6) as pool:
        tops = sorted(set(projects.values()))
        walks = dict(zip(tops, pool.map(lambda t: walk(t, tasks, project=t), tops)))

        def fine(path: str) -> bool:
            project = projects[path]
            w = walks[project]
            if now - w.newest.get(project, now) <= QUIET or not ws.process_dirs() or ws.path_in_use(project):
                return False
            if os.path.isfile(path):
                return image_ok(path, project, [r for r, _ in w.repos])
            if tracked(path):
                return False
            names, beside = set(os.listdir(path)), set(os.listdir(os.path.dirname(path)))
            return kind_of(path, names, beside) == "sources" or not holds_repo(path)

        return [p for p, ok in zip(left, pool.map(fine, left)) if ok]


def project_of(path: str, home: str) -> str:
    """The same answer `walk` gives, from the path alone."""
    tops = {os.path.join(home, p) for p in PLACES}
    found = at = os.path.dirname(path)
    while at not in tops and len(at) > 1:
        if is_task(at, os.path.join(home, TASKS)):
            return at
        if os.path.exists(os.path.join(at, ".git")):
            found = at
        at = os.path.dirname(at)
    return found
