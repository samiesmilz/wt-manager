import SwiftUI
import WTManagerKit

/// The review before caches are cleared, and then what came of it.
struct ClearSheet: View {
    @ObservedObject var store: Store
    let run: ClearRun
    @State private var opened: Set<String> = []

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 5) {
                Text(title).font(.system(size: TypeScale.title, weight: .semibold))
                if !blurb.isEmpty {
                    Text(blurb).font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(.horizontal, 28).padding(.top, 26).padding(.bottom, 18)
            Hairline()
            ScrollView { content.padding(.horizontal, 28).padding(.vertical, 18) }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            Hairline()
            HStack(spacing: 10) { Spacer(); buttons }.padding(.horizontal, 28).padding(.vertical, 16)
        }
        .frame(width: 600, height: height)
        .background(Palette.ground)
        .interactiveDismissDisabled(run.stage == .clearing)
    }

    private var height: CGFloat {
        let rows: Int
        switch run.stage {
        case .review(let items): rows = items.count
        case .done(let o): rows = o.results.count
        default: rows = 1
        }
        var extra = 0
        if case .review(let items) = run.stage {
            for i in items where i.ready && i.paths.count > 1 {
                extra += i.paths.count <= 4 || opened.contains(i.id) ? i.paths.count : 5
            }
        }
        return min(640, 250 + CGFloat(rows) * 58 + CGFloat(extra) * 15)
    }

    private var title: String {
        switch run.stage {
        case .checking: return "Checking what is in use"
        case .review(let items):
            let n = items.filter(\.ready).count
            return n == 0 ? "Nothing can be cleared right now" : "Clear \(Store.count(n, "item"))?"
        case .clearing: return "Clearing"
        case .done(let o): return o.title
        case .failed: return "Nothing was cleared"
        }
    }

    private var blurb: String {
        switch run.stage {
        case .review(let items) where items.contains(where: \.ready):
            return "These are deleted, not moved to the Trash. Each can be downloaded or built again."
        case .review: return "Close what is using them, then try again."
        case .done(let o): return o.cleared.isEmpty ? "" : "\(SpaceReport.size(o.after)) is free now."
        default: return ""
        }
    }

    @ViewBuilder
    private var content: some View {
        switch run.stage {
        case .checking:
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("A few seconds.").font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
            }
        case .review(let items):
            VStack(alignment: .leading, spacing: 16) {
                ForEach(items) { item in
                    row(mark: item.ready ? "checkmark.circle" : "pause.circle",
                        tint: item.ready ? Palette.safeInk : Palette.riskInk,
                        title: item.name, trailing: item.label,
                        detail: item.ready ? item.after.prefix(1).uppercased() + item.after.dropFirst() + "."
                            : "Left alone: \(item.busy).",
                        place: item.ready && !item.command.isEmpty ? "Runs " + item.command : "",
                        paths: item.ready && item.command.isEmpty ? item.paths.map(Self.short) : [], id: item.id)
                }
            }
        case .clearing:
            VStack(alignment: .leading, spacing: 10) {
                Bar(fraction: store.spaceProgress?.fraction, tint: Palette.brand)
                Text(store.spaceProgress?.label ?? "Starting").font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
            }
        case .done(let o):
            VStack(alignment: .leading, spacing: 16) {
                ForEach(o.results) { r in
                    let good = r.status == "cleared"
                    row(mark: good ? "checkmark.circle" : r.status == "failed" ? "xmark.circle" : "pause.circle",
                        tint: good ? Palette.safeInk : Palette.riskInk, title: r.name,
                        trailing: ["cleared": "Cleared", "partly": "Mostly cleared", "skipped": "Left alone"][r.status] ?? "Not cleared",
                        detail: r.why.isEmpty ? "" : r.why.prefix(1).uppercased() + r.why.dropFirst() + ".", place: "")
                }
            }
        case .failed(let why):
            Text(why).font(.system(size: TypeScale.body)).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func row(mark: String, tint: Color, title: String, trailing: String, detail: String, place: String,
                     paths: [String] = [], id: String = "") -> some View {
        let all = paths.count <= 4 || opened.contains(id)
        return HStack(alignment: .firstTextBaseline, spacing: 12) {
            Image(systemName: mark).foregroundStyle(tint).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: TypeScale.body, weight: .medium))
                if !detail.isEmpty {
                    Text(detail).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !place.isEmpty {
                    Text(place).font(.system(size: TypeScale.caption, design: .monospaced)).foregroundStyle(Palette.muted)
                        .lineLimit(4).truncationMode(.middle).help(place)
                }
                ForEach(all ? paths : Array(paths.prefix(3)), id: \.self) { p in
                    Text(p).font(.system(size: TypeScale.caption, design: .monospaced)).foregroundStyle(Palette.muted)
                        .lineLimit(1).truncationMode(.middle).help(p)
                }
                if !all {
                    Button("Show all \(paths.count) places") { opened.insert(id) }.buttonStyle(.wt(.quiet))
                }
            }
            Spacer(minLength: 8)
            Text(trailing).font(.system(size: TypeScale.body)).monospacedDigit().fixedSize()
        }
        .accessibilityElement(children: all ? .combine : .contain)
    }

    /// Escape closes; Return does nothing, so a stray key clears nothing.
    @ViewBuilder
    private var buttons: some View {
        switch run.stage {
        case .review(let items) where items.contains(where: \.ready):
            Button("Cancel") { store.clearRun = nil }.buttonStyle(.wt(.secondary)).keyboardShortcut(.cancelAction)
            Button("Clear up to " + SpaceReport.size(items.filter(\.ready).reduce(0) { $0 + $1.bytes })) { store.commitClear() }
                .buttonStyle(.wt(.primary))
        case .clearing:
            Button("Working…") {}.buttonStyle(.wt(.secondary)).disabled(true)
        default:
            Button(run.stage == .checking ? "Cancel" : "Close") { store.clearRun = nil }
                .buttonStyle(.wt(.secondary)).keyboardShortcut(.cancelAction)
        }
    }

    private static func short(_ path: String) -> String { (path as NSString).abbreviatingWithTildeInPath }
}
