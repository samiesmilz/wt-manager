import SwiftUI
import WTManagerKit

/// Keys read both by the store and by the plain structs that build engine
/// arguments, so they live outside the main-actor class.
enum SettingKey {
    static let fetch = "wtmanager.fetchBeforeReview"
    static let branch = "wtmanager.deleteFinishedBranch"
}

/// Everything the UI reads, in one place.
///
/// Both surfaces — the window and the menu bar item — observe this object, so
/// they cannot show different answers. The same reason the headline is derived
/// from the mood rather than ranked again: two readers of one state are fine,
/// two rankings of it are not.
@MainActor
final class Store: ObservableObject {
    @Published private(set) var envelope: Envelope?
    @Published private(set) var error: String?
    @Published private(set) var busy = false
    /// What it is doing right now, so a slow pass reads as work rather than as
    /// a hang. Counting takes seconds; measuring disk can take minutes on a
    /// cold cache, and "Counting…" for two minutes is indistinguishable from
    /// being stuck.
    @Published private(set) var phase: String?
    /// The last disk figures that were actually measured. A counts-only refresh
    /// carries none, and letting it overwrite these would make the totals appear
    /// after the first disk pass and then vanish five minutes later.
    @Published private(set) var disk: (total: Int, reclaim: Int)?
    /// Per-worktree sizes from the last pass that measured. The totals were
    /// already carried across counts-only refreshes; the rows were not, so the
    /// Disk tab and every row's size vanished for fifty-five minutes of each
    /// hour and reappeared after the next measurement.
    private var lastSizes: [String: (size: Int, reclaim: Int)] = [:]
    /// The last folder verdict that saw each folder's local files.
    private var lastFolders: [String: FolderInfo] = [:]
    /// New worktrees already sent for a one-off measure, so one that cannot
    /// be measured is not asked about again on every refresh.
    private var measureAttempted: Set<String> = []
    @Published var plan: Plan?
    @Published var completion: Plan?
    @Published private(set) var scanProgress: Engine.Progress?
    @Published var history = CleanupHistory()
    @Published var prLifecycle = PRLifecycle()
    @AppStorage("wtmanager.mergeNudges") var mergeNudges = true
    private let prLifecycleKey = "wtmanager.prLifecycle.v1"
    func savePRLifecycle() {
        if let data = try? JSONEncoder().encode(prLifecycle) { UserDefaults.standard.set(data, forKey: prLifecycleKey) }
    }
    func dismissMerge(_ id: String) { prLifecycle.dismiss(id); savePRLifecycle() }
    func dismissReview(_ id: String) { prLifecycle.dismissReview(id); savePRLifecycle() }
    let updates = UpdateChecker()
    @AppStorage("wtmanager.automaticUpdates") var automaticUpdates = false
    @AppStorage("wtmanager.dismissedUpdate") var dismissedUpdate = ""
    private let historyKey = "wtmanager.cleanupHistory.v1"
    func saveHistory() {
        if let data = try? JSONEncoder().encode(history) { UserDefaults.standard.set(data, forKey: historyKey) }
    }
    func prepareToQuit() -> Bool {
        guard plan?.stage != .committing else { return false }
        timers.forEach { $0.invalidate() }
        feed.stop()
        engine.shutdown()
        return true
    }
    func quit() {
        guard plan?.stage != .committing else { return }
        NSApplication.shared.terminate(nil)
    }

    @AppStorage("wtmanager.floatingMascot") var floatingMascot = true
    @AppStorage("wtmanager.mascotWanders") var mascotWanders = false
    /// Desktop companion size: "small" | "medium" | "large".
    @AppStorage("wtmanager.mascotScale") var mascotScale: String = "medium"

    @AppStorage("wtmanager.skin") var skin: String = "acorn"
    /// Which character, or `Store.ownFigure` for a picture the person chose.
    @AppStorage("wtmanager.figure") var figure: String = "cat"
    /// Callbacks wired by AppDelegate for live desktop-companion triggers from MascotsView.
    var onPetMascot: (() -> Void)?
    var onStrollNow: (() -> Void)?
    var onResetMascotPosition: (() -> Void)?
    private let figureCoatsKey = "wtmanager.figureCoats.v1"
    @AppStorage("wtmanager.theme") var theme: String = "system"     // system | light | dark
    /// Bundle identifiers. An empty editor means "the first one installed".
    /// The last line a one-sentence engine command printed, and whether one
    /// is running. Stored here: an extension cannot hold them.
    @Published var commandNote: String?
    @Published var commandRunning = false
    /// The sheet put away while its work carries on. The plan itself stays:
    /// it is what the result lands in, and what keeps Quit off.
    @Published var planHidden = false
    @AppStorage("wtmanager.diskNotifications") var diskNotifications = true
    /// Opt-in: a banner in Notification Center when a pull request merges
    /// while the window is not in front.
    @AppStorage("wtmanager.systemNotifications") var systemNotifications = false
    /// Two choices about a delete review, read where its arguments are built.
    @AppStorage(SettingKey.fetch) var fetchBeforeReview = false
    @AppStorage(SettingKey.branch) var deleteFinishedBranch = false
    @AppStorage("wtmanager.terminal") var terminalApp: String = "com.apple.Terminal"
    @AppStorage("wtmanager.editor") var editorApp: String = ""
    /// Free text, applied to the rows. Kept out of the engine on purpose:
    /// filtering is a question about what you want to look at, not about what
    /// is true, and the counts and the mood must not move when you narrow it.
    @Published var query: String = ""
    /// A worktree another page asked the list to show: it opens expanded and
    /// scrolled into view, and is cleared once it has been.
    @Published var focusPath: String?
    @Published var showingSettings = false
    /// Bumped to move focus into the filter field. A counter rather than a Bool
    /// because focusing twice in a row is a real request, and a Bool that is
    /// already true is silently ignored.
    @Published private(set) var focusFilter = 0

    /// ⌘F. The filter lives on the folder list, so asking for it there.
    func focusTheFilter() { page = .folders; focusFilter += 1 }

    enum Page { case inbox, task, folders, running, kept, mascots }
    /// The sidebar's third filter: who made the folder, nil for all.
    @Published var madeByFilter: String?
    static let makers: [String] = ["Claude Code", "Codex", "By hand"]
    /// Whose convention put a folder where it is, read from its path.
    static func madeBy(_ path: String) -> String {
        if path.contains("/.claude/worktrees/") { return "Claude Code" }
        if path.contains("/.codex/") { return "Codex" }
        return "By hand"
    }
    var leftovers: [Leftover] { envelope?.leftovers ?? [] }
    @Published var page: Page = .inbox
    /// The sidebar's verdict filter (`safe`, `busy`, `unsaved`, `kept`), nil for all.
    @Published var verdictFilter: String?

    /// Every worktree folder the engine judged, main checkouts excluded.
    var folderRows: [Worktree] { (envelope?.worktrees ?? []).filter { $0.folder != nil } }

    /// Folders that held worktrees and are empty now, as the last scan saw
    /// them, less any removed since.
    var emptyLocations: [String] { envelope?.emptyLocations ?? [] }

    /// Remove empty folders. Nothing can be lost: each is checked again here,
    /// and one with anything but Finder's `.DS_Store` in it is left alone.
    func removeEmptyLocations(_ paths: [String]) {
        let fm = FileManager.default
        var gone: Set<String> = []
        for p in paths {
            guard let inside = try? fm.contentsOfDirectory(atPath: p),
                  inside.allSatisfy({ $0 == ".DS_Store" }) else { continue }
            if inside.contains(".DS_Store") { try? fm.removeItem(atPath: p + "/.DS_Store") }
            // rmdir, not removeItem: it refuses a folder that is not empty,
            // so a file arriving between the check and here is never lost.
            if rmdir(p) == 0 { gone.insert(p) }
        }
        envelope?.emptyLocations.removeAll { gone.contains($0) }
    }

    /// Search filter: what a verdict count in the sidebar counts over.
    func inScope(_ w: Worktree) -> Bool { passes(w) }

