"""The Inbox: everything that needs the owner, across every repo and agent, ranked.

    ws inbox [--json] [--quick]          ws inbox dismiss <key>

The ranks are the design doc's table, and nothing else orders them:

    1  an agent is waiting for input                  agent hook
    2  an agent failed / exited non-zero / hit a cap  hooks + the tmux window's exit status
    3  your PR is broken: a check failing that is yours (`distinct_failing`;
       a check failing repo-wide, `endemic`, never counts), or changes requested
    4  a review: pushed since your review, re-requested, or not reviewed yet
    5  an agent finished -- its diff is ready to look at
    6  can go: folder verdict `safe`, and leftovers (`residue`, `unlinked`)
    7  couldn't check: PR state unknown (`pr_unknown`) -- shown, never called safe
    8  stale: a worktree you forgot, a server up for two days

Everything here is read, never decided again: verdicts, reasons and failing
checks are the engine's own words from its envelope; agent states are the
store's rows. Each item has exactly one primary action, as a command.

A dismissed item is remembered by its key (`seen_events`), and the key carries
the moment the item last changed: a new question from the same agent, or the
same PR breaking again, comes back.

Stdlib only, like the engine.
"""
from __future__ import annotations

import os
import shlex
import time
from typing import Any, Dict, Iterable, List, Optional

RANKS = {1: "Agent waiting", 2: "Agent needs a look", 3: "Your PR is broken", 4: "Review",
         5: "Agent finished", 6: "Can go", 7: "Couldn't check", 8: "Stale"}
NEEDS_YOU = 5                    # ranks 1..5 are the count the menu bar shows
STALE_SERVER_S = 2 * 86400
UNTRACKED_DONE_S = 12 * 3600     # an agent you are sitting with finishes turns all day
STUCK_STARTING_S = 60


