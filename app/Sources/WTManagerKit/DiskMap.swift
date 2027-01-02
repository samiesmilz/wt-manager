import CoreGraphics
import Foundation

/// The disk as tiles, each as big as what it holds. What is too small to be
/// read as a tile shares one; what was not measured is a tile as well, so the
/// map always adds up to what is used.
public struct DiskMap: Equatable, Sendable {
    public enum Kind: String, Sendable { case clear, look, fixed, rest }

    public struct Tile: Equatable, Identifiable, Sendable {
        public let id: String
        public let name: String
        public let bytes: Int
        public let kind: Kind
        /// One row, or everything that shares this tile.
        public let rows: [SpaceReport.Row]
        /// What it grew or shrank by since the last measure, where that is known.
        public let change: Int?
    }

    public let tiles: [Tile]
    public static let small = "small", unseen = "unseen"

    public init(_ report: SpaceReport, most: Int = 16, share: Double = 0.011) {
        let rows = report.rows.filter { $0.bytes > 0 }.sorted { $0.bytes > $1.bytes }
        let total = rows.reduce(0) { $0 + $1.bytes }
        let changes = Dictionary((report.previous?.changes ?? []).map { ($0.name, $0.bytes) }, uniquingKeysWith: { a, _ in a })
        let own = rows.prefix(most).prefix { Double($0.bytes) >= Double(total) * share }
        var out = own.map { r in
            Tile(id: r.id, name: r.name, bytes: r.bytes,
                 kind: r.kind == "clear" ? .clear : r.kind == "look" ? .look : .fixed, rows: [r], change: changes[r.name])
        }
        let others = Array(rows.dropFirst(own.count))
        if !others.isEmpty {
            out.append(Tile(id: Self.small, name: "\(others.count) smaller", bytes: others.reduce(0) { $0 + $1.bytes },
                            kind: .rest, rows: others, change: nil))
        }
        // Files counted twice can push the rows past what is used: then there is no rest.
        if let disk = report.disk {
            let rest = disk.size - disk.free - total
            if rest > 0, Double(rest) >= Double(total) * share {
                out.append(Tile(id: Self.unseen, name: "macOS and the rest", bytes: rest, kind: .fixed, rows: [], change: nil))
            }
        }
        tiles = out.sorted { $0.bytes > $1.bytes }
    }

    /// Rectangles as close to square as they come, biggest first, filling
    /// `bounds` (Bruls, Huizing and van Wijk's squarified treemap). `sizes`
    /// must be in falling order.
    public static func layout(_ sizes: [Double], in bounds: CGRect) -> [CGRect] {
        let total = sizes.reduce(0, +)
        guard total > 0, bounds.width > 0, bounds.height > 0 else { return sizes.map { _ in .zero } }
        let scale = Double(bounds.width * bounds.height) / total
        let areas = sizes.map { max($0, 0) * scale }
        var out: [CGRect] = [], left = bounds, i = 0

        func worst(_ row: ArraySlice<Double>, _ side: Double) -> Double {
            let sum = row.reduce(0, +)
            guard let big = row.max(), let tiny = row.min(), tiny > 0, sum > 0 else { return .infinity }
            return max(side * side * big / (sum * sum), sum * sum / (side * side * tiny))
        }
        while i < areas.count {
            let side = Double(min(left.width, left.height))
            var end = i + 1
            while end < areas.count, worst(areas[i...end], side) <= worst(areas[i..<end], side) { end += 1 }
            let row = areas[i..<end], sum = row.reduce(0, +)
            let depth = side > 0 ? sum / side : 0
            var at = 0.0
            for a in row {
                let length = depth > 0 ? a / depth : 0
                out.append(left.width >= left.height
                    ? CGRect(x: left.minX, y: left.minY + at, width: depth, height: length)
                    : CGRect(x: left.minX + at, y: left.minY, width: length, height: depth))
                at += length
            }
            if left.width >= left.height {
                left = CGRect(x: left.minX + depth, y: left.minY, width: max(0, left.width - depth), height: left.height)
            } else {
                left = CGRect(x: left.minX, y: left.minY + depth, width: left.width, height: max(0, left.height - depth))
            }
            i = end
        }
        return out
    }
}

extension SpaceReport {
    /// What can be cleared inside one tile: each cache belongs to the closest
    /// row that holds all of it. What only its own tool can find (it has no
    /// paths) goes by name. Nothing that is work to make again, unless it is all there is.
    public func clearable(in row: Row) -> [Clearable] {
        func depth(_ c: Clearable, _ r: Row) -> Int? {
            if c.paths.isEmpty { return r.name.lowercased().hasPrefix(c.id.lowercased()) ? 0 : nil }
            let hit = r.paths.filter { p in c.paths.allSatisfy { $0 == p || $0.hasPrefix(p + "/") } }
            return hit.map(\.count).max()
        }
        let mine = clear.filter { c in
            guard let here = depth(c, row) else { return false }
            return !rows.contains { $0.id != row.id && (depth(c, $0) ?? -1) > here }
        }
        let easy = mine.filter { !$0.careful }
        return easy.isEmpty ? mine : easy
    }
}
