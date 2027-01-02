"""What is using this Mac's memory, in the names a person knows.

When memory runs out macOS moves some of it to the disk (swap). Everything
slows down, and the disk fills too. This only reads.
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Tuple

import wtmanager as ws

TIPS = {
    "Docker": "Quit Docker Desktop when you are not using it, or lower its memory limit in its settings.",
    "Android emulator": "Close it when you are done testing.",
    "iPhone simulators": "Quit Simulator when you are done testing.",
    "Gradle": "A build helper that stays behind. `gradle --stop` ends it; the next build starts it again.",
    "Kotlin build helper": "Stays behind after a build and ends by itself when idle.",
}


def parse_top(text: str) -> Dict[int, int]:
    """`top -stats pid,mem` as {pid: bytes}. Unlike `ps`, top counts memory
    that was compressed or moved to disk."""
    unit = {"B": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}
    return {int(p): int(float(n) * unit[u]) for p, n, u in
            re.findall(r"^(\d+)\*?\s+([\d.]+)([BKMG])[+-]?\s*$", text, re.M)}


def label(exe: str, args: str, docker: bool) -> str:
    base = os.path.basename(exe)
    if "com.apple.Virtualization" in exe and docker:
        return "Docker"
    if base.startswith("qemu-system"):
        return "Android emulator"
    if "/CoreSimulator/" in exe or "CoreSimulator.framework" in exe or "/Simulator.app/" in exe \
            or base in ("SimMetalHost", "SimRenderServer", "launchd_sim"):
        return "iPhone simulators"
    if base == "java":
        return ("Kotlin build helper" if "KotlinCompileDaemon" in args else
                "Gradle" if "Gradle" in args else "Java")
    m = re.match(r".*?/([^/]+)\.app/", exe)        # the outermost app, not its helper
    if m and m.group(1) != "claude":
        return "Docker" if m.group(1).startswith("Docker") else m.group(1)
    if exe.startswith(("/System/", "/usr/libexec/", "/usr/sbin/", "/sbin/")):
        return "macOS"
    if "systemextension" in exe.lower():
        maker = re.search(r"com\.([a-z0-9]+)\.", exe, re.I)
        return (maker.group(1).capitalize() if maker else base) + " (security or network software)"
    return {"node": "Node (servers and tools)", "claude": "Claude Code"}.get(base, base)


def group(mem: Dict[int, int], procs: Dict[int, Tuple[str, str]]) -> List[dict]:
    docker = any("com.docker" in exe or "/Docker.app/" in exe for exe, _ in procs.values())
    out: Dict[str, dict] = {}
    for pid, n in mem.items():
        if pid not in procs:
            continue
        name = label(*procs[pid], docker)
        row = out.setdefault(name, {"name": name, "bytes": 0, "count": 0, "tip": TIPS.get(name, "")})
        row["bytes"] += n
        row["count"] += 1
    return sorted(out.values(), key=lambda r: -r["bytes"])


def simulators(mem: Dict[int, int], procs: Dict[int, Tuple[str, str]], parents: Dict[int, int],
               devices: str) -> List[dict]:
    """Simulators that are switched on, and the memory each one holds: all of
    a simulator's processes belong to its own `launchd_sim`."""
    try:
        found = [(d["udid"], d["name"], runtime) for runtime, ds in json.loads(devices)["devices"].items()
                 for d in ds if d.get("state") == "Booted"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    root = {u: p for p, (exe, args) in procs.items() if os.path.basename(exe) == "launchd_sim"
            for u, _, _ in found if u in args}
    out = []
    for udid, name, runtime in found:
        boss = root.get(udid)
        held = sum(n for p, n in mem.items() if boss and boss in (p, parents.get(p)))
        version = runtime.rsplit(".", 1)[-1].replace("-", " ", 1).replace("-", ".")
        out.append({"udid": udid, "name": name, "system": version, "bytes": held})
    return sorted(out, key=lambda s: -s["bytes"])


def swap_used(text: str) -> int:
    m = re.search(r"used = ([\d.]+)M", text)
    return int(float(m.group(1)) * 1024 ** 2) if m else 0


def read() -> dict:
    with ws.futures.ThreadPoolExecutor(max_workers=7) as pool:
        top, names, lines, family, devices, swap, ram, level = pool.map(lambda a: ws.sh(a, timeout=15)[1], (
            ["top", "-l", "1", "-stats", "pid,mem"], ["ps", "-axo", "pid=,comm="], ["ps", "-axo", "pid=,args="],
            ["ps", "-axo", "pid=,ppid="], ["xcrun", "simctl", "list", "devices", "booted", "-j"],
            ["sysctl", "-n", "vm.swapusage"], ["sysctl", "-n", "hw.memsize"],
            ["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]))
    split = lambda text: {int(p): v for p, v in re.findall(r"^\s*(\d+)\s+(.*)$", text, re.M)}
    exe, args = split(names), split(lines)
    mem = parse_top(top)
    procs = {p: (e, args.get(p, "")) for p, e in exe.items()}
    total, used = int(ram or 0), swap_used(swap)
    return {"ram": total, "swap": used, "short": bool(total) and (used > total / 4 or (level or "1") != "1"),
            "apps": group(mem, procs)[:12],
            "simulators": simulators(mem, procs, {p: int(v) for p, v in split(family).items()}, devices),
            "pids": {str(p): n for p, n in mem.items() if n >= 20 * 1024 ** 2}}


def shut_down(udid: str, as_json: bool = False) -> int:
    """Switches one simulator off. Its apps and sign-ins stay."""
    _, devices, _ = ws.sh(["xcrun", "simctl", "list", "devices", "booted", "-j"], timeout=20)
    if udid not in {s["udid"] for s in simulators({}, {}, {}, devices)}:
        ok, why = False, "it is not running any more"
    else:
        rc, out, err = ws.sh(["xcrun", "simctl", "shutdown", udid], timeout=60)
        ok, why = rc == 0, "" if rc == 0 else (err or out or "it did not say why").splitlines()[-1][:200]
    print(json.dumps({"ok": ok, "why": why}) if as_json else "shut down" if ok else why)
    return 0 if ok else 1


def run(as_json: bool = False) -> int:
    m = read()
    if as_json:
        print(json.dumps(m))
        return 0
    gb = lambda n: f"{n / 1024 ** 3:.1f} GB"
    print(f"{gb(m['ram'])} of memory, {gb(m['swap'])} more moved to disk"
          + (": this Mac is short of memory" if m["short"] else ""))
    for a in m["apps"]:
        print(f"  {gb(a['bytes']):>8}  {a['name']}" + (f" ({a['count']} processes)" if a["count"] > 1 else ""))
        if a["tip"] and a["bytes"] >= 1024 ** 3:
            print(f"  {'':>8}  {ws.C.dim}{a['tip']}{ws.C.off}")
    for s in m["simulators"]:
        print(f"  {gb(s['bytes']):>8}  {s['name']} ({s['system']}) is on: ws memory --shutdown {s['udid']}")
    return 0
