"""Land: from a task's commits to a merged PR, without opening GitHub.

    ws task pr <task> [--draft] [--yes]        open the task's PR, or adopt the one there is
    ws task checks <task> | --all              its head commit's checks, review, mergeability
    ws task merge <task> [--merge|--squash|--rebase] [--sha SHA] [--yes]
    ws land <task> [--draft] [--sha SHA] [--wait SECONDS] [--yes]

Each verb shows what it would do and does it only with `--yes`. `land` walks
the steps in order -- push, PR, checks and review, merge, cleanup offer -- and
is resumable: a step already done is recognised and passed, so running it again
after the checks finish carries on where it stopped. A run that pushed or
opened a PR stops there: its checks have not started, and a merge is only ever
done on a head whose checks were read and shown.

The rules that make it safe to have in a tool:

* **Push** is the engine's own `push` (plan hash, `--yes`), run as a child.
  There is no second way to push.
* **The PR** is created with `gh pr create`. Its title is the task's (the
  issue's title when the task came from one); its body is drafted from what is
  recorded: the source issue, the commits since base, and the last message an
  agent left on this task. Nothing is invented. A PR already open for the
  branch is adopted, never duplicated.
* **Checks** are split the engine's way: `distinct_failing` is yours,
  `endemic` (failing on most of the repo's open PRs) is shown and never
  blocks. Review state and mergeability come from GitHub as they are.
* **Merge** happens only when nothing blocks it, and always as
  `gh pr merge --match-head-commit <sha>` with the commit whose checks were
  just read: a push after the read is refused by GitHub, not merged. The
  method is the repo's (its allowed methods and its default), never
  auto-merge, never `--admin`, never past branch protection.
* **After the merge** the engine's delete review for the folder is printed: a
  dry run. Nothing is deleted here.

`gh` acts as whichever account it resolves for the repo's host. When a call
fails for want of auth, the message names that account and how to switch;
work-state never switches it.

The engine is passed in (`bind`), as for `wstask`. Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import wsdaemon

W: Any = None        # the engine module
T: Any = None        # wstask, for the store and task lookup

METHODS = ("merge", "squash", "rebase")
_PR_URL = re.compile(r"https?://[^\s/]+/[^\s/]+/[^\s/]+/pull/(\d+)")
_AUTH = ("401", "403", "authentication", "unauthorized", "not logged", "gh auth login",
         "saml", "must have", "permission", "resource not accessible")
WAIT_STEP = 15.0


def bind(engine: Any, wstask: Any) -> None:
    global W, T
    W, T = engine, wstask


class LandError(Exception):
    """Said to the person as it is, exit code 2."""


class NoPR(LandError):
    """The task has no PR yet: an answer, not a failure, for `checks --json`."""


class Refused(Exception):
    """A step that must not go ahead now (exit code 3): nothing was done."""


# ─────────────────────────────────────────────────────────────────────────────
# gh
# ─────────────────────────────────────────────────────────────────────────────


def gh(args: List[str], cwd: str, timeout: int = 60) -> Tuple[int, str, str]:
    """`gh` as it is configured: the account it resolves for this repo's host.

    Not the engine's account-hunting `gh_json`: that one is for reading
    everyone's repos. Here gh opens and merges PRs, and an identity picked by
    a fallback is not one the person chose.
    """
    return W.sh(["gh"] + list(args), cwd=cwd, timeout=timeout,
                env={"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"})


def host_of(origin: str) -> str:
    m = re.match(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^/:]+)[:/]", origin or "")
    return m.group(1) if m else "github.com"


def auth_hint(err: str, cwd: str, origin: str) -> str:
    """When a failure looks like auth: which account gh used, and how to use another."""
    low = (err or "").lower()
    if not any(k in low for k in _AUTH):
        return ""
    host = host_of(origin)
    rc, login, _ = gh(["api", "user", "--jq", ".login", "--hostname", host], cwd, timeout=10)
    who = login.strip() if rc == 0 and login.strip() else "no signed-in account"
    return (f"gh acted as {who} on {host}. To act as another account: "
            f"gh auth switch --hostname {host} --user <login> "
            f"(work-state never switches it for you)")


def gh_fail(what: str, err: str, cwd: str, origin: str) -> str:
    line = (err or "no output").strip().splitlines()[0][:300] if (err or "").strip() else "no output"
    hint = auth_hint(err, cwd, origin)
    return f"{what}: {line}" + (f"\n{hint}" if hint else "")


# ─────────────────────────────────────────────────────────────────────────────
# The task, as land sees it
# ─────────────────────────────────────────────────────────────────────────────


def context(store: wsdaemon.Store, ref: str) -> Dict[str, Any]:
    t = T.find_task(store, ref)
    path = t.get("worktree_path") or ""
    if not path or not os.path.isdir(path):
        raise LandError(f"{t['id']}: its worktree {path or '(none)'} is not there")
    branch = t.get("branch") or ""
    if not branch:
        rc, out, _ = W.git(["symbolic-ref", "--short", "-q", "HEAD"], cwd=path)
        branch = out.strip() if rc == 0 else ""
    if not branch:
        raise LandError(f"{t['id']}: detached HEAD, no branch to open a PR from")
    rc, gitdir, _ = W.git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path)
    gitdir = gitdir.strip() if rc == 0 else ""
    origin = W.repo_facts(gitdir)[1] if gitdir else ""
    remote = W.worktree_remote(path, branch) or ""
    head = W.git(["rev-parse", "HEAD"], cwd=path)[1].strip()
    base_ref = t.get("base") or ""
    return {"task": t, "id": t["id"], "path": path, "branch": branch, "gitdir": gitdir,
            "origin": origin, "remote": remote, "head": head, "base_ref": base_ref,
            "base": base_branch(base_ref, path)}


def base_branch(base_ref: str, path: str) -> str:
    """`origin/main` -> `main`: the PR's base is a branch on the forge."""
    if not base_ref:
        return ""
    first, _, rest = base_ref.partition("/")
    if rest:
        rc, out, _ = W.git(["remote"], cwd=path)
        if rc == 0 and first in out.split():
            return rest
    return base_ref


