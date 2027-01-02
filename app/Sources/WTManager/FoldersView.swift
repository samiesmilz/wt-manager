import SwiftUI
import WTManagerKit

/// Worktrees as what they are on disk: folders, grouped by the folder they
/// sit in.
///
/// Developers clear a sprint by deleting a worktrees folder. That loses
/// whatever was not pushed and leaves git's bookkeeping behind. This page
/// is that same gesture with the check in front of it. Each folder is judged
/// by the engine on one question: would deleting it lose anything? The
/// verdict comes from the blocker `reap --folders` applies, so a folder
/// called safe here is one the button removes.
struct FoldersView: View {
    @ObservedObject var store: Store
    /// The folders ticked for one delete, by path.
    @State var selected: Set<String> = []
    /// The verdict picked above the list, if any.
    private var only: Verdict? { store.verdictFilter.flatMap(Verdict.init(rawValue:)) }
    /// The folder opened to its details, as a row of the old list opened.
    @State private var open: String? = nil
    /// Which page of the list is showing.
    @State private var at = 0
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// How folders are ordered inside each group.
    @AppStorage("wtmanager.sort") private var sort = "needs"

    enum Verdict: String, CaseIterable {
        case safe, busy, agent, unsaved, kept
        /// Inside a sentence.
        var short: String {
            switch self {
            case .safe: return "safe"
            case .busy: return "in progress"
            case .agent: return "agent running"
            case .unsaved: return "unsaved"
            case .kept: return "kept"
            }
        }
        var label: String {
            switch self {
            case .safe: return "Safe to delete"
            case .busy: return "In progress"
            case .agent: return "Agent running"
            case .unsaved: return "Unsaved work"
            case .kept: return "Kept"
            }
        }
        var tint: Color {
            switch self {
            case .safe: return Palette.reclaim
            // Grey-blue for yours, the brand blue for an agent's: the two sit
            // side by side above the list and must not read as one colour.
            case .busy: return Palette.status("draft")
            case .agent: return Palette.brand
            case .unsaved: return Palette.risk
            case .kept: return Palette.status("empty")
            }
        }
        var meaning: String {
            switch self {
            case .safe: return "Nothing would be lost"
            case .busy: return "Saved, not finished"
            case .agent: return "Wait for it to finish"
            case .unsaved: return "Work that is only here"
            case .kept: return "Left alone"
            }
        }
        /// Deletes without asking you to give anything up. In progress loses
        /// nothing either; it is only left out of "clear", which is a sweep.
        var lossless: Bool { self == .safe || self == .busy }
    }

    struct Row: Identifiable {
        let worktree: Worktree
        let verdict: Verdict
        let reason: String
        let parent: String
        /// For unsaved and kept: whether "delete anyway" can act on it.
        let anyway: Bool
        var id: String { worktree.path }
        var name: String { URL(fileURLWithPath: worktree.path).lastPathComponent }
        var deletable: Bool { verdict.lossless || anyway }
        /// Whose convention put the folder here, read from where it lives.
        var madeBy: String? {
            worktree.path.contains("/.claude/worktrees/") ? "Claude Code"
                : worktree.path.contains("/.codex/") ? "Codex" : nil
        }
    }

    struct Group: Identifiable {
        let id: String
        let rows: [Row]
        /// The folders that sit alone in their parent, gathered into one card
        /// so a long tail of one-folder cards does not bury the full ones.
        var elsewhere = false
        var kb: Int { rows.reduce(0) { $0 + max($1.worktree.sizeKb, 0) } }
        var safe: [Row] { rows.filter { $0.verdict == .safe } }
    }

    static let elsewhereID = "Elsewhere"

    private var allRows: [Row] {
        let home = NSHomeDirectory()
        let maker: String? = store.madeByFilter
        let shown: [Worktree] = store.folderRows.filter { maker == nil || Store.madeBy($0.path) == maker }
        return shown.compactMap { w -> Row? in
            guard let f = w.folder else { return nil }
            let parent = (w.path as NSString).deletingLastPathComponent
            let shown = parent.hasPrefix(home) ? "~" + parent.dropFirst(home.count) : parent
            return Row(worktree: w, verdict: Verdict(rawValue: f.verdict) ?? .kept,
                       reason: f.reason, parent: String(shown), anyway: f.anyway ?? false)
        }
    }

