import Foundation

// What `ws --json task checks|pr|merge` say about a task's pull request (M6).
//
// The engine decides; the app draws and asks. Merge is enabled only on the
// engine's `ready`, and the confirm sheet names exactly what the engine's dry
// run said it would merge: the PR, its head commit, the method. Every key is
// read with a default, as for the inbox: an older engine means less detail,
// never a page that fails to decode.

/// A task PR's state as `task checks` last read it (also the `pr` of the
/// daemon's `pr.changed`).
public struct LandStatus: Decodable, Equatable, Sendable {
    public let task: String
    public let path: String
    /// Nil when the task has no PR yet (`no_pr`).
    public let number: Int?
    public let url: String
    public let state: String
    public let draft: Bool
    public let title: String
    public let head: String
    public let base: String
    /// passing | failing | pending | endemic | none
    public let checks: String
    public let distinctFailing: [String]
    public let endemic: [String]
    public let pending: [String]
    /// APPROVED | CHANGES_REQUESTED | REVIEW_REQUIRED | none
    public let review: String
    public let mergeable: String
    public let blockers: [String]
    public let ready: Bool
    public let waiting: Bool
    // When there is no PR yet: whether the branch is on its remote.
    public let noPR: Bool
    public let onRemote: Bool
    public let unpushed: Int?

    enum CodingKeys: String, CodingKey {
        case task, path, number, url, state, draft, title, head, base, checks, endemic, pending
        case review, mergeable, blockers, ready, waiting, unpushed
        case distinctFailing = "distinct_failing", noPR = "no_pr", onRemote = "on_remote"
    }

    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        task = try c.decodeIfPresent(String.self, forKey: .task) ?? ""
        path = try c.decodeIfPresent(String.self, forKey: .path) ?? ""
        number = try? c.decodeIfPresent(Int.self, forKey: .number)
        url = try c.decodeIfPresent(String.self, forKey: .url) ?? ""
        state = try c.decodeIfPresent(String.self, forKey: .state) ?? ""
        draft = try c.decodeIfPresent(Bool.self, forKey: .draft) ?? false
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        head = try c.decodeIfPresent(String.self, forKey: .head) ?? ""
        base = try c.decodeIfPresent(String.self, forKey: .base) ?? ""
        checks = try c.decodeIfPresent(String.self, forKey: .checks) ?? "none"
        distinctFailing = try c.decodeIfPresent([String].self, forKey: .distinctFailing) ?? []
        endemic = try c.decodeIfPresent([String].self, forKey: .endemic) ?? []
        pending = try c.decodeIfPresent([String].self, forKey: .pending) ?? []
        review = try c.decodeIfPresent(String.self, forKey: .review) ?? "none"
        mergeable = try c.decodeIfPresent(String.self, forKey: .mergeable) ?? "UNKNOWN"
        blockers = try c.decodeIfPresent([String].self, forKey: .blockers) ?? []
        ready = try c.decodeIfPresent(Bool.self, forKey: .ready) ?? false
        waiting = try c.decodeIfPresent(Bool.self, forKey: .waiting) ?? false
        noPR = try c.decodeIfPresent(Bool.self, forKey: .noPR) ?? (number == nil)
        onRemote = try c.decodeIfPresent(Bool.self, forKey: .onRemote) ?? false
        unpushed = try? c.decodeIfPresent(Int.self, forKey: .unpushed)
    }

    /// A PR can be opened from here: none yet, and every commit is on the remote.
    public var canOpenPR: Bool { noPR && onRemote && (unpushed ?? 1) == 0 }

    /// Merge is offered only on the engine's word.
    public var canMerge: Bool { !noPR && state == "OPEN" && ready && !head.isEmpty }

    /// One line: checks, then review, then what blocks a merge.
    public var line: String {
        guard let n = number else {
            if !onRemote { return "No PR yet · push the branch first" }
            if let u = unpushed, u > 0 { return "No PR yet · \(u) commit\(u == 1 ? "" : "s") not pushed" }
            return "No PR yet"
        }
        var parts = ["PR #\(n) " + state.lowercased() + (draft ? " · draft" : "")]
        if state == "OPEN" {
            switch checks {
            case "passing": parts.append("checks passing")
            case "failing": parts.append("failing: " + distinctFailing.joined(separator: ", "))
            case "pending": parts.append("checks running")
            case "endemic": parts.append("checks passing apart from \(endemic.count) failing repo-wide")
            default: parts.append("no checks")
            }
            switch review {
            case "APPROVED": parts.append("approved")
            case "CHANGES_REQUESTED": parts.append("changes requested")
            case "REVIEW_REQUIRED": parts.append("review required")
            default: break
            }
            // Blockers the checks and review parts already said are not said twice.
            let said = ["failing:", "still running", "changes requested", "review required"]
            let other = blockers.first { b in !said.contains { b.hasPrefix($0) } }
            parts.append(ready ? "ready to merge" : (other.map { "blocked: " + $0 } ?? ""))
        }
        return parts.filter { !$0.isEmpty }.joined(separator: " · ")
    }

    public static func checksArguments(path: String) -> [String] {
        ["--json", "task", "checks", path]
    }
}