def pushed_state(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """How the branch stands against its remote copy (read locally: a push
    updates the remote-tracking ref, so this is right after our own push)."""
    remote, branch, path = ctx["remote"], ctx["branch"], ctx["path"]
    ref = f"refs/remotes/{remote}/{branch}" if remote else ""
    rc, at, _ = W.git(["rev-parse", "--verify", "-q", ref], cwd=path) if ref else (1, "", "")
    if rc != 0:
        return {"on_remote": False, "remote_head": "", "unpushed": None}
    rc, n, _ = W.git(["rev-list", "--count", f"{ref}..HEAD"], cwd=path)
    return {"on_remote": True, "remote_head": at.strip(),
            "unpushed": int(n) if rc == 0 and n.strip().isdigit() else None}


def commits_since_base(ctx: Dict[str, Any], limit: int = 30) -> List[str]:
    if not ctx["base_ref"]:
        return []
    rc, out, _ = W.git(["log", "--reverse", "--format=%s", f"{ctx['base_ref']}..HEAD"],
                       cwd=ctx["path"])
    subjects = [s for s in out.splitlines() if s.strip()] if rc == 0 else []
    return subjects[-limit:] if len(subjects) > limit else subjects


def agent_summary(store: wsdaemon.Store, task_id: str) -> Optional[Dict[str, str]]:
    """The last thing an agent said on this task, as recorded by its hooks.

    Only a run that finished a turn counts (done, or exited cleanly): a
    question it is still waiting on is not a summary of the work.
    """
    for r in store.agents(include_ended=True):          # newest first
        if r.get("task_id") != task_id:
            continue
        if r.get("state") not in ("done", "exited") or (r.get("state") == "exited"
                                                       and r.get("exit_status") not in (None, 0)):
            continue
        msg = (r.get("message") or "").strip()
        if msg:
            return {"tool": r.get("tool") or "agent", "run": r["id"], "message": msg}
    return None


def issue_title(ctx: Dict[str, Any]) -> Optional[Tuple[int, str, str]]:
    """(number, title, url) of the issue the task came from, asked of gh."""
    t = ctx["task"]
    if t.get("source_kind") != "issue":
        return None
    src = t.get("source") or ""
    m = re.search(r"(?:#|/issues/)(\d+)$", src)
    if not m:
        return None
    n = int(m.group(1))
    rc, out, _ = gh(["issue", "view", str(n), "--json", "number,title,url"], ctx["path"], 20)
    if rc == 0:
        try:
            d = json.loads(out)
            return n, str(d.get("title") or ""), str(d.get("url") or src)
        except ValueError:
            pass
    title = t.get("title") or ""
    return n, ("" if title == f"#{n}" else title), src if src.startswith("http") else ""


def draft(store: wsdaemon.Store, ctx: Dict[str, Any], as_draft: bool = False) -> Dict[str, Any]:
    """The PR as it would be opened: title, body, base, head. Every line of
    the body comes from something recorded; a missing piece is left out."""
    t = ctx["task"]
    issue = issue_title(ctx)
    title = (issue[1] if issue and issue[1] else "") or t.get("title") or ctx["branch"]
    parts: List[str] = []
    summary = agent_summary(store, ctx["id"])
    if summary:
        parts.append(f"## Summary\n\n{summary['message']}\n\n"
                     f"_The last message from {summary['tool']} on this task._")
    commits = commits_since_base(ctx)
    if commits:
        parts.append("## Commits\n\n" + "\n".join(f"- {s}" for s in commits))
    if issue:
        parts.append(f"Closes #{issue[0]}" + (f" ({issue[2]})" if issue[2] else ""))
    elif t.get("source_kind") == "pr" and t.get("source"):
        parts.append(f"Follows {t['source']}")
    return {"title": title, "body": "\n\n".join(parts) + ("\n" if parts else ""),
            "base": ctx["base"], "head": ctx["branch"], "draft": bool(as_draft),
            "agent_summary": summary, "commits": commits,
            "issue": {"number": issue[0], "url": issue[2]} if issue else None}


# ─────────────────────────────────────────────────────────────────────────────
# Finding the PR
# ─────────────────────────────────────────────────────────────────────────────

PR_FIELDS = "number,url,state,isDraft,title,headRefName,headRefOid,baseRefName"


def find_pr(ctx: Dict[str, Any]) -> Optional[dict]:
    """The branch's PR: an open one first, else a merged one. A closed,
    unmerged PR is history, and a new one may be opened beside it."""
    rc, out, err = gh(["pr", "list", "--head", ctx["branch"], "--state", "all",
                       "--limit", "20", "--json", PR_FIELDS], ctx["path"], 30)
    if rc != 0:
        raise LandError(gh_fail("could not list the branch's PRs", err, ctx["path"],
                                ctx["origin"]))
    try:
        rows = [r for r in json.loads(out or "[]") if isinstance(r, dict)]
    except ValueError:
        raise LandError("could not read gh's answer for the branch's PRs")
    rows = [r for r in rows if r.get("headRefName") in (None, ctx["branch"])]
    for state in ("OPEN", "MERGED"):
        hits = sorted((r for r in rows if r.get("state") == state),
                      key=lambda r: -int(r.get("number") or 0))
        if hits:
            return hits[0]
    return None


def record_pr(store: wsdaemon.Store, ctx: Dict[str, Any], pr: dict, how: str) -> dict:
    t = ctx["task"]
    n, url, state = int(pr["number"]), pr.get("url") or "", pr.get("state") or "OPEN"
    if (t.get("pr_number"), t.get("pr_url"), t.get("pr_state")) != (n, url, state):
        t = store.update_task(ctx["id"], pr_number=n, pr_url=url, pr_state=state) or t
        if how:
            store.record(f"pr.{how}", {"number": n, "url": url}, ctx["id"])
        ctx["task"] = t
    return t


# ─────────────────────────────────────────────────────────────────────────────
# ws task pr
# ─────────────────────────────────────────────────────────────────────────────


def open_pr(store: wsdaemon.Store, ctx: Dict[str, Any], as_draft: bool, yes: bool,
            say) -> Dict[str, Any]:
    """Adopt, or show the draft, or (with yes) create. Returns what happened."""
    existing = find_pr(ctx)
    if existing:
        record_pr(store, ctx, existing, "adopted")
        say(f"PR #{existing['number']} {existing.get('state', '').lower()} for {ctx['branch']}"
            f" — {existing.get('url', '')}")
        return {"status": "adopted", "pr": existing}
    d = draft(store, ctx, as_draft)
    ps = pushed_state(ctx)
    say(f"{W.C.bold}PR{' (draft)' if as_draft else ''}{W.C.off} {d['head']} → {d['base'] or '?'}")
    say(f"  title: {d['title']}")
    for line in (d["body"].rstrip().splitlines() or ["(empty body)"]):
        say(f"  {W.C.dim}│{W.C.off} {line}")
    if not ps["on_remote"] or ps["unpushed"]:
        why = ("the branch is not on its remote yet" if not ps["on_remote"]
               else f"{ps['unpushed']} commit{'s' if ps['unpushed'] != 1 else ''} not pushed")
        return {"status": "needs_push", "draft": d, "why": why}
    if not d["base"]:
        raise LandError(f"{ctx['id']}: no base branch recorded; cannot say what the PR targets")
    if not yes:
        say(f"{W.C.dim}dry run — add --yes to open it.{W.C.off}")
        return {"status": "dry_run", "draft": d}
    args = ["pr", "create", "--head", d["head"], "--base", d["base"], "--title", d["title"],
            "--body", d["body"]] + (["--draft"] if as_draft else [])
    rc, out, err = gh(args, ctx["path"], 90)
    if rc != 0:
        raise LandError(gh_fail("gh pr create failed", err or out, ctx["path"], ctx["origin"]))
    m = _PR_URL.search(out) or _PR_URL.search(err)
    if not m:
        raise LandError(f"gh pr create answered without a PR URL: {out[:200]}")
    pr = {"number": int(m.group(1)), "url": m.group(0), "state": "OPEN", "isDraft": as_draft}
    record_pr(store, ctx, pr, "opened")
    say(f"{W.C.green}opened{W.C.off} PR #{pr['number']} — {pr['url']}")
    return {"status": "opened", "pr": pr, "draft": d}


def cmd_pr(args) -> int:
    as_json = bool(getattr(args, "json", False))
    store = T.open_store()
    try:
        ctx = context(store, args.task)
        out = open_pr(store, ctx, bool(args.draft), bool(args.yes), _sayer(as_json))
    finally:
        store.close()
    if out["status"] == "needs_push" and not as_json:
        print(f"{W.C.yellow}not yet{W.C.off}: {out['why']}. Push first: "
              f"ws push --path {shlex.quote(ctx['path'])} --yes  (or ws land {ctx['id']})")
    if as_json:
        print(json.dumps(dict(out, task=ctx["id"]), indent=2))
    return 3 if out["status"] == "needs_push" else 0


# ─────────────────────────────────────────────────────────────────────────────
# ws task checks
# ─────────────────────────────────────────────────────────────────────────────

VIEW_FIELDS = ("number,url,state,isDraft,title,headRefName,headRefOid,baseRefName,"
               "statusCheckRollup,reviewDecision,mergeable,mergeStateStatus")
_PENDING = ("PENDING", "IN_PROGRESS", "QUEUED", "EXPECTED", "WAITING", "REQUESTED", None)


def repo_endemic(ctx: Dict[str, Any]) -> Tuple[set, int]:
    """Check names failing on most of the repo's open PRs: the engine's own
    baseline (`fetch_prs` + `subtract_baseline`), not a second definition."""
    main = T.main_checkout(ctx["gitdir"]) if ctx["gitdir"] else ctx["path"]
    try:
        # Fresh, not the scan's cached list: that one may predate this very
        # PR (a push scans the repo first), and a baseline read without it
        # can fall under the three-PR floor and call shared breakage yours.
        _, _, failure_rate, total = W.fetch_prs(main, ctx["gitdir"], ttl=0)
    except Exception:
        return set(), 0
    if total < 3:
        return set(), total
    return {name for name, n in failure_rate.items() if n / total >= 0.5}, total


def classify(view: dict, endemic_names: set) -> Dict[str, Any]:
    """One PR's state, decided: what fails that is yours, what fails
    everywhere, what is still running, and everything that blocks a merge."""
    rollup = view.get("statusCheckRollup") or []
    failing, pending, passed = [], [], 0
    for c in rollup:
        state = c.get("conclusion") or c.get("state")
        name = c.get("name") or c.get("context") or "?"
        if state in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED",
                     "STARTUP_FAILURE"):
            failing.append(name)
        elif state in _PENDING:
            pending.append(name)
        else:
            passed += 1
    distinct = [f for f in failing if f not in endemic_names]
    endemic = [f for f in failing if f in endemic_names]
    if distinct:
        checks = "failing"
    elif pending:
        checks = "pending"
    elif endemic:
        checks = "endemic"
    elif rollup:
        checks = "passing"
    else:
        checks = "none"
    state = view.get("state") or "OPEN"
    review = view.get("reviewDecision") or ""
    mergeable = view.get("mergeable") or "UNKNOWN"
    merge_state = view.get("mergeStateStatus") or "UNKNOWN"
    blockers: List[str] = []
    waiting = False
    if state != "OPEN":
        blockers.append(f"the PR is {state.lower()}")
    else:
        if view.get("isDraft"):
            blockers.append("it is a draft")
        if distinct:
            blockers.append("failing: " + ", ".join(distinct))
        if pending:
            blockers.append("still running: " + ", ".join(pending))
            waiting = True
        if review == "CHANGES_REQUESTED":
            blockers.append("changes requested")
        elif review == "REVIEW_REQUIRED":
            blockers.append("review required")
        if mergeable == "CONFLICTING" or merge_state == "DIRTY":
            blockers.append("conflicts with its base")
        elif mergeable != "MERGEABLE":
            blockers.append("GitHub has not worked out whether it can merge yet")
            waiting = True
        if merge_state == "BEHIND":
            blockers.append("behind its base: the repo requires it up to date")
        elif merge_state == "BLOCKED" and not blockers:
            # Ours are all clear and GitHub still says no: a required check
            # failing repo-wide, or a rule we cannot see. Never bypassed.
            blockers.append("branch protection blocks it" + (
                f" (failing repo-wide: {', '.join(endemic)})" if endemic else ""))
    return {"number": view.get("number"), "url": view.get("url") or "", "state": state,
            "draft": bool(view.get("isDraft")), "title": view.get("title") or "",
            "head": view.get("headRefOid") or "", "base": view.get("baseRefName") or "",
            "checks": checks, "failing": failing, "distinct_failing": distinct,
            "endemic": endemic, "pending": pending, "passed": passed,
            "review": review or "none", "mergeable": mergeable, "merge_state": merge_state,
            "blockers": blockers, "waiting": waiting and len(blockers) == sum(
                1 for b in blockers if b.startswith(("still running", "GitHub has not"))),
            "ready": not blockers}


