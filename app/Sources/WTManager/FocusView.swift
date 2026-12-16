import AppKit
import SwiftUI
import WTManagerKit

/// The centre pane: one task. Its header says `branch · repo · PR #n ● checks`;
/// below it the six tabs. Terminal is a launcher, not a terminal: decision #3
/// keeps sessions in the person's own terminal app.
struct FocusView: View {
    @ObservedObject var store: Store

    var body: some View {
        if let t = store.focusedTask {
            VStack(spacing: 0) {
                header(t)
                tabBar(t)
                Rectangle().fill(Palette.line).frame(height: 1)
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        notes
                        tabContent(t)
                    }
                    .padding(.horizontal, 28).padding(.vertical, 20)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                Text(store.tasksLoaded ? "That task is gone" : "Reading tasks…")
                    .font(.system(size: TypeScale.section, weight: .semibold))
                Text("Pick a task on the left, or ⌘J to switch.")
                    .font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
            }
            .padding(28).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }

    @ViewBuilder private var notes: some View {
        if let note = store.workNote {
            Banner(tone: .info, symbol: "info.circle", title: note, detail: "", outer: 0,
                   onDismiss: { store.workNote = nil }) { EmptyView() }
        }
    }

    // MARK: header

    private func header(_ t: TaskRow) -> some View {
        let status = TaskBoard.status(t, runs: store.agents.runs)
        let land = store.land[t.worktreePath]
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(status.glyph).font(.system(size: 15, weight: .bold, design: .monospaced))
                    .foregroundStyle(TaskGlyph.ink(status)).accessibilityHidden(true)
                Text(t.name).font(.system(size: TypeScale.title, weight: .semibold))
                    .lineLimit(1).truncationMode(.tail)
                    .accessibilityLabel("Task \(t.name), \(status.label)")
                Text(t.kind).font(.system(size: TypeScale.caption, weight: .semibold))
                    .foregroundStyle(Palette.muted)
                    .padding(.horizontal, 6).padding(.vertical, 1.5)
                    .background(Capsule().fill(Palette.quiet))
                Spacer(minLength: 8)
                if let w = store.worktree(for: t), store.editorChoice != nil {
                    Button("Editor") { store.openInEditor(w) }.buttonStyle(.wt(.quiet))
                        .help("Open the task's folder in your editor")
                }
                Button("Terminal") { store.openTerminal(task: t.id) }.buttonStyle(.wt(.quiet))
                    .help("ws task open \(t.id)")
                if !t.isDone {
                    Button("Land…") { store.askLand(t.id) }.buttonStyle(.wt(.secondary))
                        .help("Push, open the PR, merge — each step confirmed (ws land)")
                }
                Button {
                    store.inspectorShown.toggle()
                } label: { Image(systemName: "sidebar.right") }
                    .buttonStyle(.wt(.quiet))
                    .accessibilityLabel(store.inspectorShown ? "Hide the inspector" : "Show the inspector")
                    .help("Inspector")
            }
            Text(verbatim: FocusHeader.line(t, land: land))
                .font(.system(size: TypeScale.secondary, design: .monospaced))
                .foregroundStyle(Palette.muted).lineLimit(1).truncationMode(.middle)
                .textSelection(.enabled)
            if status == .waiting, let run = store.runs(for: t).first(where: { $0.state == "waiting" }) {
                HStack(spacing: 10) {
                    Text("NEXT").font(.system(size: TypeScale.caption, weight: .bold)).foregroundStyle(Palette.rust)
                    Text("\(run.displayName) is waiting for your answer"
                         + (run.elapsed(now: Date().timeIntervalSince1970).map { " · " + $0 } ?? ""))
                        .font(.system(size: TypeScale.body))
                    Spacer()
                    if store.focusTab != .agent {
                        Button("Answer") { store.select(tab: .agent) }.buttonStyle(.wt(.secondary))
                    }
                }
                .padding(.horizontal, 12).padding(.vertical, 9)
                .background(RoundedRectangle(cornerRadius: 10).fill(Palette.warnFill))
                .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Palette.warnLine, lineWidth: 1))
            }
        }
        .padding(.horizontal, 28).padding(.top, 16).padding(.bottom, 12)
    }

    // MARK: tabs

    private func tabBar(_ t: TaskRow) -> some View {
        HStack(spacing: 2) {
            ForEach(Array(FocusTab.allCases.enumerated()), id: \.element) { i, tab in
                let on = store.focusTab == tab
                Button { store.select(tab: tab) } label: {
                    HStack(spacing: 5) {
                        Text(tab.title).font(.system(size: TypeScale.body, weight: on ? .semibold : .regular))
                        if let badge = badge(tab, t) {
                            Text(badge.text).font(.system(size: TypeScale.caption, weight: .semibold))
                                .foregroundStyle(badge.hot ? Palette.danger : Palette.muted).monospacedDigit()
                        }
                    }
                    .padding(.horizontal, 10).padding(.vertical, 7)
                    .overlay(alignment: .bottom) {
                        Rectangle().fill(on ? Color.primary : Color.clear).frame(height: 2)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .foregroundStyle(on ? Color.primary : Palette.muted)
                .accessibilityLabel(tab.title + (badge(tab, t).map { ", " + $0.text } ?? ""))
                .accessibilityAddTraits(on ? .isSelected : [])
                .help("\(tab.title) · ⌘\(i + 1)")
            }
            Spacer()
        }
        .padding(.horizontal, 20)
    }

    private func badge(_ tab: FocusTab, _ t: TaskRow) -> (text: String, hot: Bool)? {
        switch tab {
        case .agent:
            let live = store.runs(for: t).filter(\.isLive)
            if live.contains(where: { $0.state == "waiting" }) { return ("●", true) }
            return live.isEmpty ? nil : ("\(live.count)", false)
        case .diff:
            guard let n = store.diffs[t.id]?.files.count, n > 0 else { return nil }
            return ("\(n)", false)
        case .checks:
            guard let s = store.land[t.worktreePath] ?? t.pr, s.number != nil, s.state == "OPEN" else { return nil }
            if s.checks == "failing" { return ("●", true) }
            return s.ready ? ("✓", false) : nil
        case .servers:
            let n = store.runningWorktree(for: t)?.servers.count ?? 0
            return n > 0 ? ("\(n)", false) : nil
        case .timeline, .terminal:
            return nil
        }
    }

    @ViewBuilder
    private func tabContent(_ t: TaskRow) -> some View {
        switch store.focusTab {
        case .agent: AgentTab(store: store, task: t)
        case .diff: DiffTab(store: store, task: t)
        case .checks: ChecksTab(store: store, task: t)
        case .servers:
            if store.runningWorktree(for: t) == nil {
                emptyCard("Nothing is listening", "No dev server in this task's folder is on a port right now."
                          + (t.port.map { " Its leased port is :\($0)." } ?? ""))
            } else {
                RunningView(store: store, scope: t.worktreePath)
            }
        case .timeline: TimelineTab(store: store, task: t)
        case .terminal: TerminalTab(store: store, task: t)
        }
    }
}

/// The colour of a task's glyph: what needs you is warm, work is blue.
enum TaskGlyph {
    static func ink(_ s: TaskStatus) -> Color {
        switch s {
        case .waiting: return Palette.rust
        case .failed: return Palette.danger
        case .working, .queued: return Palette.agentInk
        case .review: return Palette.riskInk
        case .finished, .merged, .done: return Palette.safeInk
        case .idle: return Palette.faint
        }
    }
}

func emptyCard(_ title: String, _ detail: String) -> some View {
    CardBox {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.system(size: TypeScale.body, weight: .semibold))
            Text(detail).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.horizontal, 20).padding(.vertical, 16)
    }
}