    let mascot: Mascot?
    let engine = Engine()
    private let feed = DaemonFeed()
    /// While the daemon is connected and its refreshes succeed, it is the
    /// clock: the app's own timer passes are skipped. When it disconnects the
    /// app refreshes at once and its timers take over; when its refreshes fail
    /// or stop, these go stale and the timers take over on their next tick.
    @Published private(set) var daemonConnected = false
    /// Set when the daemon goes away, so the first refresh the app then runs
    /// itself leaves a line in the log saying the fallback worked.
    private var noteOwnRefresh = false
    private var daemonOkAt = Date.distantPast
    private var daemonDiskOkAt = Date.distantPast
    private var daemonIsClock: Bool {
        daemonConnected && Date().timeIntervalSince(daemonOkAt) < Engine.fastInterval
    }
    private var timers: [Timer] = []

    /// What needs you, ranked by the engine (`ws inbox`). Pushed by the daemon
    /// when it is up; read every few seconds from the CLI when it is not.
    @Published private(set) var inbox: Inbox = .empty
    /// False until the first inbox arrives, so the menu bar keeps its old
    /// count instead of flashing zero beside an engine that has no inbox.
    @Published private(set) var inboxLoaded = false
    @Published var inboxNote: String? = nil
    /// The run a reply is on its way to; its Send button waits.
    @Published private(set) var replying: String? = nil
    private var readingInbox = false
    private var inboxFromDaemon = false
    /// Seconds between the app's own inbox reads while the daemon is away.
    static let inboxInterval: TimeInterval = 5
    private var wakeObserver: NSObjectProtocol?

    init(mascot: Mascot?) {
        self.mascot = mascot
        if let data = UserDefaults.standard.data(forKey: prLifecycleKey),
           let saved = try? JSONDecoder().decode(PRLifecycle.self, from: data) { prLifecycle = saved }
        if let data = UserDefaults.standard.data(forKey: historyKey),
           let stored = try? JSONDecoder().decode(CleanupHistory.self, from: data) { history = stored }
        if figure == "owl" { figure = "rooster"; skin = "sunrise" }
        if figure == "dragon" { figure = "rabbit"; skin = "snow" }
    }

    var colorScheme: ColorScheme? {
        switch theme {
        case "light": return .light
        case "dark":  return .dark
        default:      return nil
        }
    }

    var counts: [String: Int] { envelope?.counts ?? [:] }
    var attention: Int { (counts["blocked"] ?? 0) + (counts["review"] ?? 0) }
    /// A cleanup just landed: the character wears the proud face for a few
    /// seconds, in the window, the menu bar and on the desktop alike.
    @Published private(set) var cheer: Face?
    /// The inbox's mood, when it outranks the engine's (an agent waiting is
    /// never drawn as "nothing waiting").
    var inboxMood: InboxMood? { InboxMood.from(inbox, over: envelope?.face) }
    var face: Face? { cheer ?? inboxMood?.face(over: envelope?.face) ?? envelope?.face }

