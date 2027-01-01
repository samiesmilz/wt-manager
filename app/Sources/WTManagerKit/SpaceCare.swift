import Foundation

/// One thing that can be downloaded or built again, as `ws --json clear` lists it.
public struct Clearable: Decodable, Equatable, Identifiable, Sendable {
    public let id: String
    public let name: String
    public let bytes: Int
    /// The tool decides how much goes, so the size is a ceiling.
    public let upTo: Bool
    /// What clearing it costs.
    public let after: String
    /// Nobody would notice it is gone.
    public let easy: Bool
    /// Never ticked for anyone: making it again is work.
    public let careful: Bool
    /// Why it has to wait, or empty.
    public let busy: String
    public let paths: [String]
    public let command: String
    /// Names exactly what was reviewed; the engine refuses if that changed.
    public let plan: String

    enum CodingKeys: String, CodingKey { case id, name, bytes, after, easy, careful, busy, paths, command, plan, upTo = "up_to" }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = try c.decode(String.self, forKey: .name)
        bytes = try c.decode(Int.self, forKey: .bytes)
        upTo = try c.decodeIfPresent(Bool.self, forKey: .upTo) ?? false
        after = try c.decodeIfPresent(String.self, forKey: .after) ?? ""
        easy = try c.decodeIfPresent(Bool.self, forKey: .easy) ?? false
        careful = try c.decodeIfPresent(Bool.self, forKey: .careful) ?? false
        busy = try c.decodeIfPresent(String.self, forKey: .busy) ?? ""
        paths = try c.decodeIfPresent([String].self, forKey: .paths) ?? []
        command = try c.decodeIfPresent(String.self, forKey: .command) ?? ""
        plan = try c.decodeIfPresent(String.self, forKey: .plan) ?? ""
    }

    public var ready: Bool { busy.isEmpty }
    public var label: String { (upTo ? "up to " : "") + SpaceReport.size(bytes) }

    /// What is ticked before anyone chooses: what nobody would notice, or
    /// everything ready once the disk is nearly full.
    public static func suggested(_ items: [Clearable], diskLow: Bool) -> Set<String> {
        Set(items.filter { $0.ready && !$0.careful && ($0.easy || diskLow) }.map(\.id))
    }
}

/// Something only a person can decide, and why it is worth a look.
public struct Suggestion: Decodable, Equatable, Identifiable, Sendable {
    public let id: String
    public let title: String
    public let detail: String
    public let bytes: Int
    public let path: String
    /// The places it is about, when there is more than one.
    public let items: [Item]?
    public struct Item: Decodable, Equatable, Identifiable, Sendable {
        public let name: String
        public let detail: String
        public let path: String
        public var id: String { path }
    }
}

public struct ClearReview: Decodable, Equatable, Sendable {
    public let items: [Clearable]
}

/// What a clear did. The only figure it claims is the disk's own.
public struct ClearOutcome: Decodable, Equatable, Sendable {
    public struct Result: Decodable, Equatable, Identifiable, Sendable {
        public let id: String
        public let name: String
        public let status: String         // cleared | partly | skipped | failed
        public let why: String
    }
    public let results: [Result]
    public let before: Int
    public let after: Int
    public let error: String?

    enum CodingKeys: String, CodingKey { case results, before, after, error }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        results = try c.decodeIfPresent([Result].self, forKey: .results) ?? []
        before = try c.decodeIfPresent(Int.self, forKey: .before) ?? 0
        after = try c.decodeIfPresent(Int.self, forKey: .after) ?? 0
        error = try c.decodeIfPresent(String.self, forKey: .error)
    }

    public var gained: Int { after - before }
    public var cleared: [Result] { results.filter { $0.status == "cleared" || $0.status == "partly" } }
    public var left: [Result] { results.filter { $0.status != "cleared" } }
    public var title: String {
        if cleared.isEmpty { return "Nothing was cleared" }
        // Other programs write while this runs, and can use up a small gain.
        return gained >= 50_000_000 ? SpaceReport.size(gained) + " more free space" : "Cleared"
    }
}