// MARK: - Agent

private struct AgentTab: View {
    @ObservedObject var store: Store
    let task: TaskRow
    @State private var drafts: [String: String] = [:]

    var body: some View {
        let runs = store.runs(for: task)
        VStack(alignment: .leading, spacing: 14) {
            if let note = store.agentNote {
                Banner(tone: .info, symbol: "paperplane", title: note, detail: "", outer: 0,
                       onDismiss: { store.agentNote = nil }) { EmptyView() }
            }
            if runs.isEmpty {
                emptyCard("No agent on this task",
                          "Start one from a terminal: ws agent start \(task.id) --agent claude --brief \"…\". Its state, last message and cost appear here.")
            }
            ForEach(runs) { run in card(run) }
        }
    }

    private func card(_ run: AgentRun) -> some View {
        let now = Date().timeIntervalSince1970
        return CardBox {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(run.displayName).font(.system(size: TypeScale.section, weight: .semibold))
                    pill(run.state, tone(run.state))
                    if !run.capped.isEmpty { pill("capped", Palette.riskInk) }
                    Spacer()
                    Text([run.elapsed(now: now), run.costText].compactMap { $0 }.joined(separator: " · "))
                        .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .accessibilityLabel("Elapsed and cost: " + [run.elapsed(now: now), run.costText].compactMap { $0 }.joined(separator: ", "))
                }
                if !run.brief.isEmpty {
                    Text("Brief: " + run.brief).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .lineLimit(3).textSelection(.enabled)
                }
                Text(run.message.isEmpty ? "No message yet." : run.message)
                    .font(.system(size: TypeScale.body))
                    .foregroundStyle(run.message.isEmpty ? Palette.muted : Color.primary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                    .background(RoundedRectangle(cornerRadius: 8).fill(Palette.quiet))
                    .accessibilityLabel("Last message: " + (run.message.isEmpty ? "none" : run.message))
                if run.canReply {
                    HStack(spacing: 8) {
                        TextField(run.state == "waiting" ? "Answer — it goes straight to the live session"
                                  : "Reply — typed into the live session",
                                  text: Binding(get: { drafts[run.id] ?? "" }, set: { drafts[run.id] = $0 }),
                                  axis: .vertical)
                            .textFieldStyle(.roundedBorder).lineLimit(1...4)
                            .onSubmit { send(run) }
                            .accessibilityLabel("Reply to \(run.displayName)")
                        Button(store.agentBusy.contains(run.id) ? "Sending…" : "Send") { send(run) }
                            .buttonStyle(.wt(.primary))
                            .disabled((drafts[run.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                      || store.agentBusy.contains(run.id))
                    }
                }
                HStack(spacing: 8) {
                    if !run.window.isEmpty, run.isLive {
                        Button("Attach") { store.openTerminal(task: task.id, window: run.window) }
                            .buttonStyle(.wt(.quiet)).help("ws task open \(task.id) \(run.window)")
                    }
                    if run.canStop {
                        Button("Stop…") { store.askStopAgent(run.id) }
                            .buttonStyle(.wt(.quiet)).help("ws agent stop \(run.id) — shown first, then confirmed")
                    } else if !run.launched && run.isLive {
                        Text("Started outside work-state: observe-only.")
                            .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                    }
                    Spacer()
                    Text(run.id).font(.system(size: TypeScale.caption, design: .monospaced)).foregroundStyle(Palette.faint)
                        .textSelection(.enabled)
                }
            }
            .padding(16)
        }
    }

    private func send(_ run: AgentRun) {
        let text = drafts[run.id] ?? ""
        store.reply(run: run, text) { ok in if ok { drafts[run.id] = "" } }
    }

    private func tone(_ state: String) -> Color {
        switch state {
        case "waiting": return Palette.rust
        case "working", "starting", "queued": return Palette.agentInk
        case "failed", "capped": return Palette.danger
        case "done", "exited": return Palette.safeInk
        default: return Palette.muted
        }
    }
}

func pill(_ text: String, _ ink: Color) -> some View {
    Text(text).font(.system(size: TypeScale.caption, weight: .semibold))
        .foregroundStyle(ink)
        .padding(.horizontal, 7).padding(.vertical, 2)
        .background(Capsule().strokeBorder(ink.opacity(0.45), lineWidth: 1))
}

// MARK: - Diff

private struct DiffTab: View {
    @ObservedObject var store: Store
    let task: TaskRow