    func start() {
        // Counts first, disk second. Reading every repo takes about eight
        // seconds; measuring hundreds of gigabytes takes up to two minutes from
        // cold. Doing the slow one first means the window shows nothing at all
        // until the slow one finishes, which is the whole of the wait spent
        // looking broken. This way the answer appears quickly and the gauge
        // fills in behind it.
        refresh(measureDisk: false) { [weak self] in
            self?.refresh(measureDisk: true)
        }
        refreshRunning()
        Pulse.shared.start()
        if automaticUpdates { updates.check() }
        feed.start(onEnvelope: { [weak self] env in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.applyPushed(env) } }
        }, onRefresh: { [weak self] ok, disk in
            DispatchQueue.main.async { MainActor.assumeIsolated {
                guard let self, ok else { return }
                self.daemonOkAt = Date()
                if disk { self.daemonDiskOkAt = self.daemonOkAt }
            } }
        }, onConnection: { [weak self] up in
            if !up { DispatchQueue.main.async { MainActor.assumeIsolated { self?.inboxFromDaemon = false } } }
            NSLog("work-state: daemon \(up ? "connected; following its events" : "not reachable; refreshing on our own")")
            DispatchQueue.main.async { MainActor.assumeIsolated {
                guard let self else { return }
                let was = self.daemonConnected
                self.daemonConnected = up
                // It was the clock and has gone: catch up now rather than at
                // the next tick, which could be minutes off.
                if was && !up { self.noteOwnRefresh = true; self.refreshWhenIdle(measureDisk: false) }
            } }
        }, onInbox: { [weak self] box in
            DispatchQueue.main.async { MainActor.assumeIsolated {
                guard let self else { return }
                self.inboxFromDaemon = true
                self.setInbox(box)
            } }
        }, onPR: { [weak self] e in
            DispatchQueue.main.async { MainActor.assumeIsolated {
                guard let self, !e.path.isEmpty else { return }
                // The daemon read it; read the whole answer again.
                if self.land[e.path] != nil { self.readLand(e.path) }
                self.taskEvent("pr.changed")
            } }
        }, onEvent: { [weak self] name in
            DispatchQueue.main.async { MainActor.assumeIsolated { self?.taskEvent(name) } }
        })
        refreshWork()
        refreshInbox()
        let inboxTick = Timer.scheduledTimer(withTimeInterval: Self.inboxInterval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                // Without the daemon nothing says a task or an agent moved:
                // read them on the inbox's clock instead.
                if !self.daemonConnected { self.refreshWork() }
                guard !self.inboxFromDaemon else { return }
                self.refreshInbox()
            }
        }
        inboxTick.tolerance = 1
        timers.append(inboxTick)
        let fast = Timer.scheduledTimer(withTimeInterval: Engine.fastInterval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                if !self.daemonIsClock { self.refresh(measureDisk: false) }
                if self.automaticUpdates { self.updates.check() }
            }
        }
        fast.tolerance = 30
        timers.append(fast)
        let disk = Timer.scheduledTimer(withTimeInterval: Engine.diskInterval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                if !(self.daemonIsClock && Date().timeIntervalSince(self.daemonDiskOkAt) < Engine.diskInterval) {
                    self.refresh(measureDisk: true)
                }
            }
        }
        disk.tolerance = 120
        timers.append(disk)
        if wakeObserver == nil {
            wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
                forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { [weak self] _ in
                    MainActor.assumeIsolated { self?.catchUp() }
                }
        }
    }

    /// A refresh that waits its turn. `refresh` drops the request when one is
    /// already running, which is right for a timer and wrong for "I just
    /// deleted something": that one must land, or the window keeps showing
    /// the sizes it just freed until the hourly pass.
    private var pendingDisk: Bool?
    func refreshWhenIdle(measureDisk: Bool) {
        if busy {
            pendingDisk = (pendingDisk ?? false) || measureDisk
        } else {
            refresh(measureDisk: measureDisk)
        }
    }

    /// When the counts last landed. Not for display — for deciding whether a
    /// refresh is worth running at all.
    private(set) var countedAt = Date.distantPast

    /// Catch up with anything that happened outside this app.
    ///
    /// A worktree removed in a terminal — `wt`, `git worktree remove`, the
    /// daily reaper — is invisible here until the five-minute timer, and the
    /// window goes on offering to remove something that is already gone. The
    /// moment someone looks at the window is the moment that matters, and
    /// counts cost about eight seconds, so looking at it is the trigger.
    func catchUp(staleAfter: TimeInterval = 15) {
        refreshRunning()
        refreshWork(diff: true)
        guard Date().timeIntervalSince(countedAt) > staleAfter else { return }
        refreshWhenIdle(measureDisk: false)
    }

    func refresh(measureDisk: Bool, measure paths: [String] = [], then next: (() -> Void)? = nil) {
        guard !busy else { return }
        busy = true
        phase = measureDisk || !paths.isEmpty ? "measuring disk" : "reading repos"
        scanProgress = nil
        engine.refresh(measureDisk: measureDisk, measure: paths, progress: { [weak self] p in
            self?.scanProgress = p
        }) { [weak self] result in
            guard let self else { return }
            self.busy = false
            self.phase = nil
            self.scanProgress = nil
            switch result {
            case .success(let env):
                self.apply(env)
                if self.noteOwnRefresh {
                    self.noteOwnRefresh = false
                    NSLog("work-state: refreshed without the daemon (\(env.worktrees.count) worktrees)")
                }
            case .failure(let e):
                self.error = e.localizedDescription
            }
            next?()
            if let d = self.pendingDisk {
                self.pendingDisk = nil
                self.refresh(measureDisk: d)
            } else if !self.lastSizes.isEmpty, let env = self.envelope {
                // A worktree that appeared since the last full measure: size it
                // now, so the balloon grows when it lands, not at the hour.
                let unseen = env.worktrees.map(\.path)
                    .filter { self.lastSizes[$0] == nil && !self.measureAttempted.contains($0) }
                if !unseen.isEmpty {
                    self.measureAttempted.formUnion(unseen)
                    self.refresh(measureDisk: false, measure: unseen)
                }
            }
        }
    }


    /// One envelope landing, whoever ran the engine: this app or the daemon.
    private func apply(_ incoming: Envelope) {
        var env = incoming
        let previous = Dictionary(uniqueKeysWithValues: (envelope?.worktrees ?? []).map { ($0.path, $0) })
        if !env.measuredDisk {
            for i in env.worktrees.indices {
                let w = env.worktrees[i]
                if w.removal?.state == "check", let old = previous[w.path],
                   old.removalFingerprint == w.removalFingerprint {
                    env.worktrees[i].removal = old.removal ?? w.removal
                }
            }
        }
        if env.measuredDisk {
            disk = (env.totalKb, env.reclaimKb)
            var sizes: [String: (size: Int, reclaim: Int)] = [:]
            for w in env.worktrees { sizes[w.path] = (w.sizeKb, w.reclaimKb) }
            lastSizes = sizes
            lastFolders = Dictionary(env.worktrees.compactMap { w in
                w.folder?.checked == true ? (w.path, w.folder!) : nil }, uniquingKeysWith: { a, _ in a })
        } else {
            // A partial pass measured a few new worktrees; keep theirs
            // and carry every other size, which it left unmeasured.
            let fresh = Set(env.measuredPaths ?? [])
            for i in env.worktrees.indices {
                let w = env.worktrees[i]
                if fresh.contains(w.path), w.sizeKb >= 0 {
                    lastSizes[w.path] = (w.sizeKb, max(w.reclaimKb, 0))
                } else if let s = lastSizes[w.path] {
                    env.worktrees[i].sizeKb = s.size
                    env.worktrees[i].reclaimKb = s.reclaim
                }
                if w.folder?.checked == true {
                    lastFolders[w.path] = w.folder
                } else {
                    env.worktrees[i].folder = FolderInfo.carried(w.folder, over: lastFolders[w.path])
                }
            }
        }
        prLifecycle.observe(env.worktrees, complete: env.notices.isEmpty)
        savePRLifecycle()
        envelope = env
        error = nil
        countedAt = Date()
        announceMerges(); announceReviews(); announceDisk()
    }

    /// An envelope the daemon pushed. Skipped while this app's own refresh is
    /// in flight — that one is at least as fresh and lands in a moment — and
    /// when it is older than what is already showing.
    func applyPushed(_ env: Envelope) {
        guard !busy else { return }
        if let current = envelope, env.generatedAt > 0, env.generatedAt < current.generatedAt { return }
        apply(env)
        if env.measuredDisk { engine.noteReclaim(env.reclaimKb) }
        NSLog("work-state: daemon pushed an envelope (\(env.worktrees.count) worktrees, disk \(env.measuredDisk ? "measured" : "carried"))")
    }


    // MARK: - tasks (M7)
    //
    // What the three-pane window draws: the store's tasks and agent runs
    // (`ws task ls`, `ws agent ls`), the focused task's timeline, diff and log
    // tail. Read through the CLI on daemon events; on the inbox's clock when
    // there is no daemon. Methods are in Workstation+Store.swift.

    @Published var tasks: [TaskRow] = []
    @Published var agents: AgentList = .empty
    @Published var tasksLoaded = false
    @Published var tasksError: String?
    @Published var focusTask: String?
    @Published var focusTab: FocusTab = .agent
    @Published var timelines: [String: TaskTimeline] = [:]
    @Published var diffs: [String: TaskDiff] = [:]
    @Published var diffFile: String?
    @Published var patch: TaskDiff?
    @Published var logTail: [String: String] = [:]
    @Published var workNote: String?
    @Published var agentNote: String?
    @Published var agentBusy: Set<String> = []
    @Published var paletteOpen = false
    @Published var paletteTasksOnly = false
    @Published var paletteQuery = ""
    @Published var paletteIndex = 0
    @Published var confirmation: Confirmation?
    @Published var confirmBusy = false
    @Published var selectedInbox: String?
    @AppStorage("wtmanager.inspectorShown") var inspectorShown = true
    var readingWork = false
    var pendingWork = false
    var workEventTimer: Timer?

    // MARK: - running

    /// What is listening right now. Read on its own channel, so it never
    /// waits behind a counts or disk pass.
    @Published private(set) var running: RunningEnvelope?
    /// Task folders' PR state by path (`task checks`), and what the last
    /// Land action said. Absent for a folder that is not a task.
    @Published private(set) var land: [String: LandStatus] = [:]
    @Published var landNote: [String: String] = [:]
    @Published private(set) var landBusy: Set<String> = []
    private var landReading: Set<String> = []
    /// Test affordance only (`WS_APP_LAND`, with `WS_APP_FOCUS`): unset in use.
    @Published var autoLand: String?
    @Published private(set) var runningError: String?
    /// Servers a stop has been sent for and not yet answered.
    @Published private(set) var stopping: Set<String> = []
    /// What the last stop did, and the server it could not end, if any.
    @Published var stopOutcome: (result: StopResult, server: RunningServer)?
    private var readingRunning = false

    /// Dev servers in worktrees: the sidebar's count.
    var runningCount: Int { running?.serverCount ?? 0 }

    /// The full scan's figure for a worktree, which knows about its PR's
    /// target; the Running read measures against the repo's usual base.
    func behind(of path: String) -> Int? {
        envelope?.worktrees.first { $0.path == path }?.behind
    }

    func refreshRunning() {
        guard !readingRunning else { return }
        readingRunning = true
        engine.live(["--json", "ports"]) { [weak self] result in
            guard let self else { return }
            self.readingRunning = false
            switch result {
            case .success(let data):
                if let env = try? JSONDecoder().decode(RunningEnvelope.self, from: data) {
                    if self.running != env { self.running = env }
                    if self.runningError != env.error { self.runningError = env.error }
                } else {
                    self.runningError = "The list of running servers could not be read."
                }
            case .failure(let error):
                self.runningError = error.localizedDescription
            }
        }
    }

    private func setInbox(_ box: Inbox) {
        if inbox != box { inbox = box }
        if !inboxLoaded { inboxLoaded = true }
    }

    /// Read the inbox through the CLI. `--quick` ranks against the engine's
    /// last saved answer instead of reading every repo again; the CLI still
    /// asks the daemon first when one is up.
    func refreshInbox() {
        guard !readingInbox else { return }
        readingInbox = true
        engine.live(["--json", "inbox", "--quick"]) { [weak self] result in
            guard let self else { return }
            self.readingInbox = false
            if case .success(let data) = result, let box = try? JSONDecoder().decode(Inbox.self, from: data) {
                self.setInbox(box)
            }
            // An engine without `inbox` fails here: the page says so, nothing else changes.
        }
    }

    /// Type into the agent's own session, exactly as if typed there. The
    /// engine checks that the process is still the one it started first.
    func reply(_ item: InboxItem, _ text: String, done: @escaping (Bool) -> Void) {
        let words = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let run = item.runId, !words.isEmpty, replying == nil else { done(false); return }
        replying = run
        inboxNote = nil
        engine.live(["--json", "agent", "reply", run, words]) { [weak self] result in
            guard let self else { return }
            self.replying = nil
            var ok = false
            switch result {
            case .success(let data):
                let o = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
                ok = (o["status"] as? String) == "sent"
                self.inboxNote = ok ? "Sent to \(item.tool ?? "the agent")."
                    : "Not sent: " + ((o["reason"] as? String) ?? (o["status"] as? String) ?? "unknown")
            case .failure(let error):
                self.inboxNote = "Not sent: " + error.localizedDescription
            }
            done(ok)
            self.refreshInbox()
        }
    }

    /// An item's one action, done the app's way where the app has one: a
    /// terminal for an agent, the browser for a PR, the folder for a folder.
    /// Anything that changes something is left to the CLI command, copied.
    func act(_ item: InboxItem) {
        inboxNote = nil
        let argv = item.action.argv ?? []
        if item.kind.hasPrefix("agent."), let task = item.taskId {
            var args = ["--json", "task", "open", task]
            if argv.count > 4, argv[1] == "task", argv[2] == "open" { args.append(argv[4]) }
            args += ["--terminal", terminalApp]
            engine.live(args) { [weak self] result in
                guard let self else { return }
                switch result {
                case .success(let data):
                    if let r = try? JSONDecoder().decode(TaskOpenResult.self, from: data) {
                        self.inboxNote = r.ok ? (r.note.isEmpty ? nil : r.note + ".") : "Could not open a terminal: " + r.error
                    }
                case .failure(let error): self.inboxNote = error.localizedDescription
                }
            }
            return
        }
        if let url = item.url, let u = URL(string: url), u.scheme == "https", u.host != nil {
            NSWorkspace.shared.open(u); return
        }
        if item.kind == "pr.unknown" { refreshWhenIdle(measureDisk: false); refreshInbox(); return }
        if item.kind == "server.stale" { page = .running; return }
        if item.kind.hasPrefix("folder."), let p = item.path {
            query = ""; verdictFilter = nil; page = .folders; focusPath = p; return
        }
        if item.kind == "leftover.unlinked", let p = item.path {
            NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: p); return
        }
        copyCommand(item)
    }

    func copyCommand(_ item: InboxItem) {
        guard !item.action.command.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(item.action.command, forType: .string)
        inboxNote = "Copied: \(item.action.command)"
    }

    /// Hide an item until it means something new (its key changes).
    func dismiss(_ item: InboxItem) {
        inbox = Inbox(items: inbox.items.filter { $0.key != item.key },
                      needsYou: max(0, inbox.needsYou - (item.rank <= 5 ? 1 : 0)), engine: inbox.engine)
        engine.live(["inbox", "dismiss", item.key]) { [weak self] _ in self?.refreshInbox() }
    }

    /// Ask the engine to stop one server. It checks again that the pid is
    /// still the process shown here before it signals anything.
    func stop(_ server: RunningServer, force: Bool = false) {
        guard !stopping.contains(server.id) else { return }
        stopping.insert(server.id)
        stopOutcome = nil
        engine.live(server.stopArguments(force: force)) { [weak self] result in
            guard let self else { return }
            self.stopping.remove(server.id)
            switch result {
            case .success(let data):
                if let answer = try? JSONDecoder().decode(StopResult.self, from: data) {
                    self.stopOutcome = (answer, server)
                } else {
                    self.runningError = "The engine's answer to the stop could not be read."
                }
            case .failure(let error):
                self.runningError = error.localizedDescription
            }
            self.refreshRunning()
        }
    }

    /// What the last "Open terminal" said, when there is something to say:
    /// the terminal it fell back to, or why it could not open.
    @Published var taskNote: String? = nil

    /// The task's tmux session in a new window of the terminal chosen in
    /// Settings. The engine does the opening (`ws task open`), so the CLI and
    /// the window can never disagree on what "open" runs.
    func openTaskTerminal(_ task: RunningTask) {
        taskNote = nil
        engine.live(task.openArguments(terminal: terminalApp)) { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let data):
                if let r = try? JSONDecoder().decode(TaskOpenResult.self, from: data) {
                    self.taskNote = r.ok ? (r.note.isEmpty ? nil : r.note + ".")
                        : "Could not open a terminal: " + r.error
                } else {
                    self.taskNote = "The engine's answer could not be read."
                }
            case .failure(let error):
                self.taskNote = error.localizedDescription
            }
            self.refreshRunning()
        }
    }

    /// The task's server output, in whatever opens `.log` files (Console).
    func openTaskLog(_ task: RunningTask) {
        guard !task.logPath.isEmpty, FileManager.default.fileExists(atPath: task.logPath) else {
            taskNote = "Task \(task.id) has no log yet."
            return
        }
        NSWorkspace.shared.open(URL(fileURLWithPath: task.logPath))
    }

    /// The id that means "not one of ours".
    static let ownFigure = "own"

    var usingOwnImage: Bool { figure == Self.ownFigure && OwnFace.exists }

    /// One frame of the character, at the size asked for.
    ///
    /// The blink is applied here rather than in the art, because it belongs to
    /// the clock and not to the mood: every mood that has its eyes open blinks,
    /// and the ones already shut simply keep them shut.
    func image(height: CGFloat, frame: Int = 0, blinking: Bool = false, glancing: Bool = false,
               detailed: Bool = false,
               showSignal: Bool = true, walking: Bool = false, facesLeft: Bool = false) -> NSImage? {
        if usingOwnImage {
            // Custom pictures get the same status badge as every character.
            // Before the first envelope, the badge says the scan is working.
            guard let image = OwnFace.image(fitting: height, tint: nil) else { return nil }
            guard showSignal else { return image }
            return MascotSignal.adding(to: image, mood: face?.mood ?? "working", tint: face?.tint,
                                       facesLeft: facesLeft)
        }
        return mascot?.image(figure: figure,
                             gauge: face?.gauge ?? 0,
                             eyes: blinking ? "shut" : glancing ? "glance" : (face?.eyes ?? "shut"),
                             frame: frame,
                             skin: skin,
                             tint: face?.tint ?? "#8b93a1",
                             fitting: height, mood: face?.mood ?? "working", detailed: detailed,
                             showSignal: showSignal, walking: walking, facesLeft: facesLeft)
    }

    /// The next coat along, wrapping.
    ///
    /// Bound to clicking the character rather than buried in a menu: a
    /// mascot that does something when you poke it is the one control in
    /// this window anybody discovers without being told, and a coat is the
    /// safest thing a stray click can change — it means nothing, it is
    /// visible immediately, and one more click undoes it.
    /// Remembered coat per character, falling back to the coat the character was drawn in.
    func savedCoat(for figureId: String) -> String {
        let saved = UserDefaults.standard.dictionary(forKey: figureCoatsKey) as? [String: String]
        if let coat = saved?[figureId], mascot?.skins[coat] != nil { return coat }
        return Mascot.drawnCoats[figureId] ?? mascot?.defaultSkin ?? "acorn"
    }

    func selectFigure(_ id: String) {
        figure = id
        if id != Self.ownFigure {
            skin = savedCoat(for: id)
        }
    }

    func selectSkin(_ coat: String) {
        skin = coat
        guard figure != Self.ownFigure else { return }
        var saved = (UserDefaults.standard.dictionary(forKey: figureCoatsKey) as? [String: String]) ?? [:]
        saved[figure] = coat
        UserDefaults.standard.set(saved, forKey: figureCoatsKey)
    }

    /// Pick a fresh character (different from the current one) and a fitting coat.
    func surpriseMascot() {
        guard let figures = mascot?.figures, figures.count > 1 else { return }
        let choices = figures.filter { $0.id != figure }
        guard let pick = choices.randomElement() else { return }
        figure = pick.id
        if Bool.random(), let coats = mascot?.skins.keys.sorted(), let coat = coats.randomElement() {
            selectSkin(coat)
        } else {
            skin = savedCoat(for: pick.id)
        }
    }

    var currentMascotName: String {
        if usingOwnImage { return "Yours" }
        return mascot?.figures.first(where: { $0.id == figure })?.name ?? "Wity"
    }

    /// Jump straight to freeable folders when clicking the disk balloon.
    func showFreeable() {
        query = ""
        madeByFilter = nil
        page = .folders
        let hasSafe = folderRows.contains { $0.folder?.verdict == "safe" } || !emptyLocations.isEmpty
        verdictFilter = hasSafe ? "safe" : nil
    }

    func nextCharacter() {
        guard let figures = mascot?.figures, !figures.isEmpty else { return }
        let next = figures.firstIndex(where: { $0.id == figure }).map { ($0 + 1) % figures.count } ?? 0
        selectFigure(figures[next].id)
    }

    func nextSkin() {
        guard let names = mascot?.skins.keys.sorted(), !names.isEmpty else { return }
        let i = names.firstIndex(of: skin).map { $0 + 1 } ?? 0
        selectSkin(names[i % names.count])
    }

    /// Ask for a picture and adopt it. Returns false if the person cancelled
    /// or the file was not an image this machine can decode.
    @discardableResult
    func chooseOwnImage() -> Bool {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.image]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.prompt = "Use this"
        panel.message = "Pick a picture to stand in for the character. It is "
            + "reduced to the same 22 pixels the characters are drawn on, and "
            + "the status colour becomes its outline."
        guard panel.runModal() == .OK, let url = panel.url else { return false }
        guard OwnFace.adopt(url) else {
            error = "That file could not be read as an image."
            return false
        }
        figure = Self.ownFigure
        return true
    }

    // MARK: - first run

    /// Nobody has told the tool where the repositories are.
    var unconfigured: Bool { envelope?.unconfigured ?? false }
    var candidates: [RootCandidate] { envelope?.candidates ?? [] }
    /// True while the roots are being written and the first real scan runs.
    @Published private(set) var adopting = false
    @Published private(set) var settingsError: String?

    /// Take these folders as the roots, then read them.
    ///
    /// Written through the engine rather than by encoding JSON here: the
    /// config file has six other keys and a default for each, and a second
    /// writer that knows about one of them is how the other five get dropped
    /// by whichever process saved last.
    func adopt(roots: [String]) { setRoots(roots) }

    func setRoots(_ roots: [String]) {
        guard !adopting else { return }
        adopting = true
        settingsError = nil
        let args = roots.isEmpty ? ["config", "--clear-roots"]
                                 : ["config"] + roots.flatMap { ["--roots", $0] }
        engine.run(args) { [weak self] result in
            guard let self else { return }
            self.adopting = false
            if case .failure(let e) = result {
                self.settingsError = "Could not save folders: \(e.localizedDescription)"
                self.error = self.settingsError
                return
            }
            self.showingSettings = false
            // Counts first and disk behind them, exactly as at launch — the
            // first scan of a machine nobody has measured is the slow one.
            if self.busy {
                self.refreshWhenIdle(measureDisk: true)
            } else {
                self.refresh(measureDisk: false) { [weak self] in
                    self?.refresh(measureDisk: true)
                }
            }
        }
    }

    /// For a machine that keeps its code somewhere the conventions do not name.
    func chooseRoot() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.prompt = "Scan this"
        panel.message = "Pick the folder your repositories live in. "
            + "work-state looks three levels down, and never writes to them."
        guard panel.runModal() == .OK, !panel.urls.isEmpty else { return }
        adopt(roots: panel.urls.map(\.path))
    }

    /// Land on one folder: every filter off, so it is on the page, opened and
    /// scrolled into view.
    func show(_ w: Worktree) {
        query = ""
        verdictFilter = nil
        page = .folders
        focusPath = w.path
    }

    var filtering: Bool { !query.isEmpty || verdictFilter != nil || madeByFilter != nil }

    /// The search field: one rule for the page and the status bar's "N shown".
    func passes(_ w: Worktree) -> Bool {
        guard !query.isEmpty else { return true }
        let q = query.lowercased()
        return w.repo.lowercased().contains(q)
            || (w.branch ?? "").lowercased().contains(q)
            || URL(fileURLWithPath: w.path).lastPathComponent.lowercased().contains(q)
    }

    /// "1 commit", "2 commits": a count, where the sentence supplies the verb.
    static func count(_ n: Int, _ noun: String) -> String {
        n == 1 ? "1 \(noun)" : "\(n) \(noun)s"
    }

    /// A size, with the unit spelled far enough to be a unit. `348M` sitting in
    /// a row of plain counts — 3 needing you, 17 forgotten, 56 commits only
    /// here — reads as "348 million", which is what that column shape usually
    /// means. `MB` cannot be read as anything else, and costs one character.
    /// Kept in step with `human()` in the engine, which formats the same
    /// numbers for the table.
    /// "27 GB", with a space that cannot break: the number and its unit are
    /// two words. The engine's own text keeps its compact form.
    static func human(_ kb: Int) -> String {
        let compact: String = DiskSize.human(kb)
        guard let unit = compact.firstIndex(where: { $0.isLetter }), unit != compact.startIndex else { return compact }
        return String(compact[..<unit]) + "\u{00A0}" + String(compact[unit...])
    }
}

