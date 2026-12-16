import Foundation

// The window's data (M7): tasks and agent runs as the engine lists them, the
// task's timeline and diff, and what the panes derive for display only —
// grouping, glyphs, inspector rows. Nothing here decides what is safe, ready
// or done: verdicts, checks and blockers are the engine's strings, carried
// through untouched. Every key decodes with a default, so an older engine
// shows less and never fails to decode.

private extension KeyedDecodingContainer {
    func string(_ k: Key, _ fallback: String = "") -> String {
        ((try? decodeIfPresent(String.self, forKey: k)) ?? nil) ?? fallback
    }
    func int(_ k: Key) -> Int? { (try? decodeIfPresent(Int.self, forKey: k)) ?? nil }
    func double(_ k: Key) -> Double? {
        if let d = (try? decodeIfPresent(Double.self, forKey: k)) ?? nil { return d }
        return int(k).map(Double.init)
    }
    func bool(_ k: Key, _ fallback: Bool = false) -> Bool {
        ((try? decodeIfPresent(Bool.self, forKey: k)) ?? nil) ?? fallback
    }
}

/// One tmux window of a task's session, as `task ls` reports it.
public struct SessionWindow: Decodable, Equatable, Hashable, Sendable {
    public let name: String
    public let command: String
    public let dead: Bool
    public init(name: String, command: String = "", dead: Bool = false) {
        self.name = name; self.command = command; self.dead = dead
    }
    enum CodingKeys: String, CodingKey { case name, command, dead }
    public init(from d: Decoder) throws {
        if let s = try? d.singleValueContainer().decode(String.self) {
            name = s; command = ""; dead = false; return
        }
        let c = try d.container(keyedBy: CodingKeys.self)
        name = c.string(.name); command = c.string(.command); dead = c.bool(.dead)
    }
}

/// A task from `ws --json task ls --all`.
public struct TaskRow: Decodable, Identifiable, Equatable, Sendable {
    public let id: String
    public let title: String
    public let kind: String
    public let repo: String
    public let branch: String
    public let worktreePath: String
    public let state: String
    public let base: String
    public let port: Int?
    /// running | gone | "" (none started)
    public let server: String
    public let sessionAlive: Bool?
    public let windows: [SessionWindow]
    public let logPath: String
    public let prNumber: Int?
    public let prURL: String
    public let prState: String
    /// The last `task checks` answer kept on the task, if any.
    public let pr: LandStatus?
    public let createdAt: Double
    public let updatedAt: Double

    enum CodingKeys: String, CodingKey {
        case id, title, kind, repo, branch, state, base, port, server, pr
        case worktreePath = "worktree_path", sessionAlive = "session_alive"
        case sessionWindows = "session_windows", logPath = "log_path"
        case prNumber = "pr_number", prURL = "pr_url", prState = "pr_state"
        case createdAt = "created_at", updatedAt = "updated_at"
    }

    public init(id: String, title: String = "", kind: String = "feature", repo: String = "",
                branch: String = "", worktreePath: String = "", state: String = "active",
                base: String = "", port: Int? = nil, server: String = "", sessionAlive: Bool? = nil,
                windows: [SessionWindow] = [], logPath: String = "", prNumber: Int? = nil,
                prURL: String = "", prState: String = "", pr: LandStatus? = nil,
                createdAt: Double = 0, updatedAt: Double = 0) {
        self.id = id; self.title = title; self.kind = kind; self.repo = repo; self.branch = branch
        self.worktreePath = worktreePath; self.state = state; self.base = base; self.port = port
        self.server = server; self.sessionAlive = sessionAlive; self.windows = windows
        self.logPath = logPath; self.prNumber = prNumber; self.prURL = prURL; self.prState = prState
        self.pr = pr; self.createdAt = createdAt; self.updatedAt = updatedAt
    }

    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        id = c.string(.id)
        title = c.string(.title)
        kind = c.string(.kind, "feature")
        repo = c.string(.repo)
        branch = c.string(.branch)
        worktreePath = c.string(.worktreePath)
        state = c.string(.state, "active")
        base = c.string(.base)
        port = c.int(.port)
        server = c.string(.server)
        sessionAlive = (try? c.decodeIfPresent(Bool.self, forKey: .sessionAlive)) ?? nil
        windows = ((try? c.decodeIfPresent([SessionWindow].self, forKey: .sessionWindows)) ?? nil) ?? []
        logPath = c.string(.logPath)
        prNumber = c.int(.prNumber)
        prURL = c.string(.prURL)
        prState = c.string(.prState)
        // An empty `{}` is "never read", not a PR with no number.
        let read = (try? c.decodeIfPresent(LandStatus.self, forKey: .pr)) ?? nil
        pr = (read?.number != nil || read?.task.isEmpty == false) ? read : nil
        createdAt = c.double(.createdAt) ?? 0
        updatedAt = c.double(.updatedAt) ?? 0
    }

    /// What the list calls it: the title, else the branch, else the id.
    public var name: String {
        if !title.isEmpty { return title }
        if !branch.isEmpty { return branch }
        return id
    }
    public var isReview: Bool { kind == "review" }
    public var isDone: Bool { state == "done" }
    public var liveWindows: [SessionWindow] { windows.filter { !$0.dead } }
}