    var body: some View {
        let d = store.diffs[task.id]
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text(d?.summary ?? "Reading the diff…").font(.system(size: TypeScale.secondary))
                    .foregroundStyle(d?.error.isEmpty == false ? Palette.riskInk : Palette.muted)
                Spacer()
                Button("Refresh") { store.readDiff(task.id) }.buttonStyle(.wt(.quiet))
            }
            if let d, !d.commits.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    GroupLabel("Commits since \(d.baseRef.isEmpty ? "base" : d.baseRef)")
                    CardBox {
                        ForEach(Array(d.commits.enumerated()), id: \.element.id) { i, c in
                            if i > 0 { Hairline().padding(.horizontal, 16) }
                            HStack(spacing: 10) {
                                Text(String(c.sha.prefix(9))).font(.system(size: TypeScale.secondary, design: .monospaced))
                                    .foregroundStyle(Palette.muted)
                                Text(c.subject).font(.system(size: TypeScale.body)).lineLimit(1)
                            }
                            .padding(.horizontal, 16).padding(.vertical, 7)
                        }
                    }
                }
            }
            if let d, !d.files.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    GroupLabel("Files")
                    CardBox {
                        ForEach(Array(d.files.enumerated()), id: \.element.id) { i, f in
                            if i > 0 { Hairline().padding(.horizontal, 16) }
                            fileRow(f)
                        }
                    }
                }
            } else if let d, d.error.isEmpty {
                emptyCard("No changes", "Nothing differs from \(d.baseRef): no commits, no edits.")
            }
            if let file = store.diffFile { patch(file) }
        }
    }

    private func fileRow(_ f: TaskDiff.File) -> some View {
        let on = store.diffFile == f.path
        return Button { store.readPatch(task.id, f.path) } label: {
            HStack(spacing: 10) {
                Text(f.status).font(.system(size: TypeScale.secondary, weight: .bold, design: .monospaced))
                    .foregroundStyle(f.status == "D" ? Palette.danger : (f.status == "A" || f.status == "?" ? Palette.safeInk : Palette.agentInk))
                    .frame(width: 14)
                Text(f.path).font(.system(size: TypeScale.body, design: .monospaced)).lineLimit(1).truncationMode(.middle)
                if f.uncommitted { pill("uncommitted", Palette.riskInk) }
                Spacer(minLength: 8)
                Text(f.delta).font(.system(size: TypeScale.secondary, design: .monospaced)).foregroundStyle(Palette.muted)
            }
            .padding(.horizontal, 16).padding(.vertical, 7)
            .background(on ? Palette.selection : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(f.path), \(f.statusWord), \(f.delta)\(f.uncommitted ? ", uncommitted" : "")")
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    private func patch(_ file: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                GroupLabel(file)
                Spacer()
                if store.editorChoice != nil {
                    Button("Open in editor") { openInEditor(file) }.buttonStyle(.wt(.quiet))
                }
                Button("Close") { store.diffFile = nil; store.patch = nil }.buttonStyle(.wt(.quiet))
            }
            let text = store.patch?.file == file ? store.patch!.patch : ""
            ScrollView(.horizontal) {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(text.split(separator: "\n", omittingEmptySubsequences: false).prefix(4000).enumerated()),
                            id: \.offset) { _, line in
                        Text(verbatim: String(line).isEmpty ? " " : String(line))
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(ink(line))
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(fill(line))
                    }
                }
                .padding(10)
                .textSelection(.enabled)
            }
            .background(RoundedRectangle(cornerRadius: 8).fill(Palette.field))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Palette.line, lineWidth: 1))
            if store.patch?.truncated == true {
                Text("Cut at 200 KB; open it in your editor for the rest.")
                    .font(.system(size: TypeScale.caption)).foregroundStyle(Palette.muted)
            }
        }
    }

    private func ink(_ line: Substring) -> Color {
        if line.hasPrefix("+++") || line.hasPrefix("---") { return Palette.muted }
        if line.hasPrefix("+") { return Palette.safeInk }
        if line.hasPrefix("-") { return Palette.danger }
        if line.hasPrefix("@@") { return Palette.agentInk }
        return Color.primary
    }

    private func fill(_ line: Substring) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") { return Palette.safeInk.opacity(0.08) }
        if line.hasPrefix("-") && !line.hasPrefix("---") { return Palette.danger.opacity(0.07) }
        return .clear
    }

    private func openInEditor(_ file: String) {
        guard let editor = store.editorChoice else { return }
        OpenWith.open((task.worktreePath as NSString).appendingPathComponent(file), with: editor.id)
    }
}

