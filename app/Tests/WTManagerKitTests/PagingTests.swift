import XCTest
@testable import WTManagerKit

final class PagingTests: XCTestCase {
    private func pages(_ groups: [Int], _ room: CGFloat) -> [[Paging.Part]] {
        Paging.pages(groups: groups, row: 50, header: 40, room: room)
    }

    func testEveryRowIsOnExactlyOnePage() {
        for room in stride(from: CGFloat(0), through: 900, by: 37) {
            let groups = [1, 7, 0, 3, 22, 2], all = pages(groups, room).flatMap { $0 }
            for (g, n) in groups.enumerated() {
                XCTAssertEqual(all.filter { $0.group == g }.flatMap { Array($0.rows) }, Array(0..<n), "room \(room)")
            }
        }
    }

    func testAPageNeverNeedsMoreThanTheRoom() {
        for room in stride(from: CGFloat(90), through: 900, by: 37) {
            for page in pages([1, 7, 3, 22, 2], room) {
                XCTAssertLessThanOrEqual(page.reduce(0) { $0 + 40 + CGFloat($1.rows.count) * 50 }, room)
            }
        }
    }

    func testAHeadingIsNotLeftAloneAtTheFoot() {
        // 40 + 3 × 50 leaves 60: room for a heading, not for a row under it.
        XCTAssertEqual(pages([3, 2], 250).map(\.count), [1, 1])
    }

    func testNothingToShowIsNoPages() { XCTAssertEqual(pages([], 500).count, 0) }

    func testCardsFillTheRoomAndAreNeverNone() {
        XCTAssertEqual(Paging.cards(across: 3, height: 100, gap: 16, room: 216), 6)
        XCTAssertEqual(Paging.cards(across: 3, height: 100, gap: 16, room: 215), 3)
        XCTAssertEqual(Paging.cards(across: 3, height: 100, gap: 16, room: 10), 3)
    }

    func testCardsStackOnlyWhenAllOfThemFit() {
        // 60 + 3 × 50, a gap of 16, 60 + 2 × 50; the empty card takes nothing.
        func stacks(_ room: CGFloat) -> Bool { Paging.stacks(rows: [3, 0, 2], row: 50, header: 60, gap: 16, room: room) }
        XCTAssertTrue(stacks(386))
        XCTAssertFalse(stacks(385))
        XCTAssertTrue(Paging.stacks(rows: [], row: 50, header: 60, gap: 16, room: 0))
    }
}