def read_checks(store: wsdaemon.Store, ctx: Dict[str, Any], number: Optional[int] = None
                ) -> Dict[str, Any]:
    """Read the PR now, classify it, remember it on the task. Raises
    LandError when there is no PR to read."""
    t = ctx["task"]
    n = number or t.get("pr_number")
    if not n:
        pr = find_pr(ctx)
        if not pr:
            raise NoPR(f"{ctx['id']}: no PR for {ctx['branch']} yet — ws task pr {ctx['id']}")
        record_pr(store, ctx, pr, "adopted")
        n = pr["number"]
    rc, out, err = gh(["pr", "view", str(n), "--json", VIEW_FIELDS], ctx["path"], 45)
    if rc != 0:
        raise LandError(gh_fail(f"could not read PR #{n}", err, ctx["path"], ctx["origin"]))
    try:
        view = json.loads(out)
    except ValueError:
        raise LandError(f"could not read gh's answer for PR #{n}")
    s = classify(view, set())
    if s["failing"]:
        # Only a failure needs the repo's baseline: one list call, when it matters.
        s = classify(view, repo_endemic(ctx)[0])
    s["local_head"] = ctx["head"]
    if s["head"] and ctx["head"] and s["head"] != ctx["head"] and s["state"] == "OPEN":
        s["blockers"].append(f"this checkout is at {ctx['head'][:12]}, the PR at "
                             f"{s['head'][:12]}: push or pull first")
        s["ready"] = False
        s["waiting"] = False
    s["checked_at"] = time.time()
    remember(store, ctx, s)
    return s


