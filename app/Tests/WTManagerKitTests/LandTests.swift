import XCTest
@testable import WTManagerKit

final class LandTests: XCTestCase {
    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JSONDecoder().decode(type, from: Data(json.utf8))
    }

    private let ready = """
    {"number":41,"url":"https://github.com/acme/web/pull/41","state":"OPEN","draft":false,
     "title":"demo","head":"3f2c9a1b7d4e5f60718293a4b5c6d7e8f9012345","base":"main",
     "checks":"endemic","failing":["e2e"],"distinct_failing":[],"endemic":["e2e"],"pending":[],
     "passed":2,"review":"APPROVED","mergeable":"MERGEABLE","merge_state":"CLEAN",
     "blockers":[],"waiting":false,"ready":true,"local_head":"3f2c9a1b","checked_at":1,
     "task":"demo","path":"/tmp/web-demo"}
    """

    func testReadyStatusFromChecks() throws {
        let s = try decode(LandStatus.self, ready)
        XCTAssertTrue(s.canMerge)
        XCTAssertFalse(s.canOpenPR)
        XCTAssertEqual(s.line, "PR #41 open · checks passing apart from 1 failing repo-wide · approved · ready to merge")
    }

    func testBlockedStatusNeverMerges() throws {
        let s = try decode(LandStatus.self, """
        {"number":41,"state":"OPEN","head":"abc","checks":"failing","distinct_failing":["unit"],
         "review":"REVIEW_REQUIRED","blockers":["failing: unit","review required"],"ready":false}
        """)
        XCTAssertFalse(s.canMerge)
        XCTAssertEqual(s.line, "PR #41 open · failing: unit · review required")
    }

    func testNoPRYet() throws {
        let pushed = try decode(LandStatus.self, """
        {"task":"demo","path":"/tmp/web-demo","number":null,"no_pr":true,"on_remote":true,"unpushed":0}
        """)
        XCTAssertTrue(pushed.canOpenPR)
        XCTAssertFalse(pushed.canMerge)
        XCTAssertEqual(pushed.line, "No PR yet")
        let local = try decode(LandStatus.self, """
        {"number":null,"no_pr":true,"on_remote":false,"unpushed":null}
        """)
        XCTAssertFalse(local.canOpenPR)
        XCTAssertEqual(local.line, "No PR yet · push the branch first")
    }

    func testOldEngineDecodesToNothingMergeable() throws {
        let s = try decode(LandStatus.self, "{}")
        XCTAssertTrue(s.noPR)
        XCTAssertFalse(s.canMerge)
        XCTAssertFalse(s.canOpenPR)
    }

    func testMergePlanCommitsOnlyTheShownHead() throws {
        let plan = try decode(MergePlan.self, """
        {"status":"dry_run","method":"squash","allowed":["merge","squash"],"checks":\(ready),
         "command":["gh","pr","merge","41","--squash","--match-head-commit","3f2c"],"task":"demo"}
        """)
        XCTAssertTrue(plan.confirmable)
        XCTAssertEqual(plan.shortHead, "3f2c9a1b7d4e")
        XCTAssertEqual(plan.commitArguments(path: "/tmp/web-demo"),
                       ["--json", "task", "merge", "/tmp/web-demo", "--yes",
                        "--sha", "3f2c9a1b7d4e5f60718293a4b5c6d7e8f9012345", "--squash"])
    }

    func testRefusedPlanHasNoCommit() throws {
        let plan = try decode(MergePlan.self, """
        {"status":"refused","reason":"not merging: review required","task":"demo"}
        """)
        XCTAssertFalse(plan.confirmable)
        XCTAssertNil(plan.commitArguments(path: "/x"))
        XCTAssertEqual(plan.reason, "not merging: review required")
    }

    func testPRDraft() throws {
        let d = try decode(PRDraft.self, """
        {"status":"dry_run","task":"demo","draft":{"title":"demo","body":"## Commits\\n\\n- Add it\\n",
         "base":"main","head":"feat/demo","draft":false,"agent_summary":null,"commits":["Add it"],
         "issue":null}}
        """)
        XCTAssertEqual(d.status, "dry_run")
        XCTAssertEqual(d.title, "demo")
        XCTAssertEqual(d.head, "feat/demo")
        XCTAssertTrue(d.body.contains("- Add it"))
        let opened = try decode(PRDraft.self, """
        {"status":"opened","pr":{"number":1,"url":"https://github.com/acme/web/pull/1"}}
        """)
        XCTAssertEqual(opened.url, "https://github.com/acme/web/pull/1")
    }

    func testPRChangedEvent() throws {
        let e = try decode(PRChanged.self, """
        {"task_id":"demo","path":"/tmp/web-demo","number":41,"url":"u","state":"OPEN","pr":\(ready)}
        """)
        XCTAssertEqual(e.path, "/tmp/web-demo")
        XCTAssertEqual(e.status?.canMerge, true)
    }
}