// MARK: - Checks

private struct ChecksTab: View {
    @ObservedObject var store: Store
    let task: TaskRow

    var body: some View {
        let s = store.land[task.worktreePath]
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline) {
                Text(verbatim: s?.line ?? (task.pr?.line ?? "Reading the PR…"))
                    .font(.system(size: TypeScale.body, weight: .medium))
                    .foregroundStyle(s?.ready == true ? Palette.agentInk : Color.primary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer()
                Button("Check again") { store.readLand(task.worktreePath) }.buttonStyle(.wt(.quiet))
            }
            if let note = store.landNote[task.worktreePath] {
                Text(verbatim: note).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.riskInk)
            }
            if let s {
                if !s.distinctFailing.isEmpty { list("Failing — yours", s.distinctFailing, Palette.danger) }
                if !s.pending.isEmpty { list("Still running", s.pending, Palette.agentInk) }
                if !s.endemic.isEmpty {
                    list("Failing repo-wide — not counted against this PR", s.endemic, Palette.faint)
                }
                if s.number != nil {
                    HStack(spacing: 14) {
                        fact("Review", reviewWord(s.review))
                        fact("Mergeable", s.mergeable.lowercased())
                        if !s.head.isEmpty { fact("Head", String(s.head.prefix(12))) }
                    }
                }
                if !s.blockers.isEmpty { list("Blocking a merge", s.blockers, Palette.riskInk) }
                HStack(spacing: 8) {
                    if s.canOpenPR {
                        Button(store.landBusy.contains(task.worktreePath) ? "Opening PR…" : "Create PR…") {
                            store.askCreatePR(task.worktreePath)
                        }.buttonStyle(.wt(.secondary))
                    }
                    if s.canMerge {
                        Button(store.landBusy.contains(task.worktreePath) ? "Merging…" : "Merge…") {
                            store.askMerge(task.worktreePath)
                        }.buttonStyle(.wt(.primary))
                    }
                    if !s.url.isEmpty, let u = URL(string: s.url), u.scheme == "https" {
                        Button("Open on GitHub") { NSWorkspace.shared.open(u) }.buttonStyle(.wt(.quiet))
                    }
                }
            }
        }
    }

    private func list(_ title: String, _ items: [String], _ ink: Color) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            GroupLabel(title)
            CardBox {
                ForEach(Array(items.enumerated()), id: \.offset) { i, name in
                    if i > 0 { Hairline().padding(.horizontal, 16) }
                    HStack(spacing: 8) {
                        Circle().fill(ink).frame(width: 7, height: 7).accessibilityHidden(true)
                        Text(verbatim: name).font(.system(size: TypeScale.body))
                            .foregroundStyle(ink == Palette.faint ? Palette.muted : Color.primary)
                    }
                    .padding(.horizontal, 16).padding(.vertical, 7)
                }
            }
        }
    }

    private func fact(_ label: String, _ value: String) -> some View {
        HStack(spacing: 6) {
            Text(label).foregroundStyle(Palette.muted)
            Text(verbatim: value).font(.system(size: TypeScale.secondary, design: .monospaced))
        }
        .font(.system(size: TypeScale.secondary))
    }

    private func reviewWord(_ r: String) -> String {
        switch r {
        case "APPROVED": return "approved"
        case "CHANGES_REQUESTED": return "changes requested"
        case "REVIEW_REQUIRED": return "review required"
        default: return "none"
        }
    }
}

