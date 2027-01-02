import SwiftUI
import WTManagerKit

/// Clean up's second tab.
struct LeftoversView: View {
    @ObservedObject var store: Store
    var body: some View {
        let items = store.leftovers, kb = items.reduce(0) { $0 + max($1.kb, 0) }
        PageFit { _, _ in
            PageLead(title: items.isEmpty ? "No leftovers" : Store.count(items.count, "leftover"),
                     unit: kb > 0 ? Store.human(kb) : "",
                     detail: store.envelope == nil ? "Reading your repos…"
                         : items.isEmpty ? "Folders git has lost track of show up here. There are none."
                         : "Git and the disk disagree about these. They are not counted as worktrees.") { EmptyView() }
            // A prune or a delete here is answered here.
            if let note = store.commandNote {
                Text(note).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted).textSelection(.enabled)
            }
            if !items.isEmpty {
                PagedCards(store: store, items: items, across: 1, height: 64, gap: 10, noun: "leftover") { LeftoversCard(store: store, item: $0) }
            }
        }
    }
}

/// Folders and registrations git and the disk disagree about. Shown, with the
/// way to look at each. Only `residue`, a folder of nothing but unmistakable
/// build output, can be deleted here, after a confirmation, and the engine
/// checks it again before it does.
struct LeftoversCard: View {
    @ObservedObject var store: Store
    let item: Leftover
    @State private var pendingDelete: Leftover?

    var body: some View {
        row(item).frame(maxHeight: .infinity)
        .background(RoundedRectangle(cornerRadius: 12).fill(Palette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Palette.line))
        .confirmationDialog("Delete this leftover folder?",
                            isPresented: Binding(get: { pendingDelete != nil },
                                                 set: { if !$0 { pendingDelete = nil } }),
                            presenting: pendingDelete) { item in
            Button("Delete", role: .destructive) {
                store.runCommand(["prune", "--residue", item.path, "--yes"])
                pendingDelete = nil
            }
            Button("Cancel", role: .cancel) { pendingDelete = nil }
        } message: { item in
            Text((item.path as NSString).abbreviatingWithTildeInPath
                 + " holds only build output a build or install makes again. It is deleted, not moved to the Trash. If anything else has appeared in it, nothing is deleted.")
        }
    }

    private func row(_ item: Leftover) -> some View {
        // Only a registration with no folder is pruned; only a folder of
        // nothing but rebuildable output is deleted, and the engine checks it
        // again before it does. Everything else is shown, never touched.
        let prunable: Bool = item.kind == "prunable"
        let residue: Bool = item.kind == "residue"
        let name: String = URL(fileURLWithPath: item.path).lastPathComponent
        let size: String = item.kb > 0 ? " · " + Store.human(item.kb) : ""
        let command: String = "git -C '" + item.main + "' worktree prune"
        return HStack(spacing: 16) {
            VStack(alignment: .leading, spacing: 3) {
                Text(name).font(.system(size: 13, weight: .semibold)).lineLimit(1)
                Text((item.path as NSString).abbreviatingWithTildeInPath)
                    .font(.system(size: 12, design: .monospaced)).foregroundStyle(Palette.muted)
                    .lineLimit(1).truncationMode(.head).textSelection(.enabled)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Text(item.reason.prefix(1).uppercased() + item.reason.dropFirst() + size)
                .font(.system(size: 12)).foregroundStyle(Palette.muted).lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
            if prunable {
                Button(store.commandRunning ? "Pruning…" : "Prune entry") {
                    store.runCommand(["prune", "--path", item.main, "--yes"])
                }
                .disabled(store.commandRunning)
                .help(command)
            } else {
                Button("Reveal") {
                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: item.path)])
                }
                if residue {
                    Button(store.commandRunning ? "Deleting…" : "Delete…") {
                        pendingDelete = item
                    }
                    .disabled(store.commandRunning)
                    .help("Only rebuildable output is in it; checked again before deleting")
                }
            }
        }
        .buttonStyle(.wt(.quiet))
        .padding(.horizontal, 20).padding(.vertical, 12)
    }
}
