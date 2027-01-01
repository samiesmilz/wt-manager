import SwiftUI
import WTManagerKit

/// The window: the sidebar and one page.
///
/// One surface, laid out by hand. `NavigationSplitView` gives its sidebar and
/// its detail separate materials, and in a transparent window each rounds its
/// own corners — which reads as two windows taped together rather than one app.
/// Everything here is drawn clear on top of the single backdrop the window
/// owns, so the whole thing is continuous by construction.
struct RootView: View {
    @ObservedObject var store: Store
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    static let compactBelow: CGFloat = 780
    @State private var width: CGFloat = 1000
    /// The sidebar's width, dragged and remembered.
    @AppStorage("wtmanager.pane.tasks") private var railWidth: Double = Double(Sidebar.railWidth) + 38

    var body: some View {
        let compact: Bool = width < RootView.compactBelow
        return HStack(spacing: 0) {
            if !compact {
                Sidebar(store: store)
                    .frame(width: CGFloat(railWidth))
                    .background(Palette.rail)
                PaneDivider(width: $railWidth, range: 200...380, label: "Resize the sidebar")
            }
            page(compact: compact).background(Palette.ground)
        }
        .background(GeometryReader { geo in
            Color.clear
                .onAppear { width = geo.size.width }
                .onChange(of: geo.size.width) { width = $0 }
        })
        // The window enforces the minimum via contentMinSize. Declaring it here
        // too makes the hosting view demand a size the window may not have yet,
        // and the overflow is clipped at both edges rather than scrolled.
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .animation(reduceMotion ? nil : .spring(response: 0.34, dampingFraction: 0.84), value: store.completion?.id)
        .tint(Palette.action)
        .preferredColorScheme(store.colorScheme)
        .sheet(item: Binding(get: { store.planHidden ? nil : store.plan },
                             set: { if $0 == nil && !store.planHidden { store.plan = nil } })) {
            PlanSheet(store: store, plan: $0).tint(Palette.action)
        }
        .sheet(item: Binding(get: { store.clearRun }, set: { if $0 == nil && !store.clearing { store.clearRun = nil } })) { _ in
            if let run = store.clearRun { ClearSheet(store: store, run: run).tint(Palette.action) }
        }
        .sheet(isPresented: $store.showingSettings) { SettingsSheet(store: store).tint(Palette.action) }
    }

    /// The header, banners, the folder list and the inventory strip.
    private func page(compact: Bool) -> some View {
        VStack(spacing: 0) {
            // With no rail, the header sits under the window's own buttons.
            if compact { Color.clear.frame(height: 24) }
            Header(store: store)
            if compact {
                Rectangle().fill(Palette.line).frame(height: 1)
                ChipBar(store: store)
            }
            UpdateBanner(store: store, updates: store.updates)
            if store.diskNotifications, let nudge = store.watch.current, !store.unconfigured, !(nudge.kind == .memory && store.page == .running) {
                NudgeBanner(store: store, nudge: nudge).padding(.bottom, 14)
            }
            if store.mergeNudges, let nudge = store.prLifecycle.pending.first {
                MergeSpeechBanner(store: store, nudge: nudge)
            } else if store.mergeNudges, let review = store.prLifecycle.pendingReviews.first {
                ReviewSpeechBanner(store: store, nudge: review)
            }
            Rectangle().fill(Palette.line).frame(height: 1)
            if store.planHidden, let working = store.plan, working.stage == .committing {
                Banner(tone: .info, symbol: "arrow.triangle.2.circlepath",
                       title: (working.action.kind == .reap ? "Deleting " : "Cleaning ")
                           + Store.count(working.preview?.paths.count ?? 0, "folder") + "…",
                       detail: "Still working. Quit is off until it finishes.") {
                    Button("Show") { store.planHidden = false }
                }
            }
            if let completion = store.completion {
                CompletionBanner(store: store, plan: completion)
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
            content
            Rectangle().fill(Palette.line).frame(height: 1)
            StatusBar(store: store)
        }
    }

    @ViewBuilder
    private var content: some View {
        // With no roots there is nothing to list, and the one question in
        // the way is where the repositories are.
        if store.unconfigured {
            FirstRun(store: store)
        } else {
            switch store.page {
            case .space: SpaceView(store: store)
            case .folders: FoldersView(store: store, open: store.focusPath)
            case .running: RunningView(store: store)
            case .kept: KeptFilesView()
            case .mascots: MascotsView(store: store)
            }
        }
    }
}

// MARK: - pane divider

/// A hairline that resizes the pane beside it; the width is remembered.
struct PaneDivider: View {
    @Binding var width: Double
    let range: ClosedRange<Double>
    let label: String
    @State private var start: Double?