/// One agent run from `ws --json agent ls`.
public struct AgentRun: Decodable, Identifiable, Equatable, Sendable {
    public let id: String
    public let tool: String
    public let taskId: String?
    /// queued | starting | working | waiting | done | exited | failed | stopped | capped …
    public let state: String
    public let message: String
    public let brief: String
    public let launched: Bool
    public let replyable: Bool
    /// "$0.42" or "cost unknown", the engine's own words.
    public let costText: String
    public let capped: String
    public let window: String
    public let exitStatus: Int?
    public let startedAt: Double?
    public let endedAt: Double?
    public let updatedAt: Double

    enum CodingKeys: String, CodingKey {
        case id, tool, state, message, brief, launched, replyable, capped, window
        case taskId = "task_id", costText = "cost_text", exitStatus = "exit_status"
        case startedAt = "started_at", endedAt = "ended_at", updatedAt = "updated_at"
        case createdAt = "created_at"
    }

    public init(id: String, tool: String = "claude", taskId: String? = nil, state: String,
                message: String = "", brief: String = "", launched: Bool = true, replyable: Bool = true,
                costText: String = "cost unknown", capped: String = "", window: String = "agent",
                exitStatus: Int? = nil, startedAt: Double? = nil, endedAt: Double? = nil,
                updatedAt: Double = 0) {
        self.id = id; self.tool = tool; self.taskId = taskId; self.state = state
        self.message = message; self.brief = brief; self.launched = launched
        self.replyable = replyable; self.costText = costText; self.capped = capped
        self.window = window; self.exitStatus = exitStatus; self.startedAt = startedAt
        self.endedAt = endedAt; self.updatedAt = updatedAt
    }

    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        id = c.string(.id)
        tool = c.string(.tool, "agent")
        let t = c.string(.taskId)
        taskId = t.isEmpty ? nil : t
        state = c.string(.state, "unknown")
        message = c.string(.message)
        brief = c.string(.brief)
        // sqlite hands booleans out as 0/1.
        launched = c.bool(.launched) || (c.int(.launched) ?? 0) != 0
        replyable = c.bool(.replyable)
        costText = c.string(.costText, "cost unknown")
        capped = c.string(.capped)
        window = c.string(.window)
        exitStatus = c.int(.exitStatus)
        startedAt = c.double(.startedAt)
        endedAt = c.double(.endedAt)
        updatedAt = c.double(.updatedAt) ?? c.double(.createdAt) ?? 0
    }

    public static let liveStates: Set<String> = ["queued", "starting", "working", "waiting", "done"]
    /// Still a process work-state can type into or stop.
    public var isLive: Bool { Self.liveStates.contains(state) }
    public var canStop: Bool { launched && isLive }
    public var canReply: Bool { replyable && ["waiting", "done", "working"].contains(state) }
    public var displayName: String {
        switch tool {
        case "claude": return "Claude Code"
        case "codex": return "Codex"
        default: return tool
        }
    }

    /// "12 min", "1 h 52 m": how long it has been going, or went.
    public func elapsed(now: Double) -> String? {
        guard let start = startedAt, start > 0 else { return nil }
        let end = (isLive ? nil : endedAt) ?? now
        return Self.duration(max(0, end - start))
    }

    public static func duration(_ s: Double) -> String {
        let m = Int(s / 60)
        if m < 1 { return "under a minute" }
        if m < 60 { return "\(m) min" }
        return "\(m / 60) h \(m % 60) m"
    }
}

/// `ws --json agent ls`.
public struct AgentList: Decodable, Equatable, Sendable {
    public let runs: [AgentRun]
    public let busy: Int
    public let queued: Int
    public init(runs: [AgentRun], busy: Int = 0, queued: Int = 0) {
        self.runs = runs; self.busy = busy; self.queued = queued
    }
    enum CodingKeys: String, CodingKey { case runs, busy, queued }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        runs = ((try? c.decodeIfPresent([AgentRun].self, forKey: .runs)) ?? nil) ?? []
        busy = c.int(.busy) ?? 0
        queued = c.int(.queued) ?? 0
    }
    public static let empty = AgentList(runs: [])
}

// MARK: - timeline and diff

