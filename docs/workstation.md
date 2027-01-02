# The workstation — vision

> **Dropped on 2026-12-31.** Tasks, agents, the inbox, landing and the daemon were built (M2–M7) and
> went unused, so they were removed. work-state now does one job: show what fills the Mac and what can
> be cleared without losing work. This page is kept as a record.

Status: draft for approval, 2026-11-25. M0 and M1 shipped on `review-aware-verdicts`
(2026-12); M2 (daemon, store, events) and M3 (start, bootstrap, port leases) built 2026-12-10; M4 (tmux supervisor, terminals), M5 (agents, hooks, inbox), M6 (land) and M7 (the three-pane window and ⌘K) built 2026-12-15. A clickable mockup of the Inbox and Task focus lives in
[`design/workstation-mockup.html`](design/workstation-mockup.html).

## The shift in one paragraph

wt-manager today answers *"which of these folders can go?"* — it meets a worktree at the end of
its life. The workstation meets it at the start and stays for the whole of it. The unit stops being
a **folder** and becomes a **task**: one piece of work with a branch, a worktree, the processes
running in it, the agents working in it, its pull request, its checks and its reviews. You start a
task in one keystroke, watch every task at once, step into whichever needs you, and when it is
done the safety engine you already have takes it apart without losing anything.

The thing it replaces is not another app. It is the twelve terminal tabs, three browser tabs of
GitHub, the `lsof -i :3000`, the "which worktree was that agent in?", and the Finder sweep at the
start of every sprint.

## Who it is for, and the day it has to survive

A developer running **several streams of work in parallel**, a good share of them driven by coding
agents (Claude Code, Codex), across a handful of repos, with colleagues' PRs to review in between.

A day the workstation must make calm:

1. 09:00 — four agents ran overnight. Two finished, one is waiting on a question, one died.
   Three colleagues requested reviews. One of your PRs went red. A PR merged.
2. You answer the agent's question without hunting for its terminal.
3. You start a review of PR #812: a checkout appears, dependencies install, the env file is
   linked, a dev server comes up on a port nobody else holds, the diff is open.
4. You submit the review. The checkout is marked "review done" and offered for cleanup.
5. You start a new feature from an issue, hand it to an agent with a brief, and leave.
6. 17:00 — `⌘K → "what's running"`: eleven processes, two stale servers from yesterday, stopped.
7. Friday — "Delete 9 safe", 40 GB back, nothing lost.

Every step above is something you do today by hand, in four tools, with your memory as the index.

## Principles

These are the existing project's principles, carried forward. They are not up for change.

1. **The engine owns the truth; every surface renders it.** One implementation of every rule
   (verdict, mood, safety). The app, the CLI, the menu bar and any future web view are clients.
2. **Nothing destructive without a reviewed plan.** Preview → plan hash → confirm, for deletes,
   stops, resets and force-pushes alike. Agents get the same gate as humans.
3. **Never "safe" without proof.** Missing data is *unknown*, and unknown is never safe. (This is
   why the audit fixes come first — see the build order.)
4. **Local-first, no account.** Your `gh` session, your git, your machine. No hosted service, no
   telemetry. Network only through tools you already authenticated.
5. **Process ownership outlives the window.** Closing the app must never kill an agent or a server.
6. **Keyboard-first, CLI-complete.** Every action in the window has a command; every command is
   scriptable with `--json`. The window is the fastest way to *see*; the CLI is the fastest way to
   *do*, and agents use it too.
7. **Calm by default.** One inbox, ranked. Notifications only for things that need *you*.

## The model: a Task

```
Task
├── id, title, kind: feature | review | fix | spike
├── repo, base, branch, worktree path          ← exists today (Worktree)
├── source: issue URL | PR URL | branch | blank
├── processes[]   dev servers, watchers, tests ← partly exists (ports/stop)
├── sessions[]    agent runs: tool, state, last message, started, cost
├── pr            number, state, checks, reviews, review requests ← partly exists (PR)
├── env           which env files linked/copied, port lease
├── timeline[]    events: created, pushed, agent asked, CI failed, reviewed, merged
└── verdict       the existing folder verdict, extended (review done, unknown)
```

A task is *derived* wherever it can be (a worktree you made by hand is still a task) and *recorded*
only for what cannot be derived (its source, its sessions, its timeline). A task without a
worktree is fine — a review you have not started yet lives in the inbox as a task-to-be.

## Surfaces

### 1. Inbox — "what needs me", ranked

One list across every repo and every agent, highest first:

| Rank | Item | Source |
|---|---|---|
| 1 | Agent waiting for input | agent hook |
| 2 | Agent crashed / exited non-zero | supervisor |
| 3 | Your PR: a check failing that is *yours* (`distinct_failing`), changes requested, conflict | `gh` + engine |
| 4 | Review requested of you; "pushed since your review" and "re-requested" come back here | `gh` + engine `review_verdict` |
| 5 | Agent finished — diff ready to look at | agent hook |
| 6 | Can go: verdict `safe` (merged, reviewed, on GitHub) and leftovers (`residue`, `unlinked`) | engine verdict, `leftovers` |
| 7 | Couldn't check: PR state unknown (rate limit, SAML, cap) — shown, never called safe | engine `pr_unknown` |
| 8 | Stale: server up for 2 days, worktree untouched for 3 weeks | supervisor / engine |

A check that also fails on the base branch (`endemic`) is shown on the task, greyed, and never
puts the task in "Broken" — the engine already separates the two.

Every item has one primary action (Answer, Open diff, Start review, Clean up) and `⌘↩` does it.
The menu-bar mascot's count and mood become the inbox's count and top rank.

### 2. Start — one keystroke from intent to a working checkout

`⌘N` or `ws task new <issue|PR|branch|"title">`:

1. Fetch, create branch (or check out the PR head, detached-safe), create the worktree in the
   repo's configured location.
