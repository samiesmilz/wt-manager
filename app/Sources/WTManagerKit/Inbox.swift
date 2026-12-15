import Foundation

// What `ws inbox --json` (or the daemon's `inbox` / `inbox.changed`) says.
//
// The engine ranks; the app only draws. Every key is read with a default, for
// the same reason as `Running.swift`: an older engine beside a newer app must
// mean less detail, never a page that fails to decode.

/// The one thing an item offers to do, as the engine would run it.
public struct InboxAction: Decodable, Hashable, Sendable {
    public let label: String
    /// Nil when there is nothing to run from here (answer it where it runs).
    public let argv: [String]?
    /// The same, quoted for a shell: what "Copy command" puts on the clipboard.
    public let command: String

    public init(label: String, argv: [String]?, command: String) {
        self.label = label; self.argv = argv; self.command = command
    }
    enum CodingKeys: String, CodingKey { case label, argv, command }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        label = try c.decodeIfPresent(String.self, forKey: .label) ?? ""
        argv = try c.decodeIfPresent([String].self, forKey: .argv)
        command = try c.decodeIfPresent(String.self, forKey: .command) ?? ""
    }
}

public struct InboxItem: Decodable, Identifiable, Hashable, Sendable {
    public let rank: Int
    public let group: String
    public let kind: String
    /// Stable for as long as the item means the same thing; dismissal keys on it.
    public let key: String
    public let title: String
    public let detail: String
    public let at: Double
    public let action: InboxAction
    // Agent items.
    public let runId: String?
    public let taskId: String?
    public let tool: String?
    public let state: String?
    public let replyable: Bool
    public let question: String
    public let cost: String
    // Where it points, when it points somewhere.
    public let path: String?
    public let url: String?
    public let repo: String?

    public var id: String { key }
    public var isAgent: Bool { kind.hasPrefix("agent.") }
    /// The item a reply box belongs to: an agent that asked and can be answered here.
    public var canReply: Bool { kind == "agent.waiting" && replyable && runId != nil }

    enum CodingKeys: String, CodingKey {
        case rank, group, kind, key, title, detail, at, action
        case runId = "run_id", taskId = "task_id", tool, state, replyable, question, cost
        case path, url, repo
    }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        rank = try c.decodeIfPresent(Int.self, forKey: .rank) ?? 8
        group = try c.decodeIfPresent(String.self, forKey: .group) ?? ""
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? ""
        key = try c.decode(String.self, forKey: .key)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        detail = try c.decodeIfPresent(String.self, forKey: .detail) ?? ""
        at = (try? c.decodeIfPresent(Double.self, forKey: .at)) ?? 0
        action = try c.decodeIfPresent(InboxAction.self, forKey: .action)
            ?? InboxAction(label: "", argv: nil, command: "")
        runId = try c.decodeIfPresent(String.self, forKey: .runId)
        taskId = try c.decodeIfPresent(String.self, forKey: .taskId)
        tool = try c.decodeIfPresent(String.self, forKey: .tool)
        state = try c.decodeIfPresent(String.self, forKey: .state)
        replyable = try c.decodeIfPresent(Bool.self, forKey: .replyable) ?? false
        question = try c.decodeIfPresent(String.self, forKey: .question) ?? ""
        cost = try c.decodeIfPresent(String.self, forKey: .cost) ?? ""
        path = try c.decodeIfPresent(String.self, forKey: .path)
        url = try c.decodeIfPresent(String.self, forKey: .url)
        repo = try c.decodeIfPresent(String.self, forKey: .repo)
    }
}

public struct Inbox: Decodable, Hashable, Sendable {
    public let items: [InboxItem]
    /// Items ranked 1–5: the ones that raise the menu-bar count.
    public let needsYou: Int
    /// False when only agents and tasks were looked at (no engine envelope yet).
    public let engine: Bool

    public init(items: [InboxItem], needsYou: Int, engine: Bool) {
        self.items = items; self.needsYou = needsYou; self.engine = engine
    }
    public static let empty = Inbox(items: [], needsYou: 0, engine: false)

    enum CodingKeys: String, CodingKey { case items, needsYou = "needs_you", engine }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        // One item this app cannot read must not hide the rest.
        let raw = try c.decodeIfPresent([Lenient<InboxItem>].self, forKey: .items) ?? []
        items = raw.compactMap(\.value)
        needsYou = try c.decodeIfPresent(Int.self, forKey: .needsYou)
            ?? items.filter { $0.rank <= 5 }.count
        engine = try c.decodeIfPresent(Bool.self, forKey: .engine) ?? false
    }

    /// The agent that asked most recently and can be answered from here.
    public var hero: InboxItem? { items.first(where: \.canReply) }

    /// Items in rank order, grouped under the engine's group names, hero left out.
    public var groups: [(name: String, items: [InboxItem])] {
        let heroKey = hero?.key
        var out: [(name: String, items: [InboxItem])] = []
        for i in items where i.key != heroKey {
            if let last = out.last, last.name == i.group {
                out[out.count - 1].items.append(i)
            } else {
                out.append((i.group, [i]))
            }
        }
        return out
    }
}

/// Decodes to nil instead of throwing, so one odd element cannot sink an array.
struct Lenient<T: Decodable>: Decodable {
    let value: T?
    init(from d: Decoder) throws { value = try? T(from: d) }
}