/// `ws --json task timeline <task>`: newest first, one line each, the
/// engine's own wording.
public struct TaskTimeline: Decodable, Equatable, Sendable {
    public struct Event: Decodable, Identifiable, Equatable, Sendable {
        public let id: Int
        public let at: Double
        public let kind: String
        public let text: String
        enum CodingKeys: String, CodingKey { case id, at, kind, text }
        public init(from d: Decoder) throws {
            let c = try d.container(keyedBy: CodingKeys.self)
            id = c.int(.id) ?? 0
            at = c.double(.at) ?? 0
            kind = c.string(.kind)
            text = c.string(.text, kind)
        }
    }
    public let task: String
    public let events: [Event]
    enum CodingKeys: String, CodingKey { case task, events }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        task = c.string(.task)
        events = ((try? c.decodeIfPresent([Event].self, forKey: .events)) ?? nil) ?? []
    }
}

/// `ws --json task diff <task> [--file F]`.
public struct TaskDiff: Decodable, Equatable, Sendable {
    public struct File: Decodable, Identifiable, Equatable, Sendable {
        public let path: String
        /// git's letter (A M D R C T), or ? for untracked.
        public let status: String
        public let added: Int?
        public let removed: Int?
        public let from: String
        public let uncommitted: Bool
        public let binary: Bool
        public var id: String { path }
        enum CodingKeys: String, CodingKey { case path, status, added, removed, from, uncommitted, binary }
        public init(from d: Decoder) throws {
            let c = try d.container(keyedBy: CodingKeys.self)
            path = c.string(.path)
            status = c.string(.status, "M")
            added = c.int(.added)
            removed = c.int(.removed)
            from = c.string(.from)
            uncommitted = c.bool(.uncommitted)
            binary = c.bool(.binary)
        }
        public var statusWord: String {
            switch status {
            case "A": return "added"
            case "D": return "deleted"
            case "R": return "renamed"
            case "C": return "copied"
            case "?": return "untracked"
            default: return "modified"
            }
        }
        public var delta: String {
            if binary { return "binary" }
            return "+\(added ?? 0) −\(removed ?? 0)"
        }
    }
    public struct Commit: Decodable, Identifiable, Equatable, Sendable {
        public let sha: String
        public let at: Double
        public let subject: String
        public var id: String { sha }
        enum CodingKeys: String, CodingKey { case sha, at, subject }
        public init(from d: Decoder) throws {
            let c = try d.container(keyedBy: CodingKeys.self)
            sha = c.string(.sha); at = c.double(.at) ?? 0; subject = c.string(.subject)
        }
    }
    public let task: String
    public let baseRef: String
    public let ahead: Int?
    public let behind: Int?
    public let commits: [Commit]
    public let files: [File]
    public let error: String
    public let file: String?
    public let patch: String
    public let truncated: Bool

    enum CodingKeys: String, CodingKey {
        case task, ahead, behind, commits, files, error, file, patch, truncated
        case baseRef = "base_ref"
    }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        task = c.string(.task)
        baseRef = c.string(.baseRef)
        ahead = c.int(.ahead)
        behind = c.int(.behind)
        commits = ((try? c.decodeIfPresent([Commit].self, forKey: .commits)) ?? nil) ?? []
        files = ((try? c.decodeIfPresent([File].self, forKey: .files)) ?? nil) ?? []
        error = c.string(.error)
        let f = c.string(.file)
        file = f.isEmpty ? nil : f
        patch = c.string(.patch)
        truncated = c.bool(.truncated)
    }

    public var uncommittedCount: Int { files.filter(\.uncommitted).count }
    public var summary: String {
        guard error.isEmpty || file != nil else { return error }
        var parts: [String] = []
        if !baseRef.isEmpty { parts.append("vs " + baseRef) }
        if let a = ahead, let b = behind { parts.append("\(a) ahead, \(b) behind") }
        parts.append(files.count == 1 ? "1 file" : "\(files.count) files")
        let u = uncommittedCount
        if u > 0 { parts.append("\(u) uncommitted") }
        return parts.joined(separator: " · ")
    }

    public static func arguments(task: String, file: String? = nil) -> [String] {
        ["--json", "task", "diff", task] + (file.map { ["--file", $0] } ?? [])
    }
}

// MARK: - the Tasks pane

/// Where a task stands, for the list's glyph and its one line. Derived from
/// the agent runs' and the PR's recorded states only.
public enum TaskStatus: String, Equatable, Sendable, CaseIterable {
    case waiting, failed, working, queued, finished, review, idle, merged, done

    /// The doc's glyphs: ● working, ◐ review, ? waiting on you, ✓ done.
    public var glyph: String {
        switch self {
        case .waiting: return "?"
        case .working, .queued: return "●"
        case .review: return "◐"
        case .finished, .merged, .done: return "✓"
        case .failed: return "!"
        case .idle: return "○"
        }
    }

    public var label: String {
        switch self {
        case .waiting: return "Waiting on you"
        case .failed: return "Stopped · error"
        case .working: return "Working"
        case .queued: return "Queued"
        case .finished: return "Turn finished"
        case .review: return "Your review"
        case .idle: return "No agent running"
        case .merged: return "Merged"
        case .done: return "Done"
        }
    }

