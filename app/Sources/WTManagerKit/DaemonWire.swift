import Foundation

/// The daemon's line protocol: JSON-RPC 2.0, one message per line.
///
/// Kept apart from the socket so it can be tested without one. The app never
/// needs the daemon — `Engine` falls back to running the engine itself — so
/// everything here is about reading what the daemon says, never deciding
/// anything from it.
public enum DaemonWire {
    /// Where the daemon listens: `WS_SOCKET`, else
    /// `$XDG_DATA_HOME/wt-manager/ws.sock`, else `~/.local/share/wt-manager/ws.sock`.
    /// Must agree with `wsdaemon.default_socket_path()`.
    public static func socketPath(environment env: [String: String] = ProcessInfo.processInfo.environment,
                                  home: String = NSHomeDirectory()) -> String {
        if let s = env["WS_SOCKET"], !s.isEmpty { return s }
        let data = env["XDG_DATA_HOME"].flatMap { $0.isEmpty ? nil : $0 }
            ?? (home as NSString).appendingPathComponent(".local/share")
        return (data as NSString).appendingPathComponent("wt-manager/ws.sock")
    }

    /// One request, newline included.
    public static func request(id: Int, method: String, params: [String: Any]? = nil) -> Data {
        var obj: [String: Any] = ["jsonrpc": "2.0", "id": id, "method": method]
        if let params { obj["params"] = params }
        var d = (try? JSONSerialization.data(withJSONObject: obj)) ?? Data()
        d.append(0x0a)
        return d
    }

    public enum Message: Equatable {
        /// An answer. `result` is the raw JSON of the result, ready to decode.
        case result(id: Int?, result: Data)
        case error(id: Int?, code: Int, message: String)
        /// A pushed event (`envelope.changed`, `refresh.done`, ...), raw JSON data.
        case event(name: String, data: Data)
        /// A `wt-progress` line forwarded from the engine during a request.
        case progress(line: String)
        /// Valid JSON the app does not know. Ignored, never fatal: a newer
        /// daemon beside an older app shows less, it does not break.
        case other
    }

    public static func parse(_ line: Data) -> Message? {
        guard let obj = (try? JSONSerialization.jsonObject(with: line, options: [.fragmentsAllowed])) as? [String: Any]
        else { return nil }
        let id = obj["id"] as? Int
        if let err = obj["error"] as? [String: Any] {
            return .error(id: id, code: err["code"] as? Int ?? -1,
                          message: err["message"] as? String ?? "the daemon refused")
        }
        if obj.keys.contains("result") {
            return .result(id: id, result: raw(obj["result"]))
        }
        guard let method = obj["method"] as? String else { return .other }
        let params = obj["params"] as? [String: Any] ?? [:]
        switch method {
        case "event":
            guard let name = params["name"] as? String else { return .other }
            return .event(name: name, data: raw(params["data"]))
        case "progress":
            guard let line = params["line"] as? String else { return .other }
            return .progress(line: line)
        default:
            return .other
        }
    }

    /// The subscribe answer's current envelope, if the daemon had one yet.
    public static func subscribedEnvelope(_ result: Data) -> Data? {
        guard let obj = (try? JSONSerialization.jsonObject(with: result)) as? [String: Any],
              let env = obj["envelope"], !(env is NSNull) else { return nil }
        return raw(env)
    }

    private static func raw(_ value: Any?) -> Data {
        guard let value, !(value is NSNull) else { return Data("null".utf8) }
        return (try? JSONSerialization.data(withJSONObject: value, options: [.fragmentsAllowed]))
            ?? Data("null".utf8)
    }
}
