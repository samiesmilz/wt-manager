import AppKit
import IOKit.ps
import SwiftUI
import UserNotifications
import WTManagerKit

/// One clear, from the check to the result.
struct ClearRun: Identifiable {
    enum Stage: Equatable {
        case checking
        case review([Clearable])
        case clearing
        case done(ClearOutcome)
        case failed(String)
    }
    let id = UUID()
    let names: [String]
    var stage: Stage = .checking
}

extension Store {
    // MARK: clearing

    /// Looks again at what was ticked: what is in use may have changed.
    func reviewClear(_ names: [String]) {
        guard !names.isEmpty, clearRun == nil, !measuringSpace else { return }
        let run = ClearRun(names: names)
        clearRun = run
        engine.clear(["clear"] + names, progress: nil) { [weak self] result in
            guard let self, self.clearRun?.id == run.id else { return }
            switch result.flatMap({ data in Result { try JSONDecoder().decode(ClearReview.self, from: data) } }) {
            case .success(let r): self.clearRun?.stage = .review(r.items)
            case .failure(let e): self.clearRun?.stage = .failed(Store.lastLine(e.localizedDescription))
            }
        }
    }

    /// Clears exactly what the sheet showed and nothing that changed since.
    func commitClear() {
        guard case .review(let items)? = clearRun?.stage else { return }
        let ready = items.filter(\.ready)
        guard !ready.isEmpty else { return }
        clearRun?.stage = .clearing
        spaceProgress = nil
        engine.clear(["clear"] + ready.map(\.id) + ["--yes"] + ready.flatMap { ["--plan", $0.plan] },
                     progress: { [weak self] p in self?.spaceProgress = p }) { [weak self] result in
            guard let self else { return }
            self.spaceProgress = nil
            switch result.flatMap({ data in Result { try JSONDecoder().decode(ClearOutcome.self, from: data) } }) {
            case .success(let o):
                self.clearRun?.stage = o.error.map { .failed($0.prefix(1).uppercased() + $0.dropFirst() + ".") } ?? .done(o)
            case .failure(let e): self.clearRun?.stage = .failed(Store.lastLine(e.localizedDescription))
            }
            self.readSpace(measure: false)
        }
    }

    /// Asks again which caches are in use; the sizes are from the report.
    func checkClearable() {
        guard space != nil, !measuringSpace, !checkingClearable else { return }
        checkingClearable = true
        engine.clear(["clear"], progress: nil) { [weak self] result in
            guard let self else { return }
            self.checkingClearable = false
            if case .success(let data) = result, let r = try? JSONDecoder().decode(ClearReview.self, from: data) {
                self.space?.clear = r.items
            }
        }
    }

    var clearing: Bool { clearRun?.stage == .clearing }
    /// Deleting something right now, so quitting waits.
    var working: Bool { plan?.stage == .committing || clearing }

    // MARK: memory

    func readMemory() {
        guard !readingMemory else { return }
        readingMemory = true
        engine.live(["--json", "memory"]) { [weak self] result in
            guard let self else { return }
            self.readingMemory = false
            if case .success(let data) = result, let m = try? JSONDecoder().decode(MemoryReport.self, from: data) {
                self.memory = m
            }
        }
    }

    func shutDown(_ sim: MemoryReport.Simulator) {
        guard !shuttingDown.contains(sim.udid) else { return }
        shuttingDown.insert(sim.udid)
        engine.live(["--json", "memory", "--shutdown", sim.udid], timeout: 80) { [weak self] result in
            guard let self else { return }
            self.shuttingDown.remove(sim.udid)
            struct Answer: Decodable { let ok: Bool; let why: String }
            switch result.flatMap({ data in Result { try JSONDecoder().decode(Answer.self, from: data) } }) {
            case .success(let a): self.memoryNote = a.ok ? "\(sim.name) is off." : "\(sim.name) was left on: \(a.why)."
            case .failure(let e): self.memoryNote = "\(sim.name): " + Store.lastLine(e.localizedDescription)
            }
            self.readMemory()
        }
    }

