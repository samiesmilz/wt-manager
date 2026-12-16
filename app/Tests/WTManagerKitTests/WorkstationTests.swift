import XCTest
@testable import WTManagerKit

final class WorkstationTests: XCTestCase {
    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JSONDecoder().decode(type, from: Data(json.utf8))
    }

    // `ws --json task ls --all`, trimmed to what matters, fictional data.
    private let tasksJSON = """
    [{"id":"checkout-v2","title":"Checkout v2: saved cards","kind":"feature","repo":"storefront",
      "branch":"feat/checkout-saved-cards","worktree_path":"/w/storefront-wt/checkout","state":"active",
      "base":"origin/main","port":3101,"server":"running","session_alive":true,
      "session_windows":[{"name":"shell","command":"zsh","dead":false},{"name":"agent","command":"claude","dead":false},
                         {"name":"old","command":"","dead":true}],
      "log_path":"/l/checkout.log","pr_number":431,"pr_url":"https://github.com/acme/storefront/pull/431",
      "pr_state":"OPEN","pr":{"number":431,"state":"OPEN","checks":"failing","distinct_failing":["e2e"],
      "head":"abc","review":"REVIEW_REQUIRED","blockers":["failing: e2e"]},"created_at":10,"updated_at":50},
     {"id":"orders-index","title":"Orders table: add index","kind":"fix","repo":"storefront","branch":"fix/orders",
      "worktree_path":"/w/o","state":"active","base":"origin/main","pr":{},"created_at":5,"updated_at":40},
     {"id":"review-812","title":"Review: rate limiter","kind":"review","repo":"api","branch":"rate-limit",
      "worktree_path":"/w/r","state":"active","pr":{},"updated_at":30},
     {"id":"sso-fix","title":"Fix SSO redirect","kind":"fix","repo":"harbor","branch":"fix/sso","state":"active",
      "pr_state":"MERGED","pr":{},"updated_at":20},
     {"id":"old","title":"","kind":"spike","repo":"harbor","branch":"spike/x","state":"done","pr":{},"updated_at":1}]
    """

    private let agentsJSON = """
    {"runs":[{"id":"claude-1","tool":"claude","task_id":"checkout-v2","state":"waiting","launched":1,
              "message":"Which token store?","replyable":true,"cost_text":"$0.42","window":"agent",
              "started_at":1000,"updated_at":1700},
             {"id":"claude-0","tool":"claude","task_id":"checkout-v2","state":"exited","launched":1,
              "started_at":500,"ended_at":900,"replyable":true,"cost_text":"$0.10"},
             {"id":"codex-1","tool":"codex","task_id":"orders-index","state":"failed","exit_status":1,
              "launched":0,"cost_text":"cost unknown","started_at":200}],
     "busy":1,"queued":0,"caps":{}}
    """

    private func fixtures() throws -> ([TaskRow], [AgentRun]) {
        (try decode([TaskRow].self, tasksJSON), try decode(AgentList.self, agentsJSON).runs)
    }

    // MARK: decoding

    func testTaskRowsDecodeWhatTheEngineSends() throws {
        let (tasks, _) = try fixtures()
        let t = tasks[0]
        XCTAssertEqual(t.name, "Checkout v2: saved cards")
        XCTAssertEqual(t.port, 3101)
        XCTAssertEqual(t.liveWindows.map(\.name), ["shell", "agent"])
        XCTAssertEqual(t.pr?.distinctFailing, ["e2e"])
        XCTAssertNil(tasks[1].pr, "an empty pr object is never read, not a PR")
        XCTAssertEqual(tasks[4].name, "spike/x")
        XCTAssertTrue(tasks[4].isDone)
    }

    func testEverythingDecodesWithDefaults() throws {
        let t = try decode(TaskRow.self, "{}")
        XCTAssertEqual(t.state, "active")
        XCTAssertEqual(t.kind, "feature")
        XCTAssertNil(t.port)
        XCTAssertNil(t.pr)
        XCTAssertEqual(t.windows, [])
        let older = try decode(TaskRow.self, #"{"id":"a","session_windows":["shell","server"]}"#)
        XCTAssertEqual(older.windows.map(\.name), ["shell", "server"])
        let r = try decode(AgentRun.self, "{}")
        XCTAssertEqual(r.costText, "cost unknown")
        XCTAssertFalse(r.canStop)
        XCTAssertEqual(try decode(AgentList.self, "{}").runs, [])
        XCTAssertEqual(try decode(TaskTimeline.self, "{}").events, [])
        let d = try decode(TaskDiff.self, "{}")
        XCTAssertEqual(d.files.count, 0)
        XCTAssertNil(d.file)
    }

    func testAgentRunsReadSqliteBooleansAndElapsed() throws {
        let (_, runs) = try fixtures()
        XCTAssertTrue(runs[0].launched)
        XCTAssertTrue(runs[0].canStop)
        XCTAssertTrue(runs[0].canReply)
        XCTAssertFalse(runs[2].canStop, "observe-only runs are never stopped from here")
        XCTAssertEqual(runs[0].elapsed(now: 1000 + 12 * 60), "12 min")
        XCTAssertEqual(runs[1].elapsed(now: 99_999), "6 min", "an ended run's time is fixed")
        XCTAssertEqual(AgentRun.duration(112 * 60), "1 h 52 m")
        XCTAssertEqual(AgentRun.duration(10), "under a minute")
    }

    func testTimelineAndDiffDecode() throws {
        let tl = try decode(TaskTimeline.self, """
        {"task":"a","events":[{"id":3,"task_id":"a","at":5,"kind":"pr.merged","data":{},"text":"PR #7 merged by squash"},
                              {"id":2,"at":4,"kind":"agent.new"}]}
        """)
        XCTAssertEqual(tl.events.map(\.text), ["PR #7 merged by squash", "agent.new"])
        let d = try decode(TaskDiff.self, """
        {"task":"a","base_ref":"origin/main","ahead":2,"behind":1,"error":"",
         "commits":[{"sha":"abc","at":1,"subject":"Add app"}],
         "files":[{"path":"app.js","status":"A","added":2,"removed":0,"uncommitted":false,"binary":false},
                  {"path":"logo.png","status":"M","added":null,"removed":null,"uncommitted":true,"binary":true},
                  {"path":"new.txt","status":"?","added":3,"removed":0,"uncommitted":true,"binary":false}]}
        """)
        XCTAssertEqual(d.summary, "vs origin/main · 2 ahead, 1 behind · 3 files · 2 uncommitted")
        XCTAssertEqual(d.files.map(\.delta), ["+2 −0", "binary", "+3 −0"])
        XCTAssertEqual(d.files.map(\.statusWord), ["added", "modified", "untracked"])
        XCTAssertEqual(TaskDiff.arguments(task: "a", file: "x y"), ["--json", "task", "diff", "a", "--file", "x y"])
        let broken = try decode(TaskDiff.self, #"{"error":"the task's folder is gone"}"#)
        XCTAssertEqual(broken.summary, "the task's folder is gone")
    }

    // MARK: grouping

    func testStatusAndGlyphs() throws {
        let (tasks, runs) = try fixtures()
        let s = tasks.map { TaskBoard.status($0, runs: runs) }
        XCTAssertEqual(s, [.waiting, .failed, .review, .merged, .done])
        XCTAssertEqual(s.map(\.glyph), ["?", "!", "◐", "✓", "✓"])
        XCTAssertEqual(TaskStatus.working.glyph, "●")
        let working = [AgentRun(id: "x", taskId: "orders-index", state: "working", startedAt: 300)]
        XCTAssertEqual(TaskBoard.status(tasks[1], runs: working + runs), .working, "a live run outranks an old failure")
        let finished = [AgentRun(id: "y", taskId: "orders-index", state: "done", startedAt: 300)]
        XCTAssertEqual(TaskBoard.status(tasks[1], runs: finished + runs), .finished, "the newest run decides")
    }

    func testSectionsGroupAndOrder() throws {
        let (tasks, runs) = try fixtures()
        let sections = TaskBoard.sections(tasks, runs: runs)
        XCTAssertEqual(sections.map(\.title), ["In progress", "Reviewing", "Done"])
        XCTAssertEqual(sections[0].cards.map(\.id), ["checkout-v2", "orders-index"])
        XCTAssertEqual(sections[1].cards.map(\.id), ["review-812"])
        XCTAssertEqual(sections[2].cards.map(\.id), ["sso-fix", "old"])
        XCTAssertEqual(TaskBoard.sections(tasks, runs: runs, doneLimit: 1).last?.cards.count, 1)
        XCTAssertEqual(TaskBoard.sections([], runs: []).count, 0, "empty groups are not drawn")
    }

    // MARK: header and inspector

    func testFocusHeaderLine() throws {
        let (tasks, _) = try fixtures()
        XCTAssertEqual(FocusHeader.line(tasks[0], land: nil),
                       "feat/checkout-saved-cards · storefront · PR #431 ● checks failing")
        XCTAssertEqual(FocusHeader.line(tasks[1], land: nil), "fix/orders · storefront")
        XCTAssertEqual(FocusHeader.line(TaskRow(id: "x"), land: nil), "detached")
    }

    func testInspectorFieldsAndTheVerdictVerbatim() throws {
        let (tasks, _) = try fixtures()
        let w = try decode(Worktree.self, """
        {"repo":"storefront","branch":"feat/checkout-saved-cards","status":"active","meaning":"in progress",
         "path":"/w/storefront-wt/checkout","ahead":2,"behind":3,"dirty":1,"deleted":0,"unpushed":0,"age_days":1,
         "size_kb":1468006,"reclaim_kb":737280,"last_commit":1,"base":"origin/main","base_source":"origin/HEAD",
         "primary":false,"pr":null,
         "folder":{"verdict":"busy","reason":"pushed since your review of PR #431"}}
        """)
        let env = try decode([EnvFolder].self, #"[{"folder":"","present":[".env.local"],"missing":[]}]"#)
        let facts = InspectorFacts.make(task: tasks[0], worktree: w, land: nil, env: env, diff: nil)
        let byLabel = Dictionary(uniqueKeysWithValues: facts.map { ($0.label, $0) })
        XCTAssertEqual(byLabel["Branch"]?.value, "feat/checkout-saved-cards")
        XCTAssertEqual(byLabel["Base"]?.value, "origin/main · 3 behind · 2 ahead")
        XCTAssertEqual(byLabel["Base"]?.tone, .risk)
        XCTAssertEqual(byLabel["PR"]?.value, "#431 · open")
        XCTAssertEqual(byLabel["Checks"]?.value, "failing")
        XCTAssertEqual(byLabel["Port"]?.value, ":3101 · serving")
        XCTAssertEqual(byLabel["Env"]?.value, "✓ .env.local")
        XCTAssertEqual(byLabel["Disk"]?.value, DiskSize.human(1468006) + " · " + DiskSize.human(737280) + " rebuildable")
        XCTAssertEqual(byLabel["Edits"]?.value, "1 uncommitted")
        let v = try XCTUnwrap(InspectorFacts.verdict(w))
        XCTAssertEqual(v.verdict, "busy")
        XCTAssertEqual(v.reason, "pushed since your review of PR #431")
    }

    func testInspectorSaysUnknownRatherThanGuessing() throws {
        let t = TaskRow(id: "x", branch: "b")
        let facts = InspectorFacts.make(task: t, worktree: nil, land: nil, env: nil, diff: nil)
        let byLabel = Dictionary(uniqueKeysWithValues: facts.map { ($0.label, $0.value) })
        XCTAssertEqual(byLabel["Base"], "unknown")
        XCTAssertEqual(byLabel["PR"], "none yet")
        XCTAssertEqual(byLabel["Port"], "none")
        XCTAssertEqual(byLabel["Env"], "unknown")
        XCTAssertEqual(byLabel["Disk"], "not measured yet")
        XCTAssertNil(InspectorFacts.verdict(nil))
        let missing = try decode([EnvFolder].self, #"[{"folder":"apps/web","present":[],"missing":[".env"]}]"#)
        XCTAssertEqual(InspectorFacts.envFact(missing).value, "✗ missing apps/web/.env")
        XCTAssertEqual(InspectorFacts.envFact([]).value, "no env files")
        XCTAssertEqual(InspectorFacts.baseLine("main", ahead: 0, behind: 0), "main · even")
    }

    // MARK: ⌘K

    private func paletteItems() throws -> [PaletteItem] {
        let (tasks, runs) = try fixtures()
        let inbox = try decode(Inbox.self, """
        {"needs_you":1,"engine":true,"items":[
          {"rank":4,"group":"Reviews","kind":"review.requested","key":"review:api:812:new",
           "title":"Review PR #812: Rate limiter rewrite","detail":"rate-limit · by dana","at":1,
           "action":{"label":"Review","argv":["open","https://github.com/acme/api/pull/812/files"],"command":"open …"},
           "path":"/w/r","url":"https://github.com/acme/api/pull/812"},
          {"rank":6,"group":"Can go","kind":"folder.safe","key":"safe:/w/a","title":"Can go: a","detail":"",
           "at":1,"action":{"label":"Clean up","argv":["ws","reap"],"command":"ws reap"},"path":"/w/a"},
          {"rank":6,"group":"Can go","kind":"folder.safe","key":"safe:/w/b","title":"Can go: b","detail":"",
           "at":1,"action":{"label":"Clean up","argv":["ws","reap"],"command":"ws reap"},"path":"/w/b"}]}
        """)
        let running = try decode(RunningEnvelope.self, """
        {"worktrees":[{"path":"/w/storefront-wt/checkout","name":"checkout","repo":"storefront","branch":"feat/x",
          "primary":false,"base":"origin/main","env":[],
          "servers":[{"pid":4101,"command":"node","started":"Fri","ports":[3001],"cwd":"/w","folder":"","stoppable":true}]}],
         "other":[]}
        """)
        return PaletteIndex.build(tasks: tasks, runs: runs, inbox: inbox.items,
                                  running: running.worktrees, repos: ["storefront", "api"])
    }

    func testFuzzyMatchesWordsInAnyFieldAndRejectsMissingOnes() {
        XCTAssertNotNil(Fuzzy.score("chk", title: "checkout"))
        XCTAssertNil(Fuzzy.score("zzz", title: "checkout"))
        XCTAssertNil(Fuzzy.score("stop 9999", title: "Stop server :3001"), "every word must match")
        XCTAssertEqual(Fuzzy.score("", title: "anything"), 0)
        let whole = Fuzzy.score("land", title: "Land checkout")!
        let inside = Fuzzy.score("and", title: "Land checkout")!
        let scattered = Fuzzy.score("lnd", title: "Land checkout")!
        XCTAssertGreaterThan(whole, inside)
        XCTAssertGreaterThan(inside, scattered)
        XCTAssertGreaterThan(Fuzzy.score("checkout", title: "Checkout v2")!,
                             Fuzzy.score("checkout", title: "Orders", rest: "checkout")!, "the title counts more")
    }

    func testTheDocsExamplesLandOnTheRightEntry() throws {
        let items = try paletteItems()
        func top(_ q: String) -> PaletteItem? { PaletteIndex.results(q, items).first }
        XCTAssertEqual(top("stop 3001")?.command, .stopServer(pid: 4101, started: "Fri"))
        XCTAssertEqual(top("review 812")?.id, "inbox:review:api:812:new")
        XCTAssertEqual(top("clean safe")?.command, .cleanUp(paths: ["/w/a", "/w/b"]))
        XCTAssertEqual(top("land checkout")?.command, .land(task: "checkout-v2"))
        XCTAssertEqual(top("new task Fix the footer")?.command, .newTask("Fix the footer"))
        XCTAssertEqual(top("checkout")?.kind, .task, "a task outranks its own actions on a tie")
        XCTAssertEqual(top("storefront")?.command, .openRepo("storefront"), "a repo's exact name finds the repo")
        XCTAssertTrue(PaletteIndex.results("storefront", items).contains { $0.command == .openTask("checkout-v2") })
        XCTAssertTrue(PaletteIndex.results("", items, tasksOnly: true).allSatisfy { $0.kind == .task })
        XCTAssertEqual(PaletteIndex.results("", items, tasksOnly: true).count, 5)
    }

    func testOnlyLiveLaunchedAgentsAndStoppableServersAreOffered() throws {
        let items = try paletteItems()
        XCTAssertTrue(items.contains { $0.command == .stopAgent(run: "claude-1") })
        XCTAssertFalse(items.contains { $0.command == .stopAgent(run: "codex-1") }, "observe-only")
        XCTAssertFalse(items.contains { $0.command == .stopAgent(run: "claude-0") }, "an exited run")
        XCTAssertFalse(items.contains { $0.command == .land(task: "old") }, "a done task is not landed again")
    }

    func testOutwardAndDestructiveActionsAlwaysConfirm() {
        let confirmed: [PaletteCommand] = [
            .stopServer(pid: 1, started: "x"), .stopAgent(run: "r"), .push(path: "/p"), .createPR(path: "/p"),
            .merge(path: "/p"), .land(task: "t"), .cleanUp(paths: ["/p"]), .newTask("t"),
        ]
        XCTAssertTrue(confirmed.allSatisfy(\.needsConfirmation))
        let direct: [PaletteCommand] = [
            .openTask("t"), .openTab(task: "t", tab: .diff), .page("inbox"), .openRepo("r"),
            .openTerminal(task: "t"), .inbox(key: "k"), .refresh,
        ]
        XCTAssertFalse(direct.contains(where: \.needsConfirmation))
        XCTAssertEqual(PaletteCommand.merge(path: "/p").verb, "ws task merge")
        XCTAssertEqual(PaletteCommand.cleanUp(paths: []).verb, "ws reap --folders")
    }

    func testNewTaskTitleParsing() {
        XCTAssertEqual(PaletteIndex.newTaskTitle("new task  Fix login "), "Fix login")
        XCTAssertEqual(PaletteIndex.newTaskTitle("New dark mode"), "dark mode")
        XCTAssertNil(PaletteIndex.newTaskTitle("new task "))
        XCTAssertNil(PaletteIndex.newTaskTitle("newsletter"))
    }

    // MARK: confirm plans

    func testStopPlanIsConfirmableOnlyWhenTheEngineSaysSo() throws {
        let plan = try decode(AgentStopPlan.self, """
        {"run":"claude-1","tool":"claude","pid":4242,"command":"claude","window":"ws-checkout:agent",
         "uncommitted":3,"state":"waiting","status":"confirm"}
        """)
        XCTAssertTrue(plan.confirmable)
        XCTAssertEqual(plan.commitArguments(), ["--json", "agent", "stop", "claude-1", "--yes"])
        XCTAssertEqual(plan.sentence, "Stops claude (claude, pid 4242) in ws-checkout:agent, now waiting. 3 uncommitted changes in its folder stay where they are.")
        let refused = try decode(AgentStopPlan.self, #"{"run":"x","status":"refused","reason":"observe-only"}"#)
        XCTAssertFalse(refused.confirmable)
        XCTAssertFalse(try decode(AgentStopPlan.self, "{}").confirmable)
        XCTAssertEqual(plan.outcome(refused), "Not stopped: observe-only")
    }

    func testStoppingAQueuedAgentIsConfirmedAsAQueueRemoval() throws {
        let plan = try decode(AgentStopPlan.self, """
        {"run":"q1","tool":"claude","pid":null,"command":"","window":"","uncommitted":0,
         "state":"queued","status":"confirm"}
        """)
        XCTAssertTrue(plan.confirmable)
        XCTAssertEqual(plan.title, "Take claude off the queue?")
        XCTAssertEqual(plan.button, "Remove from queue")
        XCTAssertFalse(plan.sentence.contains("pid"))
        // A run that started while the sheet was open must not be stopped.
        XCTAssertEqual(plan.commitArguments(), ["--json", "agent", "stop", "q1", "--yes", "--if-queued"])
        XCTAssertEqual(plan.outcome(try decode(AgentStopPlan.self, #"{"run":"q1","status":"cancelled"}"#)),
                       "claude taken off the queue.")
    }

    func testNewTaskPlanDecodesTheDryRun() throws {
        let p = try decode(NewTaskPlan.self, """
        {"dry_run":true,"plan":{"title":"Fix footer","kind":"feature","repo":"storefront","base":"origin/main",
         "branch":"feat/fix-footer","worktree":"/w/storefront-wt/fix-footer","install":["pnpm install"],
         "env":[".env.local"],"env_missing":[]}}
        """)
        XCTAssertEqual(p.branch, "feat/fix-footer")
        XCTAssertEqual(p.install, ["pnpm install"])
        XCTAssertEqual(NewTaskPlan.previewArguments(title: "Fix footer", repo: "/w/storefront").suffix(3),
                       ["--repo", "/w/storefront", "--dry-run"])
        XCTAssertFalse(NewTaskPlan.commitArguments(title: "t", repo: "/r").contains("--dry-run"))
    }
}
