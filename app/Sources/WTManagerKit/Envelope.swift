import Foundation

// What the engine says, as plain data.
//
// Here rather than beside the process that spawns it because an executable
// target cannot be imported by a test. That is not a technicality: the rule
// that keeps `counts` consistent with `worktrees` after a local edit lived in
// the executable, could not be tested, and was wrong — the list emptied while
// the number beside it went on claiming the rows were there.

public struct PRInfo: Decodable, Sendable {
    public let number: Int
    public let title: String?
    public let state: String
    public let draft: Bool
    public let checks: String
    public let review: String
    public let distinctFailing: [String]
    public let endemic: [String]
    public let url: String
    public let mergedAt: String
    public let author: String
    public let reviewDone: Bool
    public enum CodingKeys: String, CodingKey {
        case number, title, state, draft, checks, review, url, author
        case mergedAt = "merged_at"
        case distinctFailing = "distinct_failing"
        case endemic
        case reviewDone = "review_done"
    }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        number = try c.decode(Int.self, forKey: .number)
        title = try c.decodeIfPresent(String.self, forKey: .title)
        state = try c.decodeIfPresent(String.self, forKey: .state) ?? "OPEN"
        draft = try c.decodeIfPresent(Bool.self, forKey: .draft) ?? false
        checks = try c.decodeIfPresent(String.self, forKey: .checks) ?? "none"
        review = try c.decodeIfPresent(String.self, forKey: .review) ?? "none"
        distinctFailing = try c.decodeIfPresent([String].self, forKey: .distinctFailing) ?? []
        endemic = try c.decodeIfPresent([String].self, forKey: .endemic) ?? []
        url = try c.decodeIfPresent(String.self, forKey: .url) ?? ""
        mergedAt = try c.decodeIfPresent(String.self, forKey: .mergedAt) ?? ""
        author = try c.decodeIfPresent(String.self, forKey: .author) ?? ""
        reviewDone = try c.decodeIfPresent(Bool.self, forKey: .reviewDone) ?? false
    }
}

public struct RemovalInfo: Decodable, Sendable {
    public let state: String
    public let reason: String
    public init(state: String, reason: String) {
        self.state = state
        self.reason = reason
    }
    enum CodingKeys: String, CodingKey { case state, reason }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        state = try c.decodeIfPresent(String.self, forKey: .state) ?? "blocked"
        reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
    }
}

/// Whether a worktree's folder can be deleted, as the engine judges it with
/// the same check `reap --folders` applies: `safe`, `busy`, `unsaved` or `kept`.
public struct FolderInfo: Decodable, Equatable, Sendable {
    public let verdict: String
    public let reason: String
    /// For `unsaved` and `kept`: whether "delete anyway" can act on it, which
    /// is everything except what git itself refuses (a lock, submodules).
    public var anyway: Bool? = nil
    /// Whether this verdict saw the folder's local files. Only a full measure
    /// scans them, so a quick refresh cannot see a folder of unrecognised
    /// files and would call it safe.
    public var checked: Bool? = nil

    public init(verdict: String, reason: String, anyway: Bool? = nil, checked: Bool? = nil) {
        self.verdict = verdict
        self.reason = reason
        self.anyway = anyway
        self.checked = checked
    }

    enum CodingKeys: String, CodingKey { case verdict, reason, anyway, checked }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        verdict = try c.decodeIfPresent(String.self, forKey: .verdict) ?? "kept"
        reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
        anyway = try c.decodeIfPresent(Bool.self, forKey: .anyway)
        checked = try c.decodeIfPresent(Bool.self, forKey: .checked)
    }

    /// The verdict to show after a refresh. An unchecked "safe" or "in
    /// progress" cannot overrule a checked "kept": it never looked at what
    /// kept it. Everything else the fresh verdict knows better, because
    /// commits, edits and PRs are read on every refresh.
    public static func carried(_ fresh: FolderInfo?, over previous: FolderInfo?) -> FolderInfo? {
        guard let fresh, fresh.checked == false, let previous, previous.checked == true,
              previous.verdict == "kept", fresh.verdict == "safe" || fresh.verdict == "busy"
        else { return fresh }
        return previous
    }
}

