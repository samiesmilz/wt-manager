import SwiftUI
import WTManagerKit

/// A page that fits the window: one margin and one widest width. Only a window
/// too small for the least a page can show scrolls.
struct PageFit<Content: View>: View {
    /// Whether two columns fit, and how tall the window leaves the page.
    @ViewBuilder let content: (_ wide: Bool, _ height: CGFloat) -> Content
    static var margin: CGFloat { 24 }
    var body: some View {
        GeometryReader { geo in
            let inner = VStack(alignment: .leading, spacing: 18) { content(geo.size.width >= 820, geo.size.height) }
                .padding(Self.margin)
                .frame(maxWidth: 1440, alignment: .leading)
                .frame(maxWidth: .infinity)
            ViewThatFits(in: .vertical) {
                inner.frame(maxHeight: .infinity, alignment: .top)
                ScrollView { inner }
            }
            .frame(width: geo.size.width, height: geo.size.height, alignment: .top)
        }
    }
}

/// Which page of a list this is, and the way to the others. Left and right
/// arrow keys turn it too.
struct Pager: View {
    @ObservedObject var store: Store
    @Binding var at: Int
    let pages: Int
    let note: String
    static let height: CGFloat = 30
    var body: some View {
        HStack(spacing: 8) {
            Text(note).font(.system(size: TypeScale.secondary)).monospacedDigit().foregroundStyle(Palette.muted).lineLimit(1)
            Spacer(minLength: 8)
            if pages > 1 {
                turn("chevron.left", "Previous page", -1)
                Text("\(at + 1) of \(pages)").font(.system(size: TypeScale.secondary, weight: .medium)).monospacedDigit()
                turn("chevron.right", "Next page", 1)
            }
        }
        .frame(height: Self.height)
        .onReceive(store.turn) { step in move(step) }
    }
    private func move(_ by: Int) { at = min(max(at + by, 0), pages - 1) }
    private func turn(_ symbol: String, _ label: String, _ by: Int) -> some View {
        Button { move(by) } label: { Image(systemName: symbol).font(.system(size: 11, weight: .semibold)).frame(width: 12, height: 14) }
            .buttonStyle(.wt(.quiet)).disabled(at + by < 0 || at + by >= pages)
            .help(label + (by < 0 ? " (←)" : " (→)")).accessibilityLabel(label)
    }
}

/// Cards of one height, as many as fit, and pages for the rest.
struct PagedCards<Item: Identifiable, Card: View>: View {
    @ObservedObject var store: Store
    let items: [Item]
    let across: Int
    let height: CGFloat
    var gap: CGFloat = 16
    /// What one of them is called, for "1–6 of 26 sets".
    let noun: String
    @ViewBuilder let card: (Item) -> Card
    @State private var at = 0

    var body: some View {
        GeometryReader { geo in
            let all = Paging.cards(across: across, height: height, gap: gap, room: geo.size.height)
            let fits = items.count <= all
            let per = fits ? all : Paging.cards(across: across, height: height, gap: gap, room: geo.size.height - Pager.height - gap)
            let pages = max(1, (items.count + per - 1) / per), now = min(at, pages - 1)
            let shown = Array(items.dropFirst(now * per).prefix(per))
            VStack(spacing: gap) {
                ForEach(Array(stride(from: 0, to: shown.count, by: across)), id: \.self) { line in
                    Across(gap: gap) {
                        ForEach(line..<(line + across), id: \.self) { i in
                            if i < shown.count { card(shown[i]).frame(height: height).id(shown[i].id) }
                            else { Color.clear.frame(height: 1).accessibilityHidden(true) }
                        }
                    }
                    .frame(height: height)
                }
                if !fits {
                    Spacer(minLength: 0)
                    Pager(store: store, at: Binding(get: { now }, set: { at = $0 }), pages: pages,
                          note: "\(now * per + 1)–\(now * per + shown.count) of \(Store.count(items.count, noun))")
                }
            }
            .frame(maxHeight: .infinity, alignment: .top)
        }
        .frame(minHeight: height + Pager.height + gap)
    }
}
