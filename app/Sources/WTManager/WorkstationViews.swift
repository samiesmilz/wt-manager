import AppKit
import SwiftUI
import WTManagerKit

// MARK: - Inspector

/// The right pane: facts about the focused task, and the engine's verdict on
/// its folder exactly as the engine wrote it.
struct InspectorView: View {
    @ObservedObject var store: Store

    var body: some View {
        if let t = store.focusedTask {
            let w = store.worktree(for: t)
            let status = TaskBoard.status(t, runs: store.agents.runs)
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    Color.clear.frame(height: 26)   // the window's own title bar
                    HStack(spacing: 8) {
                        Text(status.glyph).font(.system(size: 13, weight: .bold, design: .monospaced))
                            .foregroundStyle(TaskGlyph.ink(status)).accessibilityHidden(true)
                        Text(status.label).font(.system(size: TypeScale.body, weight: .semibold))
                    }
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: 10).fill(Palette.cardFill))
                    .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Palette.line, lineWidth: 1))
                    .accessibilityElement(children: .combine)

                    let facts = InspectorFacts.make(task: t, worktree: w, land: store.land[t.worktreePath],
                                                    env: store.runningWorktree(for: t)?.env,
                                                    diff: store.diffs[t.id])
                    section("Task") {
                        row("Folder", (t.worktreePath as NSString).abbreviatingWithTildeInPath, mono: true)
                        ForEach(facts) { f in row(f.label, f.value, mono: ["Branch", "Base", "Port"].contains(f.label), tone: f.tone) }
                    }
                    section("Verdict") {
                        if let v = InspectorFacts.verdict(w) {
                            Text(verbatim: v.verdict).font(.system(size: TypeScale.body, weight: .semibold))
                                .accessibilityLabel("Verdict: " + v.verdict)
                            if !v.reason.isEmpty {
                                Text(verbatim: v.reason).font(.system(size: TypeScale.secondary))
                                    .foregroundStyle(Palette.muted).fixedSize(horizontal: false, vertical: true)
                                    .textSelection(.enabled)
                            }
                        } else {
                            Text(store.envelope == nil ? "Reading your repos…" : "Not judged yet: the engine has not scanned this folder.")
                                .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if let w, !w.meaning.isEmpty {
                            Text(verbatim: w.meaning).font(.system(size: TypeScale.caption)).foregroundStyle(Palette.faint)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    HStack(spacing: 6) {
                        Button("Finder") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: t.worktreePath)]) }
                            .buttonStyle(.wt(.quiet)).disabled(t.worktreePath.isEmpty)
                        Button("Shell") { store.openTerminal(task: t.id, window: "shell") }.buttonStyle(.wt(.quiet))
                            .accessibilityLabel("Open the task's shell window")
                        if let w, w.reclaimKb > 0 {
                            Button("Caches") { store.preview(Store.Action(kind: .clean, paths: [w.path])) }
                                .buttonStyle(.wt(.quiet)).help("Review cleaning \(Store.human(w.reclaimKb)) of build output")
                        }
                    }
                }
                .padding(.horizontal, 16).padding(.bottom, 16)
            }
            .scrollIndicators(.never)
        } else {
            Color.clear
        }
    }

    private func section<C: View>(_ title: String, @ViewBuilder _ content: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title.uppercased()).font(.system(size: 11, weight: .semibold)).tracking(0.5)
                .foregroundStyle(Palette.muted)
            content()
        }
    }

    private func row(_ label: String, _ value: String, mono: Bool = false, tone: InspectorFact.Tone = .plain) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                .frame(width: 58, alignment: .leading)
            Text(verbatim: value)
                .font(.system(size: TypeScale.secondary, design: mono ? .monospaced : .default))
                .foregroundStyle(tone == .risk ? Palette.riskInk : (tone == .good ? Palette.safeInk : Color.primary))
                .lineLimit(2).truncationMode(.middle)
                .textSelection(.enabled)
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: - pane dividers

/// A hairline that resizes the pane beside it; the width is remembered.
struct PaneDivider: View {
    @Binding var width: Double
    let range: ClosedRange<Double>
    /// Which side the pane is on: dragging toward it shrinks it.
    let paneOnLeft: Bool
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
                            let dx = Double(g.translation.width) * (paneOnLeft ? 1 : -1)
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

// MARK: - ⌘K

/// The palette: fuzzy over tasks, actions and repos. ↑↓ move, ↩ runs,
/// Esc closes (the keys are read in AppDelegate's monitor, so they work
/// while the field has focus). An entry marked "confirm" opens its sheet;
/// none runs an outward or destructive step by itself.
struct CommandPaletteView: View {
    @ObservedObject var store: Store
    @FocusState private var focused: Bool