// MARK: - reclaim

extension Store {
    /// What cleaning up could free — the header line and the balloon's number,
    /// from one calculation.
    var freeable: DiskBalloon.Freeable? { DiskBalloon.freeable(envelope?.worktrees ?? []) }

    /// Every checkout with rebuildable output, main checkouts included: most
    /// of the caches live in the repos themselves, which no delete reaches.
    var cacheCandidates: [Worktree] { (envelope?.worktrees ?? []).filter { $0.reclaimKb > 0 } }
}


// MARK: - actions
//
// Two rules hold this together.
//
// **Scope is explicit.** Every action carries the exact paths it will touch, so
// "clean this one worktree" and "clean everything" are the same code with a
// different list rather than two behaviours that can drift apart. A bulk sweep
// is the special case, not the default.
//
// **You approve the dry run's own output.** Not a sentence describing it. A
// description drifts from the thing it describes; its own output cannot.

extension Store {
    enum ActionKind: String, CaseIterable, Identifiable {
        case reap, clean
        var id: String { rawValue }
        var verb: String {
            switch self {
            case .reap:  return "Remove"
            case .clean: return "Delete"
            }
        }
        var icon: String {
            switch self {
            case .reap:  return "scissors"
            case .clean: return "sparkles"
            }
        }
    }