    /// Ordering inside a group: what needs you first.
    public var weight: Int { Self.allCases.firstIndex(of: self) ?? 0 }
}

public struct TaskCard: Identifiable, Equatable, Sendable {
    public let task: TaskRow
    public let status: TaskStatus
    public var id: String { task.id }
}

public enum TaskBoard {
    /// The task's runs, newest first.
    public static func runs(for task: String, in runs: [AgentRun]) -> [AgentRun] {
        runs.filter { $0.taskId == task }
            .sorted { ($0.startedAt ?? $0.updatedAt) > ($1.startedAt ?? $1.updatedAt) }
    }

    public static func status(_ t: TaskRow, runs all: [AgentRun]) -> TaskStatus {
        if t.isDone { return .done }
        if t.prState == "MERGED" || t.pr?.state == "MERGED" { return .merged }
        let runs = runs(for: t.id, in: all)
        if runs.contains(where: { $0.state == "waiting" }) { return .waiting }
        if runs.contains(where: { $0.state == "working" || $0.state == "starting" }) { return .working }
        if runs.contains(where: { $0.state == "queued" }) { return .queued }
        if let last = runs.first {
            if ["failed", "capped"].contains(last.state) || (last.state == "exited" && (last.exitStatus ?? 0) != 0) {
                return .failed
            }
            if last.state == "done" || last.state == "exited" { return .finished }
        }
        return t.isReview ? .review : .idle
    }

    public struct Section: Identifiable, Equatable, Sendable {
        public let title: String
        public let cards: [TaskCard]
        public var id: String { title }
    }

    /// In progress, Reviewing, Done — the mockup's three groups, each sorted
    /// by what needs you, then most recently touched. Done keeps the few
    /// most recent; the rest are history (`ws task ls --all`).
    public static func sections(_ tasks: [TaskRow], runs: [AgentRun], doneLimit: Int = 5) -> [Section] {
        let cards = tasks.map { TaskCard(task: $0, status: status($0, runs: runs)) }
        func sorted(_ xs: [TaskCard]) -> [TaskCard] {
            xs.sorted {
                $0.status.weight != $1.status.weight ? $0.status.weight < $1.status.weight
                    : $0.task.updatedAt > $1.task.updatedAt
            }
        }
        let finished: (TaskCard) -> Bool = { $0.status == .done || $0.status == .merged }
        let progress = sorted(cards.filter { !finished($0) && !$0.task.isReview })
        let review = sorted(cards.filter { !finished($0) && $0.task.isReview })
        let done = Array(cards.filter(finished).sorted { $0.task.updatedAt > $1.task.updatedAt }.prefix(doneLimit))
        return [Section(title: "In progress", cards: progress),
                Section(title: "Reviewing", cards: review),
                Section(title: "Done", cards: done)].filter { !$0.cards.isEmpty }
    }
}

// MARK: - the Focus pane

public enum FocusTab: String, CaseIterable, Identifiable, Sendable {
    case agent, diff, checks, servers, timeline, terminal
    public var id: String { rawValue }
    public var title: String {
        switch self {
        case .agent: return "Agent"
        case .diff: return "Diff"
        case .checks: return "Checks"
        case .servers: return "Servers"
        case .timeline: return "Timeline"
        case .terminal: return "Terminal"
        }
    }
}

/// The Focus header's line: `branch · repo · PR #n ● checks`.
public enum FocusHeader {
    public static func line(_ t: TaskRow, land: LandStatus?) -> String {
        var parts = [t.branch.isEmpty ? "detached" : t.branch]
        if !t.repo.isEmpty { parts.append(t.repo) }
        let pr = land ?? t.pr
        if let n = pr?.number ?? t.prNumber {
            var s = "PR #\(n)"
            if let pr, pr.number != nil {
                if pr.state == "MERGED" { s += " ● merged" }
                else if pr.state == "CLOSED" { s += " ● closed" }
                else { s += " ● " + checksWord(pr) }
            }
            parts.append(s)
        }
        return parts.joined(separator: " · ")
    }

    public static func checksWord(_ pr: LandStatus) -> String {
        switch pr.checks {
        case "passing": return "checks passing"
        case "failing": return "checks failing"
        case "pending": return "checks running"
        case "endemic": return "checks passing (repo-wide failures)"
        default: return "no checks"
        }
    }
}

// MARK: - the Inspector

public struct InspectorFact: Equatable, Sendable, Identifiable {
    public enum Tone: Equatable, Sendable { case plain, risk, good }
    public let label: String
    public let value: String
    public let tone: Tone
    public var id: String { label }
    public init(_ label: String, _ value: String, _ tone: Tone = .plain) {
        self.label = label; self.value = value; self.tone = tone
    }
}

