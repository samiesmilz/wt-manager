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
    @State private var choosing = false
    /// The suggestion whose list is open. `WS_APP_OPEN=only-here` opens one for a picture.
    @State private var opened = ProcessInfo.processInfo.environment["WS_APP_OPEN"]

    /// The tile whose words show under the map; `WS_APP_TILE=Name` picks one for a picture.
    @State private var tile: String?
    @State private var listing = false
    private static let asked = ProcessInfo.processInfo.environment["WS_APP_TILE"]

    var body: some View {
        PageFit { wide, height in
            if store.tab == .look, store.space != nil { lookLead } else { top }
            if let error = store.spaceError {
                Banner(tone: .error, symbol: "exclamationmark.triangle", title: "The report could not be made",
                       detail: error, outer: 0) { EmptyView() }
            }
            if let report = store.space {
                if store.tab == .look { lookPage(report, wide, height) } else { page(report, wide, height) }
            } else if store.spaceLoaded && !store.measuringSpace && store.spaceError == nil {
                GridCard(title: "Not measured yet") {
                    Text("Measuring reads folder sizes across the whole Mac. It takes about a minute and changes nothing. macOS may ask for permission to some folders; any you refuse are left out and named.")
                        .font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .onAppear { store.checkClearable() }
    }

    private var top: some View {
        let disk = store.space?.disk
        let free = store.freeNow ?? disk?.free
        let tight = disk.map { SpaceWatch.isLow(free: free ?? $0.free, size: $0.size) } ?? false
        return PageLead(title: free.map(SpaceReport.size) ?? "Space", unit: disk.map { "free of " + SpaceReport.size($0.size) } ?? "free",
                        detail: store.space.map { "Measured \(Self.when($0.at))" } ?? "What fills this Mac, and what you can clear.",
                        tint: tight ? Palette.riskInk : .primary) {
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

    @ViewBuilder
    private func page(_ r: SpaceReport, _ wide: Bool, _ height: CGFloat) -> some View {
        let clears = !r.clear.isEmpty || (store.freeable?.totalKb ?? 0) > 0 || store.checkingClearable
        // Beside the map when there is room. When there is not, one line above
        // it, so the thing to do is never out of sight.
        let beside = wide && height >= 640
        if clears && !beside { clearLine(r) }
        Across(weights: beside && clears ? [2, 1] : [1], fills: true) {
            mapCard(r)
            if beside && clears { clearCard(r, rows: max(2, Int((height - 480) / 54))) }
        }
        .frame(minHeight: 290, maxHeight: .infinity)
        let said = notes(r).joined(separator: " ")
        Text(said).font(.system(size: TypeScale.caption)).foregroundStyle(Palette.muted).lineLimit(2).help(said)
    }

    private func notes(_ r: SpaceReport) -> [String] {
        var out = r.problems.map { "Could not measure " + $0 + "." }
        if r.usedEarlierSizes { out.append("The Mac was busy, so some sizes are from an earlier measure. Measuring again starts with those.") }
        if r.rows.contains(where: \.tooLow) { out.append("≥ some of it was not measured in time.") }
        if r.anyShared { out.append("* may count files shared with other folders more than once.") }
        return out + ["Sizes are what folders weigh. Deleting one can give back less."]
    }

    // MARK: worth a look

    private var lookLead: some View {
        let n = store.space?.suggest.count ?? 0
        return PageLead(title: n == 0 ? "Nothing" : Store.count(n, "thing"), unit: "worth a look",
                        detail: "These need you to decide, so nothing here is cleared for you.") { EmptyView() }
    }

    /// What needs a person, what moved, and what has to wait. Each card is as
    /// tall as what it holds. A narrow window stacks them, unless it is also
    /// too short for that: side by side is tighter, but nothing is out of sight.
    private func lookPage(_ r: SpaceReport, _ wide: Bool, _ height: CGFloat) -> some View {
        let waiting = r.clear.filter { !$0.ready }
        let rows = [r.suggest.count, r.previous.map { min(max($0.changes.count, 1), 5) } ?? 0, waiting.count]
        let stacks = Paging.stacks(rows: rows, row: 52, header: 60, gap: 16, room: height - 122)
        return Columns(wide: !r.suggest.isEmpty && (wide || !stacks), weights: wide ? [3, 2] : [1, 1]) {
            if !r.suggest.isEmpty { look(r.suggest).fixedSize(horizontal: false, vertical: true) }
            VStack(spacing: 16) {
                if let p = r.previous { changed(p) }
                if !waiting.isEmpty { wait(waiting) }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: the map

    private func mapCard(_ r: SpaceReport) -> some View {
        let map = DiskMap(r)
        let shown = map.tiles.first { $0.id == tile || (tile == nil && $0.name == Self.asked) } ?? map.tiles.first
        return VStack(alignment: .leading, spacing: 12) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 14) { mapTitle(r); Spacer(minLength: 8); legend }
                VStack(alignment: .leading, spacing: 6) { mapTitle(r); legend }
            }
            DiskTiles(map: map, selected: shown?.id) { tile = $0; listing = false }
                .frame(minHeight: 140, maxHeight: .infinity)
            if let shown { about(shown, r) }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(RoundedRectangle(cornerRadius: Radius.card).fill(Palette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: Radius.card).strokeBorder(Palette.line, lineWidth: 1))
    }

    private func mapTitle(_ r: SpaceReport) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text("What fills the disk").font(.system(size: TypeScale.section, weight: .semibold)).accessibilityAddTraits(.isHeader)
            if let d = r.disk {
                Text(SpaceReport.size(d.size - d.free)).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
            }
        }
        .fixedSize()
    }

    private var legend: some View {
        HStack(spacing: 14) {
            ForEach([("Can go", DiskMap.Kind.clear), ("Worth a look", .look), ("Stays", .fixed)], id: \.0) { name, kind in
                HStack(spacing: 6) {
                    RoundedRectangle(cornerRadius: 3).fill(DiskTiles.fill(kind))
                        .overlay(RoundedRectangle(cornerRadius: 3).strokeBorder(Palette.controlLine, lineWidth: 1))
                        .frame(width: 11, height: 11)
                    Text(name).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                }
            }
        }
        .fixedSize().accessibilityHidden(true)
    }

    /// The chosen tile in words. Always there, so choosing one moves nothing.
    private func about(_ t: DiskMap.Tile, _ r: SpaceReport) -> some View {
        let row = t.rows.count == 1 && t.kind != .rest ? t.rows[0] : nil
        let note = t.id == DiskMap.unseen ? "What macOS keeps for itself, and what could not be measured."
            : t.kind == .rest ? "Each too small for a tile of its own." : (row?.note ?? "")
        return HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(t.name).font(.system(size: TypeScale.body, weight: .semibold))
                    Text(row?.label ?? SpaceReport.size(t.bytes)).foregroundStyle(Palette.muted).monospacedDigit()
                    if let c = t.change { Text(SpaceReport.signed(c)).monospacedDigit().foregroundStyle(c > 0 ? Palette.riskInk : Palette.safeInk) }
                }
                .font(.system(size: TypeScale.body)).lineLimit(1)
                Text([note.prefix(1).uppercased() + note.dropFirst(), row?.partsLine ?? ""].filter { !$0.isEmpty }.joined(separator: "\n"))
                    .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted).lineLimit(2)
            }
            Spacer(minLength: 8)
            if let row, t.kind == .clear { clearTile(r.clearable(in: row)) }
            if t.kind == .rest {
                Button("See them") { listing = true }.buttonStyle(.wt(.quiet))
                    .popover(isPresented: $listing, arrowEdge: .bottom) { smaller(t.rows) }
            } else if let path = row?.paths.first(where: { FileManager.default.fileExists(atPath: $0) }) {
                show(path, t.name).buttonStyle(.wt(.quiet))
            }
        }
        .frame(minHeight: 50, alignment: .top)
        .accessibilityElement(children: .contain)
    }

    /// A tile clears through the same review as the list: this only opens it.
    @ViewBuilder
    private func clearTile(_ items: [Clearable]) -> some View {
        let ready = items.filter(\.ready)
        if !ready.isEmpty {
            Button("Clear up to \(SpaceReport.size(ready.reduce(0) { $0 + $1.bytes }))…") { store.reviewClear(ready.map(\.id)) }
                .buttonStyle(.wt(.primary, compact: true))
                .disabled(store.measuringSpace || store.clearRun != nil)
                .help(ready.map(\.name).joined(separator: ", ") + ". You see exactly what goes before anything is deleted")
        } else if let busy = items.first?.busy {
            Text(busy.prefix(1).uppercased() + busy.dropFirst()).font(.system(size: TypeScale.secondary))
                .foregroundStyle(Palette.riskInk).fixedSize(horizontal: false, vertical: true).frame(maxWidth: 170, alignment: .trailing)
        }
    }

    private func smaller(_ rows: [SpaceReport.Row]) -> some View {
        ScrollView {
            VStack(spacing: 0) {
                ForEach(rows) { r in
                    CardLine(title: r.name, detail: r.note, amount: r.label) {
                        if let path = r.paths.first(where: { FileManager.default.fileExists(atPath: $0) }) { show(path, r.name) }
                    }
                }
            }
            .padding(.horizontal, 16).padding(.bottom, 8)
        }
        .frame(width: 440, height: 380)
    }

    private func chosen(_ r: SpaceReport) -> Set<String> {
        let low = r.disk.map { SpaceWatch.isLow(free: $0.free, size: $0.size) } ?? false
        return (picked ?? Clearable.suggested(r.clear, diskLow: low)).intersection(r.clear.map(\.id))
    }

    // MARK: what can go

    /// The card as one line, for a narrow window; the list opens over the page.
    private func clearLine(_ r: SpaceReport) -> some View {
        let bytes = r.clear.filter(\.ready).reduce(0) { $0 + $1.bytes }
        return HStack(spacing: 12) {
            Text("You can clear now").font(.system(size: TypeScale.section, weight: .semibold))
            if bytes > 0 { Text("up to " + SpaceReport.size(bytes)).font(.system(size: TypeScale.body)).monospacedDigit().foregroundStyle(Palette.muted) }
            Spacer(minLength: 8)
            Button("Choose…") { choosing = true }.buttonStyle(.wt(.primary, compact: true))
                .popover(isPresented: $choosing, arrowEdge: .bottom) { clearCard(r, rows: 5).frame(width: 380).padding(10) }
        }
        .padding(.horizontal, 16).padding(.vertical, 10)
        .background(RoundedRectangle(cornerRadius: Radius.card).fill(Palette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: Radius.card).strokeBorder(Palette.line, lineWidth: 1))
    }

    /// `rows`: how many the window has height for. The rest open beside it.
    private func clearCard(_ r: SpaceReport, rows: Int) -> some View {
        let on = chosen(r)
        let total = r.clear.filter { on.contains($0.id) }.reduce(0) { $0 + $1.bytes }
        let projects = store.freeable.map { $0.totalKb } ?? 0
        let ready = r.clear.filter(\.ready), waiting = r.clear.filter { !$0.ready }
        let fold = ready.count > rows + 1
        return GridCard(title: "You can clear now") {
            Text("Nothing here is your work. It can all be downloaded or built again.")
                .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, -6).padding(.bottom, 10)
            if ready.isEmpty && store.checkingClearable {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Checking what can go…").font(.system(size: TypeScale.body)).foregroundStyle(Palette.muted)
                }
                .padding(.vertical, 8)
            }
            ForEach(fold ? Array(ready.prefix(rows)) : ready) { tick($0, on) }
            if fold {
                let rest = Array(ready.dropFirst(rows)), ticked = rest.filter { on.contains($0.id) }.count
                CardLine(title: "\(rest.count) smaller ones", detail: ticked > 0 ? "\(ticked) of them ticked" : "None ticked",
                         amount: SpaceReport.size(rest.reduce(0) { $0 + $1.bytes })) {
                    Button("Show") { showAll = true }.accessibilityLabel("Show \(rest.count) smaller ones")
                        .popover(isPresented: $showAll, arrowEdge: .leading) {
                            VStack(spacing: 0) { ForEach(rest) { tick($0, on) } }.padding(.horizontal, 16).padding(.bottom, 6).frame(width: 340)
                        }
                }
            }
            if projects > 0 {
                CardLine(title: "In your projects", detail: "Build output and finished folders",
                         amount: SpaceReport.size(projects * 1024)) {
                    Button("Open") { store.verdictFilter = nil; store.go(.folders, .folders) }.accessibilityLabel("Open Clean up")
                }
            }
            if !waiting.isEmpty {
                CardLine(title: "In use, so they wait", detail: "\(waiting.count) more to clear later",
                         amount: SpaceReport.size(waiting.reduce(0) { $0 + $1.bytes })) {
                    Button("See") { store.go(.space, .look) }.accessibilityLabel("See what is in use")
                }
            }
            Spacer(minLength: 10)
            if !ready.isEmpty {
                Button { store.reviewClear(r.clear.map(\.id).filter(on.contains)) } label: {
                    Text(on.isEmpty ? "Tick something to clear" : "Review up to \(SpaceReport.size(total))…")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.wt(.primary, wide: true))
                .disabled(on.isEmpty || store.measuringSpace || store.clearRun != nil)
                .help("You see exactly what goes before anything is deleted")
            }
        }
    }

    private func tick(_ c: Clearable, _ on: Set<String>) -> some View {
        let after = c.after
        return VStack(spacing: 0) {
            Hairline()
            Toggle(isOn: Binding(get: { on.contains(c.id) }, set: { picked = $0 ? on.union([c.id]) : on.subtracting([c.id]) })) {
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(c.name).font(.system(size: TypeScale.body, weight: .medium))
                        Text(after.prefix(1).uppercased() + after.dropFirst())
                            .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer(minLength: 4)
                    Text(c.label).font(.system(size: TypeScale.body, weight: .semibold)).monospacedDigit().lineLimit(1).fixedSize()
                }
                .padding(.leading, 6).contentShape(Rectangle())
            }
            .toggleStyle(.checkbox)
            .padding(.vertical, 8)
        }
    }

    // MARK: the cards on Worth a look

    private func look(_ items: [Suggestion]) -> some View {
        GridCard(title: "For you to decide") {
            ForEach(items) { s in
                CardLine(title: s.title, detail: s.detail, amount: s.bytes > 0 ? SpaceReport.size(s.bytes) : "") {
                    if let items = s.items, !items.isEmpty {
                        Button("See which") { opened = s.id }.accessibilityLabel("See which: " + s.title)
                            .popover(isPresented: Binding(get: { opened == s.id }, set: { if !$0 { opened = nil } }), arrowEdge: .trailing) { places(items) }
                    } else if !s.path.isEmpty { show(s.path, s.title) }
                }
            }
        }
    }

    private func places(_ items: [Suggestion.Item]) -> some View {
        let list = VStack(alignment: .leading, spacing: 10) {
            ForEach(items) { item in
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(item.detail.prefix(1).uppercased() + item.detail.dropFirst())
                            .font(.system(size: TypeScale.secondary, weight: .medium))
                            .fixedSize(horizontal: false, vertical: true)
                        Text(item.name).font(.system(size: TypeScale.caption, design: .monospaced)).foregroundStyle(Palette.muted)
                            .lineLimit(1).truncationMode(.middle).help(item.path)
                    }
                    Spacer(minLength: 4)
                    show(item.path, item.name).buttonStyle(.wt(.quiet))
                }
            }
        }
        .padding(16)
        // Ten or so stand as they are; a longer list scrolls in its own box.
        return ViewThatFits(in: .vertical) { list; ScrollView { list } }.frame(width: 440).frame(maxHeight: 480)
    }

    private func changed(_ p: SpaceReport.Previous) -> some View {
        let free = p.freeChange.map { SpaceReport.size(abs($0)) + ($0 < 0 ? " less free" : " more free") } ?? ""
        return GridCard(title: "Since \(p.when)", fact: free, factInk: (p.freeChange ?? 0) < 0 ? Palette.riskInk : Palette.safeInk) {
            ForEach(Array(p.changes.prefix(5).enumerated()), id: \.offset) { _, c in
                CardLine(title: c.name, detail: c.parts.first.map { "\($0.name) \(SpaceReport.signed($0.bytes))" } ?? "",
                         amount: SpaceReport.signed(c.bytes), ink: c.bytes > 0 ? Palette.riskInk : Palette.safeInk)
                    .accessibilityElement(children: .combine)
            }
            if p.changes.isEmpty { CardLine(title: "Nothing moved by 500 MB or more") }
        }
    }

    /// In use right now, so they are only named.
    private func wait(_ items: [Clearable]) -> some View {
        GridCard(title: "In use, so they wait", fact: SpaceReport.size(items.reduce(0) { $0 + $1.bytes })) {
            ForEach(items) { c in
                CardLine(title: c.name, detail: c.busy, amount: c.label).accessibilityElement(children: .combine)
            }
        }
    }

    private func show(_ path: String, _ name: String) -> some View {
        Button("Show") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
            .help("Show \(path) in Finder").accessibilityLabel("Show \(name) in Finder")
    }

    private static func when(_ at: Int) -> String {
        let age = Date().timeIntervalSince1970 - Double(at)
        if age < 90 { return "just now" }
        let f = RelativeDateTimeFormatter()
        return f.localizedString(for: Date(timeIntervalSince1970: Double(at)), relativeTo: Date())
    }
}

