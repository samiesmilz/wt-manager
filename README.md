<div align="center">

# work-state

*Formerly wt-manager. The CLI is `ws`; `wt-manager` still works as an alias, and settings, caches and kept files stay where they were.*

**Too many worktrees. Too much disk. One clear next step.**

A native macOS menu-bar companion for developers working across Git branches, projects, and coding agents.

[Install](#install) · [How it works](#your-first-five-minutes) · [Safety](#cleanup-with-a-review-first) · [CLI](#the-same-tool-in-your-terminal)

![work-state overview with example projects](docs/images/overview.png)

</div>

A Git worktree is another checkout of a repository, with its own files and branch. It makes parallel work easy. It also makes it easy to forget a finished branch, leave a dependency folder behind, or lose track of work that exists only on your laptop.

work-state answers three questions:

- **What needs me?** See active work, review requests, failing checks, forgotten branches, and finished checkouts.
- **Where did my space go?** Measure checkout sizes, find rebuildable output, and watch disk usage change between full scans.
- **What can I safely clean?** Review the exact paths first. Keep work at risk in place. Preserve protected files before removing eligible worktrees.

No hosted account. No subscription. A Python standard-library engine, a native SwiftUI app, and a pixel companion that lives in your menu bar.

## Install

### Download the app — Apple Silicon

1. Download `wt-manager-macos-arm64.zip` from the [latest release](https://github.com/samiesmilz/wt-manager/releases/latest).
2. Unzip it and move **work-state.app** into **Applications**.
3. Open the app. Choose the folders containing your repositories.

You need **macOS 13 or later**, **Git**, and **Python 3.9 or later**. The app looks for Python in the standard Apple and Homebrew locations. It does not bundle a Python runtime. GitHub pull-request enrichment is optional and requires the [GitHub CLI](https://cli.github.com/) signed into accounts that can read your repositories.

This initial release is **ad-hoc signed, not Apple notarized**. macOS may ask you to approve opening it in System Settings → Privacy & Security. If you prefer building the code yourself, use the source installation below. Intel Macs can build from source; the downloadable binary is for Apple Silicon.

The downloaded app starts when you open it. To launch it at login, add it in System Settings → General → Login Items. Source installation can configure this for you.

### Build from source

Install Xcode Command Line Tools (or Xcode with a Swift 5.9+ toolchain), Git, and Python 3.9+. Then:

```sh
git clone https://github.com/samiesmilz/wt-manager.git
cd wt-manager
make install
```

This builds the app, installs it into `/Applications`, links the CLI at `~/.local/bin/ws`, and registers a login item. Add `~/.local/bin` to your shell's `PATH` if it is not already there.

To install without launching at login:

```sh
LOGIN=0 make install
```

The app and CLI share the engine inside the installed bundle, so they use the same safety rules.

## Your first five minutes

1. **Choose watched folders.** Select a parent such as `~/dev`. work-state searches up to three directory levels deep for repositories.
2. **Read the Folders page.** Every worktree folder, its size, and one verdict: safe to delete, in progress, unsaved work, or kept. The header says how much you could free. The first full scan can take a few minutes; counts appear first and disk measurement runs behind them.
3. **Pick a cleanup.** **Clean caches** removes rebuildable output in every checkout, main ones included. **Delete N safe** removes every folder that loses nothing. Each row has its own **clean** link and delete button.
4. **Review cleanup.** Read the exact paths and preservation details. Nothing is deleted during the preview.
5. **Confirm deliberately.** Only confirmed completions earn reclaimed-space credit. Results remain available after the modal closes.

The sidebar holds the filters: **Show** narrows the list to one verdict, and **Made by** to the tool that created the folder (Claude Code, Codex, or by hand). A folder a coding agent has locked reads **Agent running** and is left alone until the session ends. **Kept files** lists what was set aside before deletions, with restore, reveal and an optional expiry. **Locations** lists every place your worktree folders live, biggest first, with its size, verdicts and caches; open one to see only its folders. Empty locations left behind count as safe to delete. Search by folder, branch or repo name, click a row to open its details (the commits that exist only here, its base and pull request), and hand work off to Terminal or Finder. **Mascots** shows the whole cast, large and animated, with the coat, your own picture and the desktop companion's settings; clicking the character in the header opens it too.

Folders answers what can go. It replaced the old status lists (All worktrees, Needs you, In flight, With others, Forgotten, Finished), which sorted the same worktrees by branch history and left "is it safe to delete?" to you.

## The window: tasks, focus, inspector

The window opens on the **Inbox**. On the left, your tasks, grouped In progress, Reviewing and Done, each with its state (`?` waiting on you, `●` working, `◐` your review, `✓` finished); under them Running, Clean up and Kept files. Click a task for its focus: Agent (reply, stop), Diff (commits and files against base, one file's patch), Checks (your failures apart from repo-wide ones, Create PR and Merge), Servers, Timeline and Terminal, which opens the task's tmux session in your own terminal app and shows the server log read-only. The Inspector on the right lists the branch, base, PR, port, env files, disk and the engine's verdict in its own words. Drag the dividers to resize; the widths are kept.

Press **⌘K** for tasks, actions and repos: "stop 3001", "review 812", "clean safe", "land checkout", "new task Fix the footer". Anything that pushes, opens a PR, merges, cleans up, stops or starts asks first in a sheet. Live updates come from the daemon; without it the window refreshes on its own and says "daemon off".

## Cleanup with a review first

work-state has two different actions:

| Action | What changes | What stays |
|---|---|---|
| **Clean build output** | Recognized rebuildable folders such as dependency/build output | The checkout, environment files, keys, and unrecognized files |
| **Remove eligible worktrees** | Finished, eligible extra checkouts via `git worktree remove` | Work at risk; verified copies of protected local files |
| **Delete folders** (the Folders section) | Any extra checkout whose work is all on a remote, finished or not | The branch itself, work at risk, and protected local files |

**Folders** shows every worktree as what it is on disk: a folder, grouped by where it lives, with one verdict each. A folder is *safe to delete* when deleting it loses nothing: its PR merged, or its branch is on GitHub. It is *in progress* when it has an open PR or was worked on this week, and has *unsaved work* when commits or edits exist only on this Mac. **Clear everything safe** is the start-of-sprint cleanup people do by hand in Finder, with the check in front of it. `git worktree remove` keeps the branch, so an unmerged branch on GitHub survives its folder. Tick several folders to delete them together. A folder with unsaved work can still go when you are done with it ("delete anyway"): its edits are saved as a patch, its commits stay on their branch or are bundled when they are on none, and the preview names anything that is deleted outright. From the terminal: `ws reap --folders`, plus `--discard-work` to delete anyway.

Removal checks local changes, unpushed work, base resolution, locks, submodules, and unknown-file size. Primary/base checkouts are kept. Protected ignored files, such as environment files, are copied to `~/.local/share/wt-manager/kept/` and verified byte for byte before removal. Recognized output containing protected descendants preserves those descendants without archiving the whole build folder. Truly unclassified data over the backup limit (100 MB) blocks removal.

The preview and confirmation are bound to the same reviewed set. If that set changes, the operation asks for another review. Execution can still refuse if permissions, files, or Git state change. A Git warning about skipped directories, or a failed status command, blocks cleanup/removal for that checkout and is shown in the preview; overrides do not bypass an incomplete inventory. Partial results list only confirmed completions and show what failed.

**Deletion is consequential.** Preserved local files are not a full checkout backup. Read the preview and keep your own backups. Rebuildable output must be installed or built again.

## A little celebration

A successful cleanup in the app triggers a short burst of pixel sparks, and the result banner shows how much you have freed in all. Turn effects off in **Mascots → Celebrate a cleanup**. macOS **Reduce Motion** disables the particle burst and mascot motion; readable completion feedback stays.

## Merge messages

After work-state has observed a PR open, a later verified merge produces a mascot speech message. It appears in the window, or beside the floating companion when the window is closed. **Review checkout** opens the engine's safety preview; merging a PR never automatically deletes files. New local commits, protected files, locked worktrees and unreadable folders can still prevent removal. Occupied disk space is labelled separately from safely reclaimable space.

The first scan quietly establishes a baseline. Messages and dismissals persist locally, partial scans preserve known state, and duplicate checkouts do not duplicate alerts. Turn them off using **Mascots → Tell me when a pull request merges**. PR reads use your existing `gh` session and short local caches; detection follows periodic refreshes, rather than real-time GitHub push events.


## Meet the pixel crew

Detailed companions have **32×32 drawings**, shown at **64×64pt** on the desktop. The menu bar shows the same character: each 22px icon is computed from the desktop drawing, so the two cannot differ. Wity and Nipper are already 22px wide and are used as they are.

You can also let the floating companion take slow, short screen strolls from **Mascots → Let it wander now and then**. This is off by default. Moving companions use separate side profiles, facing their direction of travel, then turn back to their front portraits when resting. Their gaits suit their shapes: the rabbit hops with a planted back foot, the crab scuttles, Bork trots on diagonal pairs, Chomp stomps on thick legs with its head landing a beat late, and the little machines lift each foot ahead before landing. Mallow rolls. Walking keeps each character’s portrait scale and foot baseline, with a brief blend when turning into or out of its profile. Coco stays rooted: a gust sways its fronds and trunk while its base and sand never move. The companion pauses between mostly horizontal walks, then returns to the position you chose at the same gentle pace. Clicking or dragging stops it at once. The first stroll starts a few seconds after enabling wandering, whether the work-state window is open or closed. Wandering pauses during cleanup and while macOS Reduce Motion is enabled. Unread PR messages stay still and readable without stopping the mascot. The body advances with each alternating walking pose and hides its status arrow while walking. The pose clock runs only during travel.

![Side-profile walking poses: Wity, Nipper, Byte, Cooper, Pip, Flurry, Mallow, Bop, Bork and Chomp](docs/images/walking.gif)

![Detailed pixel companions and simplified menu-bar mascots](docs/images/mascots.png)

| Companion | Personality |
|---|---|
| **Wity** | The original cat, with a plume and status collar; walks on all fours |
| **Nipper** | A crab with snapping claws and tiny legs |
| **Byte** | An original slate robot with a visor, scanning signal lights, and a small smile |
| **Cooper** | A cock in profile: red comb and wattles, a dark sickle tail, sturdy yellow legs |
| **Pip** | A fluffy bunny with tall ears, round cheeks, a white chest and a cotton tail |
| **Flurry** | A snowman with a top hat, waving twig hand, carrot nose, and fluttering scarf |
| **Coco** | A palm tree with swaying fronds and coconuts |
| **Mallow** | A limbless pearl orb with slanted eyes and a rolling highlight |
| **Bop** | A red antenna character with rounded side arms, short feet and a wave |
| **Bork** | A snow-white puppy with floppy ears, a red bandana, and one proud tooth |
| **Chomp** | A tiny rex with vacant eyes, angry brows, and arms that miss its mouth |

### The disk balloon

The floating character holds a balloon showing **how much work-state could free**: the whole of every folder that is safe to delete, plus the rebuildable caches (`node_modules`, `.build` and the like) inside everything else. Main checkouts and blocked removals count only their caches, because cleaning up cannot remove them.

- **Colour** is green below 5 GB, yellow to 20 GB, and orange above. When the disk is more than 90% full, it steps up one colour. A colour only falls back once the figure is half a gigabyte below the boundary, so it does not flicker.
- **Size** grows in three steps with the amount; urgency changes the colour, not the size.
- **Growth** shows as a brief "+0.6 GB" tag each time the figure crosses a half-gigabyte step. A new worktree is measured as soon as it appears instead of waiting for the hourly measure. After a cleanup the balloon shrinks and shows what was freed.
- **Motion:** the character holds the string in its hand (Bork ties it to his bandana, Mallow to its side). A breeze swings the balloon from out at the side to almost overhead, and the character glances up when it passes. Setting off swings it back, and stopping makes it overshoot. In orange, it tugs restlessly. With nothing left to free, the character lets go and it floats away. Reduce Motion holds it still at its resting lean.
- **Clicking** the balloon opens the window, whose header shows the same number beside the actions that free it. Only the character and its balloon take clicks; the rest of the floating window lets them through.

Before anything has been measured the balloon is grey with "…", and grey with "?" if nothing could be measured.

The character is decoration. In the window, its framed status badge is the instrument; on the desktop, the balloon replaces it, and the menu bar keeps the mood. Every badge uses the same size, colour field, high-contrast borders, and distinct glyph for each of eight moods. The larger signal stays readable on light and dark backgrounds, and changing character does not change its meaning. Characters share a baseline, while Byte now has a compact body and a lighter slate coat. Coco's coconuts no longer cover its expression.

![Framed mood signals used on larger mascots](docs/images/signals.png)

Each companion has its own idle gesture: Byte scans its signal lights, Cooper nods and alternates toe lifts, Pip flops its ears, Flurry waves and flutters its scarf, and Coco changes its frond shapes in the breeze. Cooper keeps one foot grounded while stepping; the other companions keep their bodies planted. Reduce Motion freezes the gestures.

![Individual idle gestures: signal lights, pecks, ear folds, scarf and twig wave, and palm fronds](docs/images/motions.gif)

Choose a character with **one click on its portrait beneath the window headline**. The selected portrait is highlighted. Clicking the large header mascot cycles to the next character. Coats are available in **Appearance**. You can also use your own picture, reduced to the same pixel grid and stored locally.

![Cooper, Pip and the small menu icons](docs/images/cooper-pip.gif)

**The menu-bar mascot stays clean, without the arrow/status badge; the attention count still appears beside it.** Full status badges remain on the window's mascot, and the menu-bar tooltip explains current status. The floating character carries the disk balloon instead.

**Click the desktop or menu-bar mascot to open work-state immediately.** Right-click either mascot for less frequent actions, including Quit. The compact floating desktop mascot is shown by default. Drag it anywhere without opening the window; its position survives restarting the app. Right-click the large header mascot for coat, update and Quit actions. Hide/show the desktop companion using **Mascots → Show it on the desktop** or its right-click menu. **Reset mascot position** brings it back if needed. It stays available when you close the main window and follows your Mac's Spaces. Saved positions are recovered onto a connected display when the display layout changes.

The menu-bar mascot also offers Open window, Refresh, Watched folders, updates, and Quit. Quit is unavailable while a destructive operation is running. Closing the window leaves the menu-bar companion running; quitting stops the app until you open it again or the next configured login launch.

## Updates

Automatic update checks are **off by default**. Enable **Appearance → Check updates automatically** to check this repository's latest stable GitHub release at launch and then no more than once a day after a successful check. An existing explicitly saved preference is retained. A new version appears in a dismissible banner with a link to the release and installation instructions. You can always check manually from either mascot menu or Appearance.

Updates are **announced, not silently installed**. To update a downloaded app, quit work-state and replace it with the new download. For a source install, update your checkout and run `make install` again. Settings and local reward history survive replacement.

Turn automatic checks off in **Appearance → Check updates automatically**. Checks contact GitHub's public release API without an authentication token or repository data. GitHub receives ordinary network metadata such as your IP address and the installed app version. Offline or failed checks are shown honestly when requested manually; they do not erase a previously discovered update.

## What is running

**Running** lists every dev server listening on this Mac, under the worktree it was started in: its port, its command, and the folder inside the worktree (`apps/web`) it runs from. **Open** opens `http://localhost:<port>`; **Stop** names every process it will signal and asks first. Each worktree also shows how far behind its base it is, as of the last fetch (the app does not fetch to find out), and which app folders have their env files. A file the main checkout has and the worktree lacks is marked **missing**, which is the usual reason a fresh worktree's server starts and then fails every request.

Stop is deliberate about what it touches:

- It sends SIGTERM to the listener and to the runners that would restart it (`pnpm`, `npm`, a one-command `sh -c`), walking up only while each parent sits inside the same worktree. The shell you are typing into, your editor and a coding agent are never signalled.
- A process id is not trusted on its own. The engine re-reads the process and refuses unless its command and start time are the ones the page showed, and its working directory is inside a worktree.
- One that ignores the request is reported as still running. **Force stop** (SIGKILL) is a second, separate confirmation.
- A coding agent's own port is listed and has no Stop. Listeners outside every worktree (apps, system services, databases) are listed under **Not in a worktree** so a port clash can be explained, and cannot be stopped from here.

The page checks every few seconds while it is on screen and not otherwise, on its own channel, so it never waits behind a scan or a disk measurement.

## Design compare

**Design compare** puts a design image beside the page your dev server is really serving. Pick a running server and a path, pick a width (390, 600, 900 or 1440), and **Capture**: the page is loaded from `localhost` in a hidden web view at that width and photographed top to bottom. Drop, paste or choose the design image. Then look at the two **side by side**, drag a **slider** across them, lay the design over the page as an **overlay** with adjustable opacity, or see the **difference** (black where they agree).

Both images are scaled to the same width before they are compared; when their proportions differ, the page says by how much instead of stretching either one. Each pair is kept per worktree, path and width, so coming back to a page shows its last design and capture.

- Capture needs no Screen Recording permission: it is the app's own web view, not a picture of your screen.
- A page behind a login is captured as whoever is signed in. **Sign in…** opens the same page in a window so you can do that yourself; the capture never fills in a form.
- Only local images are used as designs. There is no design-tool integration and no network call.
- A capture is at most 12,000pt tall, and a page shorter than 900pt is captured at 900pt, the height of the view it was loaded in.

**Simulator or device** compares a design with a phone screen instead: pick a booted iOS simulator or a connected Android device, name the screen it is showing (`checkout`, `settings`) so each screen keeps its own design, and Capture. The screen comes from `xcrun simctl io … screenshot` or `adb exec-out screencap`, so this needs no Screen Recording permission either. An Android device has to be authorised for debugging; one that is `unauthorized` or `offline` is not listed.

## The same tool in your terminal

For a source installation, the CLI is linked automatically. For a downloaded app, optionally link its embedded engine:

```sh
mkdir -p "$HOME/.local/bin"
ln -sf /Applications/work-state.app/Contents/Resources/engine/wtmanager.py "$HOME/.local/bin/ws"
```

Add `~/.local/bin` to your `PATH`, then:

```sh
ws                            # work across watched repositories
ws --all                      # include finished and primary checkouts
ws --here                     # just the current repository
ws size                       # measure checkout and rebuildable sizes
ws doctor                     # explain base resolution and forge access
ws --json                     # machine-readable inventory
ws clean                      # preview rebuildable-output cleanup
ws reap                       # preview eligible worktree removal
ws ports                      # dev servers listening now, by worktree
```

From a source checkout, see what fills the whole Mac, not only your repositories. It takes about a minute, and it only reports:

```sh
python3 wsspace.py            # biggest users, what grew, what is usually safe to clear
python3 wsspace.py --all      # every place, however small
```

Sizes marked `*` may count shared (cloned) files more than once, so none of them is a promise of what deleting would give back.

Explicitly act on a checkout after reviewing it:

```sh
ws clean --path /path/to/worktree --yes
ws reap --path /path/to/worktree --yes
```

Stop one server that `ports` listed. The start time and command are part of the request, so a pid that has since been reused is refused:

```sh
ws ports --json
ws stop --pid 4101 --started "Fri Nov 20 09:14:02 2026" --command node
```

For scripts, bind confirmation to the preview hash with `--json` and `--plan HASH`. Read `ws --help`, `ws clean --help`, and `ws reap --help` for the complete options, including advanced overrides. The app uses the conservative defaults.

Start a task: one command from intent to a ready checkout. It shows the plan, then makes the branch and worktree (where the repo's worktrees already live), links the main checkout's env files by name, runs the install step, leases a port nothing else holds, and with `--serve` starts the dev server on it:

```sh
ws task new "Guest checkout keeps the address"     # a title: a new feat/ branch from the base
ws task new '#388'                                  # an issue: fix/388-…; a PR number: its head
ws task new feat/search-fuzzy --serve               # an existing branch, server on $PORT
ws task new acme/web#812 --dry-run                  # the plan only
ws task ls                                          # tasks, their ports, servers and sessions
ws task attach search-fuzzy                         # join its tmux session here (server window: add `server`)
ws task open search-fuzzy                           # the same, in a new Terminal window
ws task logs search-fuzzy -f                        # the dev server's output
ws task sh search-fuzzy -- pnpm test                # a command in a new window of the session
ws task done guest-checkout-keeps-the-address       # stop its server, free its port, end its session, show the delete review
```

Each task's shell and dev server live in a tmux session (`ws-<task>`) on a tmux server of their own, `tmux -L work-state`, never the one your own `tmux` uses. Quitting the app or restarting the daemon leaves them running; attach from any terminal or over SSH. `done` keeps a session that is still running something other than a shell prompt and says which window (`--kill-session` ends it anyway). Without tmux (`brew install tmux`) a task still starts, without a session, and `--serve` is refused rather than run unmanaged. In the app, a task's card on the Running page has **Open terminal** (in the terminal chosen in Settings; apps other than Terminal fall back to Terminal, and say so) and **Logs**.

### Agents and the inbox

```sh
ws hooks install                                    # show the diff for Claude Code and Codex hooks
ws hooks install --yes                              # write it (a backup is kept beside each file)
ws task new "Fix flaky test" --agent claude --brief "find and fix the flaky checkout test"
ws agent ls                                         # runs, their state and cost
ws agent reply fix-flaky-test "yes, go ahead"       # type into the live session
ws agent stop fix-flaky-test --yes                  # shows what it stops first without --yes
ws inbox                                            # what needs you, most urgent first
ws config --agent-max-running 2 --agent-cost-cap-day 20
```

The agents tell work-state what they are doing through their own hooks (Claude Code's `settings.json` hooks, Codex's `notify`); nothing reads their screens. `ws hooks install` adds its own entries and never changes yours, and `uninstall` removes only those. An agent started with `--agent … --brief` runs in the task's tmux session, so replies and stop are checked against the process that was started. Beyond `agent_max_running`, runs queue and start oldest first. Cost is read from Claude's transcript; when it cannot be priced it says "cost unknown". A cost cap marks a run or holds the queue; it never kills an agent.

`ws inbox` ranks: agents waiting for you, agents that failed or hit a cap, your PRs with real failures or changes requested, reviews back or requested, finished agent work, what can be cleaned up, PRs that could not be checked, and stale servers. The app's **Inbox** page shows the same list, with a reply field for an agent that asked, and the menu-bar count is the number of items that need you.

```sh
ws task timeline checkout-v2          # what happened to a task, newest first
ws task diff checkout-v2              # commits and files against base, read-only
ws task diff checkout-v2 --file src/checkout.js
```

### Land: from commits to a merged PR

```sh
ws land fix-flaky-test                  # each step shown, nothing done: push, PR draft, checks, merge
ws land fix-flaky-test --yes            # push and open the PR, then stop: its checks start now
ws task checks fix-flaky-test           # your failures vs repo-wide ones, review, mergeability
ws land fix-flaky-test                  # once green: shows exactly what would merge, and its commit
ws land fix-flaky-test --yes --sha 3f2c9a1b7d4e   # merge that commit, then the cleanup review
ws task pr fix-flaky-test [--draft] [--yes]       # or step by step
ws task merge fix-flaky-test [--squash|--merge|--rebase] [--yes]
```

Push is the ordinary `ws push`. The PR's title is the task's (the issue's, when it came from one), and its body is drafted from what is recorded: the commits since base, the issue it closes, and the last message an agent left on the task. A PR already open for the branch is adopted, not duplicated. A check that fails on most of the repo's open PRs is shown as repo-wide and never blocks you. Merge happens only when checks are green apart from those, required reviews are in and GitHub says it can merge, and always as `gh pr merge --match-head-commit <sha>` with the commit whose checks were shown: anything pushed after that is refused by GitHub. The method is the repo's default unless you pick an allowed one. No auto-merge, no `--admin`. After the merge you get the folder's delete review, and nothing is deleted. `gh` acts as whichever account it uses for that host; if that fails for auth, the message names the account and the `gh auth switch` to run. work-state never switches it.

In the app, a task's folder shows its PR line (checks, review, what blocks it) with **Create PR** and **Merge**. Each opens a sheet that shows exactly what will be sent (the drafted PR, or the PR, commit and method), and neither is the sheet's default button. After a merge the delete review opens. The daemon re-reads open task PRs on its clock and sends `pr.changed`. A task PR with a failure of its own, changes requested or a conflict is a rank-3 inbox item.

`done` deletes nothing: it prints the engine's own review for that folder and the `ws reap --folders --path … --yes` that would remove it. A repo can commit a `.wt.toml` (every key optional; absent means detected from lockfiles and `package.json`):

```toml
bootstrap   = "pnpm install --frozen-lockfile"   # or a list; else .wt/bootstrap, else detected
dev         = "pnpm dev"                          # what --serve runs, with $PORT set
ports       = "3100-3199"                         # the range leases come from (default 3100-3199)
env         = [".env.local", "apps/web/.env"]     # files to link; default: every env file the main checkout has
rebuildable = ["node_modules", ".next"]           # folders that rebuild themselves
```

Optional live updates: a background service that refreshes on its own and pushes changes to the app. Nothing needs it; with it off the app and `ws` run the engine themselves.

```sh
make daemon-on                # run it under launchd (make daemon-off to remove)
ws daemon status              # is one running
```

Configure folders and bases:

```sh
ws config --init
ws config --roots ~/dev --roots ~/projects
ws config --clear-cache
```

## What is read, stored, and sent

- **Git repositories:** local refs, status, worktree metadata, and directory sizes. work-state performs `git fetch` only when you turn on **Check the remote first** in Settings (or pass `reap --fetch`), and then once per repo, capped at a few seconds, before a delete review. It changes no branch's history; with **Delete its branch too** on, a branch that merged or has no commit of its own is deleted with its folder, and the review names it first.
- **GitHub PRs:** optional queries through `gh`. Multiple signed-in accounts are tried per repository without changing your active CLI account. Without `gh`, local Git inventory still works. `ws task pr` and `ws task merge` (and `ws land`, and the app's Create PR and Merge) are the only writes, each after you confirm, as the account `gh` itself uses for the host.
- **Update checks:** the public release endpoint for this project. No scanned paths, branch names, disk measurements, reward data, or PR data are included in update requests.
- **Running processes:** the Running page reads which of your processes are listening on a TCP port, their working directories, start times and parent processes, with `lsof` and `ps`. It reads the *names* of env files (`.env`, `.env.local`, `.env.development*`) to say whether they are present, and never opens one. Nothing is signalled until you confirm a Stop.
- **Local pages:** Design compare loads `http://localhost:<port>` pages in a web view inside the app, hidden for a capture and visible for **Sign in…**. It keeps that web view's cookies so a sign-in lasts, and loads nothing you did not point it at.
- **Simulators and devices:** in Design compare's device mode, `xcrun simctl` and `adb` are asked which simulators are booted and which devices are connected, and for one screenshot when you press Capture.
- **Design images and captures:** copied into Application Support (`wt-manager/compare/`) and never sent anywhere.
- **Tasks:** `ws task new` runs `git fetch` for that one repo, creates a branch and a worktree, and runs the install command your `.wt.toml` names or your lockfile implies, in that worktree. Env files are *symlinked* from the main checkout by name; their contents are never read or copied. Tasks, their timeline, port leases and the last read of each task's PR are kept in `~/.local/share/wt-manager/ws.db`. With `gh`, an issue's or PR's title and head are looked up as for PR status.
- **Local settings:** watched folders/base pins under `~/.config/wt-manager/`; caches under `~/.cache/wt-manager/`; preserved files under `~/.local/share/wt-manager/kept/`; native appearance, rewards, and measurements in app preferences. Custom images live in Application Support.

Counts refresh about every five minutes, disk measurements about hourly. Opening the window catches up on stale counts. Cached sizes can lag changes outside the app; Refresh requests a full measurement. Duplicate/shared repository content means summed checkout estimates are not an exact measure of unique physical bytes.

## Shortcuts and lifecycle

| Shortcut | Action |
|---|---|
| `⌘K` | Tasks, actions and repos |
| `⌘J` | Switch to a task |
| `⌘.` | Stop the focused task's agent or server (asks first) |
| `⌘↩` | Primary action of the selected Inbox item |
| `⌘1`–`⌘6` | Agent, Diff, Checks, Servers, Timeline, Terminal |
| `⌘R` | Refresh and measure disk |
| `⌘F` | Find a checkout |
| `⌘,` | Settings |

From a source checkout:

```sh
make stop         # stop until explicitly started or the next login
make start        # launch again
make login-off    # disable launch at login
make login-on     # enable launch at login
make uninstall    # remove app, CLI link, and login item
```

Uninstall intentionally leaves settings, caches, reward history, and preserved files. Backups are yours to retain or remove. `ws config --clear-cache` only clears the engine's caches.

## Development

```sh
python3 -m unittest -q test_wtmanager
swift test --package-path app
make bundle
make snapshots
```

`make snapshots` draws Running and Design compare from `docs/running-envelope.json` and two fixture images, never from this machine's ports or a live page. Two checks cover what that cannot, against a server you start yourself inside a worktree:

```sh
app/.build/debug/WTManager --check-stop 8765                         # read it, stop it, see it gone
app/.build/debug/WTManager --check-capture /tmp/out http://localhost:8765/   # capture at all four widths
app/.build/debug/WTManager --check-devices /tmp/out                          # photograph each booted simulator or device
```

The native render harness covers light/dark appearance, normal/minimum window sizes, setup, every section, safety/refusal states, progress, success, and partial failures. Documentation screenshots use fictional projects. Accessibility support includes named controls, keyboard shortcuts, persistent text results, and Reduce Motion; a complete VoiceOver certification has not been performed.

See [CONTRIBUTING](CONTRIBUTING.md) for development and [RELEASING](RELEASING.md) for publishing a release. Report reproducible bugs through [Issues](https://github.com/samiesmilz/wt-manager/issues). When reporting cleanup problems, redact private paths and file contents.

## License

[MIT](LICENSE). Built by [Samuel Abinsinguza](https://github.com/samiesmilz).