// MARK: - Timeline

private struct TimelineTab: View {
    @ObservedObject var store: Store
    let task: TaskRow

    var body: some View {
        let events = store.timelines[task.id]?.events
        if let events, !events.isEmpty {
            CardBox {
                ForEach(Array(events.enumerated()), id: \.element.id) { i, e in
                    if i > 0 { Hairline().padding(.horizontal, 16) }
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        Text(Self.when(e.at)).font(.system(size: TypeScale.secondary, design: .monospaced))
                            .foregroundStyle(Palette.muted).frame(width: 110, alignment: .leading)
                        Text(verbatim: e.text).font(.system(size: TypeScale.body))
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 8)
                        Text(e.kind).font(.system(size: TypeScale.caption, design: .monospaced)).foregroundStyle(Palette.faint)
                    }
                    .padding(.horizontal, 16).padding(.vertical, 7)
                    .accessibilityElement(children: .combine)
                }
            }
        } else {
            emptyCard(events == nil ? "Reading the timeline…" : "Nothing recorded yet",
                      "Everything that happens to the task lands here: created, agent asked, pushed, CI, merged.")
        }
    }

    static func when(_ at: Double) -> String {
        let d = Date(timeIntervalSince1970: at)
        let f = DateFormatter()
        f.dateFormat = Calendar.current.isDateInToday(d) ? "'today' HH:mm:ss" : "MMM d HH:mm"
        return f.string(from: d)
    }
}