2. **Bootstrap**: link or copy env files from the main checkout (names shown, values never read —
   the existing env-presence check), run the repo's install step (`.wt/bootstrap` script, else
   detected: `pnpm install`, `bun install`, `uv sync`, `swift package resolve`), lease a port.
3. Optionally launch: a dev server, an agent with a brief, an editor.
4. The task appears in the list, live.

Per-repo recipes live in a small committed file (`.wt.toml`): bootstrap command, dev command,
port range, which env files to link, which folders are rebuildable. Absent = detected defaults.

### 3. Focus — the task view

The main window becomes three panes:

```
┌──────────────┬─────────────────────────────────────────────────┬──────────────┐
│ TASKS        │  feat/checkout-v2 · acme/web · PR #431 ● checks  │ INSPECTOR    │
│              │ ┌Terminal┬Agent┬Diff┬Checks┬Servers┬Timeline┐    │              │
│ ▸ Inbox (5)  │ │                                          │    │ branch       │
│ ● checkout   │ │  live terminal / agent transcript /      │    │ base  main↓3 │
│ ◐ review 812 │ │  diff vs base / CI log / server log      │    │ PR    #431   │
│ ? onboarding │ │                                          │    │ ports :3001  │
│ ✓ fix-login  │ │                                          │    │ env   ✓ .env │
│              │ └──────────────────────────────────────────┘    │ disk  1.2 GB │
│ Running (4)  │  ⌘K command · ⌘J switch task · ⌘. stop · ⌘⇧R    │ verdict      │
│ Clean up (9) │                                                 │  in progress │
└──────────────┴─────────────────────────────────────────────────┴──────────────┘
```

- **Terminal** — real terminals attached to the task's sessions (see Architecture). Many per task.
- **Agent** — the agent's state (working / waiting / done / failed), its last message, a reply box
  that goes straight to its stdin, elapsed time and cost when the tool reports it. Diff-so-far.
- **Diff** — working tree and commits vs base, file tree, staged/unstaged, "open in editor".
  Read-mostly; staging and committing stay one keystroke away in the terminal or editor.
- **Checks** — CI runs for the head commit, failing job log tail, re-run.
- **Servers** — today's Running page scoped to the task, with logs and a port. Design compare lives
  here.
- **Timeline** — everything that happened to the task, so "what did the agent do at 3am" has an
  answer.

The existing Folders, Locations, Kept files and Mascots pages stay, under **Clean up** and
**Settings**. They are the end of a task's life, not the front door.

### 4. Review — a lifecycle, not a checkout

Start review → checkout at PR head (detached or tracking, matched by commit, not name) → bootstrap
→ diff + server open → you submit on GitHub (or from the app via `gh pr review`) → the engine sees
your review on the head commit → task reads **review done** → offered for cleanup. A new push or a
re-request moves it back to the inbox with "pushed since your review". This shipped as M1: the
engine's verdicts are `safe · you reviewed PR #N · nothing of yours here`, `busy · pushed since your
review of PR #N` and `busy · re-requested on PR #N`. A review folder with stray local edits (a
lockfile the dev server rewrote) is still `safe`, with "N edits saved first": they go to a rescue
ref before the folder does. The workstation renders these strings; it does not re-derive them.

### 5. Land — push to merged without leaving

Push (existing confirm), open PR with title/body from the task (and a draft from the agent's
summary), watch checks, see review state, merge when green if the repo allows. Then the merged-PR
moment (already built) and the cleanup offer.

### 6. Command palette and CLI

`⌘K` everywhere: fuzzy over tasks, actions and repos ("stop 3001", "review 812", "clean safe").
The CLI grows a `task` noun with the same verbs:

```
ws task new <issue|pr|branch|title> [--agent claude --brief "..."] [--serve]
ws task ls [--json]            ws task open <id>        ws task log <id>
ws inbox [--json]              ws run <id> -- <cmd>     ws attach <id> [session]
ws review <pr>                 ws land <id>             ws done <id>   # → reap --folders --path <it>
```

`ws done` names its folder on purpose: the engine refuses `reap --folders` without `--path`,
because a folder sweep reaches unfinished work. "Clean up 9 safe" in the window is nine named
paths in one reviewed plan, not a sweep.

Agents get the CLI too: an agent can `ws run` a server and read its port instead of guessing 3000.

## What the engine already gives the workstation

Read from the code on `review-aware-verdicts` (2026-12-10). The workstation is mostly a new way to
*see* these, plus the start/supervise/land verbs the engine does not have yet.

| Engine today | Where it shows up in the workstation |
|---|---|
| Five folder verdicts: `agent`, `unsaved`, `kept`, `busy`, `safe`, each with a one-line reason (`_folder_verdict`) | The inspector's Verdict card and every "Can go" row use these words and reasons verbatim |
| Review lifecycle: `review_done`, `viewer_review_state`, pushed-since, re-requested; PRs matched by head commit and upstream | Review tasks, "Back to you" inbox rows, the cleanup offer after a review |
| `pr_unknown`: failed, rate-limited or capped PR data is `busy` with its reason | Inbox group "Couldn't check" — honest, never folded into "safe" |
| `distinct_failing` vs `endemic` checks | "Broken" counts only yours; base-branch failures are shown greyed on the task |
| `ports` / `stop` with pid + start-time + command identity, restart chains, agents refused | Servers tab, Running, `⌘.` stop |
| `leftovers`: `unlinked` checkouts, `residue` (build output only), checked again by `prune --residue` | Sidebar "Leftovers", a "Can go" row |
| Post-removal disk check: what a dev server wrote back is finished off, anything else is named | The cleanup result says what is really gone |
| `generated` files (husky `_`, generator headers, `.tsbuildinfo`) are not kept; env files compared setting by setting across every live checkout | Fewer, truer "kept files"; Start can link env files knowing which differ |
| `disk`: simulators, Xcode, build and app caches outside worktrees, each with how its own tool cleans it; deletes nothing | Sidebar "Disk · outside worktrees" page with "Copy command", never a delete button |
| `in_use`, `created`, `head_moved`, agent locks | Task freshness, "Agent running", why a fresh task is never offered for cleanup |