    var body: some View {
        Rectangle().fill(Palette.line).frame(width: 1)
            .overlay(
                Color.clear.frame(width: 9).contentShape(Rectangle())
                    .onHover { inside in if inside { NSCursor.resizeLeftRight.push() } else { NSCursor.pop() } }
                    .gesture(DragGesture(minimumDistance: 1, coordinateSpace: .global)
                        .onChanged { g in
                            let s = start ?? width
                            start = s
                            let dx = Double(g.translation.width)
                            width = min(max(s + dx, range.lowerBound), range.upperBound)
                        }
                        .onEnded { _ in start = nil })
            )
            .accessibilityElement()
            .accessibilityLabel(label)
            .accessibilityValue("\(Int(width)) points")
            .accessibilityAdjustableAction { dir in
                switch dir {
                case .increment: width = min(width + 20, range.upperBound)
                case .decrement: width = max(width - 20, range.lowerBound)
                @unknown default: break
                }
            }
    }
}

// MARK: - sidebar

struct Sidebar: View {
    /// The rail, hairline included. Named because the window's width ceiling
    /// is measured against it: half the screen is promised to the content, and
    /// the rail is added on top of that rather than taken out of it.
    static let railWidth: CGFloat = 194
    /// One entry, ground included: 12.5pt text on 5.5pt of padding either side,
    /// plus the half-point that separates it from its neighbour.
    static let rowHeight: CGFloat = 28

    @ObservedObject var store: Store

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // The traffic lights end 23pt down — measured, not guessed — and
            // only the sidebar owes them anything, since they sit entirely
            // within its width. But clearing them by a hair is not the same as
            // looking clear of them: 24pt puts the first row's tint directly
            // under the green button. A whole row's height of air above the
            // first row reads as deliberate, and the header keeps its own
            // tighter padding because nothing overlaps it.
            Color.clear.frame(height: 34)
            (Text("work-").foregroundColor(Palette.rust) + Text("state"))
                .font(.system(size: 15, weight: .bold, design: .monospaced))
                .accessibilityLabel("work-state")
                .padding(.horizontal, 19).padding(.bottom, 18)

            let ready = store.envelope != nil && !store.unconfigured
            entry("Space", "internaldrive", nil, tint: Palette.reclaim, on: store.page == .space) {
                store.page = .space
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    let safe = store.safeFolderCount
                    entry("Clean up", "trash", ready && safe > 0 ? "\(safe)" : nil,
                          tint: Palette.reclaim, on: store.page == .folders && store.verdictFilter == nil) {
                        store.page = .folders
                        store.verdictFilter = nil
                    }
                    if store.page == .folders && ready && !(store.folderRows.isEmpty && store.emptyLocations.isEmpty) {
                        cleanupFilters
                    }
                    entry("Kept files", "archivebox", nil, tint: Palette.muted, on: store.page == .kept) {
                        store.page = .kept
                    }
                    entry("Running", "dot.radiowaves.left.and.right", store.runningCount > 0 ? "\(store.runningCount)" : nil,
                          tint: Palette.reclaim, on: store.page == .running) {
                        store.page = .running
                    }
                }
            }
            .scrollIndicators(.never)