// MARK: - Terminal (a launcher)

private struct TerminalTab: View {
    @ObservedObject var store: Store
    let task: TaskRow

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Sessions open in your own terminal app. Nothing is embedded here; the log below is read-only.")
                .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
            CardBox {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("tmux session").font(.system(size: TypeScale.body, weight: .semibold))
                        Text(task.sessionAlive == true ? "alive · \(task.liveWindows.count) window\(task.liveWindows.count == 1 ? "" : "s")"
                             : task.sessionAlive == false ? "gone — opening it makes a new one" : "none yet — opening it makes one")
                            .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                    }
                    Spacer()
                    Button("Open session") { store.openTerminal(task: task.id) }.buttonStyle(.wt(.secondary))
                        .help("ws task open \(task.id)")
                }
                .padding(.horizontal, 16).padding(.vertical, 12)
                ForEach(task.liveWindows, id: \.name) { w in
                    Hairline().padding(.horizontal, 16)
                    HStack(spacing: 10) {
                        Text(w.name).font(.system(size: TypeScale.body, design: .monospaced))
                        if !w.command.isEmpty {
                            Text(w.command).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        }
                        Spacer()
                        Button("Open") { store.openTerminal(task: task.id, window: w.name) }.buttonStyle(.wt(.quiet))
                            .accessibilityLabel("Open window \(w.name) in your terminal")
                            .help("ws task open \(task.id) \(w.name)")
                    }
                    .padding(.horizontal, 16).padding(.vertical, 7)
                }
            }
            HStack {
                GroupLabel("Server log · last 200 lines")
                Spacer()
                Button("Refresh") { store.readLog(task.id) }.buttonStyle(.wt(.quiet))
            }
            // Vertical only: a two-axis scroll view lets the text float to the middle.
            ScrollView(.vertical) {
                Text(verbatim: store.logTail[task.id] ?? "Reading…")
                    .font(.system(size: 11.5, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
            }
            .frame(minHeight: 160, maxHeight: 360)
            .background(RoundedRectangle(cornerRadius: 8).fill(Palette.field))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Palette.line, lineWidth: 1))
            .accessibilityLabel("Server log, read-only")
        }
    }
}