What it does not have yet, and the workstation adds: a task record (source, sessions, timeline),
agent session state from hooks, process supervision that outlives the app, port leases,
bootstrap recipes, and the land verbs.

## Architecture

```
            ┌───────── clients ─────────┐
  SwiftUI window · menu bar · CLI · (later) web/mobile view
            └────────────┬──────────────┘
                 JSON-RPC + event stream over a Unix socket
                         │
   ┌─────────────── wt daemon (launchd agent) ───────────────┐
   │ task store (SQLite)   event bus   scheduler / refresh    │
   │ engine (today's wtmanager.py rules: verdicts, safety)    │
   │ supervisor: tmux server per user — sessions own procs    │
   │ sources: git · gh · agent hooks · lsof/ps · fs watch     │
   └──────────────────────────────────────────────────────────┘
```

Decisions this proposes, each with its reason:

- **A daemon, not a CLI-per-refresh.** Today the app shells out to the engine and polls. A
  workstation has state that must persist and events that must arrive in seconds (an agent asking a
  question). A launchd agent owns the store and pushes events; the CLI still works standalone when
  the daemon is down (read-only, degraded), so nothing regresses.
- **SQLite for what cannot be derived** (sources, sessions, timeline, port leases, seen-events).
  Stdlib `sqlite3`, one file under `~/.local/share/wt-manager/`. Git stays the source of truth for
  everything git knows.
- **tmux as the process substrate.** Every terminal, agent and server a task runs lives in a tmux
  session named for the task. That gives principle 5 for free: quit the app, reboot the UI, attach
  from iTerm or SSH — the work is still there. The app's terminal pane is a terminal emulator view
  attached to that session. (Alternative: the daemon owns PTYs directly. More code, no external
  dependency, and nothing survives a daemon crash. tmux wins on robustness.)
- **Agent state from hooks, never from scraping.** Claude Code's `Notification`/`Stop` hooks and
  Codex's `notify` call `ws hook <event>`, which posts to the socket with the session id and cwd.
  That is a precise "waiting for input" signal. Terminal-output heuristics are the fallback only.
- **Engine stays Python, stays stdlib.** The rules already live there with 237 tests. The daemon is
  that engine with a socket loop. The app stays SwiftUI. One new Swift dependency is likely
  (a terminal emulator view such as SwiftTerm); that is an explicit decision below.
- **Envelope discipline continues.** Every field decodes with a default; an older app beside a newer
  daemon shows less, never fails.

## Safety model, extended

| Action | Gate |
|---|---|
| Delete worktree / folder | existing preview → plan hash → confirm, unchanged |
| Stop process | existing identity re-check (pid + start + command); agent sessions refused unless asked by name |
| Kill agent session | confirm naming the session and its uncommitted work |
| Discard changes / force push | preview the lost commits/files, then confirm |
| Agent-initiated destructive verb via CLI | same plan/confirm; the confirm goes to *your* inbox, never auto-approved |
| Anything with unknown inputs (PR state failed to load, base unresolved) | treated as busy/blocked, said so — already true in the engine (`pr_unknown`, unresolved base) |
| Leftover build output | `prune --residue` re-checks before deleting; only unmistakable output (node_modules, .next, cache tags), never `dist` or `output` |
| Machine caches outside worktrees | shown with their own tool's clean command; the workstation never deletes them |

