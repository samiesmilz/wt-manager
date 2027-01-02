"""Clear what can be downloaded or built again, after showing exactly what goes.

`ws clear` lists them. `ws clear NAME... --yes` clears the ones you name.
Only what a tool downloads or builds again is ever on the list. Each cache is
written out below; what old projects left behind is recognised by `wsold`.
Anything a running program is using is left alone. The check is made again
right before each one is cleared.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import wsold
import wtmanager as ws

FLOOR = 100_000_000             # smaller is not worth a line
UPDATE_AGE = 2 * 86400          # an update younger than this may be about to install


@dataclass
class Target:
    id: str
    name: str
    after: str                                  # what clearing it costs
    paths: List[str] = field(default_factory=list)      # folders to empty
    command: List[str] = field(default_factory=list)    # or the tool's own cleaner
    programs: Tuple[str, ...] = ()              # busy while one of these runs (executable name)
    app: str = ""                               # busy while this app is open
    easy: bool = False                          # nobody would notice it is gone
    words: str = ""                             # busy while a command line matches
    up_to: bool = False                         # the tool decides how much goes
    old: bool = False                           # left by old projects: the folders themselves go
    careful: bool = False                       # never ticked for anyone
    bytes: int = 0
    busy: str = ""


def targets(home: str) -> List[Target]:
    h = lambda *p: os.path.join(home, *p)
    cache = lambda *p: h("Library", "Caches", *p)
    xcode = ("Xcode", "xcodebuild", "swift-build", "swift-package", "swift-test")
    out = [
        Target("docker", "Docker build cache", "the next image builds are slower",
               command=["docker", "builder", "prune", "-f"],
               words=r"\bdocker(-buildx)?\b.*\b(build|bake)\b|\bdocker[- ]compose\b.*\bbuild\b", up_to=True),
        Target("pnpm", "Unused pnpm packages", "only packages no project links to; downloaded again if needed",
               command=["pnpm", "store", "prune"],
               words=r"\bpnpm(\.c?js)?\b.*\s(i|install|add|update|up|dlx)\b", up_to=True),
        Target("npm", "npm downloads", "packages download again when needed", [h(".npm", "_cacache")],
               words=r"\bnpm(-cli\.js)?\b\s(i|ci|install|update)\b"),
        Target("yarn", "Yarn downloads", "packages download again when needed", [cache("Yarn")],
               words=r"\byarn(\.c?js)?\b(\s(install|add|up|upgrade)\b|$)"),
        Target("pip", "Python downloads", "packages download again when needed", [cache("pip")],
               words=r"\bpip[\d.]*\b\s(install|download|wheel)\b"),
        Target("gradle", "Gradle caches", "the next Android build downloads and builds more", [h(".gradle", "caches")],
               words=r"\bGradle(Daemon|WrapperMain|WorkerMain)\b"),
        Target("swiftpm", "Swift packages", "packages download again on the next build",
               [cache("org.swift.swiftpm")], programs=xcode),
        Target("cargo", "Rust downloads", "crates download again on the next build",
               [h(".cargo", "registry", "cache"), h(".cargo", "registry", "src")],
               programs=("cargo", "rustc", "rust-analyzer")),
        Target("deriveddata", "Xcode build output", "the next build of each project starts from nothing",
               [h("Library", "Developer", "Xcode", "DerivedData")], programs=xcode),
        Target("cocoapods", "CocoaPods downloads", "pods download again when needed", [cache("CocoaPods")],
               programs=("pod",)),
        Target("homebrew", "Homebrew downloads", "only the installers go, not the tools",
               [cache("Homebrew", "downloads")], programs=("brew",), words=r"/brew\.(rb|sh)\b"),
    ]
    for ident, name, folders in (
            ("chrome", "Google Chrome", ["Google/Chrome"]), ("brave", "Brave Browser", ["BraveSoftware/Brave-Browser"]),
            ("edge", "Microsoft Edge", ["Microsoft Edge"]), ("firefox", "Firefox", ["Firefox"]),
            ("arc", "Arc", ["Arc", "company.thebrowser.Browser"]), ("dia", "Dia", ["Dia", "company.thebrowser.dia"]),
            ("comet", "Comet", ["Comet"])):
        out.append(Target(ident, f"{name} cache", "pages load a little slower once; sign-ins stay",
                          [cache(f) for f in folders], app=name))
    studio = _matching(cache("Google"), r"AndroidStudio.*")
    if studio:
        out.append(Target("androidstudio", "Android Studio caches", "it indexes your projects again when opened",
                          studio, app="Android Studio"))
    updates = [p for p in _matching(cache(), r".*(\.ShipIt|-updater|-DELETE)") if _older(p, UPDATE_AGE)]
    if updates:
        out.append(Target("updates", "Leftover app updates", "already installed, or downloaded again", updates))
    for t in out:
        t.easy = t.id in ("pnpm", "npm", "yarn", "pip", "cocoapods", "homebrew", "updates")
    return out


def _matching(folder: str, pattern: str) -> List[str]:
    try:
        return sorted(os.path.join(folder, n) for n in os.listdir(folder) if re.fullmatch(pattern, n))
    except OSError:
        return []


def _older(path: str, seconds: float) -> bool:
    """Nothing at the top two levels has changed lately."""
    try:
        newest = os.lstat(path).st_mtime
        with os.scandir(path) as entries:
            newest = max([newest] + [e.stat(follow_symlinks=False).st_mtime for e in entries])
        return time.time() - newest > seconds
    except OSError:
        return False


def ours(path: str, home: str) -> bool:
    """A real folder, where its path says it is, at least two levels inside
    the home folder. A link anywhere on the way could point at anything."""
    base = os.path.realpath(home)
    want = os.path.join(base, os.path.relpath(path, home))
    return (os.path.realpath(path) == want and os.path.isdir(want)
            and want.startswith(base + os.sep) and len(os.path.relpath(want, base).split(os.sep)) >= 2)


OLD = ("old-builds", "old-images")


def old_targets(builds: Sequence[str], images: Sequence[str]) -> List[Target]:
    out = [Target("old-builds", "Packages and build output in old projects",
                  "only in projects untouched for a month; to work on one again, install or build it again",
                  list(builds), up_to=True, old=True),
           Target("old-images", "Old release images",
                  "each is named after a commit that was pushed, so it can be built again",
                  list(images), old=True, careful=True)]
    return [t for t in out if t.paths]


def weigh_old(ts: Sequence[Target], seconds: float) -> List[Target]:
    deadline = time.monotonic() + seconds
    with ThreadPoolExecutor(max_workers=6) as pool:
        for t in ts:
            t.bytes = sum(pool.map(lambda p: max(ws.du_kb(p, max(1, int(deadline - time.monotonic())), cache=False), 0) * 1024,
                                   t.paths))
    return [t for t in ts if t.bytes >= FLOOR]


def find_old(home: str) -> Tuple[List[Target], List[dict]]:
    """A full search: what may go, and the work that is only on this Mac.

    About 15 seconds for 600,000 files, and several times that while something
    else is building, so it has a time of its own. Cut short, it says nothing."""
    cfg = ws.load_config()
    roots = [r for r in cfg.get("roots") or [] if os.path.isdir(r)]
    found = wsold.find(home, others=ws.find_repos(roots) if roots else (), deadline=time.monotonic() + 75,
                       backups=cfg.get("backups") or ())
    return weigh_old(old_targets(found.builds, found.images), 30), found.work


def recall_old(home: str, saved: Dict[str, dict], thorough: bool) -> List[Target]:
    """What the last report found, as far as it still holds."""
    still = {i: wsold.again(home, saved[i]["paths"], thorough=thorough) for i in OLD if i in saved}
    ts = old_targets(still.get("old-builds", []), still.get("old-images", []))
    changed = [t for t in ts if t.paths != saved[t.id]["paths"]]
    for t in ts:
        t.bytes = saved[t.id]["bytes"]
    gone = set(t.id for t in changed) - set(t.id for t in weigh_old(changed, 30))
    return [t for t in ts if t.id not in gone]


# ── Is anything using it ────────────────────────────────────────────────────

def processes() -> Optional[List[Tuple[str, str]]]:
    """[(executable, command line)], or None when they cannot be read."""
    me = {os.getpid(), os.getppid()}
    rc, names, _ = ws.sh(["ps", "-axo", "pid=,comm="], timeout=10)
    rc2, lines, _ = ws.sh(["ps", "-axo", "pid=,args="], timeout=10)
    if rc or rc2:
        return None
    split = lambda text: dict(m.groups() for m in re.finditer(r"^\s*(\d+)\s+(.*)$", text, re.M))
    a, b = split(names), split(lines)
    return [(a[p], b.get(p, "")) for p in a if int(p) not in me]


def busy_with(t: Target, procs: Optional[Sequence[Tuple[str, str]]]) -> str:
    if procs is None:
        return "could not check whether it is in use"
    for exe, args in procs:
        if t.app and f"/{t.app}.app/" in exe:
            return f"{t.app} is open"
        name = os.path.basename(exe)
        if name in t.programs:
            return f"{name} is running"
        if t.words and re.search(t.words, args):
            return {"gradle": "Gradle is running in the background", "docker": "an image is being built"}.get(
                t.id, "an install is running")
    return ""


# ── The list ────────────────────────────────────────────────────────────────

def survey(home: str, docker_cache: Optional[int] = None, seconds: float = 25,
           known: Optional[Dict[str, int]] = None, only: Sequence[str] = ()) -> List[Target]:
    """Everything worth clearing, biggest first, each with what blocks it.
    `known` sizes are taken as they are; what blocks it is always asked again."""
    found = [t for t in targets(home) if not only or t.id in only]
    for t in found:
        t.paths = [p for p in t.paths if ours(p, home)]
    found = [t for t in found if t.paths or (t.command and shutil.which(t.command[0]))]
    deadline = time.monotonic() + seconds

    def weigh(t: Target) -> None:
        if known and t.id in known:
            t.bytes = known[t.id]
            return
        if t.id == "docker":
            t.bytes = docker_cache if docker_cache is not None else docker_reclaimable()
            return
        folders = t.paths or ([os.path.join(home, "Library", "pnpm", "store")] if t.id == "pnpm" else [])
        for p in folders:
            left = max(1, int(deadline - time.monotonic()))
            t.bytes += max(ws.du_kb(p, timeout=left), 0) * 1024

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(weigh, found))
    found = [t for t in found if t.bytes >= FLOOR]
    procs = processes()
    for t in found:
        t.busy = busy_with(t, procs)
    return sorted(found, key=lambda t: -t.bytes)


def docker_reclaimable() -> int:
    import wsspace
    _, text, _ = ws.sh(["docker", "system", "df", "--format", "{{json .}}"], timeout=20)
    return wsspace.parse_docker(text).get("Build Cache", (0, 0))[1]


def plan_of(ts: Sequence[Target]) -> str:
    """What was reviewed: which ones, and exactly which folders or command."""
    what = sorted([t.id, sorted(t.paths), t.command] for t in ts)
    return hashlib.sha256(json.dumps(what).encode()).hexdigest()[:16]


def as_dict(t: Target) -> dict:
    return {"id": t.id, "name": t.name, "bytes": t.bytes, "up_to": t.up_to, "after": t.after, "easy": t.easy, "busy": t.busy, "careful": t.careful,
            "paths": t.paths, "command": " ".join(t.command)}


# ── Clearing ────────────────────────────────────────────────────────────────

def empty(path: str) -> int:
    """Removes what is inside a folder and keeps the folder. Links are
    removed, never followed. Returns how many things would not go."""
    left = 0

    def unlock(func, p, _info):
        """Some tools make their downloads read-only."""
        nonlocal left
        try:
            os.chmod(os.path.dirname(p), stat.S_IRWXU)
            if not os.path.islink(p):
                os.chmod(p, stat.S_IRWXU)
            if func in (os.scandir, os.listdir, os.open):
                shutil.rmtree(p, onerror=count)
            else:
                func(p)
        except OSError:
            left += os.path.lexists(p)

    def count(_func, p, _info):
        nonlocal left
        left += os.path.lexists(p)

    try:
        with os.scandir(path) as it:
            entries = list(it)
    except OSError:
        return 1
    for e in entries:
        if e.is_dir(follow_symlinks=False):
            shutil.rmtree(e.path, onerror=unlock)
        else:
            try:
                os.unlink(e.path)
            except OSError:
                left += os.path.lexists(e.path)
    return left


def remove(path: str) -> int:
    """Takes a folder or a file away whole. Returns how many things would not go."""
    try:
        if os.path.isfile(path):
            os.unlink(path)
            return 0
        left = empty(path)
        if not left:
            os.rmdir(path)
        return left
    except OSError:
        return int(os.path.lexists(path))


def clear_old(t: Target, home: str) -> Tuple[str, str]:
    """Each place is asked everything again. One that changed is left alone
    and does not hold up the others."""
    fine = [p for p in wsold.again(home, t.paths, thorough=True) if ours(p if os.path.isdir(p) else os.path.dirname(p), home)]
    if not fine:
        return "skipped", "these projects changed or are in use"
    left, kept = sum(remove(p) for p in fine), len(t.paths) - len(fine)
    why = [f"{left} item{'s' if left != 1 else ''} would not go"] if left else []
    if kept:
        why.append(f"{kept} place{'s' if kept != 1 else ''} changed or came into use, so they were left alone")
    return ("partly", "; ".join(why)) if why else ("cleared", "")


def clear(t: Target, home: str, procs: Optional[Callable] = None) -> Tuple[str, str]:
    """(cleared | partly | skipped | failed, why). Checks again first: the
    review may be minutes old."""
    why = busy_with(t, (procs or processes)())
    if why:
        return "skipped", why
    if t.old:
        return clear_old(t, home)
    if t.command:
        rc, out, err = ws.sh(t.command, timeout=600)
        return ("cleared", "") if rc == 0 else ("failed", (err or out or "it did not say why").splitlines()[-1][:200])
    left = 0
    for p in t.paths:
        if not ours(p, home):
            return "failed", "the folder moved since it was reviewed"
        mine = wsold.worked_in(p)
        if mine:
            return "skipped", f"a checkout inside has changes of its own, or could not be checked: {mine}"
        left += empty(p)
    return ("partly", f"{left} item{'s' if left != 1 else ''} would not go") if left else ("cleared", "")


def free_bytes(home: str) -> int:
    st = os.statvfs(home)
    return st.f_bavail * st.f_frsize


def run(names: Sequence[str], yes: bool, plans: Sequence[str] = (), as_json: bool = False, progress: bool = False) -> int:
    import wsspace
    if sys.platform != "darwin":
        print("ws clear knows macOS caches and only runs on a Mac", file=sys.stderr)
        return 2
    home = os.path.realpath(os.path.expanduser("~"))
    saved = wsspace.recent_old()
    builtin = [n for n in names if n not in OLD]
    found = survey(home, known=wsspace.recent_clear(), only=names) if builtin or not names else []
    if not names or set(names) & set(OLD):
        try:
            old = find_old(home)[0] if saved is None else recall_old(home, saved, thorough=bool(names))
        except wsold.TooSlow:
            old = []
        found = sorted(found + [t for t in old if not names or t.id in names], key=lambda t: -t.bytes)
    unknown = [n for n in names if n not in {t.id for t in found}]
    if unknown and not as_json:
        print(f"nothing to clear called {', '.join(unknown)}; `ws clear` lists the names", file=sys.stderr)
        return 2
    chosen = [t for t in found if t.id in names] if names else found
    if not yes:
        if as_json:
            print(json.dumps({"items": [dict(as_dict(t), plan=plan_of([t])) for t in chosen],
                              "free": free_bytes(home)}))
        else:
            print(listing(chosen, wsspace.size))
        return 0
    if not names:
        print("name what to clear: `ws clear npm docker --yes`", file=sys.stderr)
        return 2
    if plans and (unknown or set(plans) != {plan_of([t]) for t in chosen}):
        message = "what is there changed since you reviewed it; review it again"
        print(json.dumps({"error": message}) if as_json else message, file=sys.stdout if as_json else sys.stderr)
        return 3
    ws.set_progress(progress)
    before, done = free_bytes(home), []
    for i, t in enumerate(chosen):
        ws.progress(i, len(chosen), t.name)
        status, why = clear(t, home)
        done.append({"id": t.id, "name": t.name, "bytes": t.bytes, "status": status, "why": why})
    time.sleep(1)               # the disk's own count lags a little
    after = free_bytes(home)
    wsspace.note_cleared([d["id"] for d in done if d["status"] in ("cleared", "partly")], after)
    if as_json:
        print(json.dumps({"results": done, "before": before, "after": after}))
    else:
        for d in done:
            print(f"  {d['status']:<8} {d['name']}" + (f": {d['why']}" if d["why"] else ""))
        print(f"free space went from {wsspace.size(before)} to {wsspace.size(after)}")
    return 1 if any(d["status"] == "failed" for d in done) else 0


def listing(ts: Sequence[Target], size: Callable[[int], str]) -> str:
    if not ts:
        return "Nothing worth clearing right now."
    c = ws.C
    out = []
    for t in ts:
        amount = ("up to " if t.up_to else "") + size(t.bytes)
        out.append(f"  {amount:>12}  {c.bold}{t.id:<14}{c.off}{t.name}: {c.dim}{t.after}{c.off}")
        if t.busy:
            out.append(f"  {'':>12}  {c.yellow}left alone: {t.busy}{c.off}")
    out.append(f"{c.dim}Nothing was cleared. To clear some: ws clear NAME NAME --yes{c.off}")
    return "\n".join(out)