            Spacer(minLength: 12)
            entry("Mascots", "pawprint", nil, tint: Palette.muted, on: store.page == .mascots) {
                store.page = .mascots
            }
            entry("Settings", "gearshape", nil, tint: Palette.muted, on: false) {
                store.showingSettings = true
            }
            Color.clear.frame(height: 12)
        }
        .frame(maxHeight: .infinity, alignment: .top)
    }

    /// The folder list's filters (verdict, who made it), under Clean up
    /// while that page is open: a filter is where you are.
    private var cleanupFilters: some View {
        VStack(alignment: .leading, spacing: 0) {
            let scoped = store.folderRows.filter(store.inScope)
            ForEach(FoldersView.Verdict.allCases, id: \.self) { v in
                // Empty leftover folders are safe by definition.
                let n = scoped.filter { $0.folder?.verdict == v.rawValue }.count
                    + (v == .safe && store.query.isEmpty ? store.emptyLocations.count : 0)
                let on = store.page == .folders && store.verdictFilter == v.rawValue
                if n > 0 || on {
                    entry(v.label, nil, n == 0 ? nil : "\(n)", dot: v.tint, tint: v.tint, on: on, dim: n == 0 && !on) {
                        store.page = .folders
                        store.verdictFilter = on ? nil : v.rawValue
                    }
                    .padding(.leading, 12)
                }
            }
            let makers: [String] = Store.makers.filter { maker in
                store.madeByFilter == maker || store.folderRows.contains { Store.madeBy($0.path) == maker }
            }
            if makers.count > 1 {
                ForEach(makers, id: \.self) { maker in
                    let n: Int = store.folderRows.filter { Store.madeBy($0.path) == maker }.count
                    let on: Bool = store.page == .folders && store.madeByFilter == maker
                    entry(maker, Sidebar.makerSymbol(maker), n == 0 ? nil : "\(n)", tint: Palette.muted, on: on) {
                        store.page = .folders
                        store.madeByFilter = on ? nil : maker
                    }
                    .padding(.leading, 12)
                }
            }
        }
    }

    /// One row, in the system's own sidebar idiom.
    ///
    /// The selected row used to be a saturated accent slab with white text on
    /// it, which is a *button*, not a selection — it shouted louder than
    /// anything in the content it was pointing at, and it made the rail the
    /// loudest thing on the window. A pale accent ground with accent ink is
    /// what every sidebar on this machine does, and it reads as selected
    /// without competing.
    static func makerSymbol(_ maker: String) -> String {
        switch maker {
        case "Claude Code": return "sparkle"
        case "Codex": return "chevron.left.forwardslash.chevron.right"
        default: return "hand.point.up.left"
        }
    }

    /// `symbol` or `dot`: an icon for a place, the verdict's colour for a
    /// filter. Each entry carries its own colour on the mark, the count and,
    /// when selected, the ground; the words stay ink so they read in both
    /// appearances.
    private func entry(_ title: String, _ symbol: String?, _ badge: String?, dot: Color? = nil,
                       tint: Color, on: Bool, dim: Bool = false, alert: Bool = false,
                       action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 9) {
                // A dot where the entry is a verdict, a line icon otherwise:
                // both sit in the same 16pt column so the words line up.
                if let dot {
                    Circle().fill(dim ? Palette.faint : dot).frame(width: 8, height: 8)
                        .frame(width: 16)
                } else if let symbol {
                    Image(systemName: symbol).font(.system(size: 12, weight: on ? .semibold : .regular))
                        .foregroundStyle(on ? Color.primary : Palette.muted)
                        .frame(width: 16).accessibilityHidden(true)
                }
                Text(title).font(.system(size: 13, weight: on ? .semibold : .regular))
                    .foregroundStyle(dim ? Palette.muted : Color.primary)
                    .lineLimit(1).truncationMode(.middle)
                Spacer(minLength: 4)
                if let badge {
                    Text(badge).font(.system(size: 11, weight: .semibold, design: .rounded))
                        // Filled means "needs you"; a plain number means "exists".
                        .foregroundStyle(alert ? Color.white : Palette.muted).monospacedDigit()
                        .padding(.horizontal, 6).padding(.vertical, 1.5)
                        .background(Capsule().fill(alert ? Palette.badge : Color.clear))
                }
            }
            .padding(.horizontal, 8).padding(.vertical, 5)
            // Selected is a raised neutral card, the same for every entry. It
            // was each entry's own colour, which made the rail three accents.
            .background(RoundedRectangle(cornerRadius: 8).fill(on ? Palette.cardFill : Color.clear))
            .overlay(RoundedRectangle(cornerRadius: 8)
                .strokeBorder(on ? Palette.line : Color.clear, lineWidth: 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(RowButtonStyle())
        .disabled(dim)
        .accessibilityAddTraits(on ? .isSelected : [])
        .padding(.horizontal, 9).padding(.vertical, 1)
    }
}