    struct Action: Identifiable, Equatable {
        let kind: ActionKind
        /// Empty means everything in scope — which is why it is never the default
        /// anywhere in the UI.
        var paths: [String] = []
        var staleOnly = false
        /// For merged PRs held back only by uncommitted edits: save the
        /// edits, then remove. A different plan from a plain removal, and the
        /// engine refuses it for anything else.
        var discardChanges = false
        /// Worktrees as folders: also removes unfinished ones whose commits
        /// are all on a remote, since the branch outlives the folder.
        var folders = false
        /// You are done with the work in these folders: delete them even with
        /// unsaved work, which the engine saves or names first.
        var discardWork = false
        var id: String { "\(kind.rawValue)/\(paths.joined(separator: ","))/\(staleOnly)/\(discardChanges)/\(folders)/\(discardWork)" }

        var single: Bool { paths.count == 1 }

        var title: String {
            if discardWork {
                return single ? "Delete this folder, unsaved work included"
                              : "Delete \(paths.count) folders, unsaved work included"
            }
            if folders {
                return single ? "Delete this folder" : "Delete \(paths.count) folders"
            }
            if discardChanges {
                return single ? "Save changes and remove this worktree"
                              : "Save changes and remove merged worktrees"
            }
            switch (kind, single, staleOnly) {
            case (.reap, true, _):      return "Review removal of this worktree"
            case (.reap, false, _):     return "Review worktree removal"
            case (.clean, true, _):     return "Reclaim this worktree's build output"
            case (.clean, false, true): return "Reclaim build output from idle folders"
            case (.clean, false, false):return "Reclaim build output everywhere"
            }
        }

