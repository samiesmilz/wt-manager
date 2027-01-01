import Foundation

/// Compare numeric release components, never lexicographic strings (0.10 > 0.9).
public struct ReleaseVersion: Comparable, Equatable {
    public let parts: [Int]
    public init?(_ text: String) {
        let value = text.hasPrefix("v") ? String(text.dropFirst()) : text
        let split = value.split(separator: ".", omittingEmptySubsequences: false)
        guard split.count == 3, split.allSatisfy({ !$0.isEmpty && $0.allSatisfy(\.isNumber) }),
              split.allSatisfy({ Int($0) != nil }) else { return nil }
        parts = split.map { Int($0)! }
    }
    public static func < (a: Self, b: Self) -> Bool { a.parts.lexicographicallyPrecedes(b.parts) }
}

public struct PublishedRelease: Codable, Equatable {
    public let tagName: String
    public let htmlURL: String
    public let draft: Bool
    public let prerelease: Bool
    enum CodingKeys: String, CodingKey {
        case tagName = "tag_name", htmlURL = "html_url", draft, prerelease
    }
    public func updateURL(current: String) -> URL? {
        guard !draft, !prerelease, let newest = ReleaseVersion(tagName),
              let installed = ReleaseVersion(current), newest > installed,
              let url = URL(string: htmlURL), url.scheme == "https", url.host == "github.com",
              url.user == nil, url.password == nil,
              url.path.hasPrefix("/samiesmilz/wt-manager/releases/tag/") else { return nil }
        return url
    }
}

/// Confirmed space freed across cleanups. Never inferred from a preview.
public struct CleanupHistory: Codable {
    public private(set) var reclaimedKb: Int = 0
    /// The least that really came back. `reclaimedKb` counted files shared
    /// with other folders in full, so it is kept but no longer shown.
    private var returned: Int?
    public var returnedKb: Int { returned ?? 0 }
    public private(set) var cleanups: Int = 0
    private var rewarded: [UUID] = []
    public init() {}

    @discardableResult
    public mutating func reward(id: UUID, done: Bool, completed: Int, freedKb: Int, backKb: Int = 0) -> Bool {
        guard done, completed > 0, freedKb > 0, !rewarded.contains(id),
              reclaimedKb <= Int.max - freedKb else { return false }
        reclaimedKb += freedKb
        returned = returnedKb + max(0, min(backKb, freedKb))
        cleanups += 1
        rewarded.append(id)
        rewarded = Array(rewarded.suffix(256))
        return true
    }
}