def remember(store: wsdaemon.Store, ctx: Dict[str, Any], s: Dict[str, Any]) -> None:
    """Write the summary to the task only when it says something new: the
    daemon turns every task write into an event."""
    t = ctx["task"]
    old = {k: v for k, v in (t.get("pr") or {}).items() if k != "checked_at"}
    new = {k: v for k, v in s.items() if k != "checked_at"}
    fields: Dict[str, Any] = {}
    if old != new:
        fields["pr"] = s
    if t.get("pr_number") != s["number"] or t.get("pr_url") != s["url"]:
        fields.update(pr_number=s["number"], pr_url=s["url"])
    if t.get("pr_state") != s["state"]:
        fields["pr_state"] = s["state"]
        if s["state"] in ("MERGED", "CLOSED"):
            store.record(f"pr.{s['state'].lower()}", {"number": s["number"]}, ctx["id"])
    if fields:
        ctx["task"] = store.update_task(ctx["id"], **fields) or t


def describe(s: Dict[str, Any], C: Any) -> List[str]:
    lines = [f"{C.bold}PR #{s['number']}{C.off} {s['state'].lower()}"
             f"{' · draft' if s['draft'] else ''} · {s['title']}",
             f"  head {s['head'][:12]} → {s['base']}  {C.dim}{s['url']}{C.off}"]
    ck = {"passing": f"{C.green}checks passing{C.off}", "none": "no checks",
          "pending": f"{C.yellow}checks running{C.off}",
          "failing": f"{C.red}failing: {', '.join(s['distinct_failing'])}{C.off}",
          "endemic": f"{C.green}checks passing{C.off} apart from repo-wide failures"}[s["checks"]]
    lines.append(f"  {ck}" + (f" ({s['passed']} passed)" if s["passed"] else ""))
    if s["endemic"]:
        lines.append(f"  {C.dim}failing repo-wide, not yours: {', '.join(s['endemic'])}{C.off}")
    rv = {"APPROVED": f"{C.green}approved{C.off}", "CHANGES_REQUESTED": f"{C.red}changes requested{C.off}",
          "REVIEW_REQUIRED": f"{C.yellow}review required{C.off}", "none": "no review required"}
    lines.append(f"  review: {rv.get(s['review'], s['review'].lower())} · "
                 f"mergeable: {s['mergeable'].lower()} ({s['merge_state'].lower()})")
    if s["state"] == "OPEN":
        if s["ready"]:
            lines.append(f"  {C.green}ready to merge{C.off}")
        else:
            for b in s["blockers"]:
                lines.append(f"  {C.yellow}blocks merge:{C.off} {b}")
    return lines