public enum InspectorFacts {
    /// Branch, base ahead/behind, PR, ports, env, disk, then the engine's
    /// verdict and its reason exactly as it wrote them. A fact the app does
    /// not have is said as unknown, never guessed.
    public static func make(task: TaskRow, worktree: Worktree?, land: LandStatus?,
                            env: [EnvFolder]?, diff: TaskDiff?) -> [InspectorFact] {
        var out: [InspectorFact] = []
        let branch = worktree?.branch ?? (task.branch.isEmpty ? nil : task.branch)
        out.append(InspectorFact("Branch", branch ?? "detached"))
        let base = worktree?.base ?? (diff?.baseRef.isEmpty == false ? diff!.baseRef : task.base)
        let ahead = worktree?.ahead ?? diff?.ahead
        let behind = worktree?.behind ?? diff?.behind
        out.append(InspectorFact("Base", baseLine(base, ahead: ahead, behind: behind),
                                 (behind ?? 0) > 0 ? .risk : .plain))
        let pr = land ?? task.pr
        if let n = pr?.number ?? task.prNumber {
            let state = (pr?.state ?? task.prState).lowercased()
            out.append(InspectorFact("PR", "#\(n)" + (state.isEmpty ? "" : " · " + state)
                                     + ((pr?.draft ?? false) ? " · draft" : "")))
            if let pr, pr.state == "OPEN" {
                out.append(InspectorFact("Checks", FocusHeader.checksWord(pr).replacingOccurrences(of: "checks ", with: ""),
                                         pr.checks == "failing" ? .risk : (pr.checks == "passing" ? .good : .plain)))
            }
        } else {
            out.append(InspectorFact("PR", "none yet"))
        }
        if let port = task.port {
            let serving = task.server == "running" ? " · serving" : (task.server == "gone" ? " · server gone" : " · leased")
            out.append(InspectorFact("Port", ":\(port)" + serving, task.server == "gone" ? .risk : .plain))
        } else {
            out.append(InspectorFact("Port", "none"))
        }
        out.append(envFact(env))
        if let w = worktree, w.sizeKb > 0 {
            var s = DiskSize.human(w.sizeKb)
            if w.reclaimKb > 0 { s += " · " + DiskSize.human(w.reclaimKb) + " rebuildable" }
            out.append(InspectorFact("Disk", s))
        } else {
            out.append(InspectorFact("Disk", "not measured yet"))
        }
        if let w = worktree {
            let dirty = w.dirty
            if dirty > 0 { out.append(InspectorFact("Edits", dirty == 1 ? "1 uncommitted" : "\(dirty) uncommitted", .risk)) }
        }
        return out
    }

    public static func baseLine(_ base: String, ahead: Int?, behind: Int?) -> String {
        let name = base.isEmpty ? "unknown" : base
        guard let a = ahead, let b = behind else { return name }
        var parts = [name]
        if b > 0 { parts.append("\(b) behind") }
        if a > 0 { parts.append("\(a) ahead") }
        if a == 0 && b == 0 { parts.append("even") }
        return parts.joined(separator: " · ")
    }

    /// Names only, never contents: present ones ticked, missing ones said.
    public static func envFact(_ env: [EnvFolder]?) -> InspectorFact {
        guard let env else { return InspectorFact("Env", "unknown") }
        if env.isEmpty { return InspectorFact("Env", "no env files") }
        let missing = env.flatMap { e in e.missing.map { (e.folder.isEmpty ? "" : e.folder + "/") + $0 } }
        if !missing.isEmpty { return InspectorFact("Env", "✗ missing " + missing.joined(separator: ", "), .risk) }
        let present = env.flatMap { e in e.present.map { (e.folder.isEmpty ? "" : e.folder + "/") + $0 } }
        return InspectorFact("Env", "✓ " + present.joined(separator: ", "), .good)
    }

    /// The engine's verdict and reason, verbatim. Nil when the engine has not
    /// judged this folder yet — the pane then says so rather than guessing.
    public static func verdict(_ w: Worktree?) -> (verdict: String, reason: String)? {
        guard let f = w?.folder else { return nil }
        return (f.verdict, f.reason)
    }
}

// MARK: - ⌘K

/// What a palette entry does. Every case maps to an existing CLI verb or a
/// place in the window; the outward and destructive ones say so, and the
/// window shows its usual confirm sheet before running any of them.
public enum PaletteCommand: Hashable, Sendable {
    case openTask(String)
    case openTab(task: String, tab: FocusTab)
    case page(String)                       // inbox, running, folders, kept, mascots, settings
    case openRepo(String)
    case openTerminal(task: String)
    case inbox(key: String)                 // an inbox item's own action
    case stopServer(pid: Int, started: String)
    case stopAgent(run: String)
    case push(path: String)
    case createPR(path: String)
    case merge(path: String)
    case land(task: String)
    case cleanUp(paths: [String])
    case newTask(String)
    case refresh