def _q(argv: Iterable[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)


def _first_line(s: Optional[str], n: int = 160) -> str:
    s = (s or "").strip()
    return s.splitlines()[0][:n] if s else ""


def _lstart(s: Optional[str]) -> Optional[float]:
    try:
        return time.mktime(time.strptime(s or "", "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return None


def item(rank: int, kind: str, key: str, title: str, detail: str, label: str,
         argv: Optional[List[str]], at: float = 0, **extra: Any) -> dict:
    return dict({"rank": rank, "group": RANKS[rank], "kind": kind, "key": key, "title": title,
                 "detail": detail, "at": at,
                 "action": {"label": label, "argv": argv, "command": _q(argv) if argv else ""}},
                **extra)


def agent_items(runs: List[dict], tasks: Dict[str, dict], day_capped: bool, queued: int,
                now: float) -> List[dict]:
    out: List[dict] = []
    for r in runs:
        tid = r.get("task_id")
        t = tasks.get(tid or "")
        if t is not None and t.get("state") == "done":
            continue
        who = f"{r['tool']} · {tid}" if tid else f"{r['tool']} · untracked · {r.get('cwd') or '?'}"
        ref = tid or r["id"]
        at = r.get("updated_at") or 0
        key = f"agent:{r['id']}:{r['state']}:{int(at)}"
        base = {"run_id": r["id"], "task_id": tid, "tool": r["tool"], "state": r["state"],
                "replyable": bool(r.get("replyable")), "cost": r.get("cost_text") or "",
                "path": (t or {}).get("worktree_path") or r.get("cwd")}
        msg = _first_line(r.get("message"), 400)
        open_argv = ["ws", "task", "open", tid, r.get("window") or "agent"] if tid else None
        if r["state"] == "waiting":
            if r.get("replyable"):
                out.append(item(1, "agent.waiting", key, msg or f"{r['tool']} is waiting for you",
                                who, "Answer", ["ws", "agent", "reply", r["id"], "…"], at,
                                question=r.get("message") or "", **base))
            else:
                out.append(item(1, "agent.waiting", key, msg or f"{r['tool']} is waiting for you",
                                who + " · observe-only: answer it where it runs",
                                "Open terminal" if open_argv else "Answer where it runs",
                                open_argv, at, question=r.get("message") or "", **base))
        elif r["state"] == "failed":
            code = r.get("exit_status")
            why = msg or (f"exited {code}" if code is not None else "failed")
            out.append(item(2, "agent.failed", key, f"{r['tool']} {why}"
                            if not msg else f"{r['tool']} failed: {msg}", who,
                            "Open terminal" if open_argv else "Look", open_argv, at, **base))
        elif r.get("capped") and r["state"] in ("working", "waiting", "done"):
            out.append(item(2, "agent.capped", f"agent:{r['id']}:capped", f"{r['tool']} {r['capped']}",
                            who + " · replies are refused until you send one with --force",
                            "Open terminal" if open_argv else "Look", open_argv, at, **base))
        elif r["state"] == "starting" and r.get("launched") and now - at > STUCK_STARTING_S:
            out.append(item(2, "agent.stuck", key, f"{r['tool']} has not reported since it started",
                            who + " · it may be asking something its hooks do not report "
                                  "(a trust prompt, a login)",
                            "Open terminal" if open_argv else "Look", open_argv, at, **base))
        elif r["state"] == "done" or (r["state"] == "exited" and r.get("launched")
                                      and r.get("exit_status") in (None, 0)):
            if not tid and now - at > UNTRACKED_DONE_S:
                continue
            path = (t or {}).get("worktree_path")
            base_ref = (t or {}).get("base") or ""
            diff = ["git", "-C", path, "diff", base_ref + "...HEAD"] if path and base_ref else \
                (["git", "-C", path, "diff"] if path else None)
            out.append(item(5, "agent.finished", key, msg or f"{r['tool']} finished", who,
                            "Open diff" if diff else "Look", diff, at, **base))
    if day_capped and queued:
        out.append(item(2, "agent.day_capped", f"agents:day_capped:{time.strftime('%Y-%m-%d')}",
                        f"Today's agent cost cap is reached; {queued} run"
                        f"{'s' if queued != 1 else ''} queued",
                        "queued runs start tomorrow, or when the cap is raised",
                        "Raise the cap", ["ws", "config", "--agent-cost-cap-day", "…"], now))
    return out


def _mine(pr: dict) -> Optional[bool]:
    v, a = (pr.get("viewer") or "").lower(), (pr.get("author") or "").lower()
    if not v or not a:
        return None
    return v == a


def engine_items(env: Optional[dict], now: float) -> List[dict]:
    if not env:
        return []
    out: List[dict] = []
    unknown_by_repo: Dict[str, dict] = {}
    for w in env.get("worktrees") or []:
        pr = w.get("pr") or {}
        folder = w.get("folder") or {}
        path = w.get("path") or ""
        name = f"{w.get('repo')} · {w.get('branch') or '(detached)'}"
        unknown = w.get("pr_unknown") or ""
        at = float(w.get("head_moved") or w.get("last_commit") or 0)
        if unknown:
            u = unknown_by_repo.setdefault(w.get("repo") or "?", {"reason": unknown, "paths": []})
            u["paths"].append(path)
        if pr and pr.get("state") == "OPEN" and not unknown:
            n = pr.get("number")
            url = pr.get("url") or ""
            mine = _mine(pr)
            if mine:
                broken = []
                if pr.get("distinct_failing"):
                    f = pr["distinct_failing"]
                    broken.append(f"{f[0]} failing" + (f" (+{len(f) - 1})" if len(f) > 1 else ""))
                if pr.get("review") == "CHANGES_REQUESTED":
                    broken.append("changes requested")
                if broken:
                    out.append(item(3, "pr.broken", f"pr:{w.get('repo_id') or w.get('repo')}:{n}:"
                                    f"{'+'.join(broken)}:{pr.get('head_oid', '')[:12]}",
                                    f"PR #{n}: {', '.join(broken)}", name + (
                                        f" · {len(pr['endemic'])} failing repo-wide too, not yours"
                                        if pr.get("endemic") else ""),
                                    "Open PR", ["open", url] if url else None, at,
                                    path=path, url=url))
            elif mine is False:
                reason = folder.get("reason") or ""
                if reason.startswith(("pushed since your review", "re-requested")):
                    out.append(item(4, "review.back", f"review:{w.get('repo')}:{n}:{reason}:"
                                    f"{pr.get('last_commit_at', '')}", f"PR #{n}: {reason}",
                                    name, "Review", ["open", url + "/files"] if url else None, at,
                                    path=path, url=url))
                elif not pr.get("viewer_review_state") and not pr.get("review_done"):
                    out.append(item(4, "review.requested", f"review:{w.get('repo')}:{n}:new",
                                    f"Review PR #{n}" + (f": {pr['title']}" if pr.get("title") else ""),
                                    name + (f" · by {pr['author']}" if pr.get("author") else ""),
                                    "Review", ["open", url + "/files"] if url else None, at,
                                    path=path, url=url))
        if folder.get("verdict") == "safe":
            out.append(item(6, "folder.safe", f"safe:{path}", f"Can go: {w.get('branch') or path}",
                            f"{w.get('repo')} · {folder.get('reason') or 'safe'}",
                            "Clean up", ["ws", "reap", "--folders", "--path", path], at, path=path))
        elif w.get("status") == "stale" and not unknown:
            days = w.get("age_days") or 0
            out.append(item(8, "worktree.stale", f"stale:{path}:{days // 7}",
                            f"Untouched for {days} days: {w.get('branch') or path}",
                            f"{w.get('repo')} · {w.get('meaning') or ''}".rstrip(" ·"),
                            "Review for cleanup", ["ws", "reap", "--folders", "--path", path],
                            at, path=path))
    for lo in env.get("leftovers") or []:
        kind = lo.get("kind")
        if kind not in ("residue", "unlinked"):
            continue
        p = lo.get("path") or ""
        argv = ["ws", "prune", "--residue", p] if kind == "residue" else ["open", p]
        out.append(item(6, f"leftover.{kind}", f"leftover:{p}",
                        f"Leftover {kind}: {os.path.basename(p.rstrip('/')) or p}",
                        f"{lo.get('repo') or ''} · {lo.get('reason') or ''}".strip(" ·"),
                        "Clean up" if kind == "residue" else "Show in Finder", argv, 0, path=p))
    for repo, u in sorted(unknown_by_repo.items()):
        n = len(u["paths"])
        out.append(item(7, "pr.unknown", f"unknown:{repo}:{u['reason']}",
                        f"Couldn't check PRs in {repo}",
                        f"{u['reason']} · {n} worktree{'s' if n != 1 else ''} shown as busy, "
                        f"never safe", "Refresh", ["ws", "--refresh"], now, repo=repo))
    return out


def _server_running(t: dict) -> bool:
    """The recorded server is still that process: same pid, same start time.
    (The CLI passes `server` from the engine's fuller check; the daemon,
    which does not load the engine, asks `ps` here.)"""
    if t.get("server") is not None:
        return t["server"] == "running"
    import subprocess
    try:
        p = subprocess.run(["ps", "-p", str(int(t["server_pid"])), "-o", "lstart="],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                           timeout=5, env=dict(os.environ, LC_ALL="C"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0 and " ".join(p.stdout.split()) == t.get("server_started")


def task_items(tasks: List[dict], now: float) -> List[dict]:
    out = []
    for t in tasks:
        if t.get("state") == "done" or not t.get("server_pid"):
            continue
        started = _lstart(t.get("server_started"))
        if started and now - started > STALE_SERVER_S and _server_running(t):
            days = int((now - started) // 86400)
            out.append(item(8, "server.stale", f"server:{t['id']}:{t.get('server_pid')}",
                            f"Server up for {days} days: {t['id']}",
                            f":{t.get('port')} · {t.get('server_command') or ''}",
                            "Finish the task", ["ws", "task", "done", t["id"]], started,
                            task_id=t["id"]))
    return out


def task_pr_items(tasks: List[dict], shown_urls: Iterable[str], now: float) -> List[dict]:
    """Rank 3 from a task's own PR, as `ws task checks` last read it.

    The engine's scan finds most of these already (and then this adds
    nothing: one item per PR); it misses a PR opened minutes ago, a PR in a
    repo whose open list was capped, and conflicts, which only a per-PR read
    can see. Endemic failures never count, exactly as there.
    """
    shown = set(shown_urls)
    out = []
    for t in tasks:
        pr = t.get("pr") or {}
        if t.get("state") == "done" or t.get("pr_state") not in ("", "OPEN") \
                or pr.get("state") != "OPEN" or not pr.get("number"):
            continue
        url = pr.get("url") or t.get("pr_url") or ""
        if url and url in shown:
            continue
        broken = []
        f = pr.get("distinct_failing") or []
        if f:
            broken.append(f"{f[0]} failing" + (f" (+{len(f) - 1})" if len(f) > 1 else ""))
        if pr.get("review") == "CHANGES_REQUESTED":
            broken.append("changes requested")
        if "conflicts with its base" in (pr.get("blockers") or []):
            broken.append("conflicts with its base")
        if not broken:
            continue
        n = pr["number"]
        out.append(item(3, "pr.broken", f"pr:task:{t['id']}:{n}:{'+'.join(broken)}:"
                        f"{(pr.get('head') or '')[:12]}", f"PR #{n}: {', '.join(broken)}",
                        f"{t.get('repo')} · {t.get('branch') or t['id']}" + (
                            f" · {len(pr['endemic'])} failing repo-wide too, not yours"
                            if pr.get("endemic") else ""),
                        "Open PR", ["open", url] if url else None,
                        float(pr.get("checked_at") or now), path=t.get("worktree_path"),
                        url=url, task_id=t["id"]))
    return out


def build(env: Optional[dict], agents: Optional[dict], tasks: List[dict],
          dismissed: Iterable[str] = (), now: Optional[float] = None) -> dict:
    """The ranked inbox. `agents` is `wsagent.view(...)`; `tasks` rows (with
    `server` = server_state when known)."""
    now = time.time() if now is None else now
    by_id = {t["id"]: t for t in tasks}
    items: List[dict] = []
    if agents:
        items += agent_items(agents.get("runs") or [], by_id, bool(agents.get("day_capped")),
                             int(agents.get("queued") or 0), now)
    items += engine_items(env, now)
    items += task_pr_items(tasks, [i.get("url") for i in items if i["kind"] == "pr.broken"], now)
    items += task_items(tasks, now)
    gone = set(dismissed)
    items = [i for i in items if i["key"] not in gone]
    # Rank first; inside a rank the newest first, except stale (oldest first).
    items.sort(key=lambda i: (i["rank"], i["at"] if i["rank"] == 8 else -i["at"], i["key"]))
    needs = sum(1 for i in items if i["rank"] <= NEEDS_YOU)
    return {"version": 1, "generated_at": now, "items": items, "count": len(items),
            "needs_you": needs, "top_rank": items[0]["rank"] if items else None,
            "engine": env is not None,
            "engine_at": (env or {}).get("generated_at"), "agents": {k: v for k, v in (agents or {}).items()
                                                   if k != "runs"}}


def render(inbox: dict, C: Any) -> str:
    if not inbox["items"]:
        return f"{C.dim}Nothing needs you.{C.off}" + ("" if inbox.get("engine") else
                                                      f" {C.dim}(agents and tasks only){C.off}")
    lines = []
    last = None
    for i in inbox["items"]:
        if i["rank"] != last:
            last = i["rank"]
            n = sum(1 for j in inbox["items"] if j["rank"] == last)
            lines.append(f"{C.bold}{i['rank']} {i['group']}{C.off} {C.dim}({n}){C.off}")
        lines.append(f"  {i['title']}")
        sub = i["detail"] + (f" · {i['cost']}" if i.get("cost") else "")
        if sub:
            lines.append(f"    {C.dim}{sub}{C.off}")
        if i["action"]["command"]:
            lines.append(f"    {C.dim}→ {i['action']['label']}: {i['action']['command']}{C.off}")
    if not inbox.get("engine"):
        lines.append(f"{C.dim}(agents and tasks only: PRs, reviews and cleanup need the "
                     f"engine; drop --quick or start the daemon){C.off}")
    elif inbox.get("engine_at") and time.time() - inbox["engine_at"] > 15 * 60:
        mins = int((time.time() - inbox["engine_at"]) // 60)
        lines.append(f"{C.dim}(PRs and cleanup as of {mins} min ago){C.off}")
    return "\n".join(lines)