/// The disk as tiles, each as big as what it holds.
struct DiskTiles: View {
    let map: DiskMap
    let selected: String?
    let pick: (String) -> Void
    private static let gap: CGFloat = 3

    static func fill(_ k: DiskMap.Kind) -> Color {
        switch k {
        case .clear: return Palette.tileClear
        case .look: return Palette.tileLook
        case .fixed, .rest: return Palette.tileFixed
        }
    }

    var body: some View {
        GeometryReader { geo in
            let g = Self.gap
            let rects = DiskMap.layout(map.tiles.map { Double($0.bytes) },
                                       in: CGRect(x: 0, y: 0, width: geo.size.width + g, height: geo.size.height + g))
            ForEach(Array(zip(map.tiles, rects)), id: \.0.id) { t, r in
                tile(t, CGSize(width: max(r.width - g, 1), height: max(r.height - g, 1))).offset(x: r.minX, y: r.minY)
            }
        }
    }

    private func tile(_ t: DiskMap.Tile, _ size: CGSize) -> some View {
        let on = t.id == selected, big = size.width > 104 && size.height > 50
        let words = size.width > 46 && size.height > 32
        let amount = SpaceReport.size(t.bytes)
        return Button { pick(t.id) } label: {
            VStack(alignment: .leading, spacing: 2) {
                if words {
                    Text(t.name).font(.system(size: big ? 13 : 11, weight: .semibold)).lineLimit(size.height > 62 && t.name.contains(" ") ? 2 : 1).minimumScaleFactor(0.85)
                    (Text(amount).foregroundColor(t.kind == .clear ? .primary : Palette.muted)
                     + Text(size.width > 128 && big && t.change != nil ? " " + SpaceReport.signed(t.change!) : "")
                        .foregroundColor((t.change ?? 0) > 0 ? Palette.riskInk : Palette.safeInk).fontWeight(.semibold))
                        .font(.system(size: big ? 12 : 11)).monospacedDigit().lineLimit(1)
                }
            }
            .multilineTextAlignment(.leading)
            .padding(.horizontal, big ? 11 : 7).padding(.vertical, big ? 9 : 6)
            .frame(width: size.width, height: size.height, alignment: .topLeading)
            .background(RoundedRectangle(cornerRadius: 6).fill(Self.fill(t.kind)))
            .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(on ? Color.primary : Palette.line, lineWidth: on ? 2 : 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(t.name + " · " + amount)
        .accessibilityLabel(t.name + ", " + amount)
        .accessibilityAddTraits(on ? .isSelected : [])
    }
}
