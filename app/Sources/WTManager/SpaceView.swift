import AppKit
import SwiftUI
import WTManagerKit

/// The first page: what fills this Mac, what grew, and what is usually safe
/// to clear. A report. The only thing it deletes is nothing: each row says how
/// its own tool clears it, and project folders are cleared on Clean up.
struct SpaceView: View {
    @ObservedObject var store: Store
    @State private var copied: String?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                top
                if let error = store.spaceError {
                    Banner(tone: .error, symbol: "exclamationmark.triangle", title: "The report could not be made",
                           detail: error, outer: 0) { EmptyView() }
                }
                if let report = store.space {
                    page(report)
                } else if store.spaceLoaded && !store.measuringSpace && store.spaceError == nil {
                    CardBox {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Not measured yet").font(.system(size: TypeScale.body, weight: .semibold))
                            Text("Measuring reads folder sizes across the whole Mac. It takes about a minute and changes nothing. macOS may ask for permission to some folders; any you refuse are left out and named.")
                                .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.horizontal, 20).padding(.vertical, 16)
                    }
                }
            }
            .padding(28)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var top: some View {
        HStack(alignment: .top, spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Space").font(.system(size: TypeScale.title, weight: .semibold))
                Text(store.space.map { "Measured \(Self.when($0.at))" } ?? "What fills this Mac, and what you can clear.")
                    .font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
            }
            Spacer(minLength: 12)
            if store.measuringSpace {
                VStack(alignment: .trailing, spacing: 6) {
                    Text("Measuring, about a minute").font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                    Bar(fraction: store.spaceProgress?.fraction, tint: Palette.brand).frame(width: 160)
                }
            } else {
                Button(store.space == nil ? "Measure this Mac" : "Measure again") { store.readSpace(measure: true) }
                    .buttonStyle(.wt(.primary))
            }
        }
    }

    @ViewBuilder
    private func page(_ r: SpaceReport) -> some View {
        if let disk = r.disk { free(disk) }
        if let p = r.previous { changed(p) }
        if !r.clearable.isEmpty || store.safeFolderCount > 0 {
            section("Usually safe to clear") {
                if store.safeFolderCount > 0 {
                    line(amount: nil, title: Store.count(store.safeFolderCount, "finished project folder"),
                         detail: "Checked for unsaved and unpushed work.") {
                        Button("Open Clean up") { store.verdictFilter = "safe"; store.page = .folders }
                    }
                    if !r.clearable.isEmpty { Hairline().padding(.horizontal, 20) }
                }
                rows(r.clearable, safe: true)
            }
        }
        section("Biggest users of space") { rows(r.biggest, safe: false) }
        VStack(alignment: .leading, spacing: 4) {
            ForEach(r.problems, id: \.self) { Text("Could not measure " + $0 + ".") }
            if r.usedEarlierSizes { Text("The Mac was busy, so some sizes are from an earlier measure. Measuring again starts with those.") }
            if r.rows.contains(where: \.tooLow) { Text("≥ some of it was not measured in time.") }
            if r.anyShared { Text("* may count files shared with other folders more than once.") }
            Text("Sizes are what folders weigh, not a promise of what deleting them gives back.")
        }
        .font(.system(size: TypeScale.caption)).foregroundStyle(Palette.muted)
    }

    private func free(_ disk: SpaceReport.Disk) -> some View {
        let used = Double(disk.size - disk.free) / Double(max(disk.size, 1))
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(SpaceReport.size(disk.free)).font(.system(size: 44, weight: .bold)).monospacedDigit()
                    .foregroundStyle(used > 0.9 ? Palette.riskInk : Color.primary)
                Text("free of \(SpaceReport.size(disk.size))")
                    .font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Palette.quiet)
                    Capsule().fill(used > 0.9 ? Palette.risk : Palette.brand).frame(width: geo.size.width * used)
                }
            }
            .frame(height: 8)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(SpaceReport.size(disk.free)) free of \(SpaceReport.size(disk.size))")
    }

    private func changed(_ p: SpaceReport.Previous) -> some View {
        section("Since \(p.when)") {
            VStack(alignment: .leading, spacing: 8) {
                if let n = p.freeChange {
                    Text("Free space \(SpaceReport.signed(n))").font(.system(size: TypeScale.body, weight: .semibold))
                }
                ForEach(Array(p.changes.prefix(6).enumerated()), id: \.offset) { _, c in
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        Text(SpaceReport.signed(c.bytes)).monospacedDigit()
                            .foregroundStyle(c.bytes > 0 ? Palette.riskInk : Palette.safeInk)
                            .frame(width: 76, alignment: .trailing)
                        Text(c.name)
                        if let part = c.parts.first {
                            Text("\(part.name) \(SpaceReport.signed(part.bytes))").foregroundStyle(Palette.muted)
                                .lineLimit(1).truncationMode(.middle)
                        }
                    }
                    .font(.system(size: TypeScale.body))
                    .accessibilityElement(children: .combine)
                }
                if p.changes.isEmpty {
                    Text("Nothing moved by 500 MB or more.").font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
                }
            }
            .padding(.horizontal, 20).padding(.vertical, 14)
        }
    }

    private func section<C: View>(_ title: String, @ViewBuilder _ content: @escaping () -> C) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            GroupLabel(title)
            CardBox(content: content)
        }
    }

    private func rows(_ rows: [SpaceReport.Row], safe: Bool) -> some View {
        ForEach(Array(rows.enumerated()), id: \.element.id) { i, r in
            if i > 0 { Hairline().padding(.horizontal, 20) }
            line(amount: r.label, title: r.name,
                 detail: safe || r.partsLine.isEmpty ? r.note : r.partsLine,
                 hint: safe && Self.command(r) == nil ? r.how : "") {
                if safe, let command = Self.command(r) {
                    Button(copied == r.id ? "Copied" : "Copy command") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(command, forType: .string)
                        copied = r.id
                    }
                    .help(command)
                } else if let path = r.paths.first(where: { FileManager.default.fileExists(atPath: $0) }) {
                    Button("Show") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
                        .help("Show \(path) in Finder")
                        .accessibilityLabel("Show \(r.name) in Finder")
                }
            }
        }
    }

    private func line<B: View>(amount: String?, title: String, detail: String, hint: String = "",
                               @ViewBuilder button: () -> B) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 14) {
            Text(amount ?? "").font(.system(size: TypeScale.body, weight: .semibold)).monospacedDigit()
                .frame(width: 76, alignment: .trailing)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: TypeScale.body, weight: .medium))
                if !detail.isEmpty {
                    Text(detail).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !hint.isEmpty {
                    Text("How: " + hint).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            button().buttonStyle(.wt(.quiet))
        }
        .padding(.horizontal, 20).padding(.vertical, 11)
    }

    /// `how` is a command for some tools and a sentence for others.
    static func command(_ r: SpaceReport.Row) -> String? {
        let tools = ["docker ", "pnpm ", "npm ", "pod ", "brew ", "xcrun "]
        return tools.contains { r.how.hasPrefix($0) } ? r.how : nil
    }

    private static func when(_ at: Int) -> String {
        let age = Date().timeIntervalSince1970 - Double(at)
        if age < 90 { return "just now" }
        let f = RelativeDateTimeFormatter()
        return f.localizedString(for: Date(timeIntervalSince1970: Double(at)), relativeTo: Date())
    }
}
