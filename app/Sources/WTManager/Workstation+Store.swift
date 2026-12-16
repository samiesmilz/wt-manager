import AppKit
import SwiftUI
import WTManagerKit

/// An outward or destructive step, held until the person confirms it. The
/// palette, the shortcuts and the Focus buttons all end here: nothing that
/// pushes, opens a PR, merges, stops or creates runs without one of these
/// (clean up goes through the existing delete review, `PlanSheet`).
struct Confirmation: Identifiable {
    enum Kind {
        case stopServer(RunningServer, worktree: String)
        case stopAgent(AgentStopPlan)
        case push(path: String, branch: String, unpushed: Int)
        case newTask(title: String, repo: String, plan: NewTaskPlan)
        case merge(path: String, plan: MergePlan)
        case createPR(path: String, draft: PRDraft)
    }
    let id = UUID()
    let kind: Kind
}

extension Store {
    // MARK: - reading

    var focusedTask: TaskRow? { focusTask.flatMap { id in tasks.first { $0.id == id } } }

    /// The engine's full scan of the task's folder: verdict, size, ahead/behind.
    func worktree(for t: TaskRow) -> Worktree? {
        guard !t.worktreePath.isEmpty else { return nil }
        return envelope?.worktrees.first { $0.path == t.worktreePath }
    }

    func runningWorktree(for t: TaskRow) -> RunningWorktree? {
        running?.worktrees.first { $0.path == t.worktreePath }
    }

    func runs(for t: TaskRow) -> [AgentRun] { TaskBoard.runs(for: t.id, in: agents.runs) }

    var sections: [TaskBoard.Section] { TaskBoard.sections(tasks, runs: agents.runs) }

    var safeFolderCount: Int {
        folderRows.filter { $0.folder?.verdict == "safe" }.count + emptyLocations.count
    }