    /// Push, PR, merge, land, clean up, stop, new task: never run straight
    /// from the palette. The window answers these with a confirm sheet.
    public var needsConfirmation: Bool {
        switch self {
        case .stopServer, .stopAgent, .push, .createPR, .merge, .land, .cleanUp, .newTask: return true
        case .openTask, .openTab, .page, .openRepo, .openTerminal, .inbox, .refresh: return false
        }
    }

    /// The CLI verb behind it, for the palette's hint column.
    public var verb: String {
        switch self {
        case .openTask, .openTab: return "open"
        case .page, .openRepo: return "go"
        case .openTerminal: return "ws task open"
        case .inbox: return "act"
        case .stopServer: return "ws stop"
        case .stopAgent: return "ws agent stop"
        case .push: return "ws push"
        case .createPR: return "ws task pr"
        case .merge: return "ws task merge"
        case .land: return "ws land"
        case .cleanUp: return "ws reap --folders"
        case .newTask: return "ws task new"
        case .refresh: return "ws refresh"
        }
    }
}

public struct PaletteItem: Identifiable, Equatable, Sendable {
    public enum Kind: Int, Comparable, Sendable {
        case task = 0, action = 1, repo = 2
        public static func < (a: Kind, b: Kind) -> Bool { a.rawValue < b.rawValue }
        public var heading: String {
            switch self {
            case .task: return "Tasks"
            case .action: return "Actions"
            case .repo: return "Repos"
            }
        }
    }
    public let id: String
    public let kind: Kind
    public let title: String
    public let subtitle: String
    /// Extra words it answers to (ids, ports, PR numbers, verbs).
    public let keywords: [String]
    public let command: PaletteCommand
    public init(id: String, kind: Kind, title: String, subtitle: String = "", keywords: [String] = [],
                command: PaletteCommand) {
        self.id = id; self.kind = kind; self.title = title; self.subtitle = subtitle
        self.keywords = keywords; self.command = command
    }
    public var needsConfirmation: Bool { command.needsConfirmation }
}

public enum Fuzzy {
    /// A score for `query` against `text`, or nil when some word of the query
    /// is not in it. Each query word must appear as an in-order subsequence;
    /// a word that appears whole, or at the start of a word, scores more,
    /// and the title counts more than the rest.
    public static func score(_ query: String, title: String, rest: String = "") -> Int? {
        let words = query.lowercased().split(whereSeparator: { $0 == " " || $0 == "\t" }).map(String.init)
        if words.isEmpty { return 0 }
        let t = title.lowercased(), r = rest.lowercased()
        var total = 0
        for w in words {
            let a = wordScore(w, t).map { $0 * 2 }
            let b = wordScore(w, r)
            guard let best = [a, b].compactMap({ $0 }).max() else { return nil }
            total += best
        }
        return total
    }

    static func wordScore(_ w: String, _ hay: String) -> Int? {
        if hay.isEmpty { return nil }
        if let range = hay.range(of: w) {
            let atStart = range.lowerBound == hay.startIndex
                || !(hay[hay.index(before: range.lowerBound)].isLetter || hay[hay.index(before: range.lowerBound)].isNumber)
            let end = range.upperBound
            let whole = atStart && (end == hay.endIndex || !(hay[end].isLetter || hay[end].isNumber))
            return 10 * w.count + (atStart ? 20 : 0) + (whole ? 15 : 0)
        }
        // Subsequence: every letter in order, fewer gaps score more.
        var score = 0, gaps = 0
        var i = hay.startIndex
        var prevHit: String.Index? = nil
        for ch in w {
            guard let hit = hay[i...].firstIndex(of: ch) else { return nil }
            if let p = prevHit, hay.index(after: p) != hit { gaps += 1 }
            prevHit = hit
            i = hay.index(after: hit)
            score += 3
        }
        return max(1, score - gaps * 2)
    }

    /// Ranked: score, then tasks before actions before repos, then the order given.
    public static func rank(_ query: String, _ items: [PaletteItem], limit: Int = 50) -> [PaletteItem] {
        let q = query.trimmingCharacters(in: .whitespaces)
        var scored: [(Int, Int, PaletteItem)] = []
        for (i, item) in items.enumerated() {
            let rest = ([item.subtitle] + item.keywords).joined(separator: " ")
            if let s = score(q, title: item.title, rest: rest) { scored.append((s, i, item)) }
        }
        scored.sort {
            if $0.0 != $1.0 { return $0.0 > $1.0 }
            if $0.2.kind != $1.2.kind { return $0.2.kind < $1.2.kind }
            return $0.1 < $1.1
        }
        return Array(scored.prefix(limit).map(\.2))
    }
}

