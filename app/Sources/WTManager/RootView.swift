import SwiftUI
import WTManagerKit

/// The window: one bar across the top, and one page with the whole width.
///
/// Four pages do not need a column of their own. Drawn by hand on the window's
/// single backdrop, so it is one surface from edge to edge.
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

    /// The bar, what wants saying, and the page.
    private var page: some View {
        VStack(spacing: 0) {
            TopBar(store: store)
            UpdateBanner(store: store, updates: store.updates)
            // Not on the page that already shows it.
            if store.diskNotifications, let nudge = store.watch.current, !store.unconfigured,
               store.page != (nudge.kind == .memory ? .running : .space) {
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
        .background(Palette.ground)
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

    private func bar(words: Bool) -> some View {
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
            tabs
            HStack(spacing: 4) {
                if words, let phase = store.phase {
                    Text(phase + (count.map { " · " + $0 } ?? "")).font(.system(size: TypeScale.caption)).monospacedDigit()
                        .foregroundStyle(Palette.muted).lineLimit(1).fixedSize().padding(.trailing, 6)
                }
                // Space has a button of its own: this one reads the project folders.
                if store.page != .space && store.page != .mascots {
                    icon("arrow.clockwise", "Refresh, measuring disk (⌘R)", on: false) { store.refresh(measureDisk: true) }
                        .disabled(store.busy)
                }
                icon("pawprint", "Mascots", on: store.page == .mascots) { store.page = .mascots }
                icon("gearshape", "Settings (⌘,)", on: false) { store.showingSettings = true }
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

    private var tabs: some View {
        HStack(spacing: 2) {
            tab("Space", .space, 0)
            tab("Clean up", .folders, store.safeFolderCount)
            tab("Running", .running, store.runningCount)
            tab("Kept files", .kept, 0)
        }
        .padding(3)
        .background(RoundedRectangle(cornerRadius: 10).fill(Palette.track))
        .fixedSize()
    }

    private func tab(_ title: String, _ page: Store.Page, _ n: Int) -> some View {
        let on = store.page == page
        return Button {
            if page == .folders { store.verdictFilter = nil }
            store.page = page
        } label: {
            HStack(spacing: 6) {
                Text(title).font(.system(size: 13, weight: on ? .semibold : .medium))
                if n > 0 {
                    Text("\(n)").font(.system(size: 11, weight: .semibold)).monospacedDigit().foregroundStyle(Palette.muted)
                }
            }
            .foregroundStyle(on ? Color.primary : Palette.muted)
            .padding(.horizontal, 13).frame(height: 26)
            .background(RoundedRectangle(cornerRadius: 7).fill(on ? Palette.cardFill : Color.clear)
                .shadow(color: Color.black.opacity(on ? 0.10 : 0), radius: 1.5, y: 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    private func icon(_ symbol: String, _ label: String, on: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.system(size: 13, weight: .medium))
                .foregroundStyle(on ? Color.primary : Palette.muted)
                .frame(width: 30, height: 28)
                .background(RoundedRectangle(cornerRadius: 8).fill(on ? Palette.track : Color.clear))
        }
        .buttonStyle(RowButtonStyle()).help(label).accessibilityLabel(label)
        .accessibilityAddTraits(on ? .isSelected : [])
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

    private func widths(_ total: CGFloat, _ n: Int) -> [CGFloat] {
        let w = weights.count == n ? weights : Array(repeating: 1, count: n)
        let room = total - gap * CGFloat(max(n - 1, 0)), sum = max(w.reduce(0, +), 0.001)
        return w.map { max(0, (room * $0 / sum).rounded(.down)) }
    }
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let w = proposal.width ?? 900
        let h = zip(subviews, widths(w, subviews.count)).map { $0.sizeThatFits(ProposedViewSize(width: $1, height: nil)).height }.max() ?? 0
        return CGSize(width: w, height: h)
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

/// A page: one margin, one widest width, and whether two columns fit.
struct PageScroll<Content: View>: View {
    @ViewBuilder let content: (_ wide: Bool) -> Content
    static var margin: CGFloat { 24 }
    var body: some View {
        GeometryReader { geo in
            ScrollView {
                VStack(alignment: .leading, spacing: 20) { content(geo.size.width >= 880) }
                    .padding(Self.margin)
                    .frame(maxWidth: 1440, alignment: .leading)
                    .frame(maxWidth: .infinity)
            }
        }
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
