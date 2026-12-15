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
}
