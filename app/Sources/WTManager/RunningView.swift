import AppKit
import SwiftUI
import WTManagerKit

/// What is running right now: every dev server listening on a port, under the
/// worktree it was started in.
///
/// The rest of the window answers "what can I delete". This answers the
/// question asked far more often in a day: which folder is `:3000`, is it the
/// one I think it is, and how do I make it stop. It was `lsof`, a squint at a
/// pid, and `kill`; here it is a row and a button, and the button names what
/// it will signal before it does.
struct RunningView: View {
    @ObservedObject var store: Store
    @State private var pending: Pending? = nil
    @State private var probe = WindowProbe.Box()
    /// Fast enough to feel live, slow enough that reading three process
    /// tables is not itself something running all day.
    private let slowTick = Timer.publish(every: 30, tolerance: 5, on: .main, in: .common).autoconnect()
    private let tick = Timer.publish(every: 3, tolerance: 0.5, on: .main, in: .common).autoconnect()

    struct Pending: Identifiable {
        let server: RunningServer
        let worktree: String
        var force: Bool = false
        var id: String { server.id + (force ? "!" : "") }
    }

    var body: some View {
        PageFit { wide, _ in
            switch store.tab {
            case .memory: memoryLead
            case .others: othersLead
            default: lead
            }
            if let outcome = store.stopOutcome { outcomeBanner(outcome.result, outcome.server) }
            if let error = store.runningError, store.tab != .memory {
                Banner(tone: .error, symbol: "exclamationmark.triangle", title: "Running servers could not be read",
                       detail: error, outer: 0) {
                    Button("Try again") { store.refreshRunning() }
                }
            }
            switch store.tab {
            case .memory:
                if let memory = store.memory { MemoryCard(store: store, memory: memory, wide: wide) }
            case .others:
                if let running = store.running {
                    Columns(wide: wide) {
                        if !running.agentPlaces.isEmpty { agents(running.agentPlaces) }
                        if !running.other.isEmpty { others(running.other) }
                    }
                    .fixedSize(horizontal: false, vertical: true)
                }
            default:
                if let running = store.running { servers(running.withServers, wide) }
            }
        }
        .background(WindowProbe(box: probe))
        .onAppear { store.refreshRunning(); store.readMemory() }
        .onReceive(slowTick) { _ in if probe.visible { store.readMemory() } }
        // Only while someone can see it. The view stays mounted when the
        // window is closed to the menu bar, and a poll nobody is reading is
        // three subprocesses every three seconds for nothing.
        .onReceive(tick) { _ in if probe.visible { store.refreshRunning() } }
        .confirmationDialog(pending.map(title) ?? "",
                            isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
                            titleVisibility: .visible, presenting: pending) { ask in
            Button(ask.force ? "Force stop" : "Stop", role: .destructive) {
                store.stop(ask.server, force: ask.force)
                pending = nil
            }
            Button("Cancel", role: .cancel) { pending = nil }
        } message: { ask in
            Text(ask.server.stopDetail(in: ask.worktree)
                 + (ask.force ? " It ignored a polite request. Forcing it gives it no chance to clean up after itself." : ""))
        }
    }

    private func title(_ ask: Pending) -> String {
        (ask.force ? "Force " : "Stop ") + ask.server.command + " on " + ask.server.portLabel + "?"
    }

    // MARK: the servers

    private var lead: some View {
        let list = store.running?.withServers ?? []
        let n = list.reduce(0) { $0 + $1.devServers.count }
        return PageLead(title: store.running == nil ? "Running" : n == 0 ? "No servers" : Store.count(n, "server"),
                        unit: store.running == nil ? "" : n == 0 ? "running" : "on, in " + Store.count(list.count, "folder"),
                        detail: store.running == nil && store.runningError == nil ? "Looking for listening ports…"
                            : "Dev servers started in your worktrees.") { EmptyView() }
    }

    private var memoryLead: some View {
        let m = store.memory
        return PageLead(title: m.map { MemoryReport.size($0.ram) } ?? "Memory", unit: m == nil ? "" : "of memory",
                        detail: m.map { $0.short ? "Short: \(MemoryReport.size($0.swap)) has moved to the disk, which is much slower. Closing something big helps most."
                            : "Enough for what is open." } ?? "Reading what uses it…",
                        tint: m?.short == true ? Palette.riskInk : .primary) { EmptyView() }
    }