def cmd_checks(args) -> int:
    as_json = bool(getattr(args, "json", False))
    store = T.open_store()
    try:
        if getattr(args, "all", False):
            return checks_all(store, as_json)
        if not args.task:
            raise LandError("name a task, or --all")
        ctx = context(store, args.task)
        try:
            s = read_checks(store, ctx)
        except NoPR as e:
            if not as_json:
                raise
            ps = pushed_state(ctx)
            print(json.dumps({"task": ctx["id"], "path": ctx["path"], "number": None,
                              "no_pr": True, "on_remote": ps["on_remote"],
                              "unpushed": ps["unpushed"], "note": str(e)}, indent=2))
            return 0
    finally:
        store.close()
    if as_json:
        print(json.dumps(dict(s, task=ctx["id"], path=ctx["path"]), indent=2))
    else:
        print("\n".join(describe(s, W.C)))
    return 0


def checks_all(store: wsdaemon.Store, as_json: bool) -> int:
    """Every live task with an open PR, read once (the daemon's refresh)."""
    out = []
    for t in store.tasks(include_done=False):
        if not t.get("pr_number") or t.get("pr_state") not in ("", "OPEN"):
            continue
        try:
            ctx = context(store, t["id"])
            s = read_checks(store, ctx)
            out.append(dict(s, task=t["id"]))
        except LandError as e:
            out.append({"task": t["id"], "error": str(e).splitlines()[0]})
    if as_json:
        print(json.dumps(out, indent=2))
    else:
        for s in out:
            print(f"{s['task']}: " + (s["error"] if "error" in s else
                                      ("ready" if s["ready"] else "; ".join(s["blockers"]))))
    return 0


