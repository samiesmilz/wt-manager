import XCTest
@testable import WTManagerKit

final class DaemonWireTests: XCTestCase {
    func testSocketPathMatchesTheDaemon() {
        XCTAssertEqual(DaemonWire.socketPath(environment: [:], home: "/Users/ada"),
                       "/Users/ada/.local/share/wt-manager/ws.sock")
        XCTAssertEqual(DaemonWire.socketPath(environment: ["XDG_DATA_HOME": "/x/data"], home: "/Users/ada"),
                       "/x/data/wt-manager/ws.sock")
        XCTAssertEqual(DaemonWire.socketPath(environment: ["WS_SOCKET": "/tmp/ws.sock",
                                                           "XDG_DATA_HOME": "/x"], home: "/Users/ada"),
                       "/tmp/ws.sock")
    }

    func testRequestIsOneLine() throws {
        let d = DaemonWire.request(id: 3, method: "subscribe")
        XCTAssertEqual(d.last, 0x0a)
        XCTAssertEqual(d.filter { $0 == 0x0a }.count, 1)
        let obj = try JSONSerialization.jsonObject(with: d) as? [String: Any]
        XCTAssertEqual(obj?["method"] as? String, "subscribe")
        XCTAssertEqual(obj?["id"] as? Int, 3)
        XCTAssertEqual(obj?["jsonrpc"] as? String, "2.0")
    }

    func testParsesEventsResultsErrorsAndProgress() {
        let event = Data(#"{"jsonrpc":"2.0","method":"event","params":{"name":"envelope.changed","data":{"counts":{"active":2}}}}"#.utf8)
        guard case .event(let name, let data)? = DaemonWire.parse(event) else { return XCTFail() }
        XCTAssertEqual(name, "envelope.changed")
        XCTAssertEqual((try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["counts"] as? [String: Int],
                       ["active": 2])

        let err = Data(#"{"jsonrpc":"2.0","id":4,"error":{"code":-32601,"message":"no such method: rm"}}"#.utf8)
        XCTAssertEqual(DaemonWire.parse(err), .error(id: 4, code: -32601, message: "no such method: rm"))

        let prog = Data(#"{"jsonrpc":"2.0","method":"progress","params":{"line":"wt-progress 1 2 reading"}}"#.utf8)
        XCTAssertEqual(DaemonWire.parse(prog), .progress(line: "wt-progress 1 2 reading"))

        let res = Data(#"{"jsonrpc":"2.0","id":1,"result":{"subscribed":true,"envelope":null}}"#.utf8)
        guard case .result(let id, let raw)? = DaemonWire.parse(res) else { return XCTFail() }
        XCTAssertEqual(id, 1)
        XCTAssertNil(DaemonWire.subscribedEnvelope(raw), "no envelope yet is not an envelope")
    }

    /// Envelope discipline: something newer than this app is ignored, not fatal.
    func testUnknownMessagesAreIgnored() {
        XCTAssertEqual(DaemonWire.parse(Data(#"{"jsonrpc":"2.0","method":"telemetry","params":{}}"#.utf8)), .other)
        XCTAssertEqual(DaemonWire.parse(Data(#"{"jsonrpc":"2.0","method":"event","params":{}}"#.utf8)), .other)
        XCTAssertNil(DaemonWire.parse(Data("not json".utf8)))
    }

    func testAPushedEnvelopeDecodesWithItsTimestamp() throws {
        let line = Data(#"""
        {"jsonrpc":"2.0","id":1,"result":{"subscribed":true,"envelope":
        {"version":1,"generated_at":1796900000,"counts":{"active":1},"reclaim_kb":0,"total_kb":0,
         "measured_disk":false,"notices":[],"headline":"All calm","worktrees":[],
         "face":{"mood":"proud","meaning":"nothing waiting, nothing wasted","eyes":"open",
                 "tint":"#3fb27f","tint_name":"good","bob":[0,0,1,1],"gauge":0,"mark":"spark"}}}}
        """#.utf8).filter { $0 != 0x0a }
        guard case .result(_, let raw)? = DaemonWire.parse(line),
              let env = DaemonWire.subscribedEnvelope(raw) else { return XCTFail("no envelope") }
        let decoded = try JSONDecoder().decode(Envelope.self, from: env)
        XCTAssertEqual(decoded.generatedAt, 1796900000)
        XCTAssertEqual(decoded.counts, ["active": 1])
    }
}