/// `task merge --json` without `--yes`: what would merge, as the sheet shows it.
public struct MergePlan: Decodable, Equatable, Sendable {
    public let status: String          // dry_run | refused | merged | merged_already
    public let reason: String
    public let method: String
    public let checks: LandStatus?

    enum CodingKeys: String, CodingKey { case status, reason, method, checks }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? ""
        reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
        method = try c.decodeIfPresent(String.self, forKey: .method) ?? ""
        checks = try? c.decodeIfPresent(LandStatus.self, forKey: .checks)
    }

    /// Mergeable as shown: a dry run that named a head and a method.
    public var confirmable: Bool {
        status == "dry_run" && !method.isEmpty && (checks?.canMerge ?? false)
    }

    public var shortHead: String { String((checks?.head ?? "").prefix(12)) }

    public static func previewArguments(path: String) -> [String] {
        ["--json", "task", "merge", path]
    }

    /// The commit: only the head that was shown, by the method that was shown.
    public func commitArguments(path: String) -> [String]? {
        guard confirmable, let head = checks?.head else { return nil }
        return ["--json", "task", "merge", path, "--yes", "--sha", head, "--" + method]
    }
}

/// `task pr --json` without `--yes`: the drafted PR, as the sheet shows it.
public struct PRDraft: Decodable, Equatable, Sendable {
    public let status: String          // dry_run | adopted | needs_push | opened
    public let title: String
    public let body: String
    public let base: String
    public let head: String
    public let why: String
    public let url: String

    enum CodingKeys: String, CodingKey { case status, draft, why, pr }
    enum DraftKeys: String, CodingKey { case title, body, base, head }
    enum PRKeys: String, CodingKey { case url }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? ""
        why = try c.decodeIfPresent(String.self, forKey: .why) ?? ""
        if let dc = try? c.nestedContainer(keyedBy: DraftKeys.self, forKey: .draft) {
            title = try dc.decodeIfPresent(String.self, forKey: .title) ?? ""
            body = try dc.decodeIfPresent(String.self, forKey: .body) ?? ""
            base = try dc.decodeIfPresent(String.self, forKey: .base) ?? ""
            head = try dc.decodeIfPresent(String.self, forKey: .head) ?? ""
        } else {
            title = ""; body = ""; base = ""; head = ""
        }
        if let pc = try? c.nestedContainer(keyedBy: PRKeys.self, forKey: .pr) {
            url = try pc.decodeIfPresent(String.self, forKey: .url) ?? ""
        } else {
            url = ""
        }
    }

    public static func previewArguments(path: String) -> [String] {
        ["--json", "task", "pr", path]
    }

    public static func commitArguments(path: String) -> [String] {
        ["--json", "task", "pr", path, "--yes"]
    }
}

/// The daemon's `pr.changed`: one task's PR, read again.
public struct PRChanged: Decodable, Equatable, Sendable {
    public let taskId: String
    public let path: String
    public let status: LandStatus?

    enum CodingKeys: String, CodingKey { case taskId = "task_id", path, pr }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        taskId = try c.decodeIfPresent(String.self, forKey: .taskId) ?? ""
        path = try c.decodeIfPresent(String.self, forKey: .path) ?? ""
        status = try? c.decodeIfPresent(LandStatus.self, forKey: .pr)
    }
}
