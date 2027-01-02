import XCTest
@testable import WTManagerKit

final class DiskMapTests: XCTestCase {
    private func report(_ rows: [(String, Int, String)], used: Int, change: String = "") throws -> SpaceReport {
        let list = rows.map { #"{"name":"\#($0.0)","bytes":\#($0.1),"kind":"\#($0.2)"}"# }.joined(separator: ",")
        let previous = change.isEmpty ? "null" : #"{"when":"x","free_change":0,"changes":[{"name":"\#(change)","bytes":5,"parts":[]}]}"#
        return try JSONDecoder().decode(SpaceReport.self, from: Data(
            #"{"at":1,"disk":{"size":2000,"free":\#(2000 - used)},"rows":[\#(list)],"previous":\#(previous)}"#.utf8))
    }

    func testTheTilesAddUpToWhatIsUsed() throws {
        let map = DiskMap(try report([("A", 600, "look"), ("B", 300, "clear"), ("c", 3, "look"), ("d", 2, "in use")], used: 1000, change: "B"))
        XCTAssertEqual(map.tiles.map(\.bytes).reduce(0, +), 1000)
        XCTAssertEqual(map.tiles.map(\.name), ["A", "B", "macOS and the rest", "2 smaller"])
        XCTAssertEqual(map.tiles.map(\.kind), [.look, .clear, .fixed, .rest])
        XCTAssertEqual(map.tiles[3].rows.map(\.name), ["c", "d"])
        XCTAssertEqual(map.tiles.map(\.change), [nil, 5, nil, nil])
    }

    func testCountingAFileTwiceLeavesNoNegativeTile() throws {
        let map = DiskMap(try report([("A", 900, "look"), ("B", 300, "look")], used: 1000))
        XCTAssertEqual(map.tiles.map(\.name), ["A", "B"])
    }

    func testNothingMeasuredIsNoTiles() throws {
        XCTAssertEqual(DiskMap(try report([], used: 0)).tiles, [])
    }

    func testEachTileIsAsBigAsItsSizeAndNoneOverlap() {
        let sizes: [Double] = [155, 94, 75, 52, 42, 31, 27, 23, 23, 21, 16, 15, 14, 12, 12, 9]
        for bounds in [CGRect(x: 0, y: 0, width: 640, height: 340), CGRect(x: 5, y: 7, width: 300, height: 700)] {
            let rects = DiskMap.layout(sizes, in: bounds)
            XCTAssertEqual(rects.count, sizes.count)
            let each = Double(bounds.width * bounds.height) / sizes.reduce(0, +)
            for (r, s) in zip(rects, sizes) {
                XCTAssertEqual(Double(r.width * r.height), s * each, accuracy: 0.01)
                XCTAssertTrue(bounds.insetBy(dx: -0.01, dy: -0.01).contains(r))
                XCTAssertLessThan(max(r.width / r.height, r.height / r.width), 4, "a sliver cannot be read")
            }
            for i in rects.indices { for j in rects.indices where j > i {
                let both = rects[i].intersection(rects[j])
                XCTAssertLessThan(both.isNull ? 0 : both.width * both.height, 0.01)
            } }
        }
    }

    func testATileOffersOnlyTheCachesInsideIt() throws {
        func cache(_ id: String, _ paths: String, _ careful: Bool = false) -> String {
            #"{"id":"\#(id)","name":"\#(id)","bytes":1,"paths":[\#(paths)],"careful":\#(careful)}"#
        }
        let r = try JSONDecoder().decode(SpaceReport.self, from: Data("""
        {"at":1,"rows":[
          {"name":"App caches","bytes":9,"kind":"clear","paths":["/c"]},
          {"name":"SwiftPM","bytes":3,"kind":"clear","paths":["/c/swiftpm"]},
          {"name":"pnpm store","bytes":3,"kind":"clear","paths":["/p"]},
          {"name":"Xcode","bytes":3,"kind":"clear","paths":["/x"]}],
         "clear":[\(cache("chrome", #""/c/chrome""#)),\(cache("two", #""/c/a","/c/b""#)),\(cache("swiftpm", #""/c/swiftpm""#)),
          \(cache("pnpm", "")),\(cache("split", #""/c/a","/d""#)),\(cache("slow", #""/c/slow""#, true)),
          \(cache("near", #""/cc/x""#)),\(cache("xcode", #""/x""#, true))]}
        """.utf8))
        XCTAssertEqual(r.rows.map { r.clearable(in: $0).map(\.id) }, [["chrome", "two"], ["swiftpm"], ["pnpm"], ["xcode"]])
    }

    func testNoRoomOrNoSizesDoesNotCrash() {
        XCTAssertEqual(DiskMap.layout([], in: CGRect(x: 0, y: 0, width: 10, height: 10)), [])
        XCTAssertEqual(DiskMap.layout([1, 2], in: .zero), [.zero, .zero])
        XCTAssertEqual(DiskMap.layout([0, 0], in: CGRect(x: 0, y: 0, width: 10, height: 10)), [.zero, .zero])
    }
}
