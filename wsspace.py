#!/usr/bin/env python3
"""Where did the space on this Mac go? A report, and only a report.

    python3 wsspace.py

`ws size` answers this for worktrees and `ws disk` for developer caches. On
the Mac this was written on, those two together explained under a third of the
used space. This one measures the whole startup disk and says how much of what
`df` reports it could account for.

It never deletes, and has no option to. The only files it writes are its own:
a history with one line per run, so that the next run can say what grew, and
the last size of each folder, for when a run is short of time.

Sizes are what `du` counts, in the decimal GB that Finder and `df -H` use.
APFS can store one block for many files (clones, which pnpm and Finder's
Duplicate make), and `du` counts it once per file. A size is therefore an
upper limit, never a promise of what deleting would return.
"""

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

import wsclear
import wsold
import wtmanager as ws

CLEAR, LOOK, IN_USE = "clear", "look", "in use"

DEFAULT_SECONDS = 60
# Measuring waits on the disk more than on a core, so more readers than a
# compile would use still help; `nice` keeps them behind real work.
WORKERS = 12
SLOW_UNIT = 8.0            # a folder slower than this is split on the next run,
SLOW_PER_RUN = 12          # the slowest few at a time
MAX_SEPARATE = 100         # more children than this are measured in batches
BATCHES = 48
SHOW = 1_000_000_000       # rows under 1 GB are folded into one line
TOOL_FOLDER = "a tool's own folder"
GREW = 500_000_000         # smaller changes are noise on a Mac in use
PART_KEPT = 50_000_000     # smaller parts are not worth a line in the snapshot
ROOTS = ("/Applications", "/Library", "/opt", "/usr/local", "/private/tmp", "/private/var",
         "/System/Library/AssetsV2", "/Users/Shared")


@dataclass
class Area:
    name: str
    kind: str
    note: str
    paths: List[str]
    how: str = ""
    shared: bool = False    # known to hold cloned or hard-linked files
    split: int = 0          # levels to open: names the parts, and lets them run side by side
    bytes: int = 0
    parts: Dict[str, int] = field(default_factory=dict)
    unfinished: List[str] = field(default_factory=list)   # no size at all
    older: List[str] = field(default_factory=list)        # size kept from an earlier run
    unreadable: int = 0


@dataclass
class Unit:
    """One `du` call."""
    paths: List[str]
    area: Area
    seconds: float = 0.0
    done: bool = False
    bytes: int = 0

    @property
    def key(self) -> str:
        return f"{self.paths[0]} +{len(self.paths) - 1}" if len(self.paths) > 1 else self.paths[0]


# ── What there is to measure ────────────────────────────────────────────────

def areas_for(home: str, temp: str = "", temp_cache: str = "",
              env: Optional[Dict[str, str]] = None) -> List[Area]:
    """Every place with a name. A more specific path always wins, so a cache
    inside ~/Library/Caches is counted under its own row and only there."""
    h = lambda *p: os.path.join(home, *p)
    lib = lambda *p: h("Library", *p)
    out = [
        Area("Docker", LOOK, "volumes can hold databases that exist nowhere else",
             [lib("Containers", "com.docker.docker"), lib("Group Containers", "group.com.docker"), h(".docker")]),
        Area("iPhone simulators", LOOK, "each holds its installed apps and sign-ins",
             [lib("Developer", "CoreSimulator", "Devices"), lib("Developer", "CoreSimulator")],
             shared=True, split=1),
        Area("Simulator systems (iOS versions)", IN_USE, "remove old ones in Xcode > Settings > Components",
             ["/System/Library/AssetsV2/com_apple_MobileAsset_iOSSimulatorRuntime",
              "/Library/Developer/CoreSimulator"]),
        Area("Android emulators", LOOK, "each holds its installed apps and sign-ins",
             [h(".android", "avd"), h(".android")], split=1),
        Area("Android SDK", LOOK, "can be downloaded again, but builds and emulators stop until it is",
             [lib("Android")], split=1),
        Area("Codex folders in Documents", LOOK, "old sessions; may hold work that was never pushed",
             [h("Documents", "Codex")], shared=True, split=2),
        Area("Claude history and settings", LOOK, "past conversations, backups and settings",
             [h(".claude")], split=1),
        Area("Downloads", LOOK, "may hold the only copy of something", [h("Downloads")], split=2),
        Area("Documents", LOOK, "your own files", [h("Documents")], split=1),
        Area("Trash", LOOK, "empties only when you empty it", [h(".Trash")]),
        Area("App data", LOOK, "apps keep your data here, not only caches",
             [lib("Application Support"), lib("Containers"), lib("Group Containers")], split=1),
        Area("Rest of your Library", LOOK, "settings, mail, messages and other app data", [lib()]),
        Area("App caches", CLEAR, "apps refill these; quit the app first", [lib("Caches")], split=1),
        Area("AI models (LM Studio, Ollama)", LOOK, "can be downloaded again while they are still offered",
             [h(".lmstudio"), h(".ollama")]),
        Area("Applications", IN_USE, "installed apps", ["/Applications", h("Applications")], split=1),
        Area("Shared temporary folder", LOOK, "may belong to something still running", ["/private/tmp"],
             shared=True, split=2),
        Area("System Library", IN_USE, "shared by all users and apps", ["/Library"]),
        Area("Homebrew and other command-line tools", IN_USE, "installed tools", ["/opt", "/usr/local"]),
        Area("Downloaded macOS parts", IN_USE, "managed by macOS", ["/System/Library/AssetsV2"]),
        Area("macOS working files", IN_USE, "managed by macOS", ["/private/var"]),
        Area("Shared user folder", LOOK, "files shared between users", ["/Users/Shared"]),
    ]
    if temp:
        out.append(Area("Your temporary folder", LOOK,
                        "build leftovers; check that no build is running", [temp],
                        shared=True, split=1))
    if temp_cache:
        out.append(Area("Your temporary caches", CLEAR, "macOS and apps refill these", [temp_cache]))
    # The developer caches `ws disk` already knows, with its reasons.
    kinds = {ws.REBUILDS: CLEAR, ws.REVIEW: LOOK, ws.KEEP: IN_USE}
    for item in ws.disk_plan(home, None, os.environ if env is None else env):
        how = item["how"]
        out.append(Area(item["name"], kinds[item["kind"]], item["note"], [item["path"]],
                        how="" if how.startswith("rm ") else how,
                        shared="pnpm" in item["name"],
                        split={"pnpm store": 2, "npm cache": 1, "Gradle": 1}.get(item["name"], 0)))
    return out