        var blurb: String {
            if discardWork {
                return "You are done with this work, so it goes, but not without a copy. Edits are saved as a patch, commits stay on their branch or are saved as a bundle when they are on none, and only unrecognised files too large to set aside are deleted outright."
            }
            if folders {
                return "Each folder is deleted through git, which keeps its branch. Nothing that exists only on this Mac goes: .env files and keys are set aside, and stray edits on merged or review folders are saved first."
            }
            if discardChanges {
                return "For pull requests that merged with every commit inside them. Uncommitted edits are saved as a patch and untracked files copied and verified, then the worktree is removed."
            }
            switch kind {
            case .reap:
                return "Removes only eligible worktrees. Protected files and small unclassified files are copied and verified first. Work at risk is kept in place."
            case .clean:
                return "Deletes only what a build or install would put back. Environment files, keys and anything unrecognised are left alone."
            }
        }

        /// The dry run, as a machine-readable plan. `--json` is a global flag
        /// and has to precede the subcommand.
        var previewArgs: [String] {
            var a = ["--json", kind.rawValue]
            if kind == .clean && staleOnly && paths.isEmpty { a += ["--stale"] }
            if kind == .reap && discardChanges { a += ["--discard-changes"] }
            if kind == .reap && folders { a += ["--folders"] }
            if kind == .reap && discardWork { a += ["--discard-work"] }
            // The preview asks the remote, so what you review is current. The
            // commit does not ask again: it acts on exactly what was reviewed.
            if kind == .reap && !paths.isEmpty && UserDefaults.standard.bool(forKey: SettingKey.fetch) {
                a += ["--fetch"]
            }
            if kind == .reap && UserDefaults.standard.bool(forKey: SettingKey.branch) { a += ["--delete-branch"] }
            for p in paths { a += ["--path", p] }
            return a
        }

        /// The commit names the *set* the preview showed, not the filter that
        /// produced it: every path explicitly, plus the plan's hash, which the
        /// engine recomputes and refuses to act on if it no longer matches.
        /// Re-running the filter would delete whatever entered scope between
        /// the preview and the click without it ever having been on screen.
        func commitArgs(for preview: PlanResult) -> [String] {
            var a = [kind.rawValue]
            if kind == .clean && staleOnly && paths.isEmpty { a += ["--stale"] }
            if kind == .reap && discardChanges { a += ["--discard-changes"] }
            if kind == .reap && folders { a += ["--folders"] }
            if kind == .reap && discardWork { a += ["--discard-work"] }
            // Whether branches go is part of the plan's hash. It is read from
            // the reviewed plan, not the switch, so flipping the switch after
            // a review cannot change what that review approved.
            if kind == .reap && !preview.branches.isEmpty { a += ["--delete-branch"] }
            for p in preview.paths { a += ["--path", p] }
            return a + ["--plan", preview.plan, "--yes"]
        }
    }

    /// What `reap --json` / `clean --json` print: the dry run's own text, and
    /// the exact set it describes.
    struct PlanResult: Decodable {
        struct Skipped: Decodable {
            let path: String
            let repo: String
            let name: String
            let why: String
            let override: String
        }
        let kind: String
        let text: String
        let paths: [String]
        let plan: String
        var count: Int = 0
        var kb: Int = 0
        var skipped: [Skipped] = []
        var precious: [String: [String]] = [:]
        /// Where reap copies `precious` before removing; empty when they are
        /// discarded instead.
        var keptIn: String = ""
        /// Whether `unknown` is set aside with them rather than deleted.
        var keepsUnknown: Bool = false
        var unknown: [String: [String]] = [:]
        var entries: [String: [String]] = [:]
        /// Uncommitted edits each removal saves, then discards.
        var changes: [String: [String]] = [:]
        var changesKeptIn: String = ""
        /// Commits on no remote, and where each set ends up.
        var commits: [String: String] = [:]
        /// Finished branches that go with their folders, by folder path.
        var branches: [String: String] = [:]
        /// Protected files that are the main checkout's own copy: not set aside.
        var duplicates: [String: [String]] = [:]
        /// Unrecognised files too large to set aside, deleted with the folder.
        var droppedUnknown: [String: [String]] = [:]
        var done: Bool = false
        var removed: Int = 0
        var completedPaths: [String] = []
        var freedKb: Int = 0
        var failed: Int = 0
        var rc: Int = 0
        enum CodingKeys: String, CodingKey {
            case kind, text, paths, plan, count, kb, skipped, precious, unknown, entries, changes, commits
            case branches, duplicates
            case done, removed, failed, rc
            case changesKeptIn = "changes_kept_in"
            case droppedUnknown = "dropped_unknown"
            case freedKb = "freed_kb"
            case completedPaths = "completed_paths"
            case keptIn = "kept_in"
            case keepsUnknown = "keeps_unknown"
        }
        init(from d: Decoder) throws {
            let c = try d.container(keyedBy: CodingKeys.self)
            kind = try c.decode(String.self, forKey: .kind)
            text = try c.decode(String.self, forKey: .text)
            paths = try c.decode([String].self, forKey: .paths)
            plan = try c.decode(String.self, forKey: .plan)
            count = try c.decodeIfPresent(Int.self, forKey: .count) ?? 0
            kb = try c.decodeIfPresent(Int.self, forKey: .kb) ?? 0
            skipped = try c.decodeIfPresent([Skipped].self, forKey: .skipped) ?? []
            precious = try c.decodeIfPresent([String: [String]].self, forKey: .precious) ?? [:]
            keptIn = try c.decodeIfPresent(String.self, forKey: .keptIn) ?? ""
            keepsUnknown = try c.decodeIfPresent(Bool.self, forKey: .keepsUnknown) ?? false
            unknown = try c.decodeIfPresent([String: [String]].self, forKey: .unknown) ?? [:]
            entries = try c.decodeIfPresent([String: [String]].self, forKey: .entries) ?? [:]
            changes = try c.decodeIfPresent([String: [String]].self, forKey: .changes) ?? [:]
            branches = try c.decodeIfPresent([String: String].self, forKey: .branches) ?? [:]
            duplicates = try c.decodeIfPresent([String: [String]].self, forKey: .duplicates) ?? [:]
            changesKeptIn = try c.decodeIfPresent(String.self, forKey: .changesKeptIn) ?? ""
            commits = try c.decodeIfPresent([String: String].self, forKey: .commits) ?? [:]
            droppedUnknown = try c.decodeIfPresent([String: [String]].self, forKey: .droppedUnknown) ?? [:]
            done = try c.decodeIfPresent(Bool.self, forKey: .done) ?? false
            removed = try c.decodeIfPresent(Int.self, forKey: .removed) ?? 0
            completedPaths = try c.decodeIfPresent([String].self, forKey: .completedPaths) ?? []
            freedKb = try c.decodeIfPresent(Int.self, forKey: .freedKb) ?? 0
            failed = try c.decodeIfPresent(Int.self, forKey: .failed) ?? 0
            rc = try c.decodeIfPresent(Int.self, forKey: .rc) ?? 0
        }
    }

    struct Plan: Identifiable {
        enum Stage { case previewing, reviewing, committing, done, failed, changed }

        let id = UUID()
        let action: Action
        var stage: Stage = .previewing
        var preview: PlanResult?
        var result: PlanResult?
        var error: String?
        /// The last thing the engine said about how far along it is.
        var progress: Engine.Progress?
        /// When the current stage began, so a wait can say how long it has
        /// been waiting. An indeterminate spinner over ninety seconds is
        /// indistinguishable from a hang; the same spinner over "48s" is not.
        var since = Date()

        var running: Bool { stage == .previewing || stage == .committing }
        var done: Bool { stage == .done }
        var failed: String? { stage == .failed ? (error ?? "failed") : nil }
        var output: String { (stage == .done ? result?.text : preview?.text) ?? "" }
        /// Nothing in the set. The verb said so itself, in its own count.
        var empty: Bool { stage == .reviewing && (preview?.paths.isEmpty ?? true) }
    }

