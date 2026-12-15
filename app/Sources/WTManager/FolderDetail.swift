import SwiftUI
import WTManagerKit

/// A folder's row, opened: one tinted panel, as the design draws it. What is
/// only here, said in the folder's own commit subjects, then what you can do
/// about it.
struct WorktreeDetail: View {
    @ObservedObject var store: Store
    let worktree: Worktree
    @State private var confirmingPush = false
    @State private var mergePlan: MergePlan?
    @State private var prDraft: PRDraft?

    private enum Tone { case agent, stale, risk, plain }

    private var tone: Tone {
        if let folder = worktree.folder {
            if folder.verdict == "agent" { return .agent }
            if folder.reason.contains("git worktree unlock") { return .stale }
        }
        if worktree.atRisk > 0 || worktree.dirty > 0 { return .risk }
        return .plain
    }

    private var title: String {
        switch tone {
        case .agent: return "An agent session is working here"
        case .stale: return "The session that locked this has ended"
        case .risk:  return "Only on this Mac"
        case .plain: return "Nothing here is at risk"
        }
    }

    private var ink: Color {
        switch tone {
        case .agent: return Palette.agentInk
        case .stale, .risk: return Palette.riskInk
        case .plain: return Palette.muted
        }
    }

    private var fill: Color {
        switch tone {
        case .agent: return Palette.quiet
        case .stale, .risk: return Palette.warnFill
        case .plain: return Palette.quiet
        }
    }

    private var stroke: Color {
        switch tone {
        case .agent: return Palette.line
        case .stale, .risk: return Palette.warnLine
        case .plain: return Palette.line
        }
    }

    /// The muted sentence under the list: what a push or an unlock would and
    /// would not do.
    private var note: String? {
        switch tone {
        case .agent:
            return "Deleting and cleaning are off while it runs. The lock is released when the session ends."
        case .stale:
            return "Claude Code clears stale locks itself on a later run. You can also release it now; nothing is deleted by unlocking."
        case .risk:
            if worktree.dirty > 0 && worktree.atRisk > 0 {
                return "Plus " + Store.count(worktree.dirty, "uncommitted file")
                    + ". Pushing the branch would cover the commits, not the edits."
            }
            if worktree.dirty > 0 {
                return Store.count(worktree.dirty, "uncommitted file") + ", in no commit yet."
            }
            if worktree.unpushed > worktree.soloLog.count {
                return "And \(worktree.unpushed - worktree.soloLog.count) more commits on no remote."
            }
            return nil
        case .plain:
            return nil
        }
    }

    private var facts: String {
        var parts: [String] = ["Based on " + worktree.base]
        parts.append("\(worktree.ahead) ahead, \(worktree.behind) behind")
        if worktree.lastCommit > 0 { parts.append("last commit " + Store.ago(worktree.ageDays)) }
        if worktree.reclaimKb > 0 { parts.append(Store.human(worktree.reclaimKb) + " rebuildable") }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            VStack(alignment: .leading, spacing: 5) {
                Text(title).font(.system(size: 12, weight: .semibold)).foregroundStyle(ink)
                ForEach(Array(worktree.soloLog.enumerated()), id: \.offset) { _, subject in
                    Text(subject).font(.system(size: 13)).lineLimit(1).truncationMode(.tail)
                }
                if let note {
                    Text(note).font(.system(size: 11)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(worktree.path).font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(Palette.muted).lineLimit(1).truncationMode(.middle)
                    .textSelection(.enabled)
                Text(facts).font(.system(size: 11)).foregroundStyle(Palette.muted)
                    .lineLimit(1).truncationMode(.tail)
                if let land {
                    // A task's PR, as `ws task checks` read it: the engine's
                    // split of yours vs repo-wide, review, and what blocks it.
                    Text(verbatim: land.line)
                        .font(.system(size: 11)).foregroundStyle(land.ready ? Palette.agentInk : Palette.muted)
                        .lineLimit(2).truncationMode(.tail)
                        .accessibilityLabel("Pull request: " + land.line)
                } else if let pr = worktree.linkedPR {
                    Text(verbatim: "PR #\(pr.number) " + pr.state.lowercased() + (pr.draft ? " · draft" : "")
                         + " · " + proofLine(pr))
                        .font(.system(size: 11)).foregroundStyle(Palette.muted)
                        .lineLimit(1).truncationMode(.tail)
                }
                if let note = store.landNote[worktree.path] {
                    Text(verbatim: note).font(.system(size: 11)).foregroundStyle(Palette.riskInk)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { actions(0..<8) }
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) { actions(0..<3) }
                    HStack(spacing: 8) { actions(3..<8) }
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(fill))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(stroke, lineWidth: 1))
        .confirmationDialog("Push \(worktree.branch ?? "this branch") to its remote?",
                            isPresented: $confirmingPush, titleVisibility: .visible) {
            Button("Push") { store.runCommand(["push", "--path", worktree.path, "--yes"]) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Sends the commits that exist only on this Mac. Uncommitted edits stay here.")
        }
        .onAppear { store.readLand(worktree.path) }
        .onChange(of: land) { _ in autoLand() }
        .sheet(item: Binding(get: { mergePlan.map(Shown.init) }, set: { if $0 == nil { mergePlan = nil } })) { shown in
            MergeSheet(plan: shown.plan, onCancel: { mergePlan = nil }, onMerge: {
                store.merge(worktree.path, shown.plan)
                mergePlan = nil
            })
        }
        .sheet(item: Binding(get: { prDraft.map(ShownDraft.init) }, set: { if $0 == nil { prDraft = nil } })) { shown in
            PRSheet(draft: shown.draft, onCancel: { prDraft = nil }, onOpen: {
                store.openPR(worktree.path)
                prDraft = nil
            })
        }
    }

    private var land: LandStatus? { store.land[worktree.path] }

    /// `WS_APP_LAND`: press what a person would, for a scratch copy checked from a shell.
    private func autoLand() {
        guard let want = store.autoLand, let land else { return }
        let confirm = want.hasSuffix("-confirm")
        if want.hasPrefix("merge"), land.canMerge {
            store.autoLand = nil
            store.planMerge(worktree.path) { p in
                guard let p, p.confirmable else { return }
                mergePlan = p
                if confirm {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 5) {
                        store.merge(worktree.path, p); mergePlan = nil
                    }
                }
            }
        } else if want.hasPrefix("pr"), land.canOpenPR {
            store.autoLand = nil
            store.draftPR(worktree.path) { d in
                guard let d, d.status == "dry_run" else { return }
                prDraft = d
                if confirm {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 5) {
                        store.openPR(worktree.path); prDraft = nil
                    }
                }
            }
        }
    }