class Plan:
    """Splits the disk into `du` calls that never overlap."""

    def __init__(self, home: str, areas: List[Area], slow: Sequence[str] = ()):
        self.home, self.areas = home, areas
        self.claims: Dict[str, Area] = {p.rstrip("/"): a for a in areas for p in a.paths}
        # How many levels to open below a path.
        self.split: Dict[str, int] = {p.rstrip("/"): a.split for a in areas if a.split for p in a.paths}
        self.slow: Set[str] = set(slow)
        self.opened: Dict[str, List[str]] = {}      # slow folders split, by row
        # Folders that must be opened because something under them has a row.
        self.ancestors: Set[str] = {home}
        for p in self.claims:
            while p not in ("", "/"):
                p = os.path.dirname(p)
                self.ancestors.add(p)
        self.units: List[Unit] = []

    def owner(self, path: str) -> Tuple[Area, str]:
        """The most specific area for a path, and which of its paths matched."""
        p = path
        while p not in ("", "/", self.home):
            if p in self.claims:
                return self.claims[p], p
            p = os.path.dirname(p)
        # Nothing named it: each top-level folder at home gets its own row.
        rel = os.path.relpath(path, self.home)
        top = rel.split(os.sep)[0]
        root = os.path.join(self.home, top)
        if rel.startswith(".."):
            top, root = path, path
        note = TOOL_FOLDER if top.startswith(".") else "may hold your own work"
        name = "~/" + top if not os.path.isabs(top) else top
        if root in self.ancestors:
            name += ", the rest"
        area = Area(name, LOOK, note, [root],
                    shared=not top.startswith("."))
        self.areas.append(area)
        self.claims[root] = area
        return area, root

    def add(self, path: str, levels: int = 0) -> None:
        if os.path.islink(path) or not os.path.isdir(path):
            return
        levels = max(levels, self.split.get(path, 0))
        # `du` counts a hard-linked file once per call, so a folder measured in
        # pieces can come out bigger than whole (conda: 4.7 GB became 7.2).
        # Only rows already marked as counting shared files are split for speed.
        if path in self.slow and not levels and path not in self.ancestors:
            area = self.owner(path)[0]
            if area.shared:
                levels = 1
                self.opened.setdefault(area.name, []).append(path)
        if path not in self.ancestors and not levels:
            self.units.append(Unit([path], self.owner(path)[0]))
            return
        try:
            entries = list(os.scandir(path))
        except OSError:
            self.owner(path)[0].unreadable += 1
            return
        folders, loose = [], []
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    folders.append(e.path)
                else:
                    loose.append((e.path, e.stat(follow_symlinks=False).st_blocks * 512))
            except OSError:
                pass            # gone since the listing
        for p, size in loose:
            if os.path.dirname(p) == self.home:
                continue        # dotfiles; a row each would be noise
            self.credit(p, size)
        def below(p: str) -> int:
            # Your own folders at home are where the big, unnamed trees are.
            mine = path == self.home and not os.path.basename(p).startswith(".") and p not in self.claims
            return 2 if mine else levels - 1

        # A folder with thousands of children is a cache of small things.
        deeper = len(folders) <= MAX_SEPARATE
        opened = [p for p in folders if p in self.ancestors or p in self.split or p in self.slow or (deeper and below(p) > 0)]
        whole = [p for p in folders if p not in set(opened)]
        for p in opened:
            self.add(p, below(p) if deeper else 0)
        by_area: Dict[int, List[str]] = {}
        for p in whole:
            by_area.setdefault(id(self.owner(p)[0]), []).append(p)
        for paths in by_area.values():
            area = self.owner(paths[0])[0]
            step = len(paths) if len(paths) <= MAX_SEPARATE else BATCHES
            self.units += [Unit(paths[i::step], area) for i in range(step)]

    def credit(self, path: str, size: int) -> None:
        area, root = self.owner(path)
        area.bytes += size
        if path != root:
            part = os.path.relpath(path, root).split(os.sep)[0]
            area.parts[part] = area.parts.get(part, 0) + size