    private var othersLead: some View {
        let n = store.running?.agentPlaces.count ?? 0, ports = store.running?.other.count ?? 0
        return PageLead(title: store.running == nil ? "Agents and ports" : n == 0 ? Store.count(ports, "port") : Store.count(n, "folder"),
                        unit: store.running == nil ? "" : n == 0 ? "in use by other apps" : n == 1 ? "has an agent open" : "have an agent open",
                        detail: "Shown so you know what is there. Nothing on this page is stopped from here.") { EmptyView() }
    }

    /// A server and the worktree it runs in.
    private struct Spot: Identifiable {
        let wt: RunningWorktree
        let server: RunningServer
        var id: String { server.id }
    }

    /// A card each, so the port is the first thing read.
    @ViewBuilder
    private func servers(_ list: [RunningWorktree], _ wide: Bool) -> some View {
        let all = list.flatMap { wt in wt.devServers.map { Spot(wt: wt, server: $0) } }
        if all.isEmpty {
            GridCard {
                Text("Start a dev server in any worktree and it appears here with its port.")
                    .font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
            }
            .fixedSize(horizontal: false, vertical: true)
        } else {
            PagedCards(store: store, items: all, across: wide ? 3 : 2, height: 196, noun: "server") { spot in
                ServerCard(wt: spot.wt, server: spot.server, behind: store.behind(of: spot.wt.path),
                           memory: store.memory?.pids[String(spot.server.pid)], busy: store.stopping.contains(spot.server.id)) {
                    pending = Pending(server: spot.server, worktree: spot.wt.name)
                }
            }
        }
    }

    // MARK: everything else

    /// Where coding agents are open. They are ended in their own windows.
    private func agents(_ places: [RunningWorktree]) -> some View {
        GridCard(title: "Agent sessions", fact: "\(places.count)") {
            FlowRow(spacing: 18, lineSpacing: 9) {
                ForEach(places) { wt in
                    HStack(spacing: 7) {
                        Circle().fill(Palette.brand).frame(width: 7, height: 7).accessibilityHidden(true)
                        Text(wt.name).font(.system(size: TypeScale.secondary)).lineLimit(1).truncationMode(.middle)
                            .frame(maxWidth: 220, alignment: .leading).fixedSize()
                    }
                    .help(wt.path)
                }
            }
            note("End a session from its own window.")
        }
    }

    private func others(_ rows: [RunningServer]) -> some View {
        GridCard(title: "Other ports in use", fact: "\(rows.count)") {
            FlowRow(spacing: 22, lineSpacing: 9) {
                ForEach(rows) { server in
                    HStack(spacing: 7) {
                        Text(server.portLabel).font(.system(size: TypeScale.secondary, design: .monospaced))
                            .lineLimit(1).truncationMode(.tail).frame(maxWidth: 150).fixedSize()
                        Text(server.command).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                            .lineLimit(1).truncationMode(.middle).frame(maxWidth: 170).fixedSize()
                    }
                    .help("\(server.portLabel) \(server.command), pid \(String(server.pid))")
                    .accessibilityElement(children: .combine)
                }
            }
            note("Apps and system services, listed so a port clash can be explained.")
        }
    }

    private func note(_ text: String) -> some View {
        Text(text).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
            .fixedSize(horizontal: false, vertical: true).padding(.top, 10)
    }

    @ViewBuilder
    private func outcomeBanner(_ result: StopResult, _ server: RunningServer) -> some View {
        let tone: BannerTone = result.ended ? .success : (result.canForce ? .warning : .error)
        let symbol: String = result.ended ? "checkmark.circle" : (result.canForce ? "hourglass" : "hand.raised")
        let detail: String = result.ended ? server.portLabel + " is free."
            : (result.canForce ? "It is still holding " + server.portLabel + "." : "Nothing was signalled.")
        Banner(tone: tone, symbol: symbol, title: result.sentence, detail: detail, outer: 0,
               onDismiss: { store.stopOutcome = nil }) {
            if result.canForce {
                Button("Force stop…") {
                    let name: String = store.running?.worktrees.first { $0.servers.contains { $0.id == server.id } }?.name ?? "its worktree"
                    pending = Pending(server: server, worktree: name, force: true)
                }
            }
        }
    }
}

/// One listening process: its port, whose it is, what it is, and its two actions.
private struct ServerCard: View {
    let wt: RunningWorktree
    let server: RunningServer
    let behind: Int?
    let memory: Int?
    let busy: Bool
    let onStop: () -> Void