Tokens stay in memory (today's rule). Env files: names only, never values, never copied anywhere
except the worktree that needs them.

## Build order

Each milestone ships on its own and is useful on its own.

| # | Milestone | Why this order | Done when |
|---|---|---|---|
| M0 | **Truthful verdicts** — handoff Part A (8 "safe without proof" fixes) | The workstation creates and destroys far more worktrees; the base must not lie | each fix has a failing-then-passing test; `make check` + `python3 -m unittest` green |
| M1 | **Review lifecycle** — handoff Part B (match by upstream/commit, review-done verdict, nudge) | First task-shaped feature, entirely on existing plumbing | acceptance in the handoff |
| M2 ✅ | **Daemon + task store + events** | Everything after needs live state | app gets events over the socket; CLI works with the daemon off |
| M3 ✅ | **Start + bootstrap + port leases** (`task new`, `.wt.toml`) | Highest daily time saved | new task to running server in one command on a real repo |
| M4 ✅ | **Supervisor + terminals** (tmux, open in your terminal, logs) | Unlocks agents and servers inside the app | quit app, reopen, sessions intact |
| M5 ✅ | **Agents + inbox** (hooks, waiting/done/failed, reply box, ranked inbox) | The headline feature | "agent waiting" appears within 2 s of the hook |
| M6 ✅ | **Land** (PR create, checks, merge) | Closes the loop | push → PR → green → merged → cleanup offer, without leaving |
| M7 ✅ | **The three-pane window + ⌘K** | Built last on stable data, not first on guesses | daily use for a week without opening GitHub for routine checks |

M0 and M1 are done: commit `956e51e` ("Safety fixes, review-aware verdicts…") and the follow-up
accuracy pass merged as samiesmilz/wt-manager#1.

### M2 as built (2026-12-10)

- **`wsdaemon.py`**, a sibling stdlib module bundled beside `wtmanager.py`; `ws daemon run|status|stop`
  drives it. `make daemon-on` / `daemon-off` install a launchd agent
  (`com.samiesmilz.workstate.daemon`, KeepAlive, log `~/Library/Logs/work-state-daemon.log`). Off
  unless asked for; `make install` does not turn it on.
- **The daemon runs the engine, it does not import it.** Each refresh is the same child process
  the app has always run (`wtmanager.py --progress agent …`). The engine keeps module-level caches
  and notices that assume one run per process; a child per refresh keeps every verdict exactly as
  the CLI computes it and lets an engine crash cost one refresh, not the daemon.
- **Socket:** `~/.local/share/wt-manager/ws.sock` (`$WS_SOCKET` overrides), mode 0600 in a 0700
  folder. Line-delimited JSON-RPC 2.0. Methods: `ping`, `status`, `agent`, `envelope`, `refresh`,
  `subscribe`, `tasks.list`, `timeline`, `shutdown`. `agent` accepts only its own read-only flags
  (`measure_disk`, `reclaim_kb`, `measure`) — the socket cannot reach `reap`, `clean`, `stop` or
  `push`. Events: `envelope.changed` (only when the envelope differs, timestamp aside),
  `refresh.done` (every pass, with `ok`); `agent` requests also stream `progress` lines.
- **Store:** `~/.local/share/wt-manager/ws.db`, WAL, `schema_migrations` table, append-only
  migrations; v1 holds `tasks`, `timeline`, `seen_events`. A database newer than the code is
  refused, not guessed at. The daemon records only its own start/stop so far; M3 writes tasks.
- **The app:** `DaemonFeed` (in `Engine.swift`) follows the event stream and retries every 10 s
  while the daemon is absent. While connected and its refreshes succeed, the daemon is the app's
  clock and the app's own 5-minute/hourly passes are skipped; on disconnect the app refreshes at
  once and its timers resume. App-initiated refreshes and every action still run the engine
  directly, so a long daemon disk pass never makes a click wait. Envelope gained `generated_at`
  (decoded with a default).

### M3 as built (2026-12-10)

- **`wstask.py`**, a sibling stdlib module bundled beside the engine; `ws task new|ls|done`. The
  engine hands it its own module (`wstask.bind`) instead of being imported twice.
- **Intent → source**, first that fits: an existing local branch; a remote branch (made local,
  tracking); a number, `#N`, `owner/repo#N` or a PR/issue URL — PR first (`gh pr view`, else
  `git fetch <remote> refs/pull/N/head`, so a PR is found without `gh`), then issue (`gh issue
  view`); else a title. Titles make `feat/<slug>`, issues `fix/<n>-<slug>`. A PR whose own branch
  is not here yet is checked out tracking it; a fork's, or one whose branch name is already taken
  locally, is checked out detached at the head commit, so no existing branch is ever moved. A
  number nobody can look up (offline, no forge) still starts, as `fix/<n>`, and the plan says so.
- **Where:** the folder most of the repo's linked worktrees share (an agent tool's folders inside
  the main checkout, like `.claude/worktrees`, do not vote); with none, `<repo>-wt/` beside the
  main checkout.
- **Recipe:** `.wt.toml` is read from the commit the task starts at (`git show <ref>:.wt.toml`), so
  the plan shown is the plan run. Unknown keys and anything it cannot read are errors by line, never
  a silent fall back to detection. **Decision (owner, 2026-12-10): a small built-in reader.**
  The engine's floor stays Python 3.9, which has no `tomllib`. A strict reader handles the
  subset `.wt.toml` uses (top-level `key = value`; strings, integers, booleans, arrays; comments;
  no tables) and refuses anything else naming the file and line. It decides on every Python, so a
  file is valid or not regardless of version; where `tomllib` exists (3.11+) it reads the file too
  and the two must agree, or the file is refused. Tests run the reader directly (so 3.9 covers
  it) and check agreement on the subset where `tomllib` exists. Install order: `bootstrap`, else `.wt/bootstrap`, else
  lockfiles (`pnpm-lock.yaml`, `bun.lock[b]`, `package-lock.json` — one JS manager — `uv.lock`,
  `Package.swift`). `dev` falls back to `package.json`'s `dev` script. `rebuildable` is read and
  validated; wiring it into cleanup classification is left for a later milestone, since it would
  change verdict rules.
- **Env:** `.wt.toml` `env`, else every env file the engine's env-presence check finds in the main
  checkout (root and `apps/*`, `packages/*`). Each is symlinked; none is opened.
- **Port leases:** `port_leases(port PRIMARY KEY, task_id, leased_at)`. A lease is one `BEGIN
  IMMEDIATE` transaction from reading what is held to the insert, so parallel `ws task new` runs
  (separate connections) cannot share a port, and the primary key is the second wall. A candidate
  is skipped if `lsof` sees a listener or a bind probe fails on `0.0.0.0`, `::` or `127.0.0.1`
  (macOS answers differently per address, so all three are probed). Default range 3100–3199.
- **`--serve`:** `/bin/sh -c "exec <dev>"` in its own session (it outlives `ws` and the app),
  `PORT` and `WS_TASK` set, output to `~/.local/share/wt-manager/logs/<task>.log`. Pid, `ps` start
  time and command are recorded once the shell has become the command — the identity `ws stop`
  uses. `done` signals the process group only while all three still match; what does not exit is
  reported, not SIGKILLed.
- **Store v2** (append-only): task columns `state` (`bootstrapping`, `active`,
  `bootstrap_failed`, `done`), `base`, `source_kind`, `agent`, `port`, `server_pid`,
  `server_started`, `server_command`, `log_path`; table `port_leases`; `busy_timeout` 5 s so the
  CLI and the daemon wait for each other. Timeline kinds: `task.created`, `env.linked`,
  `port.leased`, `install.done|failed`, `server.started|failed`, `task.done`.
- **Daemon:** the CLI writes the store directly (it must work with the daemon off), so the daemon
  learns of a change by watching SQLite's `data_version` once a second and emits `task.changed`
  with the row (or `{id, deleted: true}`). New read-only methods `tasks.get` and `leases`;
  `tasks.list` takes `include_done`. Task creation stays in the CLI: it runs installs and git
  writes, which the socket is not for.