# ── Measuring ───────────────────────────────────────────────────────────────

def parse_du(text: str) -> Dict[str, int]:
    out = {}
    for line in text.splitlines():
        kb, _, path = line.partition("\t")
        if kb.strip().isdigit() and path:
            out[path] = int(kb) * 1024
    return out


def queue_order(units: Sequence[Unit], known: Dict[str, dict], last_run: int) -> List[Unit]:
    """What the last run missed goes first, then the most bytes per second.

    A busy Mac can take three times as long to read its folders, so a run may
    not reach everything. This way the big answers come early, and two short
    runs cover what one could not."""
    def rank(u: Unit):
        k = known.get(u.key)
        if not k or k["at"] < last_run:
            return (0, 0.0)
        return (1, -k["bytes"] / max(k["seconds"], 0.05))
    return sorted(units, key=rank)


def measure(plan: Plan, deadline: float, workers: int, known: Dict[str, dict], last_run: int = 0) -> None:
    """Runs every unit and stops at the deadline. A folder that did not finish
    keeps the size an earlier run found, and is named either way."""
    start, finished, lock = time.monotonic(), 0, threading.Lock()

    def tick() -> None:
        """The slowest folders run first, so a count alone sits at zero for most
        of the run. Time used out of time allowed moves from the start."""
        nonlocal finished
        with lock:
            finished += 1
            share = max(finished / len(order), (time.monotonic() - start) / max(deadline - start, 0.1))
            ws.progress(min(int(share * 100), 100), 100, "measuring this Mac")

    def run(unit: Unit) -> Tuple[Dict[str, int], str]:
        try:
            return size_up(unit)
        finally:
            tick()

    def size_up(unit: Unit) -> Tuple[Dict[str, int], str]:
        left = deadline - time.monotonic()
        if left < 0.5:
            return {}, ""
        began = time.monotonic()
        try:
            p = subprocess.run(["du", "-skx", *unit.paths], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               universal_newlines=True, errors="replace", timeout=left)
        except (subprocess.TimeoutExpired, OSError):
            unit.seconds = time.monotonic() - began
            return {}, ""
        unit.seconds, unit.done = time.monotonic() - began, True
        return parse_du(p.stdout), p.stderr

    order = queue_order(plan.units, known, last_run)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for unit, (sizes, errors) in zip(order, pool.map(run, order)):
            area = unit.area
            for path, size in sizes.items():
                plan.credit(path, size)
            unit.bytes = sum(sizes.values())
            area.unreadable += len(re.findall(r"(?:not permitted|Permission denied)$", errors, re.M))
            if unit.done:
                continue
            if unit.key in known:
                unit.bytes = known[unit.key]["bytes"]
                area.older.append(unit.paths[0])
                # Only the total of a batch is known; it belongs to their parent.
                plan.credit(unit.paths[0] if len(unit.paths) == 1 else os.path.dirname(unit.paths[0]), unit.bytes)
            else:
                area.unfinished.append(unit.paths[0])


def parse_docker(text: str) -> Dict[str, Tuple[int, int]]:
    """`docker system df` as {type: (size, reclaimable)} in bytes."""
    out = {}
    for line in text.splitlines():
        try:
            row = json.loads(line)
            out[row["Type"]] = (decimal_bytes(row["Size"]), decimal_bytes(row["Reclaimable"]))
        except (ValueError, KeyError, TypeError):
            continue
    return out


def decimal_bytes(text: str) -> int:
    m = re.match(r"\s*([\d.]+)\s*([kMGT]?)B", text or "")
    return int(float(m.group(1)) * {"": 1, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}[m.group(2)]) if m else 0


def parse_df(text: str) -> Dict[str, Dict[str, int]]:
    """`df -k` as {mount point: size, used, free} in bytes."""
    out = {}
    for line in text.splitlines()[1:]:
        m = re.match(r"\S+\s+(\d+)\s+(\d+)\s+(-?\d+)\s+\d+%\s+\d+\s+\d+\s+\S+\s+(/.*)$", line)
        if m:
            size, used, free = (int(m.group(i)) * 1024 for i in (1, 2, 3))
            out[m.group(4)] = {"size": size, "used": used, "free": free}
    return out