# ─────────────────────────────────────────────────────────────────────────────
# ws task merge
# ─────────────────────────────────────────────────────────────────────────────


def merge_method(ctx: Dict[str, Any], override: Optional[str]) -> Tuple[str, List[str]]:
    """The repo's method: the asked-for one if the repo allows it, else the
    repo's default for this viewer, else the first it allows."""
    rc, out, err = gh(["repo", "view", "--json",
                       "mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed,"
                       "viewerDefaultMergeMethod"], ctx["path"], 30)
    if rc != 0:
        raise LandError(gh_fail("could not read the repo's merge settings", err, ctx["path"],
                                ctx["origin"]))
    try:
        d = json.loads(out)
    except ValueError:
        raise LandError("could not read gh's answer for the repo's merge settings")
    allowed = [m for m, k in (("merge", "mergeCommitAllowed"), ("squash", "squashMergeAllowed"),
                              ("rebase", "rebaseMergeAllowed")) if d.get(k)]
    if not allowed:
        raise Refused("the repo allows no merge method gh can see")
    if override:
        if override not in allowed:
            raise Refused(f"the repo does not allow --{override}; it allows "
                          + ", ".join(f"--{m}" for m in allowed))
        return override, allowed
    default = str(d.get("viewerDefaultMergeMethod") or "").lower()
    return (default if default in allowed else allowed[0]), allowed


def merge(store: wsdaemon.Store, ctx: Dict[str, Any], *, override: Optional[str],
          sha: Optional[str], yes: bool, say) -> Dict[str, Any]:
    s = read_checks(store, ctx)
    for line in describe(s, W.C):
        say(line)
    if s["state"] == "MERGED":
        return {"status": "merged_already", "checks": s}
    if sha and not s["head"].startswith(sha.lower()):
        raise Refused(f"the PR's head moved since you looked: you approved {sha[:12]}, "
                      f"it is now {s['head'][:12]}. Look again.")
    if not s["ready"]:
        raise Refused("not merging: " + "; ".join(s["blockers"]))
    method, allowed = merge_method(ctx, override)
    cmd = ["pr", "merge", str(s["number"]), f"--{method}", "--match-head-commit", s["head"]]
    say(f"\nMerge PR #{s['number']} into {s['base']} by {method}"
        f"{' (the repo default)' if not override else ''}, at {s['head'][:12]}.")
    if not yes:
        say(f"{W.C.dim}dry run — add --yes to merge. Only {s['head'][:12]} can merge: a push "
            f"after this is refused by GitHub.{W.C.off}")
        return {"status": "dry_run", "checks": s, "method": method, "allowed": allowed,
                "command": ["gh"] + cmd}
    rc, out, err = gh(cmd, ctx["path"], 120)
    if rc != 0:
        raise LandError(gh_fail(f"gh pr merge refused PR #{s['number']}", err or out,
                                ctx["path"], ctx["origin"]))
    store.record("pr.merged", {"number": s["number"], "head": s["head"], "method": method,
                               "by": "ws"}, ctx["id"])
    after = dict(s, state="MERGED", ready=False, blockers=[])
    try:
        after = read_checks(store, ctx, s["number"])
    except LandError:
        remember(store, ctx, after)
    say(f"{W.C.green}merged{W.C.off} PR #{s['number']} by {method} at {s['head'][:12]}")
    poke_daemon()
    return {"status": "merged", "checks": after, "method": method, "head": s["head"]}