- **Upgrading:** the first `ws task` (or a daemon start) from a v2 build migrates `ws.db`. A v1
  daemon still running refuses a v2 file on its next start, so install the build (which restarts
  the daemon) before using `ws task` against real data.
- `--agent claude|codex` is recorded on the task; nothing is launched until M5.

### M4 as built (2026-12-15)

- **`wstmux.py`**, a sibling stdlib module the CLI and the daemon share; it speaks only to tmux.
  Every task gets one session, `ws-<task id>` (tmux-safe characters only), on a tmux server of its
  own: `tmux -L work-state` (`$WS_TMUX_SOCKET` overrides, as `$WS_SOCKET` does for the daemon), so
  it never mixes with a person's own tmux. Targets are always `=name`: tmux otherwise matches by
  prefix, and `ws-demo` would find `ws-demo-2`.
- **`ws task new`** starts the session in the worktree with a `shell` window, before the install
  (so a failed install is fixed from there), with `PORT` and `WS_TASK` on the session. **`--serve`**
  runs the dev command in a `server` window: tmux execs `/bin/sh -c "exec <dev>"` directly, so the
  pane's pid is the server itself, and the same command list adds `pipe-pane` to
  `logs/<task>.log` and `remain-on-exit` — tmux finishes a command list before it reads any pane or
  reaps any child, so neither the first line nor an instant exit slips past. The identity (pid, `ps`
  start, command) is recorded once the command has read the same for 0.3 s: "not a shell any more"
  is not enough, because launchers exec again (`/usr/bin/python3` becomes `Python`), and a name
  read mid-chain made every later check call a running server gone.
- **`ws task done`** stops the server by identity (as M3), then ends the session — but keeps it,
  and says why, while any window is still running something other than a shell prompt (a test run,
  a server restarted by hand, an agent), or when the server would not stop; `--kill-session` ends it
  anyway. `session_state` is written `ended` before the kill, so the daemon never reads it as lost.
- **`ws task attach <task> [window]`** execs `tmux -L work-state attach -t =ws-<task>`;
  **`open`** runs that in a new Terminal window by AppleScript. Only Terminal is driven: for the
  other terminals the app offers (Warp, Ghostty, iTerm, kitty, Alacritty) it opens Terminal and the
  answer says so (no dependency added). Every word of the command it hands a terminal is
  single-quoted: zsh, the macOS default shell, reads a bare `=ws-demo` as "the path of the command
  ws-demo", and `shlex.quote` leaves `=` bare because sh does not care. **`logs [-f] [-n N]`** reads the server log; **`sh <task>
  -- <cmd>`** runs a command in a new window left open when it ends. `attach`, `open` and `sh`
  remake a lost session (making one ends nothing; only `done` ends one). `ls` shows each session.
- **No tmux:** `ws task new` without `--serve` still works and says
  "tmux not found — `brew install tmux`"; `--serve`, `attach`, `open` and `sh` refuse with that
  line. Nothing ever falls back to an unmanaged process.
- **Store v3** (append-only): task columns `session`, `session_socket` (a task made on a scratch
  server is always looked for there), `session_state` (`starting`, `running`, `vanished`,
  `ended`), `windows`. Timeline kinds: `session.started|ended|remade|vanished|failed`,
  `window.added`.
- **Daemon:** read-only `sessions` (every session on the servers tasks use, joined to its task, with
  `vanished` and `strays`) and `session.changed` events. **Polled every 2 s, not tmux hooks:** a hook
  is a command baked into a tmux server that calls back into the socket; sessions made while the
  daemon was down would carry none, a restarted daemon would inherit hooks aimed at the last one's
  socket, and a failing hook fails silently inside tmux. One `list-windows -a` is a few
  milliseconds and right after any restart. The first look is the **reconcile on start**: a task
  whose session is gone without `done` is marked `vanished` (one conditional write, only from
  `running`); a session no task claims is reported, never killed.
- **App:** the Running page (`ws ports --json`) gives each worktree its `task` (id, session, alive,
  windows, log), read from `ws.db` read-only and never migrated; a task whose session is alive is
  shown even with nothing listening. Its card has **Open terminal** (`ws task open --terminal
  <Settings' terminal>`; a fallback is said in a banner) and **Logs** (the log file, in Console).
  Every field decodes with a default; an engine without tasks shows the page as before.
- Acceptance run on scratch fixtures (scratch XDG dirs, `WS_SOCKET`, `WS_TMUX_SOCKET`): `ws task new
  "Demo" --serve` answered on its port; the app was quit and the scratch daemon stopped; both were
  started again; `ws task ls` showed the session alive and the server still answered; `attach`
  joined it; `done` stopped the server and ended the session.

### M5 as built (2026-12-15)

- **State comes from the agents' own hooks, never from scraping a pane.** `ws hook claude <Event>`
  (Claude Code `settings.json` hooks: `Notification` → waiting, `Stop` → done, `UserPromptSubmit`
  → working, `SessionEnd` → exited) and `ws hook codex` (Codex's `notify` program,
  `agent-turn-complete` → done). The hook is `wshook.py`, a tiny stdlib entry that imports only what
  the hook path needs (no `pathlib`, `re`, `uuid`): ~90 ms wall, of which ~30 ms is Python itself,
  timed in a test. It **always exits 0**: a malformed payload, an unknown tool, a missing or older
  store are written to `logs/hook.log` and nothing else happens. It never migrates a store; a v3
  store is left alone. It writes one conditional update and a timeline row, then pokes the daemon
  (`agent.poke`, fire-and-forget), which sends `agent.changed` at once; the daemon's 1 s watch of
  the store catches anything a poke missed. Measured: waiting reaches a subscriber in under 0.9 s
  with the poke, under 2 s without.
