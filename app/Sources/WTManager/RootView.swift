import SwiftUI
import WTManagerKit

/// The window: the places down the left, what is inside the one you are in
/// across the top, and the page. Drawn by hand on the window's single
/// backdrop, so it is one surface from edge to edge.
struct RootView: View {
    @ObservedObject var store: Store
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        page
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

    private var page: some View {
        VStack(spacing: 0) {
            TopBar(store: store)
            HStack(spacing: 0) {
                Rail(store: store)
                column
            }
        }
        .background(Palette.ground)
    }

    /// What wants saying, and the page.
    private var column: some View {
        VStack(spacing: 0) {
            UpdateBanner(store: store, updates: store.updates)
            // Not on the page that already shows it.
            if store.diskNotifications, let nudge = store.watch.current, !store.unconfigured,
               nudge.kind == .memory ? store.tab != .memory : store.page != .space {
                NudgeBanner(store: store, nudge: nudge)
            }
            // A finished pull request is about a folder, so it waits on Clean up.
            if store.page == .folders, store.mergeNudges {
                if let nudge = store.prLifecycle.pending.first {
                    MergeSpeechBanner(store: store, nudge: nudge)
                } else if let review = store.prLifecycle.pendingReviews.first {
                    ReviewSpeechBanner(store: store, nudge: review)
                }
            }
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
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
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
            case .folders:
                if store.tab == .leftovers { LeftoversView(store: store) } else { FoldersView(store: store) }
            case .running: RunningView(store: store)
            case .kept: KeptFilesView(store: store)
            case .mascots: MascotsView(store: store)
            }
        }
    }
}

// MARK: - the bar

/// Where you are, what it is doing, and nothing else. Its height is the
/// window's title bar (`AppDelegate.seatButtons`), so the window's own buttons
/// sit on the same line.
struct TopBar: View {
    @ObservedObject var store: Store
    static let height: CGFloat = 50
    /// The window's three buttons end here.
    static let buttons: CGFloat = 84

    var body: some View {
        ViewThatFits(in: .horizontal) {
            bar(words: true)
            bar(words: false)
            bar(words: false, tight: true)
        }
        .frame(height: Self.height)
        .frame(maxWidth: .infinity)
        .background(Palette.rail)
        .overlay(alignment: .bottom) {
            ZStack(alignment: .leading) {
                Rectangle().fill(Palette.line).frame(height: 1)
                if store.phase != nil { Underline(fraction: done) }
            }
        }
    }

