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

// MARK: - the mood the inbox puts on the character

/// What the inbox says the character's face and the header should be, when
/// it says anything stronger than the engine's own verdict.
///
/// The engine's face is about the disk and the branches (mascot.py). The inbox
/// knows things it cannot: an agent waiting on an answer, a run that failed.
/// The stronger of the two wins, by a fixed order of moods, so an agent asking
/// is never drawn as "nothing waiting", and a quiet inbox never calms a face
/// the engine has reasons to keep worried. Only items ranked 1–5 count, the
/// same ones as the menu-bar number.
public struct InboxMood: Equatable, Sendable {
    public let mood: String
    public let headline: String
    public let meaning: String

    /// How strongly each engine mood speaks. Equal strength goes to the inbox:
    /// its items are each one action away; "carrying dead weight" is not.
    static let strength: [String: Int] = [
        "asleep": 0, "proud": 0, "calm": 1, "working": 1,
        "burdened": 2, "nudging": 2, "lost": 3, "alarmed": 4,
    ]
    /// The engine's own drawing of each mood this can choose (mascot.py MOODS).
    static let looks: [String: (eyes: String, tint: String, bob: [Int])] = [
        "alarmed": ("wide", "#e0604c", [0, 1]),
        "nudging": ("glance", "#e0a33c", [0, 0, 1, 1]),
    ]

    public init(mood: String, headline: String, meaning: String) {
        self.mood = mood; self.headline = headline; self.meaning = meaning
    }

    /// Nil when the inbox has nothing ranked 1–5, or the engine's mood is stronger.
    public static func from(_ inbox: Inbox, over engine: Face?) -> InboxMood? {
        let needs = inbox.items.filter { $0.rank <= 5 }
        guard let top = needs.map(\.rank).min() else { return nil }
        let mood = top <= 3 ? "alarmed" : "nudging"
        if let engine, (strength[engine.mood] ?? 0) > (strength[mood] ?? 0) { return nil }
        let waiting = needs.filter { $0.kind == "agent.waiting" }
        let headline: String
        let meaning: String
        if top == 1 {
            if waiting.count == 1 {
                headline = "\(toolName(waiting[0].tool)) is waiting for you"
            } else {
                headline = "\(waiting.count) agents are waiting for you"
            }
            meaning = "an agent asked and is waiting for your answer"
        } else {
            headline = needs.count == 1 ? "One thing needs you" : "\(needs.count) things need you"
            meaning = top <= 3 ? "something failed and needs you" : "work is ready for you to look at"
        }
        return InboxMood(mood: mood, headline: headline, meaning: meaning)
    }

    /// The face to draw: this mood's eyes and colour, the engine's gauge (the
    /// disk is still the disk).
    public func face(over engine: Face?) -> Face {
        let look = Self.looks[mood] ?? ("open", "#3fb27f", [0, 0, 1, 1])
        return Face(mood: mood, meaning: meaning, eyes: look.eyes, tint: look.tint,
                    bob: look.bob, gauge: engine?.gauge ?? 0)
    }

    static func toolName(_ tool: String?) -> String {
        switch tool {
        case "claude"?: return "Claude Code"
        case "codex"?: return "Codex"
        default: return "An agent"
        }
    }
}