// MARK: - header

struct Header: View {
    @ObservedObject var store: Store
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// Keep status and direct character selection available above the scrolling content.
    /// Unique facts remain a compact final row.
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 13) {
                Button { store.page = .mascots } label: {
                    WityView(store: store, height: 32).frame(width: 32, height: 32)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Choose a character")
                .help("Choose a character")
                .contextMenu {
                    Button("Next character") { store.nextCharacter() }
                    Button("Change coat") { store.nextSkin() }.disabled(store.usingOwnImage)
                    Button("Check for updates…") { store.updates.check(manual: true) }
                    Divider()
                    Button("Quit work-state") { store.quit() }
                        .disabled(store.working)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(headline)
                        .font(.system(size: 15, weight: .semibold, design: .rounded))
                        .lineLimit(1).truncationMode(.tail)
                        .help(store.face?.meaning ?? "")
                    if let phase = store.phase {
                        HStack(spacing: 6) {
                            ProgressView().controlSize(.mini).scaleEffect(0.55)
                            Text(phase).lineLimit(1).fixedSize()
                            if let p = store.scanProgress {
                                Bar(fraction: p.fraction, step: p.step, steps: p.steps, tint: Palette.brand)
                                    .frame(width: 92)
                                    .accessibilityLabel(p.label)
                            }
                        }
                        .font(.system(size: 11)).foregroundStyle(Palette.muted)
                        .fixedSize()
                    }
                }
                .layoutPriority(1)
                Spacer(minLength: 8)
                if store.page == .folders && !store.unconfigured && store.envelope != nil {
                    FilterBar(store: store, compact: true).frame(minWidth: 120, idealWidth: 220, maxWidth: 220)
                }
                controls
            }
        }
        .padding(.horizontal, 20).padding(.top, 9).padding(.bottom, 9)
    }

    /// The engine's sentence, verbatim. Before an envelope exists there is
    /// nothing to derive it from, so the only honest lines are about the wait.
    private var headline: String {
        if let cheer = store.cheer { return cheer.meaning }
        if store.error != nil { return "Something could not be read" }
        guard let env = store.envelope else {
            return store.phase == "measuring disk" ? "Measuring disk…" : "Reading your repos…"
        }
        if store.page == .running, let running = store.running { return running.headline }
        let safe = store.safeFolderCount
        if store.page == .folders, safe > 0 { return Store.count(safe, "folder") + " can go, nothing would be lost" }
        // The engine's own sentence is about work in progress; only a fault
        // in it is worth this line.
        if !env.notices.isEmpty && store.page == .folders { return env.headline }
        return store.freeNow.map { SpaceReport.size($0) + " free on this Mac" } ?? env.headline
    }

    private var controls: some View {
        HStack(spacing: 8) {
            // Space has its own button: this one reads the project folders.
            if store.page != .space {
                Button("Refresh") { store.refresh(measureDisk: true) }
                    .buttonStyle(.wt(.quiet))
                    .help("Refresh, measuring disk").disabled(store.busy)
            }
        }
    }
}

/// Inventory: what there is, not what to do about it. It lives down here and
/// not in the header because it is the least urgent thing on the window, and
/// it was in both places at once — "57 worktrees" twice, "330G" twice.
struct StatusBar: View {
    @ObservedObject var store: Store
    var body: some View {
        HStack(spacing: 4) {
            if store.unconfigured {
                // Not "0 worktrees · 0 repos". Nothing has been counted, and
                // an inventory of zero reads as a finding.
                Text("no folders being watched yet")
            } else if let env = store.envelope {
                Text(Store.count(store.folderRows.count, "folder"))
                Text("· " + Store.count(Set(env.worktrees.map(\.repo)).count, "repo"))
                if store.filtering {
                    Text("· showing \(store.folderRows.filter { store.inScope($0) && (store.verdictFilter == nil || $0.folder?.verdict == store.verdictFilter) }.count)")
                }
            }
            Spacer()
            if let d = store.disk {
                Text("\(Store.human(d.total)) on disk")
            }
        }
        .font(.system(size: 11)).foregroundStyle(Palette.muted)
        .padding(.horizontal, 28).padding(.vertical, 9)
    }
}