    /// Grouped by parent folder over every row, then filtered, so a folder
    /// does not move to "Elsewhere" just because a filter hid its neighbours.
    private func groups(_ rows: [Row]) -> [Group] {
        // The design's order: what needs you first, what can simply go after.
        let order: [Verdict] = [.unsaved, .agent, .busy, .safe, .kept]
        func sorted(_ rs: [Row]) -> [Row] {
            rs.sorted { a, b in
                switch sort {
                case "size":
                    if a.worktree.sizeKb != b.worktree.sizeKb { return a.worktree.sizeKb > b.worktree.sizeKb }
                case "age":
                    if a.worktree.ageDays != b.worktree.ageDays { return a.worktree.ageDays > b.worktree.ageDays }
                case "name":
                    break
                default:
                    let i = order.firstIndex(of: a.verdict)!, j = order.firstIndex(of: b.verdict)!
                    if i != j { return i < j }
                    if a.worktree.sizeKb != b.worktree.sizeKb { return a.worktree.sizeKb > b.worktree.sizeKb }
                }
                return a.name.localizedCaseInsensitiveCompare(b.name) == .orderedAscending
            }
        }
        let byParent = Dictionary(grouping: rows, by: \.parent)
        var full: [Group] = [], lone: [Row] = []
        for (parent, rs) in byParent {
            if rs.count == 1 { lone += rs } else { full.append(Group(id: parent, rows: sorted(rs))) }
        }
        full.sort { ($0.safe.count, $0.kb) > ($1.safe.count, $1.kb) }
        if !lone.isEmpty { full.append(Group(id: Self.elsewhereID, rows: sorted(lone), elsewhere: true)) }
        return full.compactMap { g in
            let kept = g.rows.filter { (only == nil || $0.verdict == only) && searched($0) }
            return kept.isEmpty ? nil : Group(id: g.id, rows: kept, elsewhere: g.elsewhere)
        }
    }

    /// The search field, by the one rule in Store.
    private func searched(_ row: Row) -> Bool { store.inScope(row.worktree) }

    var body: some View {
        let rows = allRows
        PageFit { wide, _ in
            header(rows.filter(searched), wide)
            // The ticked folders' one button takes the tools' place, so
            // ticking moves no row.
            if rows.count > 1 || !selected.isEmpty {
                SwiftUI.Group { if selected.isEmpty { tools } else { selectionBar(rows) } }.frame(height: 40)
            }
            if !shownEmpties.isEmpty { emptyCard(shownEmpties) }
            content(rows, wide)
        }
        .onChange(of: store.verdictFilter) { _ in at = 0 }
        .onChange(of: store.query) { _ in at = 0 }
        .onChange(of: store.madeByFilter) { _ in at = 0 }
        .onChange(of: sort) { _ in at = 0 }
        // A folder that went, by this page or any other, is no longer ticked.
        // Esc clears the ticks; Delete reviews deleting them. Both go through
        // the same preview as the buttons.
        .onExitCommand { selected = [] }
        .onDeleteCommand {
            let chosen: [Row] = rows.filter { selected.contains($0.id) }
            if !chosen.isEmpty { delete(chosen) }
        }
        .onChange(of: Set(rows.map(\.id))) { paths in selected.formIntersection(paths) }
    }

    // MARK: header