public struct Worktree: Decodable, Sendable {
    public let repo: String
    /// Stable repository identity. Two unrelated repos may share a folder name.
    public let repoId: String?
    public let branch: String?
    public let status: String
    public let meaning: String
    public let path: String
    public let ahead: Int
    public let behind: Int
    public let dirty: Int
    /// Of `dirty`, deletions of tracked files. Git still has every one, so
    /// they are changes and not a risk. Absent from an older engine.
    public let deleted: Int?
    /// Uncommitted changes that removing this worktree would actually lose.
    public var wouldLose: Int { dirty - (deleted ?? 0) }
    /// Commits on no remote this machine knows of, whoever wrote them.
    public let unpushed: Int
    /// Of those, the ones written under this repo's own `user.email`. Absent
    /// from an older engine, which could not tell them apart.
    public let unpushedMine: Int?
    /// Your work that would not come back if this disk died. A review
    /// checkout's commits are a colleague's, and their copy is elsewhere.
    public var atRisk: Int { unpushedMine ?? unpushed }
    public let ageDays: Int
    /// Mutable so a counts-only refresh can keep the last measured figures:
    /// the engine reports -1 when it did not measure, and -1 is "unknown",
    /// not "gone".
    public var sizeKb: Int
    public var reclaimKb: Int
    public let lastCommit: Int
    public let base: String
    public let baseSource: String
    /// The repo's main working tree. `git worktree remove` refuses it, always.
    public let primary: Bool
    public var removal: RemovalInfo?
    /// The checkout of the base branch itself, which git refuses for the same
    /// reason. Defaulted rather than required: an older engine on disk beside
    /// a newer app must not fail to decode over one field.
    public var isBase: Bool = false
    public let pr: PRInfo?
    public let prActivity: PRInfo?
    public var linkedPR: PRInfo? { prActivity ?? pr }
    /// The subjects of the commits that exist only here, newest first, up to
    /// five. The count alone says something is at stake and not what, which
    /// left the only way of finding out being to open a terminal — the tool
    /// handing back the question it had just raised.
    public var soloLog: [String] = []
    /// Absent for a main checkout, and from an engine older than 0.11.
    public var folder: FolderInfo?
    public enum CodingKeys: String, CodingKey {
        case repo, branch, status, meaning, path, ahead, behind, dirty, deleted, unpushed, pr, base, primary, removal, folder
        case prActivity = "pr_activity"
        case repoId = "repo_id"
        case soloLog = "solo_log"
        case isBase = "is_base"
        case ageDays = "age_days"
        case sizeKb = "size_kb"
        case reclaimKb = "reclaim_kb"
        case lastCommit = "last_commit"
        case baseSource = "base_source"
        case unpushedMine = "unpushed_mine"
    }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        repo = try c.decodeIfPresent(String.self, forKey: .repo) ?? ""
        repoId = try c.decodeIfPresent(String.self, forKey: .repoId)
        branch = try c.decodeIfPresent(String.self, forKey: .branch)
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? "?"
        meaning = try c.decodeIfPresent(String.self, forKey: .meaning) ?? ""
        path = try c.decode(String.self, forKey: .path)
        ahead = try c.decodeIfPresent(Int.self, forKey: .ahead) ?? 0
        behind = try c.decodeIfPresent(Int.self, forKey: .behind) ?? 0
        dirty = try c.decodeIfPresent(Int.self, forKey: .dirty) ?? 0
        deleted = try c.decodeIfPresent(Int.self, forKey: .deleted)
        unpushed = try c.decodeIfPresent(Int.self, forKey: .unpushed) ?? 0
        unpushedMine = try c.decodeIfPresent(Int.self, forKey: .unpushedMine)
        ageDays = try c.decodeIfPresent(Int.self, forKey: .ageDays) ?? 0
        sizeKb = try c.decodeIfPresent(Int.self, forKey: .sizeKb) ?? -1
        reclaimKb = try c.decodeIfPresent(Int.self, forKey: .reclaimKb) ?? -1
        lastCommit = try c.decodeIfPresent(Int.self, forKey: .lastCommit) ?? 0
        base = try c.decodeIfPresent(String.self, forKey: .base) ?? "(none)"
        baseSource = try c.decodeIfPresent(String.self, forKey: .baseSource) ?? "unresolved"
        primary = try c.decodeIfPresent(Bool.self, forKey: .primary) ?? false
        removal = try c.decodeIfPresent(RemovalInfo.self, forKey: .removal)
        isBase = try c.decodeIfPresent(Bool.self, forKey: .isBase) ?? false
        pr = try c.decodeIfPresent(PRInfo.self, forKey: .pr)
        prActivity = try c.decodeIfPresent(PRInfo.self, forKey: .prActivity)
        soloLog = try c.decodeIfPresent([String].self, forKey: .soloLog) ?? []
        folder = try c.decodeIfPresent(FolderInfo.self, forKey: .folder)
    }
    public var name: String { branch ?? "Detached · " + URL(fileURLWithPath: path).lastPathComponent }
    public var removalReady: Bool { removal?.state == "ready" }
    public var removalBlocked: Bool { removal?.state == "blocked" }
    /// A merged PR held back only by uncommitted edits, which removal would
    /// save first. Not `removable`: the plain remove refuses it.
    public var removalDiscards: Bool { removal?.state == "discard" }
    public var removalFingerprint: String {
        "\(status)/\(base)/\(baseSource)/\(primary)/\(isBase)/\(dirty)/\(deleted ?? 0)/\(unpushed)/\(pr?.state ?? "")"
    }
}

