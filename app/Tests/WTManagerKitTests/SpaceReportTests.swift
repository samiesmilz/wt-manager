import XCTest
@testable import WTManagerKit

final class SpaceReportTests: XCTestCase {
    private let json = #"""
    {"at":1,"when":"x","disk":{"size":995000000000,"free":115000000000,"used":1},
     "rows":[
      {"name":"Docker","bytes":125000000000,"kind":"look","note":"n","how":"","shared":false,"unfinished":[],"older":[],
       "paths":["/d"],"shown_parts":[{"name":"images","bytes":90000000000},{"name":"tiny","bytes":5}]},
      {"name":"pnpm store","bytes":12000000000,"kind":"clear","note":"n","how":"pnpm store prune","shared":true,
       "unfinished":["/a"],"older":["/b"],"paths":[],"shown_parts":[]},
      {"name":"Small cache","bytes":5000,"kind":"clear"}],
     "inside":[{"name":"Docker build cache","bytes":21000000000,"kind":"clear","how":"docker builder prune"}],
     "problems":[],
     "previous":{"when":"31 Dec 19:18","free_change":-4200000000,
                 "changes":[{"name":"Docker","bytes":568000000,"parts":[{"name":"images","bytes":310000000}]}]}}
    """#

    func testDecodesAndSortsWhatTheEngineSends() throws {
        let r = try JSONDecoder().decode(SpaceReport.self, from: Data(json.utf8))
        XCTAssertEqual(r.biggest.map(\.name), ["Docker", "pnpm store"])
        XCTAssertEqual(r.clearable.map(\.name), ["Docker build cache", "pnpm store"])
        XCTAssertEqual(r.clearableBytes, 33_000_000_000)
        XCTAssertEqual(r.rows[0].partsLine, "images 90 GB")
        XCTAssertEqual(r.rows[1].label, "≥ 12 GB*")
        XCTAssertTrue(r.usedEarlierSizes)
        XCTAssertEqual(SpaceReport.signed(try XCTUnwrap(r.previous?.freeChange)), "−4.2 GB")
    }

    func testNoReportYetIsNilNotAnError() throws {
        XCTAssertNil(try JSONDecoder().decode(SpaceReport?.self, from: Data("null\n".utf8)))
    }

    func testFreedSoFarCountsOnlyWhatCameBack() {
        var h = CleanupHistory()
        XCTAssertTrue(h.reward(id: UUID(), done: true, completed: 1, freedKb: 1000, backKb: 400))
        XCTAssertEqual(h.returnedKb, 400)
        XCTAssertEqual(h.reclaimedKb, 1000)
    }

    func testHistorySavedByAnOlderVersionStillLoads() throws {
        let old = #"{"reclaimedKb":5,"cleanups":1,"rewarded":[]}"#
        XCTAssertEqual(try JSONDecoder().decode(CleanupHistory.self, from: Data(old.utf8)).returnedKb, 0)
    }
}