    var body: some View {
        let results = store.paletteResults
        ZStack(alignment: .top) {
            Color.black.opacity(0.18).ignoresSafeArea()
                .onTapGesture { store.closePalette() }
                .accessibilityHidden(true)
            VStack(spacing: 0) {
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass").foregroundStyle(Palette.muted).accessibilityHidden(true)
                    TextField(store.paletteTasksOnly ? "Switch to a task" : "Jump to a task, PR or repo — or run an action",
                              text: $store.paletteQuery)
                        .textFieldStyle(.plain).font(.system(size: 15))
                        .focused($focused)
                        .accessibilityLabel(store.paletteTasksOnly ? "Switch task" : "Command palette")
                        .onChange(of: store.paletteQuery) { _ in store.paletteIndex = 0 }
                    Text(store.paletteTasksOnly ? "⌘J" : "⌘K").font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(Palette.muted)
                }
                .padding(.horizontal, 16).padding(.vertical, 13)
                Rectangle().fill(Palette.line).frame(height: 1)
                ScrollViewReader { proxy in
                    ScrollView {
                        VStack(alignment: .leading, spacing: 0) {
                            if results.isEmpty {
                                Text(store.tasksLoaded ? "Nothing matches. “new task …” starts one." : "Reading tasks…")
                                    .font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
                                    .padding(16)
                            }
                            ForEach(Array(results.enumerated()), id: \.element.id) { i, item in
                                if i == 0 || results[i - 1].kind != item.kind {
                                    Text(item.kind.heading.uppercased()).font(.system(size: 10.5, weight: .semibold))
                                        .tracking(0.5).foregroundStyle(Palette.faint)
                                        .padding(.horizontal, 16).padding(.top, 10).padding(.bottom, 3)
                                }
                                row(item, on: i == store.paletteIndex).id(item.id)
                            }
                        }
                        .padding(.bottom, 6)
                    }
                    .frame(maxHeight: 380)
                    .onChange(of: store.paletteIndex) { i in
                        if results.indices.contains(i) { proxy.scrollTo(results[i].id) }
                    }
                }
                Rectangle().fill(Palette.line).frame(height: 1)
                HStack(spacing: 14) {
                    Text("↑↓ move").accessibilityHidden(true)
                    Text("↩ open").accessibilityHidden(true)
                    Text("esc close").accessibilityHidden(true)
                    Spacer()
                    Image(systemName: "lock").accessibilityHidden(true)
                    Text("asks before it acts")
                }
                .font(.system(size: 11)).foregroundStyle(Palette.muted)
                .padding(.horizontal, 16).padding(.vertical, 8)
            }
            .frame(width: 600)
            .background(RoundedRectangle(cornerRadius: 12).fill(Palette.cardFill))
            .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Palette.line, lineWidth: 1))
            .shadow(color: .black.opacity(0.22), radius: 30, y: 12)
            .padding(.top, 70)
            .accessibilityAddTraits(.isModal)
        }
        .onAppear { DispatchQueue.main.async { focused = true } }
    }

    private func row(_ item: PaletteItem, on: Bool) -> some View {
        Button { store.paletteRun(item) } label: {
            HStack(spacing: 10) {
                Image(systemName: symbol(item)).font(.system(size: 12)).frame(width: 16)
                    .foregroundStyle(Palette.muted).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 1) {
                    Text(item.title).font(.system(size: TypeScale.body, weight: on ? .semibold : .regular)).lineLimit(1)
                    if !item.subtitle.isEmpty {
                        Text(item.subtitle).font(.system(size: TypeScale.caption)).foregroundStyle(Palette.muted).lineLimit(1)
                    }
                }
                Spacer(minLength: 8)
                if item.needsConfirmation {
                    Image(systemName: "lock").font(.system(size: 10)).foregroundStyle(Palette.muted)
                        .accessibilityLabel("asks first")
                }
                Text(item.command.verb).font(.system(size: 10.5, design: .monospaced)).foregroundStyle(Palette.faint)
            }
            .padding(.horizontal, 12).padding(.vertical, 6)
            .background(RoundedRectangle(cornerRadius: 7).fill(on ? Palette.selection : Color.clear))
            .padding(.horizontal, 4)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(item.title + (item.subtitle.isEmpty ? "" : ", " + item.subtitle)
                            + (item.needsConfirmation ? ", asks first" : ""))
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    private func symbol(_ item: PaletteItem) -> String {
        switch item.command {
        case .openTask, .openTab: return "checklist"
        case .openRepo: return "shippingbox"
        case .page: return "arrow.right.circle"
        case .openTerminal: return "terminal"
        case .inbox: return "tray"
        case .stopServer, .stopAgent: return "stop.circle"
        case .push: return "arrow.up.circle"
        case .createPR, .merge, .land: return "arrow.triangle.merge"
        case .cleanUp: return "trash"
        case .newTask: return "plus.circle"
        case .refresh: return "arrow.clockwise"
        }
    }
}