- **Hook → task:** a run work-state launched carries `WS_AGENT_RUN` in its window, so its hooks map
  to it exactly (a child session with another `session_id` gets its own row). A session started by
  hand is matched by tool and `session_id`, and to a task by the deepest worktree holding its `cwd`;
  it is **observe-only** unless its hook ran inside a tmux pane still running claude/codex.
- **`ws hooks install|status|uninstall`** merges into `$CLAUDE_CONFIG_DIR/settings.json` (else
  `~/.claude`) and `$CODEX_HOME/config.toml` (else `~/.codex`): one matcher group per event of its
  own, marked by the hook script's path, so the person's own hooks are never touched and a moved
  engine updates in place. It prints a diff, writes only with `--yes`, keeps the file's indent and
  mode, and leaves `<file>.ws-backup-<time>` beside it. Codex has one top-level `notify`: when the
  person already has one, install refuses and prints the line to merge by hand. Uninstall removes
  only ours; a file with nothing else becomes `{}`.
- **Launch with a brief:** `ws task new … --agent claude|codex --brief "…"` or `ws agent start
  <task> --agent … --brief …` runs the agent with the brief as its first prompt in the task's tmux
  session, in an `agent` window (`agent-2`, … for more), recorded by pid, start time and command as
  servers are. **`ws agent reply <run|task> "text"`** types into that pane (`send-keys -l`, then
  Enter) after checking the process is still the one started; a forged or reused pid is refused.
  **`ws agent stop`** shows what it will signal and how many uncommitted changes the worktree holds,
  and stops only with `--yes`. A window that dies is reconciled: an exit status → exited or failed,
  a signal (tmux names it, `term`) → failed.
- **Queue and caps:** at most `agent_max_running` (default 2) agents run at once; the rest wait in
  `queued` and start oldest first. The claim is one `BEGIN IMMEDIATE` count-and-claim, so two
  drains can never overshoot (tested with racing threads). The daemon drains when a slot frees.
  Cost comes from Claude's transcript usage (deduplicated by message id, read incrementally) and a
  price table per model; an unknown model or Codex is **"cost unknown"** and never counted as
  zero. `agent_cost_cap_session` marks a run `capped` (replies then need `--force`);
  `agent_cost_cap_day` holds the queue (an inbox item says so). Nothing is killed for cost.
- **`ws inbox`** ranks exactly the table in Surfaces §1 (`wsinbox.py`): agents waiting, then
  failed/capped/stuck, own PRs with distinct failures or changes requested (endemic never counts,
  unknown never counts), reviews back or requested, agents finished, safe folders and leftovers,
  "couldn't check" per repo, then stale. `--quick` ranks against the engine's last saved answer
  instead of reading every repo; `ws inbox dismiss KEY` hides an item until its key changes. The
  daemon answers `inbox` and sends `inbox.changed`.
- **Store v4** (append-only): `agent_sessions` (tool, session, task, state, launch identity, tmux
  target, message, transcript offset, tokens, cost, queue times). Timeline kinds `agent.<state>`,
  `agent.started|replied|stopped|capped`.
- **App:** an **Inbox** page first in the sidebar, its badge the count of items ranked 1–5. An agent
  that asked and can be answered here gets the top card: its question, a field that types straight
  into the live session (`ws agent reply`), Open terminal and Dismiss. Every other item is a row
  with its one action, done the app's way (terminal, browser, the folder) or, for anything that
  changes something, the command copied. The daemon pushes the inbox on the feed it already
  follows; without it the app reads `ws inbox --quick` every 5 s. **The menu-bar count is now the
  inbox's** (it was unsaved folders), and **so is the mood when the inbox's is stronger**: an agent
  waiting or a failure (ranks 1–3) is `alarmed`, reviews and finished work (4–5) `nudging`, with
  the headline to match ("Claude Code is waiting for you", "2 things need you"). The engine keeps a
  stronger mood (`lost`, `alarmed`), and keeps its disk gauge either way (`InboxMood`).
- **Checking a scratch app from a shell:** `WS_APP_PAGE=inbox` opens on a page and
  `WS_APP_SNAPSHOT=/path.png` writes the window's own drawing every 2 s; both off unless set. A
  menu-bar app's window cannot otherwise be screenshotted or clicked from an agent's shell.
- Acceptance on scratch data (scratch XDG dirs, `WS_SOCKET`, `WS_TMUX_SOCKET`, hooks installed into a
  scratch settings file passed with `claude --settings`): a fake Notification piped into `ws hook`
  was in `ws inbox` in 0.21 s and on the scratch app's Inbox page within 2.1 s; `ws task new "demo"
  --agent claude --brief "say hi and stop"` launched real Claude Code in tmux, it answered "Hi!",
  and its Stop hook marked the run done (cost read from its transcript); `ws agent reply` reached the
  live session and its next Stop recorded "Bye!".

### M6 as built (2026-12-15)

- **`ws land <task>`** (`wsland.py`) walks push → PR → checks and review → merge → cleanup offer.
  Without `--yes` it shows every step it can and does none. With `--yes` it acts, but a run that
  pushed or opened a PR stops there: that head has no checks yet, and a merge is only ever done
  on a head whose checks were read and shown. Run again, it recognises what is done (nothing to
  push, PR open, PR merged) and carries on. Its dry run ends with the exact command
  `ws land <task> --yes --sha <head>`; `--sha` refuses if the PR's head has moved since. `--wait
  SECONDS` polls running checks. Exit 3 when blocked or refused, 1 when a push fails.
- **Push** is the engine's `push`, run as a child with its plan hash (preview, then `--yes --plan`).
  There is no second push path.
- **`ws task pr`**: `gh pr list --head <branch> --state all` first; an open PR is adopted, else a
  merged one, and a closed one is ignored, so a new PR can sit beside it. Otherwise the draft:
  title from the task, or from the issue (`gh issue view`) when the task came from one. The body
  is built only from what is recorded: the last message of an agent run on this task that
  finished a turn (`done`, or `exited` 0, never a question still waiting), the commit subjects
  since base, and `Closes #N`. Nothing is opened until every commit is on the remote, and
  nothing without `--yes`.