def poke_daemon() -> None:
    """Ask a running daemon to refresh now, so the merged-PR moment comes
    without waiting for its clock. `refresh` only schedules a read."""
    try:
        if wsdaemon.is_running():
            wsdaemon.request("refresh", timeout=2)
    except Exception:
        pass


def cleanup_offer(path: str, as_json: bool, say) -> Any:
    """The engine's delete review for the folder: a dry run, never more."""
    if not path or not os.path.isdir(path):
        return None
    engine = os.path.join(os.path.dirname(os.path.realpath(__file__)), "wtmanager.py")
    cmd = [sys.executable, engine, "--color=" + ("never" if as_json else "auto"),
           "reap", "--folders", "--path", path] + (["--json"] if as_json else [])
    assert "--yes" not in cmd
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          env=wsdaemon.child_env())
    say(f"\n{W.C.bold}Cleanup offer{W.C.off} {W.C.dim}(a dry run: nothing has been deleted){W.C.off}")
    if as_json:
        try:
            review: Any = json.loads(proc.stdout)
        except ValueError:
            review = {"error": (proc.stderr or proc.stdout).strip()[-400:]}
    else:
        review = proc.stdout
        say(review.rstrip())
    say(f"{W.C.dim}To remove it:{W.C.off} ws reap --folders --path {shlex.quote(path)} --yes")
    return {"review": review, "remove_with": ["ws", "reap", "--folders", "--path", path, "--yes"]}


def cmd_merge(args) -> int:
    as_json = bool(getattr(args, "json", False))
    say = _sayer(as_json)
    store = T.open_store()
    try:
        ctx = context(store, args.task)
        try:
            out = merge(store, ctx, override=args.method, sha=args.sha, yes=bool(args.yes),
                        say=say)
        except Refused as e:
            out = {"status": "refused", "reason": str(e)}
            say(f"{W.C.yellow}{e}{W.C.off}")
    finally:
        store.close()
    if out["status"] in ("merged", "merged_already"):
        out["cleanup"] = cleanup_offer(ctx["path"], as_json, say)
    if as_json:
        print(json.dumps(dict(out, task=ctx["id"]), indent=2, default=str))
    return 3 if out["status"] == "refused" else 0


# ─────────────────────────────────────────────────────────────────────────────
# ws land
# ─────────────────────────────────────────────────────────────────────────────


def engine_push(path: str, yes: bool, plan: Optional[str] = None) -> Dict[str, Any]:
    """The engine's `push`, as a child: the one push path there is."""
    engine = os.path.join(os.path.dirname(os.path.realpath(__file__)), "wtmanager.py")
    cmd = [sys.executable, engine, "--color=never", "--refresh", "push", "--path", path,
           "--json"] + (["--yes"] if yes else []) + (["--plan", plan] if plan else [])
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          env=wsdaemon.child_env())
    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise LandError("push: " + ((proc.stderr or proc.stdout).strip()[-300:] or
                                     f"exit {proc.returncode}"))
    out["rc"] = proc.returncode
    return out