def parse_swap(text: str) -> int:
    m = re.search(r"total = ([\d.]+)M", text)
    return int(float(m.group(1)) * 1024 * 1024) if m else -1


def simulator_names(text: str) -> Dict[str, str]:
    try:
        runtimes = json.loads(text)["devices"]
        return {d["udid"]: d["name"] for devices in runtimes.values() for d in devices}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}


# ── History ─────────────────────────────────────────────────────────────────

def history_file() -> Path:
    """Not the cache folder: `ws config --clear-cache` empties that one."""
    base = os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")
    return Path(base) / "wt-manager" / "space-history.jsonl"


def memory_file() -> Path:
    """What each folder measured last, and how long it took. Overwritten."""
    return history_file().with_name("space-folders.json")


def load_memory(path: Path) -> dict:
    try:
        memory = json.loads(path.read_text())
        if isinstance(memory["folders"], dict) and isinstance(memory["slow"], list):
            return memory
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"at": 0, "folders": {}, "slow": []}


def last_snapshot(path: Path) -> Optional[dict]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            snap = json.loads(line)
            if isinstance(snap, dict) and isinstance(snap.get("areas"), dict):
                return snap
        except ValueError:
            continue            # a run cut off mid-write
    return None


def save_snapshot(path: Path, snap: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(snap, separators=(",", ":")) + "\n")


def changes(old: dict, new: dict, threshold: int = GREW) -> List[Tuple[int, str, List[Tuple[int, str]]]]:
    """[(bytes, area, [(bytes, part)])], biggest growth first. An area either
    run did not finish is left out, since half a number is not growth, and so
    is one that was split differently or where macOS refused more or fewer
    folders, which can change a size by itself."""
    out = []
    for name in set(old["areas"]) | set(new["areas"]):
        a, b = old["areas"].get(name), new["areas"].get(name)
        if (a and not a["complete"]) or (b and not b["complete"]):
            continue
        if a and b and a.get("split") != b.get("split"):
            continue
        if (a or b).get("unreadable", 0) != (b or a).get("unreadable", 0):
            continue
        delta = (b["bytes"] if b else 0) - (a["bytes"] if a else 0)
        if abs(delta) < threshold:
            continue
        parts = []
        if a and b and a["parts"] and b["parts"]:
            moved = [(b["parts"].get(p, 0) - a["parts"].get(p, 0), p) for p in set(a["parts"]) | set(b["parts"])]
            parts = sorted((m for m in moved if m[0] * delta > 0 and abs(m[0]) >= threshold / 5),
                           key=lambda m: -abs(m[0]))[:3]
        out.append((delta, name, parts))
    return sorted(out, key=lambda c: (-c[0], c[1]))


# ── Saying it ───────────────────────────────────────────────────────────────

def size(n: int) -> str:
    n = max(n, 0)
    for unit, factor in (("TB", 10 ** 12), ("GB", 10 ** 9), ("MB", 10 ** 6)):
        if n >= factor * 0.9995:
            v = n / factor
            return f"{v:.1f} {unit}" if v < 9.95 else f"{v:.0f} {unit}"
    return f"{n // 1000} KB"


def signed(n: int) -> str:
    return ("+" if n >= 0 else "-") + size(abs(n))


def group_parts(parts: Dict[str, int]) -> List[Tuple[str, int]]:
    """Parts biggest first, with `build.x7Kq2m` and `build.p0Zr9t` as one line."""
    def stem(name: str) -> str:
        m = re.match(r"(.{3,}[.-])([A-Za-z0-9]{6,12})$", name)
        random = m and (re.search(r"\d", m.group(2)) or re.search(r"[a-z][A-Z]", m.group(2)))
        return m.group(1) + "*" if random else name
    groups: Dict[str, List[Tuple[str, int]]] = {}
    for name, n in parts.items():
        groups.setdefault(stem(name), []).append((name, n))
    rows = [(f"{len(m)} × {s}", sum(n for _, n in m)) if len(m) > 1 else m[0] for s, m in groups.items()]
    return sorted(rows, key=lambda r: -r[1])