    private struct Shown: Identifiable { let plan: MergePlan; var id: String { plan.checks?.head ?? "" } }
    private struct ShownDraft: Identifiable { let draft: PRDraft; var id: String { draft.head + draft.title } }

    private struct Act {
        let title: String
        let primary: Bool
        let run: () -> Void
    }

    private var acts: [Act] {
        var out: [Act] = []
        let claude: Bool = worktree.path.contains("/.claude/worktrees/")
        if tone == .stale {
            out.append(Act(title: store.commandRunning ? "Unlocking…" : "Unlock", primary: true) {
                store.runCommand(["unlock", "--path", worktree.path])
            })
        } else if claude {
            out.append(Act(title: tone == .agent ? "Open session" : "Resume in Claude", primary: true) {
                store.resumeInClaude(worktree)
            })
        }
        if store.editorChoice != nil {
            out.append(Act(title: "Open in editor", primary: false) { store.openInEditor(worktree) })
        }
        out.append(Act(title: "Terminal", primary: false) { store.openInTerminal(worktree) })
        out.append(Act(title: "Reveal in Finder", primary: false) { store.reveal(worktree) })
        if tone != .agent, worktree.atRisk > 0, worktree.branch != nil {
            out.append(Act(title: "Push branch", primary: false) { confirmingPush = true })
        }
        if let land, tone != .agent {
            let busy = store.landBusy.contains(worktree.path)
            if land.canOpenPR {
                out.append(Act(title: busy ? "Opening PR…" : "Create PR", primary: false) {
                    guard !busy else { return }
                    store.draftPR(worktree.path) { d in if d?.status == "dry_run" { prDraft = d } }
                })
            }
            if land.canMerge {
                out.append(Act(title: busy ? "Merging…" : "Merge", primary: true) {
                    guard !busy else { return }
                    store.planMerge(worktree.path) { p in if p?.confirmable == true { mergePlan = p } }
                })
            } else if !land.noPR && land.state == "OPEN" {
                out.append(Act(title: "Check again", primary: false) { store.readLand(worktree.path) })
            }
        }
        if worktree.linkedPR?.url.isEmpty == false {
            out.append(Act(title: "Pull request", primary: false) { store.openPR(worktree) })
        } else if let url = land?.url, !url.isEmpty, let u = URL(string: url), u.scheme == "https" {
            out.append(Act(title: "Pull request", primary: false) { NSWorkspace.shared.open(u) })
        }
        if tone != .agent, worktree.reclaimKb > 0 {
            out.append(Act(title: "Clean caches · " + Store.human(worktree.reclaimKb), primary: false) {
                store.preview(Store.Action(kind: .clean, paths: [worktree.path]))
            })
        }
        return out
    }

    private func actions(_ range: Range<Int>) -> some View {
        let all: [Act] = acts
        let slice: [Act] = Array(all[min(range.lowerBound, all.count)..<min(range.upperBound, all.count)])
        return ForEach(Array(slice.enumerated()), id: \.offset) { _, act in
            Button(act.title, action: act.run)
                .buttonStyle(.wt(act.primary ? .primary : .quiet))
                .disabled(store.commandRunning && act.title.hasPrefix("Unlock"))
        }
    }