    /// What could be freed, and the two sweeps: caches everywhere, and every
    /// folder that loses nothing.
    private func header(_ rows: [Row], _ wide: Bool) -> some View {
        let safe = rows.filter { $0.verdict == .safe }
        let caches = store.query.isEmpty
            ? store.cacheCandidates : rows.map(\.worktree).filter { $0.reclaimKb > 0 }
        let cacheKb: Int = caches.reduce(0) { $0 + max($1.reclaimKb, 0) }
        // A safe folder's caches are already inside its size: count them once.
        let safePaths: Set<String> = Set(safe.map { $0.id })
        let overlap: Int = caches.filter { safePaths.contains($0.path) }.reduce(0) { $0 + max($1.reclaimKb, 0) }
        let safeKb: Int = safe.reduce(0) { $0 + max($1.worktree.sizeKb, 0) }
        let total: Int = cacheKb - overlap + safeKb
        return VStack(alignment: .leading, spacing: 12) {
            if let e = store.error { errorCard(e) }
            if let note = store.commandNote {
                HStack(spacing: 8) {
                    Text(note).font(.system(size: 11)).foregroundStyle(Palette.ink(Palette.brand))
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 8)
                    Button { store.commandNote = nil } label: { Image(systemName: "xmark") }
                        .buttonStyle(.plain).foregroundStyle(Palette.muted)
                        .accessibilityLabel("Dismiss")
                }
                .padding(.horizontal, 10).padding(.vertical, 7)
                .background(RoundedRectangle(cornerRadius: 8).fill(Palette.wash(Palette.brand)))
            }
            if let notices = store.envelope?.notices, !notices.isEmpty {
                notice(notices.joined(separator: "\n"), tint: Palette.status("stale"))
            }
            let lead = PageLead(title: total > 0 ? Store.human(total) : "Clean up", unit: total > 0 ? "could go" : "",
                                detail: leadDetail(cacheKb: cacheKb, safeKb: safeKb, safeCount: safe.count, overlap: overlap)) {
                if wide { sweeps(safe, caches) }
            }
            lead
            if !wide { sweeps(safe, caches) }
        }
    }

    private func sweeps(_ safe: [Row], _ caches: [Worktree]) -> some View {
        HStack(spacing: 10) {
            if !safe.isEmpty { clearButton("Delete \(safe.count) safe…", rows: safe) }
            if !caches.isEmpty { cleanButton(caches) }
        }
    }

    /// The two halves of the number above it, or why there is none yet.
    private func leadDetail(cacheKb: Int, safeKb: Int, safeCount: Int, overlap: Int) -> String {
        if store.envelope == nil { return "Reading your repos…" }
        if store.scanProgress != nil || (store.disk == nil && store.busy) {
            return "Names and verdicts are ready. Sizes fill in as each folder is measured."
        }
        var parts: [String] = []
        if cacheKb > 0 { parts.append(Store.human(cacheKb) + " of rebuildable caches") }
        if safeCount > 0 { parts.append(Store.human(safeKb) + " in " + Store.count(safeCount, "safe folder") + (overlap > 0 ? ", caches included" : "")) }
        let nothing = safeCount == 0 && !store.folderRows.isEmpty ? "No folder is safe to delete right now." : ""
        return parts.isEmpty ? (nothing.isEmpty ? "Your worktree folders, and whether each can go." : nothing)
            : parts.joined(separator: " · ") + (nothing.isEmpty ? "" : ". " + nothing)
    }

    /// Search, who made it, and the order: one line, above what they act on.
    private var tools: some View {
        HStack(spacing: 10) {
            FilterBar(store: store, compact: true)
            Picker("Made by", selection: $store.madeByFilter) {
                Text("Made by anyone").tag(String?.none)
                ForEach(Store.makers, id: \.self) { Text($0).tag(Optional($0)) }
            }
            .labelsHidden().pickerStyle(.menu).fixedSize()
            Picker("Sort by", selection: $sort) {
                Text("What needs you first").tag("needs")
                Text("Biggest first").tag("size")
                Text("Oldest first").tag("age")
                Text("By name").tag("name")
            }
            .labelsHidden().pickerStyle(.menu).fixedSize()
        }
    }

    /// What went wrong, what still works, and the one thing to do about it.
    private func errorCard(_ text: String) -> some View {
        Banner(tone: .error, symbol: "exclamationmark.triangle",
               title: "Something could not be read",
               detail: "What is listed below is from the last scan that worked. " + text,
               outer: 0) {
            Button("Try again") { store.refresh(measureDisk: false) }.disabled(store.busy)
        }
    }

    private func notice(_ text: String, tint: Color, mono: Bool = false) -> some View {
        Text(text)
            .font(.system(size: 11, design: mono ? .monospaced : .default))
            .foregroundStyle(Palette.ink(tint)).textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 10).padding(.vertical, 7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 8).fill(Palette.wash(tint)))
    }

    /// Caches in every checkout, main ones included: most build output lives
    /// in the repos themselves, which no folder delete reaches.
    private func cleanButton(_ ws: [Worktree]) -> some View {
        let kb = ws.reduce(0) { $0 + max($1.reclaimKb, 0) }
        return Button {
            store.preview(Store.Action(kind: .clean, paths: ws.map(\.path)))
        } label: {
            Text("Clean caches · \(Store.human(kb))…")
                .font(.system(size: 13, weight: .semibold))
                .padding(.horizontal, 16).padding(.vertical, 9)
                // The one filled button on the page: ink on the ground's
                // opposite, so it leads in both appearances.
                .foregroundStyle(Color(nsColor: .windowBackgroundColor))
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary))
                .fixedSize()
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Build output and dependencies in every checkout, main ones included. "
              + "Preview first; an install or build puts them back.")
    }

    // MARK: content

    private func content(_ rows: [Row], _ wide: Bool) -> some View {
        let groups = self.groups(rows)
        let empties = shownEmpties
        return VStack(alignment: .leading, spacing: 14) {
            if rows.isEmpty && !empties.isEmpty {
                // Only the empty folders: nothing more to say.
            } else if rows.isEmpty {
                VStack(spacing: 6) {
                    if store.envelope == nil {
                        // Placeholder rows where the folders will be, so the
                        // page has its shape before it has its contents.
                        VStack(spacing: 10) {
                            ForEach(0..<4, id: \.self) { _ in
                                RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.06))
                                    .frame(height: 44)
                            }
                        }
                        .frame(maxWidth: 520).padding(.bottom, 10).accessibilityHidden(true)
                    } else {
                        WityView(store: store, height: 96).frame(width: 96, height: 96)
                            .padding(.bottom, 6).accessibilityHidden(true)
                    }
                    Text(store.envelope == nil ? "Reading your repos…" : "No extra worktree folders")
                        .font(.system(size: 20, weight: .semibold))
                    if store.envelope != nil {
                        Text("Every checkout here is a repo's main one. New worktrees show up here as soon as they are created.")
                            .font(.system(size: 12)).foregroundStyle(Palette.muted)
                            .multilineTextAlignment(.center).frame(maxWidth: 380)
                        HStack(spacing: 10) {
                            if !store.cacheCandidates.isEmpty { cleanButton(store.cacheCandidates) }
                            Button { store.showingSettings = true } label: {
                                Text("Watch another folder")
                                    .font(.system(size: 13, weight: .semibold))
                                    .padding(.horizontal, 16).padding(.vertical, 9)
                                    .background(RoundedRectangle(cornerRadius: 8).fill(Palette.cardFill)
                                        .overlay(RoundedRectangle(cornerRadius: 8)
                                            .strokeBorder(Color.primary.opacity(0.22), lineWidth: 1)))
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                        .padding(.top, 10)
                    }
                }
                .frame(maxWidth: .infinity).padding(.top, 56)
            } else if groups.isEmpty, let only {
                if empties.isEmpty {
                    Text("No folders are \(only.short).")
                        .font(.system(size: 12)).foregroundStyle(Palette.muted)
                }
            } else if groups.isEmpty {
                HStack(spacing: 6) {
                    Text("No folders match.").foregroundStyle(Palette.muted)
                    Button("Clear the filters") {
                        store.query = ""; store.verdictFilter = nil; store.madeByFilter = nil
                    }
                        .buttonStyle(.link)
                }
                .font(.system(size: 12))
            } else {
                list(groups, wide)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        // Deleted folders leave, and the rest close up, rather than the page
        // jumping to its new shape.
        .animation(reduceMotion ? nil : .easeOut(duration: 0.28), value: rows.map(\.id))
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: only)
    }

    /// Empty folders left where worktrees were, when the page is showing
    /// what is safe: all of it, or the safe filter, with no narrower search.
    private var shownEmpties: [String] {
        guard only == nil || only == .safe, store.query.isEmpty else { return [] }
        return store.emptyLocations
    }

    /// Folders that held worktrees and hold nothing now. Safe by definition,
    /// so one button, and no preview: there is nothing in them to show.
    private func emptyCard(_ paths: [String]) -> some View {
        HStack(spacing: 10) {
            Image(systemName: "folder").foregroundStyle(Palette.reclaim).accessibilityHidden(true)
            Text(Store.count(paths.count, "empty folder") + " left where worktrees used to be")
                .font(.system(size: 13, weight: .medium)).lineLimit(1)
            Text(paths.map { ($0 as NSString).abbreviatingWithTildeInPath }.joined(separator: ", "))
                .font(.system(size: 12, design: .monospaced)).foregroundStyle(Palette.muted).lineLimit(1).truncationMode(.middle)
            Spacer(minLength: 8)
            Button(paths.count == 1 ? "Remove it" : "Remove them") { store.removeEmptyLocations(paths) }.buttonStyle(.wt(.quiet))
        }
        .padding(.horizontal, 16).padding(.vertical, 8)
        .help(paths.joined(separator: "\n"))
        .background(RoundedRectangle(cornerRadius: 12).fill(Palette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Palette.line))
    }

    /// What one delete of the ticked folders would do, said on its button.
    static func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    private func selectionBar(_ all: [Row]) -> some View {
        let rows = all.filter { selected.contains($0.id) }
        let kb = rows.reduce(0) { $0 + max($1.worktree.sizeKb, 0) }
        let unsaved = rows.filter { !$0.verdict.lossless }.count
        return HStack(spacing: 12) {
            Text(verbatim: "\(rows.count) selected · \(Store.human(kb))")
                .font(.system(size: 12, weight: .semibold))
            if unsaved > 0 {
                Text("\(unsaved) with unsaved work")
                    .font(.system(size: 11)).foregroundStyle(Palette.inkRisk)
            }
            Spacer(minLength: 8)
            Button("Clear selection") { selected = [] }
                .buttonStyle(.plain).font(.system(size: 11)).foregroundStyle(Palette.muted)
            clearButton(unsaved > 0 ? "Delete \(rows.count), unsaved work included" : "Delete \(rows.count)",
                        rows: rows, prominent: true, warning: unsaved > 0)
        }
        .padding(.leading, 14).padding(.trailing, 3).frame(maxHeight: .infinity)
        .background(RoundedRectangle(cornerRadius: 10).fill(Palette.quiet))
        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Palette.line, lineWidth: 1))
    }

    /// One action for any set: the paths, plus the flags the set needs.
    private func delete(_ rows: [Row]) {
        store.preview(Store.Action(kind: .reap, paths: rows.map(\.worktree.path),
                                   discardChanges: rows.contains {
                                       $0.worktree.removalDiscards || ($0.verdict.lossless && $0.worktree.dirty > 0)
                                   },
                                   folders: true,
                                   discardWork: rows.contains { !$0.verdict.lossless }))
    }

    /// `warning`: unsaved work is in the set, so it is drawn in the app's
    /// destructive red rather than the calm green of a delete that loses
    /// nothing.
    private func clearButton(_ title: String, rows: [Row], prominent: Bool = false,
                             warning: Bool = false) -> some View {
        Button { delete(rows) } label: {
            Text(title)
                .font(.system(size: 13, weight: .semibold))
                .padding(.horizontal, 16).padding(.vertical, 9)
                .foregroundStyle(prominent ? Color.white : Color.primary)
                // A fixed deep green, not the ink: ink turns light in dark
                // mode, and white on light green could not be read.
                .background(RoundedRectangle(cornerRadius: 8)
                    .fill(prominent ? (warning ? Palette.badge : Color(red: 0.17, green: 0.44, blue: 0.31))
                                    : Palette.cardFill)
                    .overlay(RoundedRectangle(cornerRadius: 8)
                        .strokeBorder(prominent ? Color.clear : Color.primary.opacity(0.22), lineWidth: 1)))
                .fixedSize()
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Preview first: nothing is deleted until you confirm")
    }

    /// The folder's own name in weight, the way to it muted, in the window's
    /// type: a narrow window cuts the way, never the name. Bold monospace was
    /// the heaviest thing on the page and lost the name first.
    private func pathTitle(_ g: Group) -> some View {
        let parent = (g.id as NSString).deletingLastPathComponent
        let name = (g.id as NSString).lastPathComponent
        // Claude Code keeps every repo's worktrees in `<repo>/.claude/worktrees`,
        // so the last step is "worktrees" for all of them. The repo is the name.
        let agentHome = !g.elsewhere && name == "worktrees"
            && (parent as NSString).lastPathComponent == ".claude"
        let repo = ((parent as NSString).deletingLastPathComponent as NSString).lastPathComponent
        let named = Text(g.elsewhere ? g.id : agentHome ? repo : name).fontWeight(.semibold).lineLimit(1)
        return named.truncationMode(.middle)
        .font(.system(size: 15))
        .help(g.elsewhere ? "Folders that sit alone in their parent" : g.id)
    }

    /// Where a group's folders live, the way the design writes it under the
    /// name: `.claude/worktrees` for an agent's home, the tilde path otherwise.
    private func groupWhere(_ g: Group) -> String {
        if g.elsewhere { return "" }
        let parent = (g.id as NSString).deletingLastPathComponent
        if (g.id as NSString).lastPathComponent == "worktrees"
            && (parent as NSString).lastPathComponent == ".claude" { return ".claude/worktrees" }
        return (g.id as NSString).abbreviatingWithTildeInPath
    }

    /// What the columns are, said once. Widths match `FolderRow`.
    private var columns: some View {
        HStack(spacing: 14) {
            Text("Folder").padding(.leading, 38).frame(maxWidth: .infinity, alignment: .leading)
            Text("Can it go?").frame(width: 300, alignment: .leading)
            Text("Size").frame(width: 84, alignment: .trailing)
            Text("Can be rebuilt").frame(width: 110, alignment: .trailing)
            Color.clear.frame(width: 32, height: 1)
        }
        .font(.system(size: 12, weight: .medium)).foregroundStyle(Palette.muted)
        .padding(.horizontal, 16)
        .accessibilityHidden(true)
    }

    private static let heading: CGFloat = 50, line: CGFloat = 52

    /// Every group in one card, as many rows as the window has height for, and
    /// pages for the rest.
    private func list(_ groups: [Group], _ wide: Bool) -> some View {
        GeometryReader { geo in
            let pages = Paging.pages(groups: groups.map(\.rows.count), row: Self.line, header: Self.heading,
                                     room: geo.size.height - Pager.height - (wide ? 46 : 18))
            let now = min(at, max(pages.count - 1, 0)), total = groups.reduce(0) { $0 + $1.rows.count }
            let before = pages.prefix(now).joined().reduce(0) { $0 + $1.rows.count }
            let here = pages.isEmpty ? [] : pages[now], n = here.reduce(0) { $0 + $1.rows.count }
            VStack(alignment: .leading, spacing: 8) {
                VStack(alignment: .leading, spacing: 0) {
                    if wide { columns.frame(height: 28) }
                    ForEach(here, id: \.group) { part in
                        let g = groups[part.group]
                        if wide || part != here.first { Hairline() }
                        heading(g, part.rows.lowerBound > 0).frame(height: Self.heading - 1).padding(.horizontal, 16)
                        ForEach(g.rows[part.rows]) { row in
                            Hairline().padding(.horizontal, 16)
                            line(row, g, wide).frame(height: Self.line - 1).padding(.horizontal, 16)
                        }
                    }
                }
                .padding(.vertical, 4)
                .background(RoundedRectangle(cornerRadius: 12).fill(Palette.cardFill))
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Palette.line))
                Spacer(minLength: 0)
                Pager(store: store, at: Binding(get: { now }, set: { at = $0; open = nil }), pages: pages.count,
                      note: (pages.count > 1 ? "\(before + 1)–\(before + n) of " : "") + Store.count(total, "folder")
                          + " · A repo’s main checkout is never listed")
            }
            // Another page asked for this folder: turn to it and open it,
            // then let go of the request.
            .onAppear { reveal(store.focusPath, groups, pages) }
            .onChange(of: store.focusPath) { reveal($0, groups, pages) }
        }
        .frame(minHeight: 200)
    }

    private func reveal(_ path: String?, _ groups: [Group], _ pages: [[Paging.Part]]) {
        guard let path else { return }
        if let p = pages.firstIndex(where: { $0.contains { groups[$0.group].rows[$0.rows].contains { $0.id == path } } }) { at = p }
        // Once the row is there for it to point at.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { open = path; store.focusPath = nil }
    }

    private func heading(_ g: Group, _ carried: Bool) -> some View {
        HStack(alignment: .center, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                pathTitle(g)
                (Text(groupWhere(g)).font(.system(size: 12, design: .monospaced))
                 + Text((groupWhere(g).isEmpty ? "" : " · ") + Store.count(g.rows.count, "folder") + " · " + Store.human(g.kb)
                        + (carried ? " · continued" : "")).font(.system(size: 12)))
                    .foregroundStyle(Palette.muted).lineLimit(1).truncationMode(.middle)
            }
            Spacer(minLength: 8)
            // Only folders that lose nothing. Unsaved work is ticked one
            // at a time: "select all" to clear a card must not sweep up
            // the one folder that still holds something.
            let rest = g.rows.filter(\.verdict.lossless), pickable = Set(rest.map(\.id))
            if pickable.count > 1 && !carried {
                let all = pickable.isSubset(of: selected)
                Button(all ? "Deselect" : "Select \(pickable.count)") {
                    if all { selected.subtract(pickable) } else { selected.formUnion(pickable) }
                }
                .buttonStyle(.wt(.quiet))
                .help("Ticks the folders that lose nothing, on every page; unsaved work is ticked one at a time")
            }
            if !g.safe.isEmpty && !carried {
                Button("Delete \(g.safe.count) safe…") { delete(g.safe) }.buttonStyle(.wt(.quiet))
                    .help("Preview first: nothing is deleted until you confirm")
            }
        }
    }

    private func line(_ row: Row, _ g: Group, _ wide: Bool) -> some View {
        FolderRow(store: store, row: row, wide: wide,
                  selected: Binding(
                    get: { selected.contains(row.id) },
                    set: { on in if on { selected.insert(row.id) } else { selected.remove(row.id) } }),
                  expanded: open == row.id,
                  toggle: { open = open == row.id ? nil : row.id },
                  delete: { delete([row]) })
            .id(row.id)
    }
}