public enum PaletteIndex {
    /// "new task <title>" or "new <title>": the title, else nil.
    public static func newTaskTitle(_ query: String) -> String? {
        let q = query.trimmingCharacters(in: .whitespaces)
        if q.lowercased() == "new task" { return nil }
        for prefix in ["new task ", "new "] where q.lowercased().hasPrefix(prefix) {
            let rest = String(q.dropFirst(prefix.count)).trimmingCharacters(in: .whitespaces)
            return rest.isEmpty ? nil : rest
        }
        return nil
    }

    /// Everything ⌘K can reach right now, from data the window already has.
    public static func build(tasks: [TaskRow], runs: [AgentRun], inbox: [InboxItem],
                             running: [RunningWorktree], repos: [String]) -> [PaletteItem] {
        var out: [PaletteItem] = []
        let live = tasks.filter { !$0.isDone }
        for t in tasks {
            let st = TaskBoard.status(t, runs: runs)
            out.append(PaletteItem(id: "task:\(t.id)", kind: .task, title: t.name,
                                   subtitle: [t.branch, t.repo, st.label].filter { !$0.isEmpty }.joined(separator: " · "),
                                   keywords: [t.id, t.kind] + (t.prNumber.map { ["#\($0)", "\($0)"] } ?? []),
                                   command: .openTask(t.id)))
        }
        for t in live {
            out.append(PaletteItem(id: "land:\(t.id)", kind: .action, title: "Land \(t.name)",
                                   subtitle: "push → PR → checks → merge, each confirmed",
                                   keywords: ["land", t.id, t.branch], command: .land(task: t.id)))
            out.append(PaletteItem(id: "term:\(t.id)", kind: .action, title: "Open terminal for \(t.name)",
                                   subtitle: "its tmux session, in your terminal app",
                                   keywords: ["terminal", "attach", "shell", t.id], command: .openTerminal(task: t.id)))
            out.append(PaletteItem(id: "diff:\(t.id)", kind: .action, title: "Diff of \(t.name)",
                                   subtitle: "commits and files vs base", keywords: ["diff", "changes", t.id],
                                   command: .openTab(task: t.id, tab: .diff)))
            for r in TaskBoard.runs(for: t.id, in: runs) where r.canStop {
                out.append(PaletteItem(id: "stopagent:\(r.id)", kind: .action,
                                       title: "Stop \(r.displayName) in \(t.name)",
                                       subtitle: "\(r.state) · \(r.costText)",
                                       keywords: ["stop", "agent", r.tool, t.id, r.id],
                                       command: .stopAgent(run: r.id)))
            }
        }
        for wt in running {
            for s in wt.servers where s.stoppable {
                let ports = s.ports.map(String.init)
                out.append(PaletteItem(id: "stopserver:\(s.id)", kind: .action,
                                       title: "Stop server \(s.portLabel) · \(wt.name)",
                                       subtitle: s.command, keywords: ["stop", "server", "kill"] + ports,
                                       command: .stopServer(pid: s.pid, started: s.started)))
            }
        }
        var safe: [String] = []
        for item in inbox {
            if item.kind == "folder.safe", let p = item.path { safe.append(p); continue }
            guard item.kind.hasPrefix("review.") || item.kind == "pr.broken" || item.kind.hasPrefix("agent.") else { continue }
            let nums = item.title.split(whereSeparator: { !$0.isNumber }).map(String.init)
            out.append(PaletteItem(id: "inbox:\(item.key)", kind: .action,
                                   title: item.kind.hasPrefix("review.") ? item.title : "\(item.action.label): \(item.title)",
                                   subtitle: item.detail,
                                   keywords: [item.kind.hasPrefix("review.") ? "review" : item.action.label.lowercased()] + nums,
                                   command: .inbox(key: item.key)))
        }
        if !safe.isEmpty {
            out.append(PaletteItem(id: "clean:safe", kind: .action,
                                   title: "Clean up \(safe.count) safe folder\(safe.count == 1 ? "" : "s")",
                                   subtitle: "one reviewed plan, named paths, nothing else",
                                   keywords: ["clean", "safe", "reap", "delete"], command: .cleanUp(paths: safe)))
        }
        let pages: [(String, String, [String])] = [
            ("inbox", "Inbox", ["needs", "me"]), ("running", "Running", ["servers", "ports"]),
            ("folders", "Clean up · Folders", ["folders", "cleanup", "worktrees"]),
            ("kept", "Clean up · Kept files", ["kept", "rescue"]), ("mascots", "Mascots", ["character"]),
            ("settings", "Settings", ["preferences", "config"]),
        ]
        for (key, title, words) in pages {
            out.append(PaletteItem(id: "page:\(key)", kind: .action, title: "Go to \(title)",
                                   keywords: ["go"] + words, command: .page(key)))
        }
        out.append(PaletteItem(id: "refresh", kind: .action, title: "Refresh",
                               subtitle: "read every repo again, measuring disk", keywords: ["reload", "scan"],
                               command: .refresh))
        for repo in repos.sorted() {
            out.append(PaletteItem(id: "repo:\(repo)", kind: .repo, title: repo, subtitle: "its folders",
                                   keywords: ["repo"], command: .openRepo(repo)))
        }
        return out
    }