- **`ws task checks`**: one `gh pr view` (rollup, review decision, `mergeable`,
  `mergeStateStatus`). A failing check is endemic by the engine's own baseline: `fetch_prs` +
  `subtract_baseline`'s rule (failing on ≥ 50 % of ≥ 3 open PRs). That baseline is read fresh,
  and only when this PR has a failure: the scan's cached list can predate the PR (the push
  scans first) and fall under the three-PR floor. That happened in acceptance, and there is a
  test. Blockers are failing (yours), still running, draft, changes requested, review required,
  conflict, behind base, GitHub not yet sure it can merge, `BLOCKED` when nothing of ours
  explains it (branch protection, never bypassed), and a local HEAD that is not the PR's head.
  `ready` = no blockers. The answer is kept on the task (store **v5**: `pr_number`, `pr_url`,
  `pr_state`, `pr_json`), written only when it changed.
- **`ws task merge`** reads checks again, refuses when not ready (no `gh pr merge` call at all),
  takes the method from `gh repo view`: the asked one if allowed, else the viewer's default if
  allowed, else the first allowed. Then `gh pr merge N --<method> --match-head-commit <sha>`, with
  the SHA just read. Never `--admin`, `--auto` or `--delete-branch` (the fake gh refuses the first
  two outright). Afterwards it records `pr.merged`, asks a running daemon to refresh (so the
  existing merged-PR moment comes now), and prints the engine's `reap --folders --path` dry run.
- **Accounts**: land calls plain `gh`, as the account gh resolves for the host, not the engine's
  per-repo account fallback: opening and merging are done as an identity the person chose. A
  failure that looks like auth names that account (`gh api user`) and the `gh auth switch`
  command; work-state never runs it.
- **Daemon**: the store watch emits **`pr.changed`** (task id, worktree path, PR summary) when a
  task's PR summary changes, ignoring `checked_at`, then re-ranks the inbox. Its clock runs
  `ws task checks --all` in a child when a live task has an open PR. The socket cannot open or
  merge anything.
- **Inbox**: `task_pr_items` adds rank 3 from a task's own PR summary (a failure of its own,
  changes requested, or a conflict, which only a per-PR read sees). A PR the engine's scan
  already listed is not listed twice.
- **App**: a task's folder detail reads `ws --json task checks <path>` and shows one line (checks,
  review, the first blocker not already said). **Create PR** opens only when there is no PR and
  every commit is pushed; its sheet shows the drafted title and body. **Merge** is enabled only on
  the engine's `ready`; its sheet shows the PR, the base, the 12-character head, the method and
  the checks line, from the engine's dry run, and the commit passes `--sha <head> --<method>`.
  Neither confirm button is the sheet's default: in acceptance, with the default-button
  shortcut on, a scratch app brought to the front by `open` once opened a PR without a click.
  Whatever pressed Return there, it must not be able to. After a merge the existing delete
  review sheet opens (`reap --folders`), unconfirmed. `pr.changed` from the daemon re-reads an
  open detail. Test affordances: `WS_APP_FOCUS=/path` opens a folder's detail;
  `WS_APP_LAND=pr|merge[-confirm]` presses those buttons; the snapshot also writes
  `<name>-sheet.png` when a sheet is up.
- **Children keep the caller's PATH order** (`wsdaemon.child_env`, the app's `processEnvironment`):
  missing standard directories go in front, ones already there keep their place. Before, Homebrew's
  directory always came first, so a `gh` chosen first on PATH (a fake one, or a pinned version)
  was skipped.
- **Fixed on the way**: `viewer_for` called an undefined `seen_by`, so with zero or one gh account
  every open-PR read died with `NameError` and the repo read as "could not check" (regression
  test in `test_wsland.EngineReads`).
