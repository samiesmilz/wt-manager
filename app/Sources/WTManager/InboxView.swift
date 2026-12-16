import AppKit
import SwiftUI
import WTManagerKit

/// What needs you, in the order it needs you (`ws inbox`).
///
/// The engine does the ranking; this page draws it. An agent that has asked
/// something and can be answered from here gets the top card with a reply
/// field, because that is the one item where the app saves a trip to a
/// terminal. Everything else is a row with its one action.
struct InboxView: View {
    @ObservedObject var store: Store
    @State private var draft = ""
    @FocusState private var replyFocused: Bool

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Inbox").font(.system(size: TypeScale.title, weight: .semibold))
                    Text("What needs you, most urgent first: agents waiting, broken PRs, reviews, finished work, then what can be cleaned up.")
                        .font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let note = store.inboxNote {
                    Banner(tone: .info, symbol: "paperplane", title: note, detail: "", outer: 0,
                           onDismiss: { store.inboxNote = nil }) { EmptyView() }
                }
                if let hero = store.inbox.hero { heroCard(hero) }
                if store.inbox.items.isEmpty {
                    CardBox {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(store.inboxLoaded ? "Nothing needs you" : "Reading the inbox…")
                                .font(.system(size: TypeScale.body, weight: .semibold))
                            Text("Agents that ask, PRs that break and reviews that come back land here.")
                                .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        }
                        .padding(.horizontal, 20).padding(.vertical, 16)
                    }
                }
                ForEach(store.inbox.groups, id: \.name) { group in
                    VStack(alignment: .leading, spacing: 8) {
                        Text("\(group.name) · \(group.items.count)")
                            .font(.system(size: TypeScale.secondary, weight: .semibold))
                            .foregroundStyle(Palette.muted)
                        CardBox {
                            ForEach(Array(group.items.enumerated()), id: \.element.key) { n, item in
                                if n > 0 { Hairline().padding(.horizontal, 20) }
                                row(item)
                            }
                        }
                    }
                }
            }
            .padding(28)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .onAppear { store.refreshInbox() }
    }

    // MARK: - the agent that asked

    private func heroCard(_ item: InboxItem) -> some View {
        CardBox {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline) {
                    Text("\(toolName(item).uppercased()) IS ASKING")
                        .font(.system(size: TypeScale.caption, weight: .bold))
                        .foregroundStyle(Palette.rust)
                    Spacer()
                    if !item.cost.isEmpty {
                        Text(item.cost).font(.system(size: TypeScale.caption)).foregroundStyle(Palette.muted)
                    }
                }
                Text(item.question.isEmpty ? item.title : item.question)
                    .font(.system(size: TypeScale.section))
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .lineLimit(12)
                Text(item.detail).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                    .lineLimit(1).truncationMode(.middle)
                HStack(spacing: 8) {
                    TextField("Write your answer — it goes straight to the live session", text: $draft, axis: .vertical)
                        .textFieldStyle(.roundedBorder)
                        .lineLimit(1...4)
                        .focused($replyFocused)
                        .onSubmit { send(item) }
                        .disabled(store.replying != nil)
                    Button(store.replying == item.runId ? "Sending…" : "Send") { send(item) }
                        .buttonStyle(.wt(.primary))
                        .keyboardShortcut(.return, modifiers: .command)
                        .disabled(draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || store.replying != nil)
                }
                HStack(spacing: 8) {
                    if item.taskId != nil {
                        Button("Open terminal") { store.act(item) }.buttonStyle(.wt(.quiet))
                    }
                    Button("Dismiss") { store.dismiss(item) }.buttonStyle(.wt(.quiet))
                }
            }
            .padding(20)
        }
    }

    private func send(_ item: InboxItem) {
        let text = draft
        store.reply(item, text) { ok in if ok { draft = "" } }
    }

    private func toolName(_ item: InboxItem) -> String {
        switch item.tool {
        case "claude": return "Claude Code"
        case "codex": return "Codex"
        default: return item.tool ?? "The agent"
        }
    }

    // MARK: - every other item

    private func row(_ item: InboxItem) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Circle().fill(color(item.rank)).frame(width: 7, height: 7)
                .alignmentGuide(.firstTextBaseline) { $0[.bottom] - 1 }
            VStack(alignment: .leading, spacing: 3) {
                Text(item.title).font(.system(size: TypeScale.body, weight: .medium))
                    .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                if !item.detail.isEmpty || !item.cost.isEmpty {
                    Text([item.detail, item.cost].filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .lineLimit(1).truncationMode(.middle)
                }
            }
            Spacer(minLength: 8)
            if store.selectedInboxItem?.key == item.key {
                Text("⌘↩").font(.system(size: 11, design: .monospaced)).foregroundStyle(Palette.muted)
                    .accessibilityHidden(true)
            }
            if let id = item.taskId, store.tasks.contains(where: { $0.id == id }) {
                Button("Task") { store.focus(id, tab: item.isAgent ? .agent : .checks) }
                    .buttonStyle(.wt(.quiet)).help("Open \(id) in Focus")
            }
            if !item.action.label.isEmpty, item.action.argv != nil || item.url != nil {
                Button(item.action.label) { store.act(item) }
                    .buttonStyle(.wt(.secondary))
                    .help(item.action.command)
            } else if !item.action.label.isEmpty {
                Text(item.action.label).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
            }
            Menu {
                if !item.action.command.isEmpty {
                    Button("Copy command") { store.copyCommand(item) }
                }
                Button("Dismiss") { store.dismiss(item) }
            } label: { Image(systemName: "ellipsis") }
                .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
        }
        .padding(.horizontal, 20).padding(.vertical, 12)
        .background(store.selectedInboxItem?.key == item.key ? Palette.selection : Color.clear)
        .contentShape(Rectangle())
        .simultaneousGesture(TapGesture().onEnded { store.selectedInbox = item.key })
        .accessibilityAddTraits(store.selectedInboxItem?.key == item.key ? .isSelected : [])
    }

    private func color(_ rank: Int) -> Color {
        switch rank {
        case 1...3: return Palette.danger
        case 4, 5: return Palette.risk
        case 6: return Palette.reclaim
        default: return Palette.muted
        }
    }
}