public struct Face: Decodable, Sendable {
    public let mood: String
    public let meaning: String
    public let eyes: String
    public let tint: String
    public let bob: [Int]
    public let gauge: Int

    public init(mood: String, meaning: String, eyes: String, tint: String, bob: [Int], gauge: Int) {
        self.mood = mood; self.meaning = meaning; self.eyes = eyes
        self.tint = tint; self.bob = bob; self.gauge = gauge
    }

    enum CodingKeys: String, CodingKey { case mood, meaning, eyes, tint, bob, gauge }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        mood = try c.decodeIfPresent(String.self, forKey: .mood) ?? "calm"
        meaning = try c.decodeIfPresent(String.self, forKey: .meaning) ?? ""
        eyes = try c.decodeIfPresent(String.self, forKey: .eyes) ?? "open"
        tint = try c.decodeIfPresent(String.self, forKey: .tint) ?? "#3fb27f"
        bob = try c.decodeIfPresent([Int].self, forKey: .bob) ?? [0, 0, 1, 1]
        gauge = try c.decodeIfPresent(Int.self, forKey: .gauge) ?? 0
    }

    /// The engine's own proud face (mascot.py MOODS), worn for a moment after
    /// a cleanup the person just confirmed. Every other face is the engine's
    /// verdict on the disk; this one answers what they did.
    public static func cheer(freedKb: Int) -> Face {
        Face(mood: "proud", meaning: "Freed at least \(DiskSize.human(freedKb))", eyes: "open",
             tint: "#3fb27f", bob: [0, 0, 1, 1], gauge: 0)
    }
}