- Tests run against `fake_gh.py`, first on PATH as `gh`. It records every argv, answers from a
  JSON state file, resolves PR heads from the local bare remote, and enforces
  `--match-head-commit` as GitHub does. Acceptance on scratch data (scratch HOME, XDG dirs,
  socket, tmux socket): `ws task new "demo"` → commit → `ws land demo` (dry) → `--yes` (pushed,
  PR #5 opened, stopped) → checks pending and review required (merge refused, no merge call) →
  green apart from a repo-wide `e2e` → `ws land demo --yes --sha …` merged with
  `--match-head-commit <full sha>` → cleanup review printed, folder kept → run again: only the
  cleanup offer. In the scratch app: the Land line, the Merge sheet, and Create PR → Merge →
  the delete review sheet on a third task (the second was where the stray PR described above was opened).

### M7 as built (2026-12-15)

- **Three panes, hand laid** (`RootView`): Tasks | Focus | Inspector, split by draggable dividers
  whose widths are kept in `@AppStorage` (`wtmanager.pane.tasks`, `wtmanager.pane.inspector`).
  Not `NavigationSplitView`: on macOS 13 it fought the existing narrow layout and the menu-bar
  popover. The Inspector shows only on a task, when the window is at least 1000 pt wide, and
  can be hidden from the task header. The window opens on the Inbox.
- **Tasks pane**: Inbox (count) first, then tasks from `ws --json task ls --all` grouped In
  progress / Reviewing / Done (the last five) with the state glyph (`?` waiting, `!` failed,
  `●` working, `◐` review, `✓` finished or merged, `○` no agent) and a one-line state. Under
  "This Mac": Running (servers), Clean up (the folders page, its count the engine's safe
  folders, with the verdict and made-by filters indented beneath it while it is open) and Kept
  files. Mascots and Settings stay at the foot. Grouping is in `WTManagerKit.TaskBoard`; the
  state comes from the task's latest agent run and its PR, never from the folder verdict.
- **Focus** (`FocusView`): header `branch · repo · PR #n ● checks`, a NEXT card when an agent is
  waiting, and six tabs (⌘1–⌘6). **Agent**: each run with its state, brief, last message, elapsed,
  cost or "cost unknown", a reply field (`ws agent reply`) and Stop… (`ws agent stop`, preview
  first). **Diff**: `ws task diff` — base, ahead/behind, commits, files (uncommitted and
  untracked marked), one file's patch read-only on click, Open in editor. **Checks**: M6's
  `ws task checks`, failures that are yours apart from repo-wide ones (greyed), review,
  mergeable, head, blockers, and Create PR… / Merge… on the M6 sheets. **Servers**: the Running
  page scoped to the task's worktree. **Timeline**: `ws task timeline`, newest first.
  **Terminal**: a launcher only (`ws task open`, per window too) and a read-only tail from
  `ws task logs -n 200`; nothing is embedded.
- **Inspector** (`InspectorView`): branch, base and ahead/behind, PR, checks, port, env files,
  disk, edits, then the engine's verdict, reason and next step printed as the engine wrote them
  (`InspectorFacts.verdict` passes them through; a test holds it to that).
- **New read-only CLI**: `ws --json task timeline TASK [-n N]` (events newest first, each with a
  `text` written by the engine) and `ws --json task diff TASK [--file PATH]` (merge-base,
  ahead/behind, commits, files with `+/−`, untracked included, a patch capped at 200 KB). Both
  only read git and the store.
- **⌘K palette** (`CommandPaletteView`, ranking in `WTManagerKit.Fuzzy` / `PaletteIndex`): tasks,
  actions and repos, ranked by subsequence with word-start and whole-word bonuses, titles
  weighted over subtitles. "stop 3001" finds that server, "review 812" the inbox review,
  "clean safe" the safe folders, "land checkout" the land action, "new task …" a new task,
  a repo name the repo. ⌘J is the same palette over tasks only. Actions that push, open a PR,
  merge, clean up, stop or start a task carry a lock and go through a sheet; the palette never
  acts past one. ⌘. stops the focused task's agent (or else its server) via the same sheet;
  ⌘↩ runs the primary action of the selected Inbox item (↑/↓ select). Land from the palette or
  the header walks push → PR → merge, each a sheet, and says what blocks it instead (in
  acceptance: "Nothing to land yet: PR #431 open · failing: e2e … · review required").
- **Confirm sheets** (`ConfirmSheet`): stop server, stop agent (the engine's own sentence),
  push, new task (the engine's dry-run plan: repo, branch, from, folder, install, env) and the
  M6 Create PR / Merge sheets. Cancel answers Escape; no confirm button is the default.
- **Live**: the daemon feed passes `task.changed`, `session.changed`, `agent.changed` and
  `pr.changed` through; the store re-reads tasks and agents, debounced 0.3 s, and the open
  task's timeline and diff. No view polls. With the daemon off the header says "daemon off" and
  the existing fallback tick re-reads tasks with the inbox. In acceptance a `ws task new` from a
  shell showed in the sidebar within 5 s with the daemon on; with it stopped every pane still
  filled.
- **Test affordances**: `WS_APP_PAGE=inbox|folders|running|…`, `WS_APP_TASK=<id>`,
  `WS_APP_TAB=agent|diff|checks|servers|timeline|terminal`, `WS_APP_DIFF_FILE`,
  `WS_APP_PALETTE=<query>` (+ `WS_APP_PALETTE_TASKS=1`), `WS_APP_ACTION=stop|land|inbox|run|new:<title>`
  (each ends at a sheet), and `WS_APP_HIDDEN=1`, which keeps the window transparent and
  click-through so a capture cannot be clicked by someone working on the same screen (that
  happened once in acceptance and focused the wrong task).
- **Differs from the mockup**: the mockup's embedded terminal is a launcher plus log tail
  (decision #3); the Inspector moved the verdict below the facts; the palette groups Tasks /
  Actions / Repos rather than one list. The mockup is left as the design reference.

## Open decisions

1. **Name — chosen 2026-12-15: _work-state_, short name `ws`** ("check your workstate"). It
   replaced _work-station_ (2026-12-10, shipped with M2–M4), which had replaced _w-station_ the
   same day. The wordmark follows the app's "wt-manager" mark: 15pt bold monospace, `work-` in
   rust, `state` in ink, top of the sidebar. `ws` is the CLI and the menu-bar title. Bundle id
   `com.samiesmilz.workstate`; the app adopts the work-station and wt-manager settings once, and
   `make install` retires both older installs, turning the daemon back on if it was on. `wt-manager`
   stays a CLI alias. Data folders keep the `wt-manager` name on purpose, so no rename moves data.
2. **Decided (owner, 2026-12-10): tmux** is the process host, on its own `-L work-state`
   socket. Built in M4.
3. **Decided (owner, 2026-12-10): no embedded terminal for now.** Sessions open in the owner's own
   terminal app (`ws task open`, the app's "Open terminal"); an embedded view is not planned for
   M4–M6.
4. **Inbox sources beyond GitHub** (issue trackers like Asana/Linear): now, later, or never. The
   architecture treats them as pluggable sources; none is needed for M0–M6.
5. **Decided (owner, 2026-12-15): full agent control.** Observe and reply, and also launch with a
   brief, stop, queue, and cap concurrent agents and cost. Built in M5.

## Not doing

- A code editor. The editor you use stays your editor; the workstation opens it at the right place.
- A hosted backend, team features or sync. Local-first; a teammate's view is GitHub.
- Replacing git porcelain. Commit, rebase and stage stay in the terminal and editor.
- Auto-deleting anything, ever. Merged and reviewed checkouts are *offered*.