    private var place: String {
        wt.primary ? "main checkout" : (wt.branch ?? "detached")
    }
    private var what: String {
        [server.command, server.folder, memory.map(MemoryReport.size) ?? ""].filter { !$0.isEmpty }.joined(separator: " · ")
    }
    /// What is wrong with it, worst first: names of files, never contents.
    private var trouble: [String] {
        let env = wt.env.filter { !$0.complete }.map { ($0.folder.isEmpty ? "" : $0.label + ": ") + $0.missing.joined(separator: ", ") + " missing" }
        let late = (behind ?? wt.behind ?? 0) > 0 ? wt.behindLabel(behind) : nil
        return env + (late.map { [$0] } ?? [])
    }

    var body: some View {
        GridCard {
            HStack(spacing: 8) {
                Circle().fill(Palette.reclaim).frame(width: 9, height: 9).accessibilityHidden(true)
                Text(server.portLabel).font(.system(size: 22, weight: .bold, design: .monospaced)).lineLimit(1).minimumScaleFactor(0.6)
                Spacer(minLength: 4)
                Button { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: wt.path)]) } label: {
                    Image(systemName: "folder").font(.system(size: 12)).foregroundStyle(Palette.muted).frame(width: 28, height: 26)
                }
                .buttonStyle(RowButtonStyle()).help("Show \(wt.path) in Finder").accessibilityLabel("Show \(wt.name) in Finder")
            }
            Text(wt.name).font(.system(size: TypeScale.body, weight: .semibold)).lineLimit(1).truncationMode(.middle)
                .help(wt.path).padding(.top, 8)
            Text(place).font(.system(size: TypeScale.secondary, design: .monospaced)).foregroundStyle(Palette.muted)
                .lineLimit(1).truncationMode(.middle).padding(.top, 2)
            Text(what).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                .lineLimit(1).truncationMode(.middle).help(what).padding(.top, 6)
            if !trouble.isEmpty {
                let said = trouble.joined(separator: " · ")
                Text(said).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.riskInk)
                    .lineLimit(1).truncationMode(.tail).help(said).padding(.top, 2)
            }
            Spacer(minLength: 12)
            HStack(spacing: 8) {
                if busy {
                    ProgressView().controlSize(.small)
                    Text("Stopping…").font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                } else if server.stoppable {
                    if let url = server.url {
                        Button("Open") { NSWorkspace.shared.open(url) }.help(url.absoluteString)
                            .accessibilityLabel("Open \(server.portLabel)")
                    }
                    Button("Stop…", action: onStop).help("Stop \(server.command) (pid \(String(server.pid)))")
                        .accessibilityLabel("Stop \(server.command) on \(server.portLabel)")
                } else {
                    Text("Agent session").font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .help("A coding agent's own port. End the session from its window.")
                }
            }
            .frame(minHeight: 28).buttonStyle(.wt(.quiet))
        }
        .accessibilityElement(children: .contain)
    }
}

/// Lays children out left to right and wraps: an env line with six apps in a
/// narrow window becomes two lines rather than one clipped one.
struct FlowRow: Layout {
    var spacing: CGFloat = 8
    var lineSpacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        place(subviews, in: proposal.width ?? .infinity).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let placed = place(subviews, in: bounds.width)
        for (view, at) in zip(subviews, placed.points) {
            view.place(at: CGPoint(x: bounds.minX + at.x, y: bounds.minY + at.y), proposal: .unspecified)
        }
    }

    private func place(_ subviews: Subviews, in width: CGFloat) -> (size: CGSize, points: [CGPoint]) {
        var x: CGFloat = 0, y: CGFloat = 0, line: CGFloat = 0, widest: CGFloat = 0
        var points: [CGPoint] = []
        for view in subviews {
            let s = view.sizeThatFits(.unspecified)
            if x > 0 && x + s.width > width {
                x = 0; y += line + lineSpacing; line = 0
            }
            points.append(CGPoint(x: x, y: y))
            x += s.width + spacing
            line = max(line, s.height)
            widest = max(widest, x - spacing)
        }
        return (CGSize(width: widest, height: y + line), points)
    }
}

/// Whether the window this view sits in can be seen. SwiftUI keeps a view
/// alive behind a window that was closed to the menu bar, so `onAppear` alone
/// cannot answer it.
struct WindowProbe: NSViewRepresentable {
    final class Box {
        weak var view: NSView?
        var visible: Bool {
            guard let window = view?.window else { return false }
            return window.isVisible && window.occlusionState.contains(.visible)
        }
    }
    let box: Box
    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        box.view = view
        return view
    }
    func updateNSView(_ view: NSView, context: Context) { box.view = view }
}