    /// The palette's answer to a query: the new-task entry first when the
    /// query asks for one, then everything else ranked.
    public static func results(_ query: String, _ items: [PaletteItem], tasksOnly: Bool = false) -> [PaletteItem] {
        let pool = tasksOnly ? items.filter { $0.kind == .task } : items
        var ranked = Fuzzy.rank(query, pool)
        if !tasksOnly, let title = newTaskTitle(query) {
            ranked.insert(PaletteItem(id: "new:\(title)", kind: .action, title: "New task “\(title)”",
                                      subtitle: "branch, worktree, env, port — shown before it runs",
                                      keywords: [], command: .newTask(title)), at: 0)
        }
        return ranked
    }
}

// MARK: - what a confirm sheet shows

/// `ws --json agent stop <run>` without `--yes`: what it would signal.
public struct AgentStopPlan: Decodable, Equatable, Sendable {
    /// confirm (nothing done yet) | cancelled | refused | gone | stopped | still_running | …
    public let status: String
    public let run: String
    public let tool: String
    public let pid: Int?
    public let command: String
    public let window: String
    public let uncommitted: Int
    public let state: String
    public let reason: String
    enum CodingKeys: String, CodingKey { case status, run, tool, pid, command, window, uncommitted, state, reason }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        status = c.string(.status, "unknown"); run = c.string(.run); tool = c.string(.tool)
        pid = c.int(.pid); command = c.string(.command); window = c.string(.window)
        uncommitted = c.int(.uncommitted) ?? 0; state = c.string(.state); reason = c.string(.reason)
    }
    /// Only a plan the engine said it would carry out is confirmable.
    public var confirmable: Bool { status == "confirm" }
    public static func previewArguments(run: String) -> [String] { ["--json", "agent", "stop", run] }
    /// Waiting for a slot: nothing has started, so there is nothing to kill.
    public var queued: Bool { state == "queued" }
    /// `--if-queued` holds the engine to what the sheet said: a run that
    /// started while the sheet was open is refused, not stopped.
    public func commitArguments() -> [String] {
        ["--json", "agent", "stop", run, "--yes"] + (queued ? ["--if-queued"] : [])
    }
    public var title: String { queued ? "Take \(tool) off the queue?" : "Stop \(tool) in \(window)?" }
    public var button: String { queued ? "Remove from queue" : "Stop" }
    /// What to say once `--yes` has answered.
    public func outcome(_ result: AgentStopPlan) -> String {
        switch result.status {
        case "stopped": return "\(tool) stopped."
        case "cancelled": return "\(tool) taken off the queue."
        default: return "Not stopped: " + (result.reason.isEmpty ? result.status : result.reason)
        }
    }
    public var sentence: String {
        if queued { return "It has not started, so no work is lost. The task and its folder stay." }
        var s = "Stops \(tool) (\(command)"
        if let pid { s += ", pid \(pid)" }
        s += ") in \(window), now \(state)."
        if uncommitted > 0 {
            s += " \(uncommitted) uncommitted change\(uncommitted == 1 ? "" : "s") in its folder stay where they are."
        }
        return s
    }
}

/// `ws --json task new <intent> --dry-run`: the plan the sheet shows before
/// anything is created.
public struct NewTaskPlan: Decodable, Equatable, Sendable {
    public let title: String
    public let kind: String
    public let repo: String
    public let base: String
    public let branch: String
    public let worktree: String
    public let install: [String]
    public let env: [String]
    public let envMissing: [String]
    enum Outer: String, CodingKey { case plan }
    enum CodingKeys: String, CodingKey {
        case title, kind, repo, base, branch, worktree, install, env
        case envMissing = "env_missing"
    }
    public init(from d: Decoder) throws {
        let outer = try d.container(keyedBy: Outer.self)
        let c = try outer.nestedContainer(keyedBy: CodingKeys.self, forKey: .plan)
        title = c.string(.title); kind = c.string(.kind, "feature"); repo = c.string(.repo)
        base = c.string(.base); branch = c.string(.branch); worktree = c.string(.worktree)
        install = ((try? c.decodeIfPresent([String].self, forKey: .install)) ?? nil) ?? []
        env = ((try? c.decodeIfPresent([String].self, forKey: .env)) ?? nil) ?? []
        envMissing = ((try? c.decodeIfPresent([String].self, forKey: .envMissing)) ?? nil) ?? []
    }
    public static func previewArguments(title: String, repo: String) -> [String] {
        ["--json", "task", "new", title, "--repo", repo, "--dry-run"]
    }
    public static func commitArguments(title: String, repo: String) -> [String] {
        ["--json", "task", "new", title, "--repo", repo]
    }
}
