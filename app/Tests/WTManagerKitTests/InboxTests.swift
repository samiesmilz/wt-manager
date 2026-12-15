import XCTest
@testable import WTManagerKit

final class InboxTests: XCTestCase {
    private func decode(_ json: String) throws -> Inbox {
        try JSONDecoder().decode(Inbox.self, from: Data(json.utf8))
    }

    func testDecodesEngineShapeAndPicksHero() throws {
        let box = try decode("""
        {"version":1,"generated_at":1,"count":3,"needs_you":2,"top_rank":1,"engine":true,
         "items":[
          {"rank":1,"group":"Agents waiting for you","kind":"agent.waiting","key":"agent:r1:waiting:5",
           "title":"Which port?","detail":"claude · acme-web","at":5,
           "action":{"label":"Answer","argv":["ws","agent","reply","r1","…"],"command":"ws agent reply r1 …"},
           "run_id":"r1","task_id":"acme-web","tool":"claude","state":"waiting","replyable":true,
           "question":"Which port?","cost":"$0.07"},
          {"rank":3,"group":"Your PRs need work","kind":"pr.broken","key":"pr:acme/web#4",
           "title":"CI failing","detail":"acme/web","at":3,
           "action":{"label":"Open PR","argv":["open","https://example.com/acme/web/pull/4"],"command":"open …"},
           "url":"https://example.com/acme/web/pull/4","path":"/tmp/acme-web"},
          {"rank":8,"group":"Stale","kind":"server.stale","key":"server:t:1","title":"Server up",
           "detail":"","at":1,"action":{"label":"Finish the task","argv":null,"command":""}}
         ]}
        """)
        XCTAssertEqual(box.items.count, 3)
        XCTAssertEqual(box.needsYou, 2)
        XCTAssertTrue(box.engine)
        XCTAssertEqual(box.hero?.runId, "r1")
        XCTAssertEqual(box.hero?.question, "Which port?")
        XCTAssertEqual(box.groups.map(\.name), ["Your PRs need work", "Stale"])
        XCTAssertNil(box.items[2].action.argv)
        XCTAssertEqual(box.items[1].url, "https://example.com/acme/web/pull/4")
    }

    func testObserveOnlyWaitingIsNotHero() throws {
        let box = try decode("""
        {"items":[{"rank":1,"group":"Agents waiting for you","kind":"agent.waiting","key":"k",
          "title":"t","run_id":"r","replyable":false}]}
        """)
        XCTAssertNil(box.hero)
        XCTAssertEqual(box.groups.first?.items.count, 1)
        // needs_you missing: counted from ranks.
        XCTAssertEqual(box.needsYou, 1)
    }

    func testOneUnreadableItemDoesNotSinkTheRest() throws {
        let box = try decode("""
        {"needs_you":0,"items":[{"title":"no key"},{"key":"ok","rank":6,"group":"Safe"}]}
        """)
        XCTAssertEqual(box.items.map(\.key), ["ok"])
        XCTAssertEqual(box.items[0].action.label, "")
    }

    func testEmpty() throws {
        let box = try decode("{}")
        XCTAssertTrue(box.items.isEmpty)
        XCTAssertNil(box.hero)
        XCTAssertEqual(box.needsYou, 0)
    }

    // MARK: mood

    private func face(_ mood: String, gauge: Int = 2) -> Face {
        Face(mood: mood, meaning: "", eyes: "open", tint: "#3fb27f", bob: [0], gauge: gauge)
    }
    private func box(_ items: [(Int, String, String?)]) throws -> Inbox {
        let rows = items.enumerated().map { n, i in
            "{\"key\":\"k\(n)\",\"rank\":\(i.0),\"kind\":\"\(i.1)\"" +
                (i.2.map { ",\"tool\":\"\($0)\"" } ?? "") + "}"
        }
        return try decode("{\"items\":[" + rows.joined(separator: ",") + "]}")
    }

    func testAgentWaitingOverridesAProudFace() throws {
        let m = try XCTUnwrap(InboxMood.from(try box([(1, "agent.waiting", "claude")]), over: face("proud")))
        XCTAssertEqual(m.mood, "alarmed")
        XCTAssertEqual(m.headline, "Claude Code is waiting for you")
        let f = m.face(over: face("proud", gauge: 2))
        XCTAssertEqual(f.eyes, "wide")
        XCTAssertEqual(f.tint, "#e0604c")
        XCTAssertEqual(f.gauge, 2, "the disk gauge stays the engine's")
    }

    func testCountsAndLesserRanks() throws {
        let two = try box([(1, "agent.waiting", "claude"), (1, "agent.waiting", "codex")])
        XCTAssertEqual(InboxMood.from(two, over: nil)?.headline, "2 agents are waiting for you")
        let broken = try box([(3, "pr.broken", nil), (5, "agent.finished", "claude")])
        XCTAssertEqual(InboxMood.from(broken, over: face("calm"))?.mood, "alarmed")
        XCTAssertEqual(InboxMood.from(broken, over: face("calm"))?.headline, "2 things need you")
        let finished = try box([(5, "agent.finished", "claude")])
        XCTAssertEqual(InboxMood.from(finished, over: face("burdened"))?.mood, "nudging")
        XCTAssertEqual(InboxMood.from(finished, over: face("burdened"))?.headline, "One thing needs you")
    }

    func testEngineKeepsAStrongerMoodAndQuietInboxChangesNothing() throws {
        let finished = try box([(5, "agent.finished", "claude")])
        XCTAssertNil(InboxMood.from(finished, over: face("lost")))
        XCTAssertNil(InboxMood.from(finished, over: face("alarmed")))
        XCTAssertNil(InboxMood.from(try box([(6, "folder.safe", nil), (8, "server.stale", nil)]), over: face("proud")))
        XCTAssertNil(InboxMood.from(.empty, over: face("proud")))
        // An agent waiting outranks an engine that cannot read something.
        XCTAssertEqual(InboxMood.from(try box([(1, "agent.waiting", nil)]), over: face("lost"))?.headline,
                       "An agent is waiting for you")
    }
}