/// What is using memory, as `ws --json memory` reads it.
public struct MemoryReport: Decodable, Equatable, Sendable {
    public struct App: Decodable, Equatable, Identifiable, Sendable {
        public let name: String
        public let bytes: Int
        public let count: Int
        public let tip: String
        public var id: String { name }
    }
    public struct Simulator: Decodable, Equatable, Identifiable, Sendable {
        public let udid: String
        public let name: String
        public let system: String
        public let bytes: Int
        public var id: String { udid }
    }
    public let ram: Int
    public let swap: Int
    /// So much has moved to the disk that everything is slower for it.
    public let short: Bool
    public let apps: [App]
    public let simulators: [Simulator]
    public let pids: [String: Int]

    public static func size(_ bytes: Int) -> String {
        let gb = Double(bytes) / 1_073_741_824
        return gb >= 9.95 ? String(format: "%.0f GB", gb) : gb >= 0.95 ? String(format: "%.1f GB", gb)
            : "\(max(1, bytes / 1_048_576)) MB"
    }
    /// The one thing most worth switching off, in a sentence.
    public var advice: String? {
        let held = simulators.reduce(0) { $0 + $1.bytes }
        if simulators.count > 1, held >= 4 << 30 {
            return "\(simulators.count) iPhone simulators are on and hold \(Self.size(held))."
        }
        return apps.first { !$0.tip.isEmpty && $0.bytes >= 2 << 30 }.map { "\($0.name) holds \(Self.size($0.bytes))." }
    }
}

/// Decides when the app should speak up, and about what. Pure, so the rules
/// can be tested: at most one thing a day, and the same thing not for a week
/// unless the disk is nearly full.
public struct SpaceWatch: Codable, Equatable, Sendable {
    public enum Kind: String, Codable, Sendable { case low, dropped, pile, memory }
    public struct Nudge: Codable, Equatable, Sendable {
        public let kind: Kind
        public let title: String
        public let detail: String
    }
    struct Sample: Codable, Equatable, Sendable { let at: Double; let free: Int }

    var samples: [Sample] = []
    var said: [String: Double] = [:]
    /// The one on screen, until it is dismissed or acted on.
    public var current: Nudge?

    public init() {}

    static let day: Double = 86400
    public static func isLow(free: Int, size: Int) -> Bool { size > 0 && free < max(size / 10, 20_000_000_000) }

    /// Takes the latest readings and returns something new to say, or nil.
    public mutating func look(now: Double, free: Int, size: Int, ready: Int, memory: MemoryReport?) -> Nudge? {
        samples.removeAll { now - $0.at > Self.day || $0.at > now }
        let fell = (samples.map(\.free).max() ?? free) - free
        samples.append(Sample(at: now, free: free))

        // A message about something that is no longer so goes away by itself.
        let low = Self.isLow(free: free, size: size)
        if current?.kind == .low && !low || current?.kind == .pile && ready < 5_000_000_000
            || current?.kind == .memory && memory?.short == false { current = nil }

        if current != nil || said.values.contains(where: { now - $0 < Self.day }) { return nil }
        func quiet(_ k: Kind) -> Bool { now - (said[k.rawValue] ?? -1e12) < (k == .low ? 1 : 7) * Self.day }
        let help = ready >= 1_000_000_000 ? "Up to \(SpaceReport.size(ready)) can go, and is downloaded or built again only when you need it."
            : "Open Space to see what is filling it."
        var found: Nudge?
        if low, !quiet(.low) {
            found = Nudge(kind: .low, title: "Only \(SpaceReport.size(free)) free on this Mac", detail: help)
        } else if fell >= 30_000_000_000, !quiet(.dropped) {
            found = Nudge(kind: .dropped, title: "\(SpaceReport.size(fell)) of free space went in the last day", detail: help)
        } else if let memory, memory.short, let advice = memory.advice, !quiet(.memory) {
            found = Nudge(kind: .memory, title: "This Mac is short of memory, so it runs slower", detail: advice)
        } else if ready >= max(20_000_000_000, size / 50), !quiet(.pile) {
            found = Nudge(kind: .pile, title: "\(SpaceReport.size(ready)) can be cleared",
                          detail: "Caches and old build output have piled up. They come back only as you need them.")
        }
        if let found { said[found.kind.rawValue] = now; current = found }
        return found
    }

    /// Whether to measure quietly now: only a report that has aged a day,
    /// only on a Mac with power to spare, and only after this copy of the app
    /// measured once with the person there to answer macOS's questions.
    public static func shouldMeasure(now: Double, last: Int?, allowed: Bool, asked: Bool, onPower: Bool, calm: Bool) -> Bool {
        guard let last, allowed, asked, onPower, calm else { return false }
        return now - Double(last) >= day
    }
}