// MARK: - confirm sheets

/// Every outward or destructive step the window can start from the palette,
/// the shortcuts or Focus. Merge and PR reuse M6's sheets. Like them, the
/// confirm button is never the default: Return typed for another window must
/// not act. Escape cancels; acting takes a click.
struct ConfirmSheet: View {
    @ObservedObject var store: Store
    let confirmation: Confirmation
    @State private var repoPath: String = ""

    var body: some View {
        switch confirmation.kind {
        case .merge(_, let plan):
            MergeSheet(plan: plan, onCancel: cancel, onMerge: go)
        case .createPR(_, let draft):
            PRSheet(draft: draft, onCancel: cancel, onOpen: go)
        case .stopServer(let server, let worktree):
            simple(title: "Stop \(server.command) on \(server.portLabel)?",
                   detail: server.stopDetail(in: worktree), button: "Stop", danger: true)
        case .stopAgent(let plan):
            simple(title: "Stop \(plan.tool) in \(plan.window)?", detail: plan.sentence, button: "Stop", danger: true)
        case .push(_, let branch, let unpushed):
            simple(title: "Push \(branch.isEmpty ? "this branch" : branch) to its remote?",
                   detail: (unpushed > 0 ? "Sends \(unpushed) commit\(unpushed == 1 ? "" : "s") that exist only on this Mac. " : "Publishes the branch. ")
                       + "Uncommitted edits stay here.", button: "Push", danger: false)
        case .newTask(let title, _, let plan):
            VStack(alignment: .leading, spacing: 10) {
                Text("Start “\(title)”?").font(.system(size: 15, weight: .semibold))
                Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 4) {
                    GridRow { Text("Repo").foregroundStyle(Palette.muted); Text(verbatim: plan.repo) }
                    GridRow { Text("Branch").foregroundStyle(Palette.muted)
                        Text(verbatim: plan.branch.isEmpty ? "detached" : plan.branch).font(.system(size: 12, design: .monospaced)) }
                    GridRow { Text("From").foregroundStyle(Palette.muted)
                        Text(verbatim: plan.base).font(.system(size: 12, design: .monospaced)) }
                    GridRow { Text("Folder").foregroundStyle(Palette.muted)
                        Text(verbatim: (plan.worktree as NSString).abbreviatingWithTildeInPath)
                            .font(.system(size: 12, design: .monospaced)).lineLimit(1).truncationMode(.middle) }
                    GridRow { Text("Install").foregroundStyle(Palette.muted)
                        Text(verbatim: plan.install.isEmpty ? "nothing" : plan.install.joined(separator: " && "))
                            .font(.system(size: 12, design: .monospaced)).lineLimit(2) }
                    if !plan.env.isEmpty {
                        GridRow { Text("Env").foregroundStyle(Palette.muted); Text(verbatim: plan.env.joined(separator: ", ")) }
                    }
                }.font(.system(size: 12))
                Text("Creates the branch and the folder, links env files by name, leases a port and runs the install. Nothing is pushed.")
                    .font(.system(size: 11)).foregroundStyle(Palette.muted).fixedSize(horizontal: false, vertical: true)
                buttons("Start task", danger: false)
            }
            .padding(20).frame(width: 460)
        }
    }

    private func simple(title: String, detail: String, button: String, danger: Bool) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(verbatim: title).font(.system(size: 15, weight: .semibold))
            Text(verbatim: detail).font(.system(size: 12)).foregroundStyle(Palette.muted)
                .fixedSize(horizontal: false, vertical: true)
            buttons(button, danger: danger)
        }
        .padding(20).frame(width: 420)
    }

    private func buttons(_ title: String, danger: Bool) -> some View {
        HStack {
            Spacer()
            Button("Cancel", action: cancel).keyboardShortcut(.cancelAction).buttonStyle(.wt(.quiet))
            Button(title, action: go).buttonStyle(.wt(danger ? .danger : .primary))
                .disabled(store.confirmBusy)
        }
    }

    private func cancel() { store.confirmation = nil }
    private func go() { store.confirm(confirmation) }
}