    private func proofLine(_ pr: PRInfo) -> String {
        if pr.state == "MERGED" {
            var s = "merged"
            if let when = Store.stamp(pr.mergedAt) { s += " " + when }
            if !pr.author.isEmpty { s += " · opened by " + pr.author }
            return s
        }
        if !pr.distinctFailing.isEmpty { return "failing: " + pr.distinctFailing.joined(separator: ", ") }
        if !pr.endemic.isEmpty { return "\(pr.endemic.count) checks failing across the whole repo, not this branch" }
        if pr.review == "CHANGES_REQUESTED" { return "changes requested" }
        if pr.review == "APPROVED" { return "approved" }
        return "checks " + pr.checks
    }
}

/// Merge, confirmed: the engine's dry run, named exactly. Only this head
/// can merge (`--match-head-commit`); a push after this is refused by GitHub.
struct MergeSheet: View {
    let plan: MergePlan
    let onCancel: () -> Void
    let onMerge: () -> Void

    var body: some View {
        let s = plan.checks
        VStack(alignment: .leading, spacing: 10) {
            Text(verbatim: "Merge PR #\(s?.number ?? 0)?").font(.system(size: 15, weight: .semibold))
            if let title = s?.title, !title.isEmpty { Text(verbatim: title).font(.system(size: 13)) }
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 4) {
                GridRow { Text("Into").foregroundStyle(Palette.muted); Text(verbatim: s?.base ?? "") }
                GridRow { Text("Commit").foregroundStyle(Palette.muted)
                    Text(verbatim: plan.shortHead).font(.system(size: 12, design: .monospaced)) }
                GridRow { Text("Method").foregroundStyle(Palette.muted); Text(verbatim: plan.method) }
                GridRow { Text("Checks").foregroundStyle(Palette.muted); Text(verbatim: s?.line ?? "") }
            }.font(.system(size: 12))
            Text("Only this commit can merge: if anything is pushed after this, GitHub refuses. No auto-merge, no admin override.")
                .font(.system(size: 11)).foregroundStyle(Palette.muted)
                .fixedSize(horizontal: false, vertical: true)
            HStack {
                Spacer()
                Button("Cancel", action: onCancel).keyboardShortcut(.cancelAction).buttonStyle(.wt(.quiet))
                // Never the default button: Return typed for another window
                // must not merge. Escape cancels; merging takes a click.
                Button("Merge by \(plan.method)", action: onMerge).buttonStyle(.wt(.primary))
            }
        }
        .padding(20).frame(width: 420)
    }
}

/// Open the PR, confirmed: the drafted title and body, as gh will send them.
struct PRSheet: View {
    let draft: PRDraft
    let onCancel: () -> Void
    let onOpen: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Open a pull request?").font(.system(size: 15, weight: .semibold))
            Text(verbatim: "\(draft.head) → \(draft.base)").font(.system(size: 12, design: .monospaced))
                .foregroundStyle(Palette.muted)
            Text(verbatim: draft.title).font(.system(size: 13, weight: .medium))
            ScrollView {
                Text(verbatim: draft.body.isEmpty ? "(no description)" : draft.body)
                    .font(.system(size: 12)).frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
            }
            .frame(maxHeight: 180)
            .padding(8).background(RoundedRectangle(cornerRadius: 8).fill(Palette.quiet))
            HStack {
                Spacer()
                Button("Cancel", action: onCancel).keyboardShortcut(.cancelAction).buttonStyle(.wt(.quiet))
                // Not the default button either: opening a PR is outward.
                Button("Open PR", action: onOpen).buttonStyle(.wt(.primary))
            }
        }
        .padding(20).frame(width: 460)
    }
}

/// The page's one filter: a folder, branch or repo name.
struct FilterBar: View {
    @ObservedObject var store: Store
    /// In the header: no margins of its own.
    var compact = false
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").font(.system(size: 11))
                .foregroundStyle(Palette.muted)
            TextField("Folder, branch or repo", text: $store.query)
                .textFieldStyle(.plain).font(.system(size: 12))
                .focused($focused)
            if !store.query.isEmpty {
                Button { store.query = "" } label: {
                    Image(systemName: "xmark.circle.fill").font(.system(size: 11))
                }.buttonStyle(.plain).foregroundStyle(Palette.muted)
                .accessibilityLabel("Clear the filter")
            }
        }
        .padding(.horizontal, 10).padding(.vertical, 7)
        .background(RoundedRectangle(cornerRadius: 8).fill(Palette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Palette.line, lineWidth: 1))
        .padding(.horizontal, compact ? 0 : 20).padding(.vertical, compact ? 0 : 10)
        // ⌘F. The counter is the request and this is the only thing that
        // answers it: a shortcut that silently does nothing is worse than one
        // that does not exist.
        .onChange(of: store.focusFilter) { _ in focused = true }
    }
}