def land(store: wsdaemon.Store, ctx: Dict[str, Any], args, say) -> Dict[str, Any]:
    yes = bool(args.yes)
    steps: List[Dict[str, Any]] = []

    def step(name: str, status: str, **kw: Any) -> Dict[str, Any]:
        steps.append(dict({"step": name, "status": status}, **kw))
        return {"steps": steps, "stopped_at": name if status not in ("done", "skipped") else None}

    def head(n: int, title: str) -> None:
        say(f"\n{W.C.bold}{n}. {title}{W.C.off}")

    # 0. Already merged: only the cleanup offer is left.
    pr = None if ctx["task"].get("pr_state") == "MERGED" else find_pr(ctx)
    if ctx["task"].get("pr_state") == "MERGED" or (pr and pr.get("state") == "MERGED"):
        if pr:
            record_pr(store, ctx, pr, "adopted")
        say(f"PR #{(pr or {}).get('number') or ctx['task'].get('pr_number')} is merged.")
        for name in ("push", "pr", "checks", "merge"):
            step(name, "skipped", why="merged already")
        res = step("cleanup", "done")
        res["cleanup"] = cleanup_offer(ctx["path"], bool(getattr(args, "json", False)), say)
        res["stopped_at"] = None
        return res

    # 1. Push.
    head(1, "Push")
    p = engine_push(ctx["path"], yes=False)
    acted = False
    if p.get("count"):
        if not yes:
            say(p.get("text", "").rstrip())
            step("push", "dry_run", plan=p.get("plan"), commits=p.get("commits"))
        else:
            done = engine_push(ctx["path"], yes=True, plan=p.get("plan"))
            say(done.get("text", "").rstrip())
            if done["rc"] != 0 or not done.get("pushed"):
                return step("push", "failed", detail=done.get("text", "").strip()[-300:])
            ctx.update(head=W.git(["rev-parse", "HEAD"], cwd=ctx["path"])[1].strip())
            step("push", "done", commits=p.get("commits"))
            acted = True
    else:
        skipped = (p.get("skipped") or [{}])[0].get("why", "")
        ps = pushed_state(ctx)
        if not ps["on_remote"]:
            say(f"{W.C.yellow}cannot push:{W.C.off} {skipped or 'no remote branch'}")
            return step("push", "blocked", why=skipped or "no remote branch")
        say(f"nothing to push {W.C.dim}({skipped or 'up to date'}){W.C.off}")
        step("push", "done", commits=0)

    # 2. PR.
    head(2, "Pull request")
    if not yes and steps[-1]["status"] == "dry_run":
        d = draft(store, ctx, bool(args.draft))
        if pr:
            say(f"PR #{pr['number']} is open — {pr.get('url', '')}")
        else:
            say(f"would open: {d['title']}  ({d['head']} → {d['base']})")
            for line in d["body"].rstrip().splitlines():
                say(f"  {W.C.dim}│{W.C.off} {line}")
        say(f"{W.C.dim}dry run — add --yes to push{'' if pr else ' and open the PR'}.{W.C.off}")
        return step("pr", "dry_run", draft=None if pr else d)
    o = open_pr(store, ctx, bool(args.draft), yes, say)
    if o["status"] == "dry_run":
        return step("pr", "dry_run", draft=o["draft"])
    if o["status"] == "needs_push":
        return step("pr", "blocked", why=o["why"])
    pr = o["pr"]
    step("pr", "done", number=pr["number"], url=pr.get("url"), how=o["status"])
    if acted or o["status"] == "opened":
        say(f"\n{W.C.dim}Checks start on the new head now. Run `ws land {ctx['id']}` again to "
            f"read them; it merges only a head whose checks it has shown.{W.C.off}")
        return step("checks", "pending", why="just pushed or opened")

    # 3. Checks and review.
    head(3, "Checks and review")
    deadline = time.time() + float(getattr(args, "wait", 0) or 0)
    while True:
        s = read_checks(store, ctx, pr["number"])
        if not s["waiting"] or time.time() >= deadline:
            break
        say(f"{W.C.dim}waiting: {'; '.join(s['blockers'])}{W.C.off}")
        time.sleep(min(WAIT_STEP, max(1.0, deadline - time.time())))
    for line in describe(s, W.C):
        say(line)
    if not s["ready"]:
        return step("checks", "waiting" if s["waiting"] else "blocked",
                    blockers=s["blockers"], checks=s)
    step("checks", "done", head=s["head"])

    # 4. Merge.
    head(4, "Merge")
    try:
        m = merge(store, ctx, override=getattr(args, "method", None),
                  sha=getattr(args, "sha", None), yes=yes, say=lambda _l: None)
    except Refused as e:
        say(f"{W.C.yellow}{e}{W.C.off}")
        return step("merge", "refused", reason=str(e))
    s = m["checks"]
    say(f"PR #{s['number']} into {s['base']} by {m.get('method')}, at {s['head'][:12]}")
    if m["status"] == "dry_run":
        say(f"{W.C.dim}dry run — to merge exactly this head: "
            f"ws land {ctx['id']} --yes --sha {s['head'][:12]}{W.C.off}")
        return step("merge", "dry_run", method=m["method"], head=s["head"],
                    command=m["command"])
    say(f"{W.C.green}merged{W.C.off} by {m['method']}")
    step("merge", "done", method=m.get("method"), head=m.get("head"))

    # 5. Cleanup offer.
    res = step("cleanup", "done")
    res["cleanup"] = cleanup_offer(ctx["path"], bool(getattr(args, "json", False)), say)
    return res


def cmd_land(args) -> int:
    as_json = bool(getattr(args, "json", False))
    store = T.open_store()
    try:
        ctx = context(store, args.task)
        res = land(store, ctx, args, _sayer(as_json))
    finally:
        store.close()
    if as_json:
        print(json.dumps(dict(res, task=ctx["id"]), indent=2, default=str))
    last = res["steps"][-1]["status"] if res["steps"] else "done"
    return {"failed": 1, "blocked": 3, "refused": 3}.get(last, 0)


def _sayer(as_json: bool):
    if as_json:
        return lambda _line: None
    return print


def run(args) -> int:
    try:
        cmd = getattr(args, "land_cmd", None) or args.task_cmd
        if cmd == "pr":
            return cmd_pr(args)
        if cmd == "checks":
            return cmd_checks(args)
        if cmd == "merge":
            return cmd_merge(args)
        return cmd_land(args)
    except Refused as e:
        print(f"{W.C.yellow}{e}{W.C.off}")
        return 3
    except (LandError, T.TaskError) as e:
        W.die(str(e))
        return 2