    /// Tasks and their agent runs, again. One read at a time; a request that
    /// arrives mid-read runs once more after it, so the last event always lands.
    func refreshWork(diff: Bool = false) {
        if readingWork { pendingWork = true; return }
        readingWork = true
        let group = DispatchGroup()
        var gotTasks: [TaskRow]?
        var gotAgents: AgentList?
        var failure: String?
        group.enter()
        engine.live(["--json", "task", "ls", "--all"]) { result in
            switch result {
            case .success(let data):
                if let rows = try? JSONDecoder().decode([TaskRow].self, from: data) { gotTasks = rows }
                else { failure = "The task list could not be read." }
            case .failure(let e): failure = Store.lastLine(e.localizedDescription)
            }
            group.leave()
        }
        group.enter()
        engine.live(["--json", "agent", "ls"]) { result in
            if case .success(let data) = result { gotAgents = try? JSONDecoder().decode(AgentList.self, from: data) }
            group.leave()
        }
        group.notify(queue: .main) { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.readingWork = false
                if let gotTasks, self.tasks != gotTasks { self.tasks = gotTasks }
                if let gotAgents, self.agents != gotAgents { self.agents = gotAgents }
                if self.tasksError != failure { self.tasksError = failure }
                if !self.tasksLoaded && (gotTasks != nil || failure != nil) { self.tasksLoaded = true }
                if let t = self.focusedTask {
                    self.readTimeline(t.id)
                    if diff || self.focusTab == .diff { self.readDiff(t.id) }
                }
                if self.pendingWork { self.pendingWork = false; self.refreshWork(diff: diff) }
            }
        }
    }

    /// A daemon event about tasks, sessions, agents or PRs. Several arrive
    /// together (a hook writes a row and a timeline entry): wait a beat and
    /// read once.
    func taskEvent(_ name: String) {
        guard ["task.changed", "session.changed", "agent.changed", "pr.changed"].contains(name) else { return }
        workEventTimer?.invalidate()
        let diff = name == "agent.changed"
        workEventTimer = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.refreshWork(diff: diff) }
        }
    }

    func readTimeline(_ id: String) {
        engine.live(["--json", "task", "timeline", id, "-n", "200"]) { [weak self] result in
            guard let self else { return }
            if case .success(let data) = result, let tl = try? JSONDecoder().decode(TaskTimeline.self, from: data),
               self.timelines[id] != tl {
                self.timelines[id] = tl
            }
        }
    }

    func readDiff(_ id: String) {
        engine.live(TaskDiff.arguments(task: id)) { [weak self] result in
            guard let self else { return }
            if case .success(let data) = result, let d = try? JSONDecoder().decode(TaskDiff.self, from: data) {
                if self.diffs[id] != d { self.diffs[id] = d }
                if let f = self.diffFile, self.focusTask == id {
                    if d.files.contains(where: { $0.path == f }) { self.readPatch(id, f) }
                    else { self.diffFile = nil; self.patch = nil }
                }
            }
        }
    }

    func readPatch(_ id: String, _ file: String) {
        diffFile = file
        engine.live(TaskDiff.arguments(task: id, file: file)) { [weak self] result in
            guard let self, self.diffFile == file else { return }
            if case .success(let data) = result, let d = try? JSONDecoder().decode(TaskDiff.self, from: data) {
                self.patch = d
            }
        }
    }

    /// The server window's output, read-only (`ws task logs`). Not a
    /// terminal: decision #3 keeps sessions in the person's own terminal app.
    func readLog(_ id: String) {
        engine.live(["task", "logs", id, "-n", "200"]) { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let data): self.logTail[id] = String(decoding: data, as: UTF8.self)
            case .failure(let e): self.logTail[id] = "(" + Store.lastLine(e.localizedDescription) + ")"
            }
        }
    }

    // MARK: - focus

    func focus(_ id: String, tab: FocusTab? = nil) {
        page = .task
        if focusTask != id { diffFile = nil; patch = nil; agentNote = nil }
        focusTask = id
        if let tab { focusTab = tab }
        guard let t = focusedTask else { refreshWork(); return }
        readTimeline(id)
        readDiff(id)
        if !t.worktreePath.isEmpty { readLand(t.worktreePath) }
        if focusTab == .terminal { readLog(id) }
        refreshRunning()
    }

    func select(tab: FocusTab) {
        focusTab = tab
        guard let t = focusedTask else { return }
        switch tab {
        case .diff: readDiff(t.id)
        case .timeline: readTimeline(t.id)
        case .terminal: readLog(t.id)
        case .checks: if !t.worktreePath.isEmpty { readLand(t.worktreePath) }
        case .servers: refreshRunning()
        case .agent: break
        }
    }

    // MARK: - acting on a task

    func openTerminal(task id: String, window: String? = nil) {
        workNote = nil
        var args = ["--json", "task", "open", id]
        if let window { args.append(window) }
        args += ["--terminal", terminalApp]
        engine.live(args) { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let data):
                if let r = try? JSONDecoder().decode(TaskOpenResult.self, from: data) {
                    self.workNote = r.ok ? (r.note.isEmpty ? nil : r.note + ".") : "Could not open a terminal: " + r.error
                }
            case .failure(let e): self.workNote = Store.lastLine(e.localizedDescription)
            }
        }
    }

    func reply(run: AgentRun, _ text: String, done: @escaping (Bool) -> Void) {
        let words = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !words.isEmpty, !agentBusy.contains(run.id) else { done(false); return }
        agentBusy.insert(run.id)
        agentNote = nil
        engine.live(["--json", "agent", "reply", run.id, words]) { [weak self] result in
            guard let self else { return }
            self.agentBusy.remove(run.id)
            var ok = false
            switch result {
            case .success(let data):
                let o = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
                ok = (o["status"] as? String) == "sent"
                self.agentNote = ok ? "Sent to \(run.displayName)."
                    : "Not sent: " + ((o["reason"] as? String) ?? (o["status"] as? String) ?? "unknown")
            case .failure(let e): self.agentNote = "Not sent: " + Store.lastLine(e.localizedDescription)
            }
            done(ok)
            self.refreshWork()
        }
    }

    /// Ask the engine what a stop would do; the sheet shows its answer.
    func askStopAgent(_ run: String) {
        agentNote = nil
        engine.live(AgentStopPlan.previewArguments(run: run)) { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let data):
                guard let plan = try? JSONDecoder().decode(AgentStopPlan.self, from: data) else {
                    self.agentNote = "The engine's answer could not be read."; return
                }
                if plan.confirmable { self.confirmation = Confirmation(kind: .stopAgent(plan)) }
                else if plan.status == "cancelled" { self.agentNote = "Queued run cancelled."; self.refreshWork() }
                else { self.agentNote = "Not stopped: " + (plan.reason.isEmpty ? plan.status : plan.reason) }
            case .failure(let e): self.agentNote = Store.lastLine(e.localizedDescription)
            }
        }
    }

    func askStopServer(pid: Int, started: String) {
        for wt in running?.worktrees ?? [] {
            if let s = wt.servers.first(where: { $0.pid == pid && $0.started == started }) {
                confirmation = Confirmation(kind: .stopServer(s, worktree: wt.name))
                return
            }
        }
        workNote = "That server is no longer running."
        refreshRunning()
    }

    /// ⌘.: the focused task's agent, else its server. Always confirmed.
    func stopFocused() {
        guard page == .task, let t = focusedTask else { NSSound.beep(); return }
        if let run = runs(for: t).first(where: \.canStop) { askStopAgent(run.id); return }
        if let s = runningWorktree(for: t)?.servers.first(where: \.stoppable) {
            confirmation = Confirmation(kind: .stopServer(s, worktree: t.name)); return
        }
        workNote = "Nothing of \(t.name)'s is running that could be stopped here."
    }

    /// Land, one confirmed step at a time: push, else open the PR, else merge
    /// when the engine says ready. Otherwise the Checks tab says why not.
    func askLand(_ id: String) {
        guard let t = tasks.first(where: { $0.id == id }), !t.worktreePath.isEmpty else { return }
        focus(id, tab: .checks)
        let path = t.worktreePath
        engine.live(LandStatus.checksArguments(path: path)) { [weak self] result in
            guard let self else { return }
            guard case .success(let data) = result, let s = try? JSONDecoder().decode(LandStatus.self, from: data) else {
                self.workNote = "Could not read the PR's state; nothing was done."; return
            }
            if s.noPR && (!s.onRemote || (s.unpushed ?? 0) > 0) {
                self.confirmation = Confirmation(kind: .push(path: path, branch: t.branch, unpushed: s.unpushed ?? 0))
            } else if s.canOpenPR {
                self.draftPR(path) { d in if let d, d.status == "dry_run" { self.confirmation = Confirmation(kind: .createPR(path: path, draft: d)) } }
            } else if s.canMerge {
                self.planMerge(path) { p in if let p, p.confirmable { self.confirmation = Confirmation(kind: .merge(path: path, plan: p)) } }
            } else {
                self.workNote = "Nothing to land yet: " + s.line
            }
        }
    }

    func askCreatePR(_ path: String) {
        draftPR(path) { [weak self] d in
            if let d, d.status == "dry_run" { self?.confirmation = Confirmation(kind: .createPR(path: path, draft: d)) }
        }
    }

    func askMerge(_ path: String) {
        planMerge(path) { [weak self] p in
            if let p, p.confirmable { self?.confirmation = Confirmation(kind: .merge(path: path, plan: p)) }
        }
    }

    /// The repo a new task goes in: the focused task's, else the first main checkout.
    var newTaskRepo: String? {
        if let t = focusedTask, !t.worktreePath.isEmpty { return t.worktreePath }
        return envelope?.worktrees.first(where: \.primary)?.path
    }

    var repoCheckouts: [(name: String, path: String)] {
        var seen = Set<String>()
        return (envelope?.worktrees ?? []).filter(\.primary).compactMap { w in
            seen.insert(w.repo).inserted ? (w.repo, w.path) : nil
        }
    }

    func askNewTask(_ title: String, repo: String? = nil) {
        guard let repo = repo ?? newTaskRepo else {
            workNote = "No repository to start a task in yet."; return
        }
        workNote = "Planning “\(title)”…"
        engine.live(NewTaskPlan.previewArguments(title: title, repo: repo), timeout: 90) { [weak self] result in
            guard let self else { return }
            self.workNote = nil
            switch result {
            case .success(let data):
                if let plan = try? JSONDecoder().decode(NewTaskPlan.self, from: data) {
                    self.confirmation = Confirmation(kind: .newTask(title: title, repo: repo, plan: plan))
                } else {
                    self.workNote = "Not planned: " + Store.lastLine(String(decoding: data, as: UTF8.self))
                }
            case .failure(let e): self.workNote = "Not planned: " + Store.lastLine(e.localizedDescription)
            }
        }
    }

    /// The confirmed step, run. Only ever called from a confirm sheet's button.
    func confirm(_ c: Confirmation) {
        confirmation = nil
        switch c.kind {
        case .stopServer(let server, _):
            stop(server)
        case .stopAgent(let plan):
            agentBusy.insert(plan.run)
            engine.live(plan.commitArguments()) { [weak self] result in
                guard let self else { return }
                self.agentBusy.remove(plan.run)
                if case .success(let data) = result, let r = try? JSONDecoder().decode(AgentStopPlan.self, from: data) {
                    self.agentNote = r.status == "stopped" ? "\(plan.tool) stopped." : "\(r.status): \(r.reason)"
                } else if case .failure(let e) = result {
                    self.agentNote = Store.lastLine(e.localizedDescription)
                }
                self.refreshWork()
            }
        case .push(let path, _, _):
            runCommand(["push", "--path", path, "--yes"])
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in self?.readLand(path) }
        case .createPR(let path, _):
            openPR(path)
        case .merge(let path, let plan):
            merge(path, plan)
        case .newTask(let title, let repo, _):
            confirmBusy = true
            workNote = "Starting “\(title)”…"
            engine.live(NewTaskPlan.commitArguments(title: title, repo: repo), timeout: 600) { [weak self] result in
                guard let self else { return }
                self.confirmBusy = false
                switch result {
                case .success(let data):
                    let o = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
                    let id = ((o["task"] as? [String: Any])?["id"] as? String) ?? (o["task"] as? String)
                    self.workNote = id.map { "Started \($0)." } ?? "Started."
                    self.refreshWork()
                    if let id { DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { self.focus(id) } }
                case .failure(let e): self.workNote = "Not started: " + Store.lastLine(e.localizedDescription)
                }
            }
        }
    }

    // MARK: - ⌘K

    var paletteItems: [PaletteItem] {
        PaletteIndex.build(tasks: tasks, runs: agents.runs, inbox: inbox.items,
                           running: running?.worktrees ?? [],
                           repos: Array(Set((envelope?.worktrees ?? []).map(\.repo))).filter { !$0.isEmpty })
    }

    var paletteResults: [PaletteItem] {
        PaletteIndex.results(paletteQuery, paletteItems, tasksOnly: paletteTasksOnly)
    }

    func openPalette(tasksOnly: Bool = false) {
        paletteTasksOnly = tasksOnly
        paletteQuery = ""
        paletteIndex = 0
        paletteOpen = true
        if !tasksLoaded { refreshWork() }
    }

    func closePalette() { paletteOpen = false }

    func paletteMove(_ by: Int) {
        let n = paletteResults.count
        guard n > 0 else { return }
        paletteIndex = (paletteIndex + by + n) % n
    }

    func paletteRun(_ item: PaletteItem? = nil) {
        let results = paletteResults
        guard let item = item ?? (results.indices.contains(paletteIndex) ? results[paletteIndex] : nil) else {
            NSSound.beep(); return
        }
        paletteOpen = false
        perform(item.command)
    }

    /// Every palette entry ends here. The ones that change something outside
    /// the window only ever open their confirm sheet.
    func perform(_ command: PaletteCommand) {
        switch command {
        case .openTask(let id): focus(id)
        case .openTab(let id, let tab): focus(id, tab: tab)
        case .page(let key):
            switch key {
            case "inbox": page = .inbox
            case "running": page = .running
            case "folders": query = ""; verdictFilter = nil; page = .folders
            case "kept": page = .kept
            case "mascots": page = .mascots
            case "settings": showingSettings = true
            default: break
            }
        case .openRepo(let repo): verdictFilter = nil; query = repo; page = .folders
        case .openTerminal(let id): openTerminal(task: id)
        case .inbox(let key): if let item = inbox.items.first(where: { $0.key == key }) { act(item) }
        case .stopServer(let pid, let started): askStopServer(pid: pid, started: started)
        case .stopAgent(let run): askStopAgent(run)
        case .push(let path):
            let w = envelope?.worktrees.first { $0.path == path }
            confirmation = Confirmation(kind: .push(path: path, branch: w?.branch ?? "", unpushed: w?.atRisk ?? 0))
        case .createPR(let path): askCreatePR(path)
        case .merge(let path): askMerge(path)
        case .land(let id): askLand(id)
        case .cleanUp(let paths): preview(Store.Action(kind: .reap, paths: paths, folders: true))
        case .newTask(let title): askNewTask(title)
        case .refresh: refresh(measureDisk: true)
        }
    }

    // MARK: - ⌘↩ on the inbox

    var selectedInboxItem: InboxItem? {
        inbox.items.first { $0.key == selectedInbox } ?? inbox.items.first
    }

    func moveInboxSelection(_ by: Int) {
        let items = inbox.items
        guard !items.isEmpty else { return }
        let i = items.firstIndex { $0.key == selectedInbox } ?? (by > 0 ? -1 : items.count)
        selectedInbox = items[(i + by + items.count) % items.count].key
    }

    /// The selected item's one action. An agent that is waiting goes to its
    /// task's Agent tab, where the reply box is.
    func primaryInboxAction() {
        guard let item = selectedInboxItem else { NSSound.beep(); return }
        if item.isAgent, let id = item.taskId, tasks.contains(where: { $0.id == id }) {
            focus(id, tab: .agent); return
        }
        act(item)
    }
}
