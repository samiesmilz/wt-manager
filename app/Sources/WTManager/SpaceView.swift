import AppKit
import SwiftUI
import WTManagerKit

/// The first page: how much room there is, what can go now, what is worth a
/// look, and what fills the rest. Ticked caches go through `ClearSheet`;
/// project folders are cleared on Clean up.
struct SpaceView: View {
    @ObservedObject var store: Store
    /// Nil until someone ticks or unticks; the suggestion stands until then.
    @State private var picked: Set<String>?
    @State private var showAll = false
    /// Suggestions whose list is open. `WS_APP_OPEN=only-here` opens one for a picture.
    @State private var opened = Set((ProcessInfo.processInfo.environment["WS_APP_OPEN"] ?? "").split(separator: ",").map(String.init))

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
        .onAppear { store.checkClearable() }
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
                    Text("Measuring, usually about a minute").font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                    Bar(fraction: store.spaceProgress?.fraction, tint: Palette.brand).frame(width: 160)
                }
            } else {
                Button(store.space == nil ? "Measure this Mac" : "Measure again") { store.readSpace(measure: true) }
                    .buttonStyle(.wt(store.space == nil ? .primary : .secondary))
                    .disabled(store.clearing)
            }
        }
    }

    private func chosen(_ r: SpaceReport) -> Set<String> {
        let low = r.disk.map { SpaceWatch.isLow(free: $0.free, size: $0.size) } ?? false
        return (picked ?? Clearable.suggested(r.clear, diskLow: low)).intersection(r.clear.map(\.id))
    }

    /// Caches to tick, then the two things Clean up does for projects.
    @ViewBuilder
    private func clearCard(_ r: SpaceReport) -> some View {
        let on = chosen(r)
        let total = r.clear.filter { on.contains($0.id) }.reduce(0) { $0 + $1.bytes }
        let projects = store.freeable.map { $0.totalKb } ?? 0
        if !r.clear.isEmpty || projects > 0 {
            section("You can clear now") {
                if !r.clear.isEmpty {
                    HStack(spacing: 14) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Nothing here is your work. It can all be downloaded or built again.")
                                .font(.system(size: TypeScale.body, weight: .medium))
                            Text(picked == nil ? "Ticked: the ones you would not notice." : "You see exactly what goes before anything is deleted.")
                                .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        }
                        Spacer(minLength: 8)
                        Button(on.isEmpty ? "Nothing ticked" : "Review up to \(SpaceReport.size(total))…") {
                            store.reviewClear(r.clear.map(\.id).filter(on.contains))
                        }
                        .buttonStyle(.wt(.primary)).disabled(on.isEmpty || store.measuringSpace || store.clearRun != nil)
                    }
                    .padding(.horizontal, 20).padding(.vertical, 14)
                    let ready = r.clear.filter(\.ready)
                    let fold = ready.count > 6 && !showAll
                    ForEach(fold ? Array(ready.prefix(5)) : ready) { c in
                        Hairline().padding(.horizontal, 20)
                        Toggle(isOn: Binding(get: { on.contains(c.id) }, set: { tick in
                            picked = tick ? on.union([c.id]) : on.subtracting([c.id])
                        })) {
                            HStack(alignment: .firstTextBaseline, spacing: 14) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(c.name).font(.system(size: TypeScale.body, weight: .medium))
                                    Text(c.after.prefix(1).uppercased() + c.after.dropFirst())
                                        .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                                }
                                Spacer(minLength: 8)
                                Text(c.label).font(.system(size: TypeScale.body, weight: .semibold)).monospacedDigit()
                            }
                            .padding(.leading, 6).contentShape(Rectangle())
                        }
                        .toggleStyle(.checkbox)
                        .padding(.horizontal, 20).padding(.vertical, 8)
                    }
                    if fold {
                        Hairline().padding(.horizontal, 20)
                        let rest = ready.dropFirst(5)
                        let ticked = rest.filter { on.contains($0.id) }.count
                        HStack {
                            Button("Show \(rest.count) smaller ones") { showAll = true }.buttonStyle(.wt(.quiet))
                            if ticked > 0 {
                                Text("\(ticked) of them ticked").font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                            }
                            Spacer(minLength: 8)
                            Text(SpaceReport.size(rest.reduce(0) { $0 + $1.bytes }))
                                .font(.system(size: TypeScale.body, weight: .semibold)).monospacedDigit()
                        }
                        .padding(.horizontal, 20).padding(.vertical, 8)
                    }
                    waiting(r.clear.filter { !$0.ready })
                }
                if projects > 0 {
                    if !r.clear.isEmpty { Hairline().padding(.horizontal, 20) }
                    HStack(alignment: .firstTextBaseline, spacing: 14) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Build output and finished folders in your projects").font(.system(size: TypeScale.body, weight: .medium))
                            Text("Checked for unsaved and unpushed work first.")
                                .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        }
                        Spacer(minLength: 8)
                        Button("Open Clean up") { store.verdictFilter = nil; store.page = .folders }.buttonStyle(.wt(.quiet))
                        Text("up to " + SpaceReport.size(projects * 1024))
                            .font(.system(size: TypeScale.body, weight: .semibold)).monospacedDigit()
                    }
                    .padding(.horizontal, 20).padding(.vertical, 11)
                }
            }
        }
    }

    private func places(_ items: [Suggestion.Item]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(items) { item in
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(item.detail.prefix(1).uppercased() + item.detail.dropFirst())
                            .font(.system(size: TypeScale.secondary, weight: .medium))
                        Text(item.name).font(.system(size: TypeScale.caption, design: .monospaced)).foregroundStyle(Palette.muted)
                            .lineLimit(1).truncationMode(.middle).help(item.path)
                    }
                    Spacer(minLength: 8)
                    show(item.path, item.name).buttonStyle(.wt(.quiet))
                }
            }
        }
        .padding(.leading, 110).padding(.trailing, 20).padding(.bottom, 12)
    }

    /// In use right now, so they are only named.
    @ViewBuilder
    private func waiting(_ items: [Clearable]) -> some View {
        if !items.isEmpty {
            Hairline().padding(.horizontal, 20)
            VStack(alignment: .leading, spacing: 7) {
                Text("In use, so they wait").font(.system(size: TypeScale.body, weight: .medium))
                ForEach(items) { c in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(c.name)
                        Text(c.busy.prefix(1).uppercased() + c.busy.dropFirst()).foregroundStyle(Palette.muted)
                        Spacer(minLength: 8)
                        Text(c.label).monospacedDigit().foregroundStyle(Palette.muted)
                    }
                    .font(.system(size: TypeScale.secondary))
                    .accessibilityElement(children: .combine)
                }
            }
            .padding(.horizontal, 20).padding(.vertical, 12)
        }
    }

    private func show(_ path: String, _ name: String) -> some View {
        Button("Show") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
            .help("Show \(path) in Finder").accessibilityLabel("Show \(name) in Finder")
    }

    @ViewBuilder
    private func page(_ r: SpaceReport) -> some View {
        if let disk = r.disk { free(size: disk.size, free: store.freeNow ?? disk.free) }
        if r.clear.isEmpty && store.checkingClearable {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Checking what can go…").font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
            }
        }
        clearCard(r)
        if !r.suggest.isEmpty {
            section("Worth a look") {
                ForEach(Array(r.suggest.enumerated()), id: \.element.id) { i, s in
                    if i > 0 { Hairline().padding(.horizontal, 20) }
                    line(amount: s.bytes > 0 ? SpaceReport.size(s.bytes) : "", title: s.title, detail: s.detail) {
                        if let items = s.items, !items.isEmpty {
                            Button(opened.contains(s.id) ? "Hide list" : "See which") { opened.formSymmetricDifference([s.id]) }
                        } else if !s.path.isEmpty { show(s.path, s.title) }
                    }
                    if let items = s.items, opened.contains(s.id) { places(items) }
                }
            }
        }
        if let p = r.previous { changed(p) }
        section("Biggest users of space") { rows(r.biggest) }
        VStack(alignment: .leading, spacing: 4) {
            ForEach(r.problems, id: \.self) { Text("Could not measure " + $0 + ".") }
            if r.usedEarlierSizes { Text("The Mac was busy, so some sizes are from an earlier measure. Measuring again starts with those.") }
            if r.rows.contains(where: \.tooLow) { Text("≥ some of it was not measured in time.") }
            if r.anyShared { Text("* may count files shared with other folders more than once.") }
            Text("Sizes are what folders weigh. Deleting one can give back less.")
        }
        .font(.system(size: TypeScale.caption)).foregroundStyle(Palette.muted)
    }

    private func free(size: Int, free: Int) -> some View {
        let used = Double(size - free) / Double(max(size, 1))
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(SpaceReport.size(free)).font(.system(size: 44, weight: .bold)).monospacedDigit()
                    .foregroundStyle(used > 0.9 ? Palette.riskInk : Color.primary)
                Text("free of \(SpaceReport.size(size))")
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
        .accessibilityLabel("\(SpaceReport.size(free)) free of \(SpaceReport.size(size))")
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

    private func rows(_ rows: [SpaceReport.Row]) -> some View {
        ForEach(Array(rows.enumerated()), id: \.element.id) { i, r in
            if i > 0 { Hairline().padding(.horizontal, 20) }
            line(amount: r.label, title: r.name, detail: r.partsLine.isEmpty ? r.note : r.partsLine) {
                if let path = r.paths.first(where: { FileManager.default.fileExists(atPath: $0) }) { show(path, r.name) }
            }
        }
    }

    private func line<B: View>(amount: String?, title: String, detail: String,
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
            }
            Spacer(minLength: 8)
            button().buttonStyle(.wt(.quiet))
        }
        .padding(.horizontal, 20).padding(.vertical, 11)
    }

    private static func when(_ at: Int) -> String {
        let age = Date().timeIntervalSince1970 - Double(at)
        if age < 90 { return "just now" }
        let f = RelativeDateTimeFormatter()
        return f.localizedString(for: Date(timeIntervalSince1970: Double(at)), relativeTo: Date())
    }
}
