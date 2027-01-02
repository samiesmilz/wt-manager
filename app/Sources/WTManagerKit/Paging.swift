import CoreGraphics

/// How a list is cut into pages that fit the window, so nothing is scrolled.
public enum Paging {
    /// Some rows of one group, under that group's heading.
    public struct Part: Equatable, Sendable {
        public let group: Int
        public let rows: Range<Int>
    }

    /// Groups cut to fit `room`. A heading is never alone at the foot of a
    /// page, and a group carried over gets its heading again.
    public static func pages(groups: [Int], row: CGFloat, header: CGFloat, room: CGFloat) -> [[Part]] {
        var out: [[Part]] = [], page: [Part] = [], used: CGFloat = 0
        for (g, n) in groups.enumerated() {
            var start = 0
            while start < n {
                var fit = Int(((room - used - header) / max(row, 1)).rounded(.down))
                if fit < 1 {
                    if !page.isEmpty { out.append(page); page = []; used = 0; continue }
                    fit = 1
                }
                let end = min(start + fit, n)
                page.append(Part(group: g, rows: start..<end))
                used += header + CGFloat(end - start) * row
                start = end
            }
        }
        if !page.isEmpty { out.append(page) }
        return out
    }

    /// How many cards of one height fit, `across` to a line; never none.
    public static func cards(across: Int, height: CGFloat, gap: CGFloat, room: CGFloat) -> Int {
        max(1, Int(((room + gap) / max(height + gap, 1)).rounded(.down))) * max(across, 1)
    }

    /// Whether cards with this many rows each fit one above the other. A card
    /// with no rows is not shown, so it takes no room.
    public static func stacks(rows: [Int], row: CGFloat, header: CGFloat, gap: CGFloat, room: CGFloat) -> Bool {
        let shown = rows.filter { $0 > 0 }
        let tall = shown.reduce(0) { $0 + header + CGFloat($1) * row }
        return tall + CGFloat(max(shown.count - 1, 0)) * gap <= room
    }
}