    private func bar(words: Bool, tight: Bool = false) -> some View {
        HStack(spacing: 0) {
            HStack(spacing: 9) {
                Button { store.page = .mascots } label: {
                    WityView(store: store, height: 32).frame(width: 32, height: 32)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Choose a character").help(store.face?.meaning ?? "Choose a character")
                .contextMenu {
                    Button("Next character") { store.nextCharacter() }
                    Button("Change coat") { store.nextSkin() }.disabled(store.usingOwnImage)
                    Button("Check for updates…") { store.updates.check(manual: true) }
                    Divider()
                    Button("Quit work-state") { store.quit() }.disabled(store.working)
                }
                if words { name.frame(maxWidth: 190, alignment: .leading).fixedSize() }
            }
            .padding(.leading, Self.buttons)
            .frame(minWidth: words ? 300 : nil, maxWidth: .infinity, alignment: .leading)
            tabs(tight)
            HStack(spacing: 4) {
                if words, let phase = store.phase {
                    Text(phase + (count.map { " · " + $0 } ?? "")).font(.system(size: TypeScale.caption)).monospacedDigit()
                        .foregroundStyle(Palette.muted).lineLimit(1).fixedSize().padding(.trailing, 6)
                }
                // Space has a button of its own: this one reads the project folders.
                if store.page != .space && store.page != .mascots {
                    icon("arrow.clockwise", "Refresh, measuring disk (⌘R)") { store.refresh(measureDisk: true) }
                        .disabled(store.busy)
                }
            }
            .padding(.trailing, 14)
            .frame(minWidth: words ? 300 : nil, maxWidth: .infinity, alignment: .trailing)
        }
    }

    /// The name, or for a moment something better to say.
    @ViewBuilder private var name: some View {
        if let cheer = store.cheer {
            Text(cheer.meaning).font(.system(size: TypeScale.secondary, weight: .semibold)).lineLimit(1)
        } else if store.error != nil {
            Text("Something could not be read").font(.system(size: TypeScale.secondary, weight: .semibold))
                .foregroundStyle(Palette.riskInk).lineLimit(1)
        } else {
            (Text("work-").foregroundColor(Palette.rust) + Text("state"))
                .font(.system(size: 14, weight: .bold, design: .monospaced)).accessibilityLabel("work-state")
        }
    }

    /// What is inside this place, or its name when it is one page.
    @ViewBuilder private func tabs(_ tight: Bool) -> some View {
        if store.page.tabs.isEmpty {
            Text("Kept files").font(.system(size: 13, weight: .semibold)).fixedSize()
                .accessibilityAddTraits(.isHeader)
        } else {
            HStack(spacing: 2) { ForEach(store.shownTabs, id: \.self) { tab($0, tight) } }
                .padding(3)
                .background(RoundedRectangle(cornerRadius: 10).fill(Palette.track))
                .fixedSize()
        }
    }

    private func words(_ t: Store.Tab) -> (title: String, count: Int) {
        switch t {
        case .overview: return ("Overview", 0)
        case .look: return ("Worth a look", store.space?.suggest.count ?? 0)
        case .folders: return ("All", store.folderRows.count)
        case .safe: return ("Safe", store.folders(t))
        case .unsaved: return ("Unsaved", store.folders(t))
        case .busy: return ("In progress", store.folders(t))
        case .agent: return ("Agent", store.folders(t))
        case .kept: return ("Kept", store.folders(t))
        case .leftovers: return ("Leftovers", store.leftovers.count)
        case .servers: return ("Servers", store.runningCount)
        case .memory: return ("Memory", 0)
        case .others: return ("Agents and ports", 0)
        case .cast: return ("Characters", 0)
        case .coat: return ("Look", 0)
        case .behaviour: return ("Behaviour", 0)
        }
    }

    private func tab(_ t: Store.Tab, _ tight: Bool) -> some View {
        let on = store.tab == t, (title, n) = words(t)
        return Button { store.go(store.page, t) } label: {
            HStack(spacing: 6) {
                Text(title).font(.system(size: 13, weight: on ? .semibold : .medium))
                if n > 0 && !tight {
                    Text("\(n)").font(.system(size: 11, weight: .semibold)).monospacedDigit().foregroundStyle(Palette.muted)
                }
            }
            .foregroundStyle(on ? Color.primary : Palette.muted)
            .padding(.horizontal, tight ? 7 : 12).frame(height: 26)
            .background(RoundedRectangle(cornerRadius: 7).fill(on ? Palette.cardFill : Color.clear)
                .shadow(color: Color.black.opacity(on ? 0.10 : 0), radius: 1.5, y: 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    private func icon(_ symbol: String, _ label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 13, weight: .medium))
                .foregroundStyle(Palette.muted).frame(width: 30, height: 28)
        }
        .buttonStyle(RowButtonStyle()).help(label).accessibilityLabel(label)
    }

    private var count: String? {
        guard let p = store.scanProgress, p.total > 0 else { return nil }
        return "\(p.done) of \(p.total)"
    }
    /// How far through every pass, not only this one.
    private var done: Double? {
        guard let p = store.scanProgress, let f = p.fraction else { return nil }
        return (Double(max(p.step, 1) - 1) + f) / Double(max(p.steps, 1))
    }
}

/// Progress as the bar's own lower edge: there when something is being read,
/// gone when it is not, and never moving the page.
private struct Underline: View {
    let fraction: Double?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    var body: some View {
        GeometryReader { geo in
            Rectangle().fill(Palette.brand).frame(width: geo.size.width * min(max(fraction ?? 0.04, 0.04), 1))
        }
        .frame(height: 2)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.3), value: fraction)
        .accessibilityElement().accessibilityLabel("Progress")
        .accessibilityValue(fraction.map { "\(Int($0 * 100)) percent" } ?? "In progress")
    }
}

// MARK: - the grid every page uses

/// Cards side by side, as wide as their weights say (equal without any) and as
/// tall as the tallest, so a row starts and ends on one line.
struct Across: Layout {
    var weights: [CGFloat] = []
    var gap: CGFloat = 16
    /// Takes all the height it is offered, not only what the tallest needs.
    var fills = false