    // MARK: speaking up

    private static let watchKey = "wtmanager.spaceWatch.v1"
    private static let measuredByKey = "wtmanager.measuredBy"

    func loadWatch() {
        if let data = UserDefaults.standard.data(forKey: Self.watchKey),
           let w = try? JSONDecoder().decode(SpaceWatch.self, from: data) { watch = w }
    }
    private func saveWatch() {
        if let data = try? JSONEncoder().encode(watch) { UserDefaults.standard.set(data, forKey: Self.watchKey) }
    }

    /// Runs a minute after launch and then hourly. Costs about a second.
    func lookAfter() {
        if SpaceWatch.shouldMeasure(now: Date().timeIntervalSince1970, last: space?.at, allowed: quietMeasure,
                                    asked: UserDefaults.standard.string(forKey: Self.measuredByKey) == Self.thisBuild,
                                    onPower: Self.onPower, calm: Self.calm) {
            readSpace(measure: true, gentle: true)
        }
        guard diskNotifications else { return }
        engine.live(["--json", "memory"]) { [weak self] result in
            guard let self else { return }
            if case .success(let data) = result { self.memory = (try? JSONDecoder().decode(MemoryReport.self, from: data)) ?? self.memory }
            guard let disk = Self.diskNow() else { return }
            self.freeNow = disk.free
            let ready = self.space?.clear.filter(\.ready).reduce(0) { $0 + $1.bytes } ?? 0
            let nudge = self.watch.look(now: Date().timeIntervalSince1970, free: disk.free, size: disk.size,
                                        ready: ready, memory: self.memory)
            self.saveWatch()
            if let nudge, self.systemNotifications, !NSApp.isActive { Notifier.say(nudge) }
        }
    }

    func dismissNudge() { watch.current = nil; saveWatch() }

    /// Where a message leads.
    func follow(_ nudge: SpaceWatch.Nudge) {
        if nudge.kind == .memory { go(.running, .memory) } else { go(.space, .overview) }
        dismissNudge()
    }

    func noteMeasuredHere() { UserDefaults.standard.set(Self.thisBuild, forKey: Self.measuredByKey) }

    static func diskNow() -> (free: Int, size: Int)? {
        guard let a = try? FileManager.default.attributesOfFileSystem(forPath: NSHomeDirectory()),
              let free = a[.systemFreeSize] as? Int, let size = a[.systemSize] as? Int else { return nil }
        return (free, size)
    }

    /// macOS ties folder permissions to one build of an unsigned app, so a
    /// new build would ask again, and must not do that with nobody there.
    private static let thisBuild: String = {
        let made = Bundle.main.executableURL.flatMap {
            try? $0.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        }
        return String(Int(made?.timeIntervalSince1970 ?? 0))
    }()

    private static var onPower: Bool {
        let info = IOPSCopyPowerSourcesInfo().takeRetainedValue()
        return IOPSGetProvidingPowerSourceType(info).takeUnretainedValue() as String == kIOPMACPowerKey
    }
    private static var calm: Bool {
        let p = ProcessInfo.processInfo
        return !p.isLowPowerModeEnabled && (p.thermalState == .nominal || p.thermalState == .fair)
    }
}

extension Notifier {
    static func say(_ nudge: SpaceWatch.Nudge) {
        let content = UNMutableNotificationContent()
        content.title = nudge.title
        content.body = nudge.detail
        center?.add(UNNotificationRequest(identifier: "care-" + nudge.kind.rawValue, content: content, trigger: nil))
    }
}

/// The message across the top of the window.
struct NudgeBanner: View {
    @ObservedObject var store: Store
    let nudge: SpaceWatch.Nudge
    var body: some View {
        Banner(tone: nudge.kind == .pile ? .info : .warning,
               symbol: nudge.kind == .memory ? "memorychip" : "internaldrive",
               title: nudge.title, detail: nudge.detail, onDismiss: { store.dismissNudge() }) {
            Button(nudge.kind == .memory ? "See what uses it" : "See what can go") { store.follow(nudge) }
        }
    }
}