    func preview(_ action: Action) {
        let request = Plan(action: action)
        plan = request
        engine.run(action.previewArgs, progress: { [weak self] p in
            guard let self, var plan = self.plan, plan.id == request.id else { return }
            plan.progress = p
            self.plan = plan
        }) { [weak self] result in
            guard let self, var p = self.plan, p.id == request.id else { return }
            switch result {
            case .success(let text):
                if let parsed = Self.decodePlan(text) {
                    p.preview = parsed
                    for skip in parsed.skipped {
                        if let i = self.envelope?.worktrees.firstIndex(where: { $0.path == skip.path }),
                           action.kind == .reap {
                            self.envelope?.worktrees[i].removal = RemovalInfo(state: "blocked", reason: skip.why)
                        }
                    }
                    p.stage = .reviewing
                } else {
                    p.error = "could not read the plan:\n" + text
                    p.stage = .failed
                }
            case .failure(let e):
                p.error = e.localizedDescription
                p.stage = .failed
            }
            p.progress = nil
            p.since = Date()
            self.plan = p
        }
    }

    func commit() {
        guard var p = plan, p.stage == .reviewing, let preview = p.preview,
              !preview.paths.isEmpty else { return }
        let planID = p.id
        let action = p.action
        p.stage = .committing
        p.progress = nil
        p.since = Date()
        planHidden = false
        plan = p
        var absorbed = false
        engine.run(["--json"] + action.commitArgs(for: preview), progress: { [weak self] pr in
            guard let self, var plan = self.plan, plan.id == planID else { return }
            plan.progress = pr
            self.plan = plan
        }) { [weak self] result in
            guard let self, var p = self.plan, p.id == planID else { return }
            switch result {
            case .success(let text):
                p.result = Self.decodePlan(text)
                if p.result?.done == true { p.stage = .done }
                else { p.stage = .failed; p.error = "The engine returned an unreadable result. Refresh before trying again." }
                absorbed = p.result.map { self.absorb($0, from: preview) } ?? false
            case .failure(let e):
                // Exit 3 is the engine refusing: the set moved under the
                // preview. Not an error to read, a preview to redo.
                if let parsed = Self.decodePlan(e.localizedDescription), parsed.rc == 3 {
                    p.result = parsed
                    p.stage = .changed
                } else if let parsed = Self.decodePlan(e.localizedDescription), parsed.done {
                    p.result = parsed
                    p.stage = .done
                } else {
                    p.error = e.localizedDescription
                    p.stage = .failed
                }
            }
            p.progress = nil
            p.since = Date()
            self.plan = p
            // Hidden while it worked: a finished run reports through the
            // banner, and anything that needs a decision brings the sheet back.
            let wasHidden: Bool = self.planHidden
            self.planHidden = false
            if wasHidden, p.stage == .done, (p.result?.failed ?? 0) == 0 { self.plan = nil }
            if p.stage == .done, let r = p.result {
                self.completion = p
                if self.history.reward(id: p.id, done: r.done, completed: r.completedPaths.count, freedKb: r.freedKb) {
                    self.saveHistory()
                    if r.failed == 0, r.freedKb > 0 {
                        let cheer = Face.cheer(freedKb: r.freedKb)
                        self.cheer = cheer
                        Task { @MainActor [weak self] in
                            try? await Task.sleep(nanoseconds: 6_000_000_000)
                            if self?.cheer?.meaning == cheer.meaning { self?.cheer = nil }
                        }
                    }
                }
                let message = r.failed > 0 ? "Operation finished with \(r.failed) issues" : "Operation completed"
                NSAccessibility.post(element: NSApplication.shared, notification: .announcementRequested,
                                     userInfo: [.announcement: message,
                                                .priority: NSAccessibilityPriorityLevel.high.rawValue])
            }
            // Counts, not bytes. Re-measuring the disk here walks every
            // worktree again — a minute and a half of spinner immediately
            // after the one thing on this window that already knows the
            // answer, because the engine reported exactly what it freed and
            // `absorb` has already applied it. The hourly pass trues it up.
            // What failed may have lost some of its files on the way, so its
            // size is measured again, alone; everything else is known.
            let failed = Set(preview.paths).subtracting(p.result?.completedPaths ?? [])
            if absorbed, !failed.isEmpty, !self.busy {
                self.refresh(measureDisk: false, measure: Array(failed))
            } else {
                self.refreshWhenIdle(measureDisk: !absorbed)
            }
        }
    }

    /// Apply an outcome the engine has already measured, rather than asking
    /// for the whole machine to be walked again.
    ///
    /// A partial run too. The engine names every path it completed, and its
    /// freed figure counts only those, so what went can be taken off the page
    /// at once. Waiting for a full re-measure instead left deleted folders on
    /// screen for minutes, as if the delete had not happened. The paths that
    /// failed are measured again on their own, in `commit`.
    @discardableResult
    private func absorb(_ r: PlanResult, from preview: PlanResult) -> Bool {
        guard r.done, !r.completedPaths.isEmpty || r.failed == 0, var env = envelope else { return false }
        let touched = Set(r.completedPaths)
        switch plan?.action.kind {
        case .reap:
            // The rebuildable total only ever counted these worktrees' caches,
            // so that is all it loses. Subtracting everything freed took the
            // whole worktrees out of it: 36 GB removed turned 68 GB of caches
            // into "32 GB rebuildable" when 57 GB were still there, and the
            // engine carried the wrong figure forward until the hourly measure.
            let removedCaches = env.worktrees.filter { touched.contains($0.path) }
                .reduce(0) { $0 + max($1.reclaimKb, 0) }
            env.worktrees.removeAll { touched.contains($0.path) }
            let freed = r.freedKb
            disk = disk.map { (total: max($0.total - freed, 0), reclaim: max($0.reclaim - removedCaches, 0)) }
        case .clean:
            for i in env.worktrees.indices where touched.contains(env.worktrees[i].path) {
                env.worktrees[i].sizeKb = max(env.worktrees[i].sizeKb - env.worktrees[i].reclaimKb, 0)
                env.worktrees[i].reclaimKb = 0
                // Not cleared: a counts-only refresh reads these back, and an
                // absent entry means "unknown", which would show the row's
                // size as a dash for the next hour.
                lastSizes[env.worktrees[i].path] = (env.worktrees[i].sizeKb, 0)
            }
            disk = disk.map { (total: max($0.total - r.freedKb, 0),
                               reclaim: max($0.reclaim - r.freedKb, 0)) }
        case .none:
            return false
        }
        // Keep the envelope internally consistent, or half the window updates
        // and half does not. `counts` drives the menu bar's number, the
        // sidebar badges and every derived figure — leaving it alone after
        // removing five worktrees from `worktrees` meant the list emptied
        // while the count beside it went on claiming they were there, until
        // the refresh landed eight seconds later. That gap is the whole of
        // "it doesn't feel like it refreshed".
        //
        // Only counts, and only by grouping: that is arithmetic over rows we
        // already have. The headline, the mood and the face are the engine's
        // *judgement*, and re-deriving those here is how two implementations
        // of one rule start disagreeing. They stay as the engine left them
        // until the engine speaks again, which is the refresh below.
        env.counts = Dictionary(grouping: env.worktrees, by: \.status)
            .mapValues(\.count)
        // And drop the tag this action just answered, rather than leaving it
        // asserting a number that is now zero. Subtracting a fact the action
        // resolved is not re-running the rule that produced it.
        let answered = plan?.action.kind == .reap ? "folders" : "reclaim"
        env.insights.removeAll { $0.id == answered }
        envelope = env
        if plan?.action.kind == .reap { for p in touched { lastSizes[p] = nil } }
        engine.noteReclaim(disk?.reclaim ?? 0)
        return true
    }

    private static func decodePlan(_ text: String) -> PlanResult? {
        // The engine emits one JSON line. Parse that line independently of
        // stderr; a warning mentioning {braces} must not hide a partial result.
        for line in text.split(separator: "\n") {
            if let result = try? JSONDecoder().decode(PlanResult.self, from: Data(line.utf8)) {
                return result
            }
        }
        return nil
    }