/// One folder. Clicking it opens its details, as a row of the list did; the
/// checkbox ticks it for one delete. Its one button deletes a folder that
/// loses nothing. Deleting unsaved work is never a lone click: it is ticked
/// and deleted from the bar, or chosen from the row's menu, and both go
/// through the preview.
private func quick(_ symbol: String, _ label: String, action: @escaping () -> Void) -> some View {
    Button(action: action) {
        Image(systemName: symbol).font(.system(size: 11, weight: .medium))
            .frame(width: 24, height: 22)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.07)))
    }
    .buttonStyle(.plain).foregroundStyle(Palette.muted)
    .help(label).accessibilityLabel(label)
}

private struct FolderRow: View {
    @ObservedObject var store: Store
    let row: FoldersView.Row
    /// Room for the caches in a column of their own.
    let wide: Bool
    @Binding var selected: Bool
    let expanded: Bool
    let toggle: () -> Void
    let delete: () -> Void
    @State private var hovering = false
    @State private var confirmingTrash = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        line.popover(isPresented: Binding(get: { expanded }, set: { if !$0 && expanded { toggle() } }), arrowEdge: .bottom) {
            WorktreeDetail(store: store, worktree: row.worktree).frame(width: 560).padding(12)
        }
    }

    @ViewBuilder
    private func cleanLink(_ w: Worktree) -> some View {
        if w.reclaimKb > 0 {
            Button("clean \(Store.human(w.reclaimKb))") {
                store.preview(Store.Action(kind: .clean, paths: [w.path]))
            }
            .buttonStyle(.plain)
            .font(.system(size: 12, weight: .semibold))
            .foregroundStyle(Palette.inkReclaim)
            .help("Clean this folder's caches (preview first). The folder stays.")
            .accessibilityLabel("Clean \(Store.human(w.reclaimKb)) of caches in \(row.name)")
        } else {
            Color.clear.frame(width: 1, height: 1)
        }
    }

    private var line: some View {
        let w = row.worktree, v = row.verdict
        return HStack(alignment: .center, spacing: 14) {
            Button { selected.toggle() } label: {
                RoundedRectangle(cornerRadius: 4)
                    .fill(selected ? Palette.action : Palette.cardFill)
                    .overlay(RoundedRectangle(cornerRadius: 4)
                        .strokeBorder(selected ? Palette.action : Palette.controlLine, lineWidth: 1.5))
                    .overlay {
                        Image(systemName: "checkmark").font(.system(size: 9, weight: .heavy))
                            .foregroundStyle(Palette.onAction)
                            .scaleEffect(selected ? 1 : 0.3).opacity(selected ? 1 : 0)
                    }
                    .animation(reduceMotion ? nil : .spring(response: 0.24, dampingFraction: 0.62), value: selected)
                    .frame(width: 16, height: 16)
                    .opacity(row.deletable ? 1 : 0.4)
                    .padding(4).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!row.deletable)
            .accessibilityAddTraits(selected ? .isSelected : [])
                .help(v.lossless ? "Select for one delete"
                                 : row.anyway ? "Tick to delete anyway: its work is saved first" : row.reason)
                .accessibilityLabel("Select \(row.name)")
            // Name over branch. A button, so the keyboard reaches it; the rest
            // of the row answers a click too.
            Button(action: toggle) { VStack(alignment: .leading, spacing: 3) {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) {
                        Text(row.name).font(.system(size: 13, weight: .semibold)).lineLimit(1).fixedSize()
                        Text(row.madeBy ?? "By hand").font(.system(size: 11)).foregroundStyle(Palette.muted)
                            .padding(.horizontal, 7).padding(.vertical, 1)
                            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Palette.line, lineWidth: 1))
                            .fixedSize()
                    }
                    Text(row.name).font(.system(size: 13, weight: .semibold)).lineLimit(1).truncationMode(.middle)
                }
                Text(w.branch ?? "detached")
                    .font(.system(size: 12, design: .monospaced)).foregroundStyle(Palette.muted)
                    .lineLimit(1).truncationMode(.middle)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle()) }
            .buttonStyle(.plain)
            .layoutPriority(1)
            .help(w.path)
            // Verdict over reason, in its own column.
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 7) {
                    Circle().fill(v.tint).frame(width: 8, height: 8)
                    Text(v.label).font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Palette.ink(v.tint))
                }
                Text(row.reason.prefix(1).uppercased() + row.reason.dropFirst()).font(.system(size: 12)).foregroundStyle(Palette.muted)
                    .lineLimit(1).truncationMode(.tail).help(row.reason)
            }
            .frame(width: wide ? 300 : 170, alignment: .leading)
            .overlay(alignment: .trailing) {
                if hovering {
                    HStack(spacing: 4) {
                        if store.editorChoice != nil {
                            quick("chevron.left.forwardslash.chevron.right", "Open in editor") { store.openInEditor(w) }
                        }
                        quick("terminal", "Open in terminal") { store.openInTerminal(w) }
                        quick("folder", "Reveal in Finder") { store.reveal(w) }
                    }
                    .padding(.leading, 10).padding(.vertical, 4)
                    .background(selected ? Color.clear : Palette.hoverFill)
                    .transition(.opacity)
                }
            }
            // The size, and under it what a build would put back.
            VStack(alignment: .trailing, spacing: 3) {
                if w.sizeKb <= 0 && store.busy {
                    // Still being measured: a placeholder the size of a figure.
                    Capsule().fill(Palette.line).frame(width: 56, height: 10)
                        .accessibilityLabel("Measuring")
                } else {
                    Text(w.sizeKb > 0 ? Store.human(w.sizeKb) : "—")
                        .font(.system(size: 13)).monospacedDigit()
                }
                if !wide { cleanLink(w) }
            }
            .frame(width: 84, alignment: .trailing)
            if wide { cleanLink(w).frame(width: 110, alignment: .trailing) }
            SwiftUI.Group {
                if v.lossless {
                    Button(action: delete) { Image(systemName: "trash").font(.system(size: 13)) }
                        .buttonStyle(TrashButtonStyle())
                    .help("Delete this folder (preview first)")
                    .accessibilityLabel("Delete \(row.name)")
                } else {
                    Color.clear.frame(width: 32, height: 32)
                }
            }
        }
        .frame(maxHeight: .infinity)
        .background(RoundedRectangle(cornerRadius: 8)
            .fill(selected ? Palette.wash(v.tint) : (hovering ? Palette.hoverFill : Color.clear))
            .padding(.horizontal, -8))
        .animation(.easeOut(duration: 0.12), value: hovering)
        .animation(.easeOut(duration: 0.12), value: selected)
        .contentShape(Rectangle())
        .onTapGesture(perform: toggle)
        .onHover { hovering = $0 }
        .contextMenu {
            if v.lossless {
                Button("Delete…", action: delete)
            } else if row.anyway {
                Button("Delete anyway…", action: delete)
            }
            if row.deletable && v != .agent {
                Button("Move to Trash instead…") { confirmingTrash = true }
            }
            if w.reclaimKb > 0 {
                Button("Clean caches · \(Store.human(w.reclaimKb))…") {
                    store.preview(Store.Action(kind: .clean, paths: [w.path]))
                }
            }
            Button("Copy name") { FoldersView.copy(row.name) }
            Button("Copy path") { FoldersView.copy(w.path) }
            if let branch = w.branch { Button("Copy branch") { FoldersView.copy(branch) } }
            Divider()
            Button(expanded ? "Hide details" : "Show details", action: toggle)
            Button("Reveal in Finder") { store.reveal(w) }
            Button("Open in Terminal") { store.openInTerminal(w) }
        }
        .confirmationDialog("Move \(row.name) to the Trash?", isPresented: $confirmingTrash, titleVisibility: .visible) {
            Button("Move to Trash") { store.moveToTrash(w) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("The whole folder goes to the Trash as it is, unsaved work included, and git is told it is gone. No space is freed until you empty the Trash. The branch stays.")
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(row.name), \(v.label), \(row.reason)")
        .accessibilityHint(expanded ? "Hides its details" : "Shows its details")
    }
}