def ago(seconds: float) -> str:
    for unit, factor in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= factor:
            n = int(seconds // factor)
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "moments ago"


def render(report: dict, everything: bool = False) -> str:
    c = ws.C
    out: List[str] = []
    rows = report["rows"]
    disk = report["disk"]
    small = 0 if everything else SHOW

    def line(r: dict) -> str:
        n = ("≥" if r["unfinished"] else "") + size(r["bytes"])
        return f"  {n:>8}{'*' if r['shared'] else ' '} {r['name']}"

    out.append(f"{c.bold}Space on this Mac{c.off}  {report['when']}, measured in {report['seconds']:.0f} s")
    if disk:
        used = disk["size"] - disk["free"]
        out.append(f"{size(disk['size'])} disk, {size(used)} used, "
                   f"{c.bold}{size(disk['free'])} free{c.off} ({disk['free'] / disk['size']:.0%})")

    out.append(f"\n{c.bold}Biggest users of space{c.off}")
    for r in [r for r in rows if r["bytes"] >= small][:None if everything else 15]:
        out.append(line(r))
        parts = [f"{name} {size(n)}" for name, n in r["shown_parts"][:3] if n >= max(SHOW / 5, r["bytes"] / 50)]
        if parts:
            out.append(f"  {'':>8}    {c.dim}{', '.join(parts)}{c.off}")

    out.append(f"\n{c.bold}What changed{c.off}")
    if report["previous"] is None:
        out.append("  First run: snapshot saved. The next run will say what grew.")
    else:
        p = report["previous"]
        free = f"; free space {signed(p['free_change'])}" if p["free_change"] is not None else ""
        out.append(f"  Since {p['when']} ({ago(p['age'])}){free}")
        for delta, name, parts in p["changes"]:
            more = f"  {c.dim}({', '.join(f'{n} {signed(d)}' for d, n in parts)}){c.off}" if parts else ""
            out.append(f"  {signed(delta):>9} {name}{more}")
        if not p["changes"]:
            out.append(f"  Nothing measured both times moved by {size(GREW)} or more.")

    def section(kind: str, title: str, floor: int) -> None:
        mine = [r for r in report["inside"] + rows if r["kind"] == kind]
        shown = sorted((r for r in mine if r["bytes"] >= floor), key=lambda r: -r["bytes"])
        rest = [r for r in mine if r["bytes"] < floor and r["bytes"] > 0]
        out.append(f"\n{c.bold}{title}{c.off}")
        # Hidden folders at home say little one by one; together they are a line.
        tools = [] if everything else [r for r in shown if r["note"] == TOOL_FOLDER]
        for r in shown:
            if r in tools:
                continue
            out.append(f"{line(r)}: {c.dim}{r['note']}{c.off}")
            if r["how"] and kind != IN_USE:
                out.append(f"  {'':>8}    {c.dim}how: {r['how']}{c.off}")
        if tools:
            out.append(f"  {size(sum(r['bytes'] for r in tools)):>8}  Hidden tool folders: {c.dim}"
                       + ", ".join(f"{r['name']} {size(r['bytes'])}" for r in tools) + c.off)
        if rest:
            out.append(f"  {size(sum(r['bytes'] for r in rest)):>8}  {len(rest)} smaller places (--all lists them)")

    section(CLEAR, "Usually safe to clear (rebuilt or downloaded again when needed)", small // 5)
    if report.get("clear"):
        out.append(f"  {c.dim}`ws clear` lists what it can clear for you{c.off}")
    section(LOOK, "Look inside first (may hold real work or data)", small)
    section(IN_USE, "In use (listed so the total makes sense)", small)

    out.append(f"\n{c.bold}Could not measure{c.off}")
    def some(key: str) -> str:
        hit = [r for r in rows if r[key]]
        return ", ".join(f"{r['name']} ({len(r[key])})" for r in hit[:6]) + (
            f" and {len(hit) - 6} more places" if len(hit) > 6 else "")

    late = any(r["unfinished"] for r in rows)
    older = any(r["older"] for r in rows)
    if late:
        out.append(f"  Ran out of time, so a size is too low or missing (folders): {some('unfinished')}")
    if older:
        out.append(f"  Ran out of time, so the last known size is used (folders): {some('older')}")
    if late or older:
        out.append(f"  {c.dim}(run it again: what was missed goes first. --seconds 120 allows longer){c.off}")
    locked = [r for r in rows if r["unreadable"]]
    if locked:
        out.append("  macOS refused some folders inside: " + ", ".join(r["name"] for r in locked))
        out.append(f"  {c.dim}(Full Disk Access for your terminal, in System Settings, lets it count them){c.off}")
    out += [f"  {p}" for p in report["problems"]]
    if not (late or older or locked or report["problems"]):
        out.append("  Nothing was skipped.")

    if disk and report["sum"]:
        s = report["sum"]
        out.append(f"\n{c.bold}How this adds up against df{c.off}")
        out.append(f"  {size(disk['size'] - disk['free']):>8}  used, says df")
        out.append(f"  {size(s['measured']):>8}  folders measured here")
        out.append(f"  {size(s['swap']):>8}  swap")
        out.append(f"  {size(s['system']):>8}  macOS itself")
        gap = s["gap"]
        out.append(f"  {size(abs(gap)):>8}  " + (
            "not explained: folders macOS refused, unfinished ones and system snapshots"
            if gap >= 0 else "counted too often: files that share storage"))
    out.append(f"\n{c.dim}* may count shared (cloned) files more than once. No size here is a promise of what "
               f"deleting would give back.\nNothing was deleted or changed. Worktrees in detail: ws size.{c.off}")
    return "\n".join(out)


# ── The run ─────────────────────────────────────────────────────────────────

INSTALLER = re.compile(r".*\.(dmg|pkg|xip|iso)$", re.I)


def installers(folder: str) -> Tuple[int, int]:
    """How many downloaded installers, and their bytes."""
    n = total = 0
    try:
        with os.scandir(folder) as entries:
            for e in entries:
                if INSTALLER.match(e.name) and e.is_file(follow_symlinks=False):
                    n, total = n + 1, total + e.stat(follow_symlinks=False).st_blocks * 512
    except OSError:
        pass
    return n, total


def days_left(path: Path, now: float, free: Optional[int]) -> Optional[int]:
    """Days until the disk is full at the pace of the last weeks. None unless
    the record spans three days and the disk really is filling."""
    points = []
    try:
        for line in path.read_text().splitlines():
            with contextlib.suppress(ValueError, KeyError, TypeError):
                snap = json.loads(line)
                if snap["free"] is not None and now - snap["at"] <= 30 * 86400:
                    points.append((snap["at"], snap["free"]))
    except OSError:
        return None
    if free is None or not points or now - points[0][0] < 3 * 86400:
        return None
    a_day = (points[0][1] - free) / ((now - points[0][0]) / 86400)
    return int(free / a_day) if a_day >= GREW else None


def suggest(rows: Sequence[dict], home: str, now: float, left: Optional[int], work: Sequence[dict] = ()) -> List[dict]:
    """Things only a person can decide, each with why it is worth a look."""
    out: List[dict] = []
    by_name = {r["name"]: r for r in rows}

    def add(ident: str, title: str, detail: str, n: int, path: str) -> None:
        out.append({"id": ident, "title": title, "detail": detail, "bytes": n, "path": path})

    if left is not None and left <= 60:
        add("trend", f"This disk fills up in about {left} days", "At the pace of the last weeks.", 0, "")
    codex = by_name.get("Codex folders in Documents")
    if codex:
        month_ago = time.strftime("%Y-%m-%d", time.localtime(now - 30 * 86400))
        old = [n for p, n in codex["parts"].items() if re.fullmatch(r"\d{4}-\d\d-\d\d", p) and p < month_ago]
        if sum(old) >= SHOW:
            add("codex", f"{len(old)} days of Codex work from over a month ago",
                "What can be made again is offered for clearing. The rest may be the only copy, so check before you delete.",
                sum(old), codex["paths"][0])
    if work:
        n = sum(w["copies"] + 1 for w in work)
        add("only-here", f"{n} old project folder{'s hold' if n != 1 else ' holds'} work that is only on this Mac",
            "Push it or copy it somewhere before you delete them. Going by what git last heard from the server.", 0, "")
        out[-1]["items"] = [{"name": os.path.relpath(w["path"], home), "detail": wsold.say(w), "path": w["path"]} for w in work]
    for name in ("Your temporary folder", "Shared temporary folder"):
        row = by_name.get(name)
        for part, n in (row["shown_parts"] if row else []):
            m = re.match(r"(\d+) × (.+)\*$", part)
            if m and int(m.group(1)) >= 3 and n >= SHOW:
                add("temp:" + m.group(2), f"{m.group(1)} leftover folders named {m.group(2).rstrip('.-_')}…",
                    "Something leaves one behind each time it runs. Check that it is not running now.", n, row["paths"][0])
    downloads = os.path.join(home, "Downloads")
    n, total = installers(downloads)
    if total >= SHOW:
        add("installers", f"{n} installer{'s' if n != 1 else ''} in Downloads",
            "Not needed once the app is installed.", total, downloads)
    trash = by_name.get("Trash")
    if trash and trash["bytes"] >= SHOW:
        add("trash", "The Trash is holding space", "It comes back when you empty it in Finder.", trash["bytes"], trash["paths"][0])
    return sorted(out, key=lambda s: (s["id"] not in ("trend", "only-here"), s["id"] != "trend", -s["bytes"]))


def build_report(seconds: int, workers: int, previous: Optional[dict], memory: dict) -> Tuple[dict, dict, dict]:
    began = time.monotonic()
    deadline = began + seconds
    home = os.path.realpath(os.path.expanduser("~"))
    temp, temp_cache = (os.path.realpath(p) if p else "" for p in
                        (ws.sh(["getconf", v])[1] for v in ("DARWIN_USER_TEMP_DIR", "DARWIN_USER_CACHE_DIR")))
    plan = Plan(home, areas_for(home, temp, temp_cache), memory["slow"])
    problems: List[str] = []

    limit = max(1, min(20, seconds))
    with ThreadPoolExecutor(max_workers=5) as side:
        # pnpm's store is measured below as a row of its own, and it is slow.
        ready = side.submit(wsclear.survey, home, None, max(5, seconds * 0.8), {"pnpm": wsclear.FLOOR})
        docker = side.submit(ws.sh, ["docker", "system", "df", "--format", "{{json .}}"], None, limit)
        sims = side.submit(ws.sh, ["xcrun", "simctl", "list", "devices", "-j"], None, limit)
        swap = side.submit(ws.sh, ["sysctl", "-n", "vm.swapusage"], None, limit)
        for root in (home, *ROOTS):
            plan.add(root)
        measure(plan, deadline, workers, memory["folders"], memory["at"])
        df = parse_df(ws.sh(["df", "-k"])[1])
        docker_rc, docker_text, _ = docker.result()
        names = simulator_names(sims.result()[1])
        swap_bytes = parse_swap(swap.result()[1])
        ready = [wsclear.as_dict(t) for t in ready.result()]
    # After the folders, not beside them: twelve readers leave it no room, and
    # by now macOS remembers most of what it asks for.
    work: Optional[List[dict]]
    ws.progress(99, 100, "looking through old projects")
    try:
        left_behind, work = wsclear.find_old(home)
    except wsold.TooSlow:
        # What was known still stands, as far as a quick look can tell.
        known = recent_old()
        left_behind = wsclear.recall_old(home, known or {}, False)
        work = (load_last() or {}).get("work") if known is not None else None
        problems.append("old projects: they took too long to read" + ("" if work is None else ", so the last answer is used"))
    ready += [wsclear.as_dict(t) for t in left_behind]

    boot, data = df.get("/"), df.get("/System/Volumes/Data")
    if not boot:
        problems.append("free space: df gave no answer")
    if swap_bytes < 0:
        problems.append("swap: sysctl gave no answer")
    elif swap_bytes:
        plan.areas.append(Area("Swap", IN_USE, "memory that did not fit in RAM; a restart usually shrinks it",
                               [], bytes=swap_bytes))

    parts_of_docker = parse_docker(docker_text)
    inside = []
    for area in plan.areas:
        if area.name == "iPhone simulators":
            area.parts = _renamed(area.parts, names)
        if area.name == "Docker" and area.bytes:
            if parts_of_docker:
                area.parts = {k.lower(): v[0] for k, v in parts_of_docker.items()}
                cache = parts_of_docker.get("Build Cache", (0, 0))[1]
                if cache:
                    inside.append({"name": "Docker build cache", "bytes": cache, "kind": CLEAR,
                                   "note": "part of the Docker total; the next image builds are slower",
                                   "how": "docker builder prune", "shared": False, "unfinished": [], "older": []})
            else:
                why = "it did not answer in time" if docker_rc == 124 else "it is not running"
                problems.append(f"what is inside Docker: {why}")

    rows = [{"name": a.name, "bytes": a.bytes, "kind": a.kind, "note": a.note, "how": a.how,
             "shared": a.shared, "unfinished": a.unfinished, "older": a.older, "unreadable": a.unreadable,
             "parts": a.parts, "shown_parts": group_parts(a.parts), "paths": a.paths}
            for a in plan.areas if a.bytes or a.unfinished or a.unreadable]
    rows.sort(key=lambda r: (-r["bytes"], r["name"]))

    total = {}
    if boot and data:
        measured = sum(r["bytes"] for r in rows if r["name"] != "Swap")
        # The disk's volumes share one pool of free space, so what is used and
        # is neither your data nor swap is macOS and its helpers.
        swap_volume = df.get("/System/Volumes/VM", {}).get("used", max(swap_bytes, 0))
        system = boot["size"] - boot["free"] - data["used"] - swap_volume
        total = {"measured": measured, "swap": swap_volume, "system": max(system, 0),
                 "gap": data["used"] - measured}

    for c in ready:
        if c["id"] == "pnpm":
            c["bytes"] = next((r["bytes"] for r in rows if r["name"] == "pnpm store"), c["bytes"])
    ready.sort(key=lambda c: -c["bytes"])

    now = time.time()
    snapshot = {
        "at": int(now),
        "free": boot["free"] if boot else None,
        "areas": {r["name"]: {"bytes": r["bytes"], "complete": not r["unfinished"] and not r["older"], "unreadable": r["unreadable"],
                              "split": sorted(plan.opened.get(r["name"], [])),
                              "parts": {k: v for k, v in r["parts"].items() if v >= PART_KEPT}} for r in rows},
    }
    # A folder that was split stays split: its children are quick now, and
    # that is why.
    slowest = sorted((u for u in plan.units if len(u.paths) == 1 and u.area.shared and u.seconds >= SLOW_UNIT),
                     key=lambda u: -u.seconds)[:SLOW_PER_RUN]
    folders = {u.key: {"bytes": u.bytes, "seconds": round(u.seconds, 2), "at": int(now)}
               if u.done else memory["folders"][u.key]
               for u in plan.units if u.done or u.key in memory["folders"]}
    new_memory = {"at": int(now), "folders": folders,
                  "slow": sorted({p for p in memory["slow"] if os.path.isdir(p)} | {u.key for u in slowest})}
    before = None
    if previous:
        free_change = (snapshot["free"] - previous["free"]
                       if snapshot["free"] is not None and previous.get("free") is not None else None)
        before = {"when": time.strftime("%d %b %H:%M", time.localtime(previous["at"])),
                  "age": now - previous["at"], "free_change": free_change, "changes": changes(previous, snapshot)}
    return {"at": int(now), "when": time.strftime("%d %b %Y %H:%M", time.localtime(now)), "seconds": time.monotonic() - began,
            "clear": ready, **({} if work is None else {"work": work}),
            "suggest": suggest(rows, home, now, days_left(history_file(), now, snapshot["free"]), work or ()),
            "disk": boot, "rows": rows, "inside": inside, "problems": problems, "sum": total,
            "previous": before}, snapshot, new_memory


def _renamed(parts: Dict[str, int], names: Dict[str, str]) -> Dict[str, int]:
    """Simulator folders are ids. Two simulators may share a name; keep both."""
    out: Dict[str, int] = {}
    for key, n in parts.items():
        name = names.get(key, key)
        out[f"{name} ({key[:4]})" if name in out else name] = n
    return out


def last_report_file() -> Path:
    """The last report whole, so it can be shown again without measuring."""
    return history_file().with_name("space-last.json")


def load_last() -> Optional[dict]:
    try:
        report = json.loads(last_report_file().read_text())
        return report if isinstance(report, dict) and isinstance(report.get("rows"), list) else None
    except (OSError, ValueError):
        return None


def recent_clear(max_age: float = 2 * 86400) -> Dict[str, int]:
    """Sizes the last report found for what can be cleared, if it is recent."""
    report = load_last()
    if not report or time.time() - report.get("at", 0) > max_age:
        return {}
    return {c["id"]: c["bytes"] for c in report.get("clear") or []}


def recent_old(max_age: float = 2 * 86400) -> Optional[Dict[str, dict]]:
    """What old projects were found to have left behind, or None when no
    recent report looked."""
    report = load_last()
    if not report or "work" not in report or time.time() - report.get("at", 0) > max_age:
        return None
    return {c["id"]: c for c in report.get("clear") or [] if c["id"] in wsclear.OLD}


def note_cleared(ids: Sequence[str], free: int) -> None:
    """The saved report stops offering what was just cleared."""
    report = load_last()
    if not report or not ids:
        return
    report["clear"] = [c for c in report.get("clear") or [] if c["id"] not in ids]
    if report.get("disk"):
        report["disk"]["free"] = free
    try:
        ws._atomic_write(last_report_file(), json.dumps(report, separators=(",", ":")))
    except OSError:
        pass                    # the next measure puts it right


def for_clients(report: dict) -> dict:
    """The same report with named fields where the text form uses pairs."""
    named = lambda pairs: [{"name": n, "bytes": b} for n, b in pairs]
    out = dict(report, rows=[dict(r, shown_parts=named(r["shown_parts"])) for r in report["rows"]])
    if report["previous"]:
        out["previous"] = dict(report["previous"], changes=[
            {"name": name, "bytes": delta, "parts": named((n, d) for d, n in parts)}
            for delta, name, parts in report["previous"]["changes"]])
    return out


def run(seconds: int, everything: bool = False, as_json: bool = False, last: bool = False,
        color: str = "auto", progress: bool = False, gentle: bool = False) -> int:
    if seconds < 1:
        print("--seconds must be at least 1", file=sys.stderr)
        return 2
    if sys.platform != "darwin":
        print("ws space reads macOS folders and only runs on a Mac", file=sys.stderr)
        return 2
    ws.C.setup({"always": True, "never": False}.get(color))
    if last:
        report = load_last()
        if report is None:
            print("null" if as_json else "No report yet. Run `ws space` to measure.")
            return 0
    else:
        os.nice(5)              # a report must not slow down the work it reports on
        if gentle:
            ws.stay_in_background()
        if sys.stderr.isatty() and not progress:
            print(f"measuring, up to {seconds} s…", file=sys.stderr)
        ws.set_progress(progress)
        report, snapshot, memory = build_report(seconds, 3 if gentle else WORKERS, last_snapshot(history_file()),
                                                load_memory(memory_file()))
        try:
            save_snapshot(history_file(), snapshot)
            ws._atomic_write(memory_file(), json.dumps(memory, separators=(",", ":")))
            ws._atomic_write(last_report_file(), json.dumps(report, separators=(",", ":")))
        except OSError as e:
            report["problems"].append(f"this run's snapshot could not be saved: {e.strerror}")
    print(json.dumps(for_clients(report), indent=2) if as_json else render(report, everything))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="wsspace", description="Report what fills this Mac. Never deletes anything.")
    p.add_argument("--all", action="store_true", help="list every place, however small")
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    p.add_argument("--last", action="store_true", help="show the last report again without measuring")
    p.add_argument("--seconds", type=int, default=DEFAULT_SECONDS, metavar="N",
                   help=f"stop measuring after N seconds (default {DEFAULT_SECONDS})")
    args = p.parse_args(argv)
    return run(args.seconds, args.all, args.json, args.last)


if __name__ == "__main__":
    sys.exit(main())