public struct Envelope: Decodable, Sendable {
    /// Mutable so a locally applied outcome can keep it consistent with
    /// `worktrees`. Grouping rows by status is arithmetic, not judgement —
    /// unlike the headline and the mood, which stay exactly as the engine
    /// decided them until the engine decides again.
    public var counts: [String: Int]
    public let reclaimKb: Int
    public let totalKb: Int
    public let measuredDisk: Bool
    public let notices: [String]
    /// The one sentence, derived from the mood by the engine. The header shows
    /// it verbatim rather than ranking the counts again: two rankings of one
    /// set of facts drift, and this one used to say "nothing wasted" under a
    /// face that said it was carrying dead weight.
    public let headline: String
    /// One fact each, coloured by what it means, aimed at the section that
    /// answers it. Never repeated in the headline or the inventory strip.
    public var insights: [Insight] = []
    public let face: Face
    public var worktrees: [Worktree]
    /// Nobody has said where the repositories are yet.
    ///
    /// A state, not a failure. The engine used to exit 2 here and the window
    /// rendered `wt-manager exited 2: not inside a git repository` in a card
    /// headed "error" — a first run reported as a fault, over the one question
    /// the tool can answer for itself.
    public var unconfigured: Bool = false
    /// Where the engine found repositories while it was answering it.
    public var candidates: [RootCandidate] = []
    /// Folders currently watched. Included so setup remains editable later.
    public var roots: [String] = []
    /// Folders that held worktrees and now hold nothing but `.DS_Store`.
    public var emptyLocations: [String] = []
    /// Where git's worktree list and the folders on disk disagree.
    public var leftovers: [Leftover] = []
    public var configPath: String = ""
    /// Set only by a partial pass: the worktrees whose sizes are new. Every
    /// other size in it is unmeasured, not zero.
    public var measuredPaths: [String]? = nil
    /// When the engine wrote it (epoch seconds; 0 from an engine too old to
    /// say). Lets a pushed envelope be told apart from an older one.
    public var generatedAt: Int = 0
    public enum CodingKeys: String, CodingKey {
        case counts, notices, face, worktrees, headline, insights
        case generatedAt = "generated_at"
        case unconfigured, candidates, roots
        case emptyLocations = "empty_locations"
        case leftovers
        case configPath = "config_path"
        case measuredPaths = "measured_paths"
        case reclaimKb = "reclaim_kb"
        case totalKb = "total_kb"
        case measuredDisk = "measured_disk"
    }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        counts = try c.decode([String: Int].self, forKey: .counts)
        reclaimKb = try c.decode(Int.self, forKey: .reclaimKb)
        totalKb = try c.decode(Int.self, forKey: .totalKb)
        measuredDisk = try c.decode(Bool.self, forKey: .measuredDisk)
        notices = try c.decode([String].self, forKey: .notices)
        headline = try c.decode(String.self, forKey: .headline)
        insights = try c.decodeIfPresent([Insight].self, forKey: .insights) ?? []
        face = try c.decode(Face.self, forKey: .face)
        worktrees = try c.decode([Worktree].self, forKey: .worktrees)
        unconfigured = try c.decodeIfPresent(Bool.self, forKey: .unconfigured) ?? false
        candidates = try c.decodeIfPresent([RootCandidate].self, forKey: .candidates) ?? []
        roots = try c.decodeIfPresent([String].self, forKey: .roots) ?? []
        emptyLocations = try c.decodeIfPresent([String].self, forKey: .emptyLocations) ?? []
        leftovers = try c.decodeIfPresent([Leftover].self, forKey: .leftovers) ?? []
        configPath = try c.decodeIfPresent(String.self, forKey: .configPath) ?? ""
        measuredPaths = try c.decodeIfPresent([String].self, forKey: .measuredPaths)
        generatedAt = (try? c.decodeIfPresent(Int.self, forKey: .generatedAt)) ?? 0
    }
}

/// What git and the disk disagree about: a worktree git lists with no folder
/// (`prunable`), a checkout whose registration git pruned (`unlinked`), a
/// folder holding only rebuildable output a removal left (`residue`), or
/// a folder where an agent keeps worktrees that git has no worktree for
/// (`orphan`).
public struct Leftover: Codable, Hashable, Identifiable, Sendable {
    public let kind: String
    public let repo: String
    public let path: String
    public let kb: Int
    public let main: String
    public let reason: String
    public var id: String { kind + ":" + path }
    enum CodingKeys: String, CodingKey { case kind, repo, path, kb, main, reason }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "orphan"
        repo = try c.decodeIfPresent(String.self, forKey: .repo) ?? ""
        path = try c.decode(String.self, forKey: .path)
        kb = try c.decodeIfPresent(Int.self, forKey: .kb) ?? 0
        main = try c.decodeIfPresent(String.self, forKey: .main) ?? ""
        reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
    }
}

/// A folder the engine found repositories in, and how many.
public struct RootCandidate: Decodable, Identifiable, Equatable, Sendable {
    public let root: String
    public let repos: Int
    public var id: String { root }
    /// `~/dev`, because the absolute path is the machine's business and the
    /// person reading it already knows where home is.
    public var display: String {
        let home = NSHomeDirectory()
        return root.hasPrefix(home) ? "~" + root.dropFirst(home.count) : root
    }
}

public struct Insight: Decodable, Identifiable, Sendable {
    public let id: String
    public let label: String
    public let tint: String
    public let target: String
    public let value: Int
    /// True when this window has nowhere else that carries the same number.
    /// The window has a sidebar, so most of these are already on screen as a
    /// count beside their section; the header shows only the ones that are not.
    public var solo: Bool = false
    public enum CodingKeys: String, CodingKey { case id, label, tint, target, value, solo }
    public init(from d: Decoder) throws {
        let c = try d.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        label = try c.decode(String.self, forKey: .label)
        tint = try c.decode(String.self, forKey: .tint)
        target = try c.decode(String.self, forKey: .target)
        value = try c.decode(Int.self, forKey: .value)
        solo = try c.decodeIfPresent(Bool.self, forKey: .solo) ?? false
    }
}
