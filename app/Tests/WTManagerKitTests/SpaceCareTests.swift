import XCTest
@testable import WTManagerKit

final class SpaceCareTests: XCTestCase {
    private let gb = 1_000_000_000
    private let size = 1000 * 1_000_000_000

    private func items() throws -> [Clearable] {
        try JSONDecoder().decode(ClearReview.self, from: Data(#"""
        {"items":[{"id":"npm","name":"npm","bytes":2000000000,"easy":true,"busy":"","plan":"a"},
                  {"id":"gradle","name":"Gradle","bytes":8000000000,"easy":false,"busy":"","plan":"b"},
                  {"id":"yarn","name":"Yarn","bytes":1000000000,"easy":true,"busy":"an install is running","plan":"c","up_to":true},
                  {"id":"old-images","name":"Old release images","bytes":9000000000,"careful":true,"busy":"","plan":"d"}]}
        """#.utf8)).items
    }
    private func memory(short: Bool, sims: Int = 0) throws -> MemoryReport {
        let s = (0..<sims).map { #"{"udid":"\#($0)","name":"S","system":"iOS 26.5","bytes":3000000000}"# }.joined(separator: ",")
        return try JSONDecoder().decode(MemoryReport.self, from: Data(
            #"{"ram":1,"swap":1,"short":\#(short),"apps":[],"simulators":[\#(s)],"pids":{}}"#.utf8))
    }

    func testTicksOnlyWhatNobodyWouldNoticeUntilTheDiskIsLow() throws {
        XCTAssertEqual(Clearable.suggested(try items(), diskLow: false), ["npm"])
        XCTAssertEqual(Clearable.suggested(try items(), diskLow: true), ["npm", "gradle"])
        XCTAssertEqual(try items()[2].label, "up to 1.0 GB")
    }

    func testTheResultClaimsOnlyWhatTheDiskShows() throws {
        func outcome(_ after: Int, _ status: String) throws -> ClearOutcome {
            try JSONDecoder().decode(ClearOutcome.self, from: Data(
                #"{"results":[{"id":"npm","name":"npm","status":"\#(status)","why":""}],"before":1000000000,"after":\#(after)}"#.utf8))
        }
        XCTAssertEqual(try outcome(3_000_000_000, "cleared").title, "2.0 GB more free space")
        XCTAssertEqual(try outcome(900_000_000, "cleared").title, "Cleared")
        XCTAssertEqual(try outcome(3_000_000_000, "skipped").title, "Nothing was cleared")
    }

    func testSaysOneThingADayAndNotTheSameThingAllWeek() {
        var w = SpaceWatch()
        let day = SpaceWatch.day
        XCTAssertEqual(w.look(now: 0, free: 500 * gb, size: size, ready: 30 * gb, memory: nil)?.kind, .pile)
        w.current = nil
        XCTAssertNil(w.look(now: day / 2, free: 50 * gb, size: size, ready: 30 * gb, memory: nil), "already spoke today")
        XCTAssertEqual(w.look(now: day * 1.1, free: 50 * gb, size: size, ready: 30 * gb, memory: nil)?.kind, .low)
        w.current = nil
        XCTAssertNil(w.look(now: day * 3.5, free: 500 * gb, size: size, ready: 30 * gb, memory: nil), "the pile was this week")
        XCTAssertEqual(w.look(now: day * 8, free: 500 * gb, size: size, ready: 30 * gb, memory: nil)?.kind, .pile)
    }

    func testNoticesASuddenDropAndShortMemory() throws {
        var w = SpaceWatch()
        XCTAssertNil(w.look(now: 0, free: 500 * gb, size: size, ready: 0, memory: nil))
        XCTAssertEqual(w.look(now: 3600, free: 460 * gb, size: size, ready: 0, memory: nil)?.title,
                       "40 GB of free space went in the last day")
        var m = SpaceWatch()
        XCTAssertNil(m.look(now: 0, free: 500 * gb, size: size, ready: 0, memory: try memory(short: true)), "nothing to suggest")
        XCTAssertEqual(m.look(now: 1, free: 500 * gb, size: size, ready: 0, memory: try memory(short: true, sims: 3))?.kind, .memory)
    }

    func testAMessageThatIsNoLongerTrueGoesAway() {
        var w = SpaceWatch()
        XCTAssertNotNil(w.look(now: 0, free: 50 * gb, size: size, ready: 0, memory: nil))
        _ = w.look(now: 60, free: 400 * gb, size: size, ready: 0, memory: nil)
        XCTAssertNil(w.current)
    }

    func testMeasuresByItselfOnlyWhenAllIsWell() {
        func go(last: Int? = 0, allowed: Bool = true, asked: Bool = true, power: Bool = true, calm: Bool = true, now: Double = 90000) -> Bool {
            SpaceWatch.shouldMeasure(now: now, last: last, allowed: allowed, asked: asked, onPower: power, calm: calm)
        }
        XCTAssertTrue(go())
        XCTAssertFalse(go(last: nil) || go(allowed: false) || go(asked: false) || go(power: false) || go(calm: false) || go(now: 3600))
    }
}
