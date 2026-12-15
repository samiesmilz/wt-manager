#!/usr/bin/env python3
"""A stand-in `gh` for tests and scratch acceptance: nothing reaches GitHub.

Put a link named `gh` to this file first on PATH and point `FAKE_GH_STATE` at
a JSON file. Every call is appended to `FAKE_GH_LOG` (one JSON argv per line)
and answered from the state file, which calls like `pr create` and `pr merge`
update, so a run behaves like a small forge:

    {"user": "dev-fake",
     "remote": "/path/to/origin.git",       # PR heads resolve from here
     "repo": {"mergeCommitAllowed": true, "squashMergeAllowed": true,
              "rebaseMergeAllowed": false, "viewerDefaultMergeMethod": "SQUASH"},
     "prs": [{"number": 7, "headRefName": "feat/x", "state": "OPEN", ...}],
     "others": [ ...open PR rows of other branches, for the repo baseline... ],
     "issues": {"12": {"title": "...", "url": "..."}},
     "checks": {"feat/x": [{"name": "unit", "conclusion": "SUCCESS"}]},
     "fail": {"pr create": "HTTP 401: Bad credentials"}}

A PR without a `headRefOid` takes its branch's head on `remote`, so a push is
seen. `pr merge --match-head-commit SHA` is refused, as GitHub refuses it,
when SHA is not that head. `--admin` and `--auto` are refused outright: the
tool under test must never send them.
"""
import json
import os
import subprocess
import sys


def load():
    with open(os.environ["FAKE_GH_STATE"]) as f:
        return json.load(f)


def save(state):
    tmp = os.environ["FAKE_GH_STATE"] + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, os.environ["FAKE_GH_STATE"])


def flag(argv, name, default=None):
    if name in argv:
        i = argv.index(name)
        return argv[i + 1] if i + 1 < len(argv) else default
    return default


def head_of(state, pr):
    if pr.get("headRefOid"):
        return pr["headRefOid"]
    remote = state.get("remote")
    if not remote:
        return ""
    p = subprocess.run(["git", "--git-dir", remote, "rev-parse", "-q", "--verify",
                        "refs/heads/" + pr["headRefName"]],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return p.stdout.strip()


def row(state, pr, fields):
    full = {"number": pr["number"], "url": pr.get("url") or
            f"https://github.com/acme/web/pull/{pr['number']}",
            "state": pr.get("state", "OPEN"), "isDraft": pr.get("isDraft", False),
            "title": pr.get("title", ""), "headRefName": pr["headRefName"],
            "headRefOid": head_of(state, pr), "baseRefName": pr.get("baseRefName", "main"),
            "statusCheckRollup": pr.get("statusCheckRollup",
                                        state.get("checks", {}).get(pr["headRefName"], [])),
            "reviewDecision": pr.get("reviewDecision", ""),
            "mergeable": pr.get("mergeable", "MERGEABLE"),
            "mergeStateStatus": pr.get("mergeStateStatus", "CLEAN"),
            "author": {"login": pr.get("author", state.get("user", "dev-fake"))},
            "latestReviews": [], "reviews": [], "reviewRequests": []}
    if not fields:
        return full
    return {k: full.get(k) for k in fields.split(",")}


def out(obj):
    print(json.dumps(obj))
    return 0


def err(msg, code=1):
    sys.stderr.write(msg + "\n")
    return code


def main(argv):
    log = os.environ.get("FAKE_GH_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps(argv) + "\n")
    state = load()
    key = " ".join(argv[:2])
    if key in state.get("fail", {}):
        return err(state["fail"][key])
    fields = flag(argv, "--json")
    prs = state.setdefault("prs", [])

    if argv[:2] == ["api", "user"]:
        print(state.get("user", "dev-fake"))
        return 0
    if argv[:1] == ["auth"]:
        return err("fake gh: no auth status")
    if argv[:2] == ["repo", "view"]:
        repo = state.get("repo") or {"mergeCommitAllowed": True, "squashMergeAllowed": True,
                                     "rebaseMergeAllowed": True,
                                     "viewerDefaultMergeMethod": "MERGE"}
        return out({k: repo.get(k) for k in (fields or "").split(",") if k} or repo)
    if argv[:2] == ["issue", "view"]:
        n = argv[2]
        iss = state.get("issues", {}).get(n)
        if not iss:
            return err(f"GraphQL: Could not resolve to an issue with the number of {n}.")
        return out({"number": int(n), "title": iss.get("title", ""),
                    "url": iss.get("url") or f"https://github.com/acme/web/issues/{n}"})
    if argv[:2] == ["pr", "list"]:
        st = (flag(argv, "--state") or "open").upper()
        head = flag(argv, "--head")
        rows = [p for p in prs if head is None or p["headRefName"] == head]
        if head is None:
            rows += state.get("others", [])
        if st != "ALL":
            rows = [p for p in rows if p.get("state", "OPEN") == st]
        return out([row(state, p, fields) for p in rows])
    if argv[:2] == ["pr", "view"]:
        n = argv[2]
        hit = [p for p in prs if str(p["number"]) == n.rsplit("/", 1)[-1]]
        if not hit:
            return err(f"GraphQL: Could not resolve to a PullRequest with the number of {n}.")
        return out(row(state, hit[0], fields))
    if argv[:2] == ["pr", "create"]:
        head = flag(argv, "--head")
        if any(p["headRefName"] == head and p.get("state", "OPEN") == "OPEN" for p in prs):
            return err(f'a pull request for branch "{head}" into branch "{flag(argv, "--base")}" '
                       "already exists")
        n = state.get("next", 1 + max([p["number"] for p in prs + state.get("others", [])]
                                      or [0]))
        state["next"] = n + 1
        url = f"https://github.com/acme/web/pull/{n}"
        prs.append({"number": n, "url": url, "state": "OPEN", "headRefName": head,
                    "baseRefName": flag(argv, "--base"), "title": flag(argv, "--title"),
                    "body": flag(argv, "--body"), "isDraft": "--draft" in argv})
        save(state)
        print(url)
        return 0
    if argv[:2] == ["pr", "merge"]:
        if "--admin" in argv or "--auto" in argv:
            return err("fake gh: --admin/--auto must never be sent", 9)
        hit = [p for p in prs if str(p["number"]) == argv[2]]
        if not hit:
            return err("no such PR")
        pr = hit[0]
        want = flag(argv, "--match-head-commit")
        if want is None:
            return err("fake gh: --match-head-commit is required by the tests", 9)
        if want != head_of(state, pr):
            return err("GraphQL: Head branch was modified. Review and try the merge again. "
                       "(mergePullRequest)")
        if pr.get("state", "OPEN") != "OPEN":
            return err("Pull request is not open")
        pr["state"] = "MERGED"
        pr["headRefOid"] = want
        pr["mergedWith"] = [m for m in ("--merge", "--squash", "--rebase") if m in argv]
        save(state)
        return 0
    return err(f"fake gh: unhandled {' '.join(argv)}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