    func reveal(_ w: Worktree) {
        NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: w.path)
    }

    func openInTerminal(_ w: Worktree) {
        if !OpenWith.open(w.path, with: terminalApp) {
            OpenWith.open(w.path, with: "com.apple.Terminal")
        }
    }

    /// The editor chosen in Settings, or the first one installed; nil if none.
    var editorChoice: OpenWith.App? {
        let found: [OpenWith.App] = OpenWith.installed(OpenWith.editors)
        return found.first { $0.id == editorApp } ?? found.first
    }

    func openInEditor(_ w: Worktree) {
        guard let editor = editorChoice else { NSSound.beep(); return }
        OpenWith.open(w.path, with: editor.id)
    }

    /// Pick a Claude Code session back up where it left off. Claude resumes a
    /// worktree session from the repo's main checkout, by the worktree's name,
    /// so that is the command; Terminal runs it from a one-line script.
    func resumeInClaude(_ w: Worktree) {
        let folder = URL(fileURLWithPath: w.path)
        let name = folder.lastPathComponent
        let parent = folder.deletingLastPathComponent()
        let grand = parent.deletingLastPathComponent()
        guard parent.lastPathComponent == "worktrees", grand.lastPathComponent == ".claude" else {
            openInTerminal(w)
            return
        }
        // `<repo>/.claude/worktrees/<name>`: three steps up is the repo.
        let repo = grand.deletingLastPathComponent().path
        func quoted(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }
        let script = "#!/bin/zsh -l\nrm -f -- \"$0\"\ncd \(quoted(repo)) && exec claude --worktree \(quoted(name)) --resume\n"
        let file = FileManager.default.temporaryDirectory
            .appendingPathComponent("wt-manager-resume-\(UUID().uuidString).command")
        do {
            try script.write(to: file, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: file.path)
            NSWorkspace.shared.open(file)
        } catch {
            NSSound.beep()
        }
    }

    /// A one-sentence engine command: unlock, prune, push. Its last line is
    /// shown as a note, and the list is read again so the result is on screen.
    func runCommand(_ args: [String]) {
        guard !commandRunning else { return }
        commandRunning = true
        engine.run(args) { [weak self] result in
            guard let self else { return }
            self.commandRunning = false
            switch result {
            case .success(let text): self.commandNote = Store.lastLine(text)
            case .failure(let e): self.commandNote = Store.lastLine(e.localizedDescription)
            }
            self.refreshWhenIdle(measureDisk: false)
        }
    }

    /// The other way to be rid of a folder: the whole thing to the Trash,
    /// intact, then git told it is gone. Nothing is freed until the Trash is
    /// emptied, and until then it can be put back and re-registered.
    func moveToTrash(_ w: Worktree) {
        guard !commandRunning else { return }
        let main: String? = envelope?.worktrees.first { other in
            other.primary && (w.repoId != nil ? other.repoId == w.repoId : other.repo == w.repo)
        }?.path
        do {
            try FileManager.default.trashItem(at: URL(fileURLWithPath: w.path), resultingItemURL: nil)
        } catch {
            commandNote = "Could not move it to the Trash: " + error.localizedDescription
            return
        }
        if let main {
            runCommand(["prune", "--path", main, "--yes"])
        } else {
            commandNote = "Moved to the Trash. Its git entry is cleared on the next prune."
            refreshWhenIdle(measureDisk: false)
        }
    }

    static func lastLine(_ text: String) -> String {
        let lines: [String] = text.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }
        return lines.last { !$0.isEmpty } ?? "Done"
    }

    // MARK: - land (M6)

    /// Read a task folder's PR state (`task checks`). A folder that is not a
    /// task answers with an error, and gets no Land line or actions.
    func readLand(_ path: String) {
        guard !landReading.contains(path) else { return }
        landReading.insert(path)
        engine.live(LandStatus.checksArguments(path: path), timeout: 60) { [weak self] result in
            guard let self else { return }
            self.landReading.remove(path)
            if case .success(let data) = result, let s = try? JSONDecoder().decode(LandStatus.self, from: data) {
                if self.land[path] != s { self.land[path] = s }
            } else {
                self.land[path] = nil
            }
        }
    }

    /// The drafted PR, for the confirm sheet. Opens nothing.
    func draftPR(_ path: String, done: @escaping (PRDraft?) -> Void) {
        landNote[path] = nil
        engine.live(PRDraft.previewArguments(path: path), timeout: 60) { [weak self] result in
            if case .success(let data) = result, let d = try? JSONDecoder().decode(PRDraft.self, from: data) {
                done(d)
            } else {
                if case .failure(let e) = result { self?.landNote[path] = Store.lastLine(e.localizedDescription) }
                done(nil)
            }
        }
    }

    func openPR(_ path: String) {
        guard !landBusy.contains(path) else { return }
        landBusy.insert(path)
        engine.live(PRDraft.commitArguments(path: path), timeout: 120) { [weak self] result in
            guard let self else { return }
            self.landBusy.remove(path)
            switch result {
            case .success(let data):
                let d = try? JSONDecoder().decode(PRDraft.self, from: data)
                self.landNote[path] = d?.url.isEmpty == false ? "Opened " + (d?.url ?? "") : "PR: " + (d?.status ?? "no answer")
            case .failure(let e): self.landNote[path] = Store.lastLine(e.localizedDescription)
            }
            self.readLand(path)
            self.refreshInbox()
        }
    }

    /// What would merge, for the confirm sheet: the engine's dry run.
    func planMerge(_ path: String, done: @escaping (MergePlan?) -> Void) {
        landNote[path] = nil
        engine.live(MergePlan.previewArguments(path: path), timeout: 90) { [weak self] result in
            if case .success(let data) = result, let p = try? JSONDecoder().decode(MergePlan.self, from: data) {
                if p.status == "refused" { self?.landNote[path] = p.reason }
                done(p)
            } else {
                if case .failure(let e) = result { self?.landNote[path] = Store.lastLine(e.localizedDescription) }
                done(nil)
            }
        }
    }

    /// Merge exactly the plan that was confirmed, then offer the cleanup: the
    /// engine's own delete review, which deletes nothing until confirmed there.
    func merge(_ path: String, _ plan: MergePlan) {
        guard let args = plan.commitArguments(path: path), !landBusy.contains(path) else { return }
        landBusy.insert(path)
        engine.live(args, timeout: 180) { [weak self] result in
            guard let self else { return }
            self.landBusy.remove(path)
            var merged = false
            switch result {
            case .success(let data):
                let o = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
                let status = o["status"] as? String ?? ""
                merged = status == "merged" || status == "merged_already"
                self.landNote[path] = merged ? "Merged PR #\(plan.checks?.number ?? 0) by \(plan.method)."
                    : "Not merged: " + ((o["reason"] as? String) ?? status)
            case .failure(let e): self.landNote[path] = "Not merged: " + Store.lastLine(e.localizedDescription)
            }
            self.readLand(path)
            self.refreshWhenIdle(measureDisk: false)
            if merged { self.preview(Store.Action(kind: .reap, paths: [path], folders: true)) }
        }
    }

    func openPR(_ w: Worktree) {
        guard let url = w.linkedPR?.url, let u = URL(string: url), u.scheme == "https", u.host != nil else { return }
        NSWorkspace.shared.open(u)
    }
}

// MARK: - formatting

extension Store {
    private static let mediumDateTime: DateFormatter = {
        let f = DateFormatter()
        f.dateStyle = .medium
        f.timeStyle = .short
        return f
    }()

    private static let mediumDateOnly: DateFormatter = {
        let f = DateFormatter()
        f.dateStyle = .medium
        return f
    }()

    private static let isoParser = ISO8601DateFormatter()

    static func date(_ epoch: Int) -> String {
        guard epoch > 0 else { return "—" }
        return mediumDateTime.string(from: Date(timeIntervalSince1970: TimeInterval(epoch)))
    }

    static func ago(_ days: Int) -> String {
        switch days {
        case 9999...: return "no commits yet"       // the engine's "no last commit"
        case ..<1:   return "today"
        case 1:      return "yesterday"
        case ..<31:  return "\(days) days ago"
        case ..<365: return "\(days / 30) month\(days / 30 == 1 ? "" : "s") ago"
        default:     return "over a year ago"
        }
    }

    /// ISO8601 from the forge, as something a person reads.
    static func stamp(_ iso: String) -> String? {
        guard !iso.isEmpty, let d = isoParser.date(from: iso) else { return nil }
        return mediumDateOnly.string(from: d)
    }
}