    private func widths(_ total: CGFloat, _ n: Int) -> [CGFloat] {
        let w = weights.count == n ? weights : Array(repeating: 1, count: n)
        let room = total - gap * CGFloat(max(n - 1, 0)), sum = max(w.reduce(0, +), 0.001)
        return w.map { max(0, (room * $0 / sum).rounded(.down)) }
    }
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let w = proposal.width ?? 900
        let h = zip(subviews, widths(w, subviews.count)).map { $0.sizeThatFits(ProposedViewSize(width: $1, height: nil)).height }.max() ?? 0
        let offered = proposal.height ?? 0
        return CGSize(width: w, height: fills && offered.isFinite ? max(h, offered) : h)
    }
    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        for (view, w) in zip(subviews, widths(bounds.width, subviews.count)) {
            view.place(at: CGPoint(x: x, y: bounds.minY), proposal: ProposedViewSize(width: w, height: bounds.height))
            x += w + gap
        }
    }
}

/// Side by side when there is room, one under the other when there is not.
struct Columns<Content: View>: View {
    let wide: Bool
    var weights: [CGFloat] = []
    @ViewBuilder let content: () -> Content
    var body: some View {
        if wide { Across(weights: weights) { content() } } else { VStack(alignment: .leading, spacing: 16) { content() } }
    }
}

/// A card in a grid: a title, one fact beside it, and what it holds.
struct GridCard<Content: View>: View {
    var title = ""
    var fact = ""
    var factInk: Color = Palette.muted
    @ViewBuilder let content: () -> Content
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if !title.isEmpty {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(title).font(.system(size: TypeScale.section, weight: .semibold)).accessibilityAddTraits(.isHeader)
                    Spacer(minLength: 4)
                    if !fact.isEmpty {
                        Text(fact).font(.system(size: TypeScale.secondary, weight: .medium)).monospacedDigit().foregroundStyle(factInk)
                    }
                }
                .padding(.bottom, 10)
            }
            content()
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(RoundedRectangle(cornerRadius: Radius.card).fill(Palette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: Radius.card).strokeBorder(Palette.line, lineWidth: 1))
    }
}

/// What it is, a few words on it, and how much: the one row every card uses.
struct CardLine<Trailing: View>: View {
    let title: String
    var detail = ""
    var amount = ""
    var ink: Color = .primary
    @ViewBuilder let trailing: () -> Trailing
    var body: some View {
        VStack(spacing: 0) {
            Hairline()
            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.system(size: TypeScale.body, weight: .medium)).fixedSize(horizontal: false, vertical: true)
                    if !detail.isEmpty {
                        Text(detail.prefix(1).uppercased() + detail.dropFirst()).font(.system(size: TypeScale.secondary))
                            .foregroundStyle(Palette.muted).fixedSize(horizontal: false, vertical: true)
                    }
                }
                Spacer(minLength: 4)
                trailing().buttonStyle(.wt(.quiet))
                if !amount.isEmpty {
                    Text(amount).font(.system(size: TypeScale.body, weight: .semibold)).monospacedDigit()
                        .foregroundStyle(ink).lineLimit(1).fixedSize()
                }
            }
            .padding(.vertical, 9)
        }
    }
}
extension CardLine where Trailing == EmptyView {
    init(title: String, detail: String = "", amount: String = "", ink: Color = .primary) {
        self.init(title: title, detail: detail, amount: amount, ink: ink) { EmptyView() }
    }
}

/// The one thing a page is about, said large, with the one action beside it.
struct PageLead<Actions: View>: View {
    let title: String
    var unit = ""
    let detail: String
    var tint: Color = .primary
    @ViewBuilder let actions: () -> Actions
    var body: some View {
        HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(title).font(.system(size: 32, weight: .bold)).monospacedDigit().foregroundStyle(tint)
                    if !unit.isEmpty { Text(unit).font(.system(size: TypeScale.section)).foregroundStyle(Palette.muted) }
                }
                if !detail.isEmpty {
                    Text(detail).font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .accessibilityElement(children: .combine)
            Spacer(minLength: 8)
            actions()
        }
    }
}
