import Foundation

/// What fills the whole Mac, as `ws --json space` reports it. Sizes are in
/// bytes and read as Finder's do. What is safe, what to look at and why are
/// the engine's words; nothing here judges.
public struct SpaceReport: Decodable, Equatable, Sendable {
    public struct Part: Decodable, Equatable, Sendable {
        public let name: String
        public let bytes: Int
    }

    public struct Row: Decodable, Equatable, Identifiable, Sendable {
        public let name: String
        public let bytes: Int
        public let kind: String           // clear | look | in use
        public let note: String
        public let how: String
        /// Cloned or linked files may be counted more than once.
        public let shared: Bool
        public let tooLow: Bool
        public let fromEarlier: Bool
        public let paths: [String]
        public let parts: [Part]
        public var id: String { name + "|" + kind + "|" + (paths.first ?? "") }

        enum CodingKeys: String, CodingKey {
            case name, bytes, kind, note, how, shared, unfinished, older, paths
            case parts = "shown_parts"
        }
        public init(from d: Decoder) throws {
            let c = try d.container(keyedBy: CodingKeys.self)
            name = try c.decode(String.self, forKey: .name)
            bytes = try c.decode(Int.self, forKey: .bytes)
            kind = try c.decode(String.self, forKey: .kind)
            note = try c.decodeIfPresent(String.self, forKey: .note) ?? ""
            how = try c.decodeIfPresent(String.self, forKey: .how) ?? ""
            shared = try c.decodeIfPresent(Bool.self, forKey: .shared) ?? false
            tooLow = !(try c.decodeIfPresent([String].self, forKey: .unfinished) ?? []).isEmpty
            fromEarlier = !(try c.decodeIfPresent([String].self, forKey: .older) ?? []).isEmpty
            paths = try c.decodeIfPresent([String].self, forKey: .paths) ?? []
            parts = try c.decodeIfPresent([Part].self, forKey: .parts) ?? []
        }

        /// "118 GB*": the star is explained once, at the foot of the page.
        public var label: String { (tooLow ? "≥ " : "") + SpaceReport.size(bytes) + (shared ? "*" : "") }
        /// The biggest parts worth naming.
        public var partsLine: String {
            parts.prefix(3).filter { $0.bytes >= max(200_000_000, bytes / 50) }
                .map { "\($0.name) \(SpaceReport.size($0.bytes))" }.joined(separator: " · ")
        }
    }

    public struct Disk: Decodable, Equatable, Sendable {
        public let size: Int
        public let free: Int
    }

    public struct Change: Decodable, Equatable, Sendable {
        public let name: String
        public let bytes: Int
        public let parts: [Part]
    }

    public struct Previous: Decodable, Equatable, Sendable {
        public let when: String
        public let freeChange: Int?
        public let changes: [Change]
        enum CodingKeys: String, CodingKey { case when, changes, freeChange = "free_change" }
    }

    public let at: Int
    public let disk: Disk?
    public let rows: [Row]
    /// Parts of a row that can be cleared on their own (Docker's build cache).
    public let inside: [Row]
    public let problems: [String]
    public let previous: Previous?
    /// Caches `ws clear` can empty, as they were when this was measured.
    public var clear: [Clearable]
    public let suggest: [Suggestion]

    enum CodingKeys: String, CodingKey { case at, disk, rows, inside, problems, previous, clear, suggest }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        at = try c.decode(Int.self, forKey: .at)
        disk = try c.decodeIfPresent(Disk.self, forKey: .disk)
        rows = try c.decode([Row].self, forKey: .rows)
        inside = try c.decodeIfPresent([Row].self, forKey: .inside) ?? []
        problems = try c.decodeIfPresent([String].self, forKey: .problems) ?? []
        previous = try c.decodeIfPresent(Previous.self, forKey: .previous)
        clear = try c.decodeIfPresent([Clearable].self, forKey: .clear) ?? []
        suggest = try c.decodeIfPresent([Suggestion].self, forKey: .suggest) ?? []
    }

    public static let floor = 1_000_000_000

    public var biggest: [Row] { Array(rows.filter { $0.bytes >= Self.floor }.prefix(15)) }
    public var clearBytes: Int { clear.reduce(0) { $0 + $1.bytes } }
    public var usedEarlierSizes: Bool { rows.contains { $0.fromEarlier } }
    public var anyShared: Bool { (rows + inside).contains { $0.shared } }

    /// Decimal, as Finder and Disk Utility count.
    public static func size(_ bytes: Int) -> String {
        for (unit, factor) in [("TB", 1e12), ("GB", 1e9), ("MB", 1e6)] where Double(abs(bytes)) >= factor {
            let v = Double(bytes) / factor
            return String(format: abs(v) < 10 ? "%.1f " : "%.0f ", v) + unit
        }
        return "\(bytes / 1000) KB"
    }
    public static func signed(_ bytes: Int) -> String { (bytes < 0 ? "−" : "+") + size(abs(bytes)) }
}
