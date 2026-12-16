import Foundation
import WTManagerKit

/// Runs the wt-manager CLI and decodes one envelope.
///
/// The app owns no opinion about what any of it means: the mood, the ordering
/// and the wording all arrive already decided. That keeps the menu bar and the
/// terminal incapable of disagreeing, which they would otherwise do the first
/// time either learned a new status.
final class Engine {
    /// Measuring disk walks hundreds of gigabytes, so it runs rarely. Counts
    /// are cheap and run often, carrying the last known reclaim total forward
    /// so the gauge does not falsely empty between measurements.
    static let fastInterval: TimeInterval = 5 * 60
    static let diskInterval: TimeInterval = 60 * 60

    private let queue = DispatchQueue(label: "wtmanager.engine", qos: .utility)
    private let child = EngineChild()
    /// A second channel, used only for what is running right now. The first
    /// is serial on purpose and can be held for two minutes by a disk pass;
    /// "is my server up" asked behind that is answered about a different
    /// minute. Nothing on this one is slow, and nothing on it deletes files.
    private let liveQueue = DispatchQueue(label: "wtmanager.engine.live", qos: .userInitiated)
    private let liveChild = EngineChild()
    func shutdown() { child.shutdown(); liveChild.shutdown() }
    /// Accessed exclusively on `queue`.
    private var lastReclaimKb: Int = 0

    /// Login items have a small PATH. Pick an absolute interpreter shared by
    /// both the refresh and action paths, including Apple Silicon and Intel
    /// Homebrew installs. The source checkout does not contain a Python runtime.
    private var pythonURL: URL? {
        let candidates = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3",
                          "/usr/bin/python3"]
        return candidates.first(where: FileManager.default.isExecutableFile(atPath:))
            .map { URL(fileURLWithPath: $0) }
    }

    private static func processEnvironment(includeSbin: Bool = false) -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        let extra = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
            + (includeSbin ? ["/usr/sbin"] : [])
        let existing = (env["PATH"] ?? "").split(separator: ":").map(String.init).filter { !$0.isEmpty }
        // Missing directories go in front (an app launched by launchd has a
        // bare PATH); ones already there keep their place, so a PATH that
        // chose its own `gh` or `git` first is honoured.
        env["PATH"] = (extra.filter { !existing.contains($0) } + existing).joined(separator: ":")
        return env
    }

    /// Tell the engine what a delete just changed, so the next counts-only
    /// pass carries the new figure forward instead of the one from before it.
    /// Without this, freeing 65G leaves "250G rebuildable" on the header until
    /// the hourly measure, and the app looks like it did not do the thing it
    /// just reported doing.
    func noteReclaim(_ kb: Int) {
        let value = max(kb, 0)
        queue.async { self.lastReclaimKb = value }
    }

    var scriptURL: URL? {
        if let res = Bundle.main.resourceURL {
            let bundled = res.appendingPathComponent("engine/wtmanager.py")
            if FileManager.default.isReadableFile(atPath: bundled.path) { return bundled }
        }
        // Running from a checkout rather than an installed bundle.
        let dev = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("wtmanager.py")
        return FileManager.default.isReadableFile(atPath: dev.path) ? dev : nil
    }

    func refresh(measureDisk: Bool, measure paths: [String] = [], progress: ((Progress) -> Void)? = nil,
                 completion: @escaping (Result<Envelope, Error>) -> Void) {
        queue.async {
            let result = self.run(measureDisk: measureDisk, paths: paths, progress: progress)
            if case .success(let env) = result, env.reclaimKb > 0, env.measuredPaths == nil {
                self.lastReclaimKb = env.reclaimKb
            }
            DispatchQueue.main.async { completion(result) }
        }
    }

    private func run(measureDisk: Bool, paths: [String], progress: ((Progress) -> Void)?) -> Result<Envelope, Error> {
        guard let script = scriptURL else {
            return .failure(Err("wtmanager.py not found in the bundle"))
        }
        guard let python = pythonURL else {
            return .failure(Err("Python 3 is required. Install it and reopen work-state."))
        }
        var args = [script.path, "--progress", "agent"]
        if !measureDisk {
            args += ["--no-size"]
            if lastReclaimKb > 0 { args += ["--reclaim-kb", String(lastReclaimKb)] }
            for p in paths { args += ["--measure", p] }
        }
        let task = Process()
        task.executableURL = python
        task.arguments = args
        // A login-item process inherits a minimal PATH, and the engine shells
        // out to git and gh. Without this it reports an empty machine and looks
        // like nothing is in flight, which is the most misleading answer it has.
        task.environment = Self.processEnvironment()
        let out = Pipe(), err = Pipe()
        task.standardOutput = out
        task.standardError = err
        do { try child.launch(task) } catch { return .failure(error) }
        defer { child.finished() }
        let timeout: TimeInterval = measureDisk ? 900 : 180
        let (data, errData, timedOut) = Self.drain(task, out, err, timeout: timeout, progress: progress)
        if timedOut {
            return .failure(Err("ws timed out after \(Int(timeout))s"))
        }
        guard task.terminationStatus == 0, !data.isEmpty else {
            let msg = String(data: errData, encoding: .utf8) ?? "no output"
            return .failure(Err("ws exited \(task.terminationStatus): \(msg.prefix(200))"))
        }
        do { return .success(try JSONDecoder().decode(Envelope.self, from: data)) }
        catch { return .failure(error) }
    }

    /// Runs any subcommand and hands back what it printed.
    ///
    /// Used for the destructive verbs, which are dry runs unless `--yes` is in
    /// the arguments. The UI always runs the dry form first and shows you its
    /// output; nothing here decides on your behalf what a plan means.
    /// Named here for the call sites; defined in the shared module, where a
    /// test can reach it.
    typealias Progress = EngineProgress

    func run(_ args: [String], progress: ((Progress) -> Void)? = nil,
             completion: @escaping (Result<String, Error>) -> Void) {
        queue.async {
            guard let script = self.scriptURL else {
                DispatchQueue.main.async { completion(.failure(Err("wtmanager.py not found"))) }
                return
            }
            guard let python = self.pythonURL else {
                DispatchQueue.main.async { completion(.failure(Err("Python 3 is required. Install it and reopen work-state."))) }
                return
            }
            let task = Process()
            task.executableURL = python
            // Global flags go before the subcommand; argparse rejects them
            // after it. Appending looks harmless and fails every action.
            // `--progress` is asked for rather than assumed: the engine stays
            // silent for every other caller, so nobody's pipeline gains sixty
            // lines of progress it never wanted.
            task.arguments = [script.path, "--color=never"]
                + (progress == nil ? [] : ["--progress"]) + args
            task.environment = Self.processEnvironment()
            let out = Pipe(), err = Pipe()
            task.standardOutput = out
            task.standardError = err
            do { try self.child.launch(task) } catch {
                DispatchQueue.main.async { completion(.failure(error)) }
                return
            }
            defer { self.child.finished() }
            let (data, errData, timedOut) = Self.drain(task, out, err, timeout: 600, progress: progress)
            let text = String(data: data, encoding: .utf8) ?? ""
            let errText = String(data: errData, encoding: .utf8) ?? ""
            DispatchQueue.main.async {
                if timedOut {
                    completion(.failure(Err("The command timed out.")))
                } else if task.terminationStatus == 0 {
                    completion(.success(text.isEmpty ? errText : text))
                } else {
                    // Both streams: a refused plan prints its JSON to stdout
                    // and exits 3, and a warning on stderr must not hide it.
                    let both = [text, errText].filter { !$0.isEmpty }.joined(separator: "\n")
                    completion(.failure(Err(both.isEmpty ? "exited \(task.terminationStatus)" : both)))
                }
            }
        }
    }

    /// Runs `ports` or `stop` and hands back what it printed, whatever it
    /// exited with: a refusal is an answer, written as JSON with exit 1.
    func live(_ args: [String], timeout: TimeInterval = 25,
              completion: @escaping (Result<Data, Error>) -> Void) {
        liveQueue.async {
            guard let script = self.scriptURL, let python = self.pythonURL else {
                DispatchQueue.main.async { completion(.failure(Err("The engine or Python 3 could not be found."))) }
                return
            }
            let task = Process()
            task.executableURL = python
            task.arguments = [script.path, "--color=never"] + args
            task.environment = Self.processEnvironment(includeSbin: true)
            let out = Pipe(), err = Pipe()
            task.standardOutput = out
            task.standardError = err
            do { try self.liveChild.launch(task) } catch {
                DispatchQueue.main.async { completion(.failure(error)) }
                return
            }
            defer { self.liveChild.finished() }
            let (data, errData, timedOut) = Self.drain(task, out, err, timeout: timeout)
            DispatchQueue.main.async {
                if timedOut {
                    completion(.failure(Err("Timed out after \(Int(timeout)) s.")))
                } else if data.isEmpty {
                    let msg = String(data: errData, encoding: .utf8) ?? ""
                    completion(.failure(Err(msg.isEmpty ? "exited \(task.terminationStatus)" : String(msg.suffix(300)))))
                } else {
                    completion(.success(data))
                }
            }
        }
    }


    /// Drains both pipes at once with a wall-clock timeout so a wedged child
    /// can never hold the serial queue indefinitely. Reading stdout to its end
    /// and only then stderr deadlocks the moment stderr fills its 64K buffer.
    private static func drain(_ task: Process, _ out: Pipe, _ err: Pipe,
                              timeout: TimeInterval,
                              progress: ((Progress) -> Void)? = nil) -> (Data, Data, Bool) {
        let lock = NSLock()
        var timedOut = false
        var errData = Data()
        let killer = DispatchWorkItem {
            guard task.isRunning else { return }
            lock.lock(); timedOut = true; lock.unlock()
            task.terminate()
            DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 2) {
                if task.isRunning { kill(task.processIdentifier, SIGKILL) }
            }
        }
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + timeout, execute: killer)
        let group = DispatchGroup()
        group.enter()
        DispatchQueue.global(qos: .utility).async {
            // Chunk at a time rather than to the end, so progress arrives
            // while it is still progress. Everything still accumulates: a
            // traceback on this stream is the whole of the error message.
            let handle = err.fileHandleForReading
            var collected = Data()
            var pending = Data()
            while true {
                let chunk = handle.availableData
                if chunk.isEmpty { break }
                collected.append(chunk)
                guard let progress else { continue }
                pending.append(chunk)
                while let nl = pending.firstIndex(of: 0x0a) {
                    let line = String(decoding: pending[pending.startIndex..<nl], as: UTF8.self)
                    pending.removeSubrange(pending.startIndex...nl)
                    if let p = Progress(line: line[...]) {
                        DispatchQueue.main.async { progress(p) }
                    }
                }
            }
            lock.lock(); errData = collected; lock.unlock()
            group.leave()
        }
        let outData = out.fileHandleForReading.readDataToEndOfFile()
        group.wait()
        task.waitUntilExit()
        killer.cancel()
        lock.lock()
        let didTimeout = timedOut
        let finalErr = errData
        lock.unlock()
        return (outData, finalErr, didTimeout)
    }

    struct Err: LocalizedError {
        let msg: String
        init(_ m: String) { msg = m }
        var errorDescription: String? { msg }
    }
}

/// The optional daemon's event stream, followed for as long as the app runs.
///
/// When the daemon is up it is the app's clock: it refreshes on its own
/// schedule and pushes each changed envelope here, so the window updates
/// without polling. When it is down — never installed, stopped, crashed — this
/// quietly retries and `Store`'s own timers and the shell-out in `Engine` do
/// the work, exactly as before the daemon existed. Nothing here can make the
/// app worse off than having no daemon at all.
final class DaemonFeed {
    private let lock = NSLock()
    private var stopped = false
    private var fd: Int32 = -1
    private var thread: Thread?

    /// Seconds between attempts while the daemon is absent. A connect to a
    /// missing socket fails at once, so this costs next to nothing.
    static let retry: TimeInterval = 10

    func start(path: String = DaemonWire.socketPath(),
               onEnvelope: @escaping (Envelope) -> Void,
               onRefresh: @escaping (_ ok: Bool, _ measuredDisk: Bool) -> Void,
               onConnection: @escaping (Bool) -> Void,
               onInbox: @escaping (Inbox) -> Void = { _ in },
               onPR: @escaping (PRChanged) -> Void = { _ in },
               onEvent: @escaping (String) -> Void = { _ in }) {
        let t = Thread { [weak self] in
            var announcedDown = false
            while let self, !self.isStopped {
                if let fd = Self.connect(path) {
                    self.setFd(fd)
                    announcedDown = false
                    onConnection(true)
                    self.follow(fd, onEnvelope: onEnvelope, onRefresh: onRefresh, onInbox: onInbox,
                                onPR: onPR, onEvent: onEvent)
                    self.setFd(-1)
                    Darwin.close(fd)
                    if self.isStopped { break }
                    announcedDown = true
                    onConnection(false)
                } else if !announcedDown {
                    announcedDown = true
                    onConnection(false)
                }
                Thread.sleep(forTimeInterval: Self.retry)
            }
        }
        t.name = "work-state daemon feed"
        t.qualityOfService = .utility
        thread = t
        t.start()
    }

    func stop() {
        lock.lock(); stopped = true; let f = fd; lock.unlock()
        if f >= 0 { shutdown(f, SHUT_RDWR) }   // wakes the blocked read
    }

    private var isStopped: Bool { lock.lock(); defer { lock.unlock() }; return stopped }
    private func setFd(_ f: Int32) { lock.lock(); fd = f; lock.unlock() }

    private func follow(_ fd: Int32, onEnvelope: @escaping (Envelope) -> Void,
                        onRefresh: @escaping (Bool, Bool) -> Void,
                        onInbox: @escaping (Inbox) -> Void,
                        onPR: @escaping (PRChanged) -> Void,
                        onEvent: @escaping (String) -> Void) {
        guard Self.send(fd, DaemonWire.request(id: 1, method: "subscribe")) else { return }
        // The inbox as it stands now; `inbox.changed` keeps it current after.
        // A daemon older than the inbox answers with an error, which is
        // ignored: the app's own poll then carries the page.
        guard Self.send(fd, DaemonWire.request(id: 2, method: "inbox")) else { return }
        var buffer = Data()
        var chunk = [UInt8](repeating: 0, count: 64 * 1024)
        let decoder = JSONDecoder()
        while !isStopped {
            let n = read(fd, &chunk, chunk.count)
            if n <= 0 { return }                  // daemon gone, or stop()
            buffer.append(contentsOf: chunk[0..<n])
            while let nl = buffer.firstIndex(of: 0x0a) {
                let line = buffer.subdata(in: buffer.startIndex..<nl)
                buffer = buffer.subdata(in: (nl + 1)..<buffer.endIndex)
                let payload: Data?
                switch DaemonWire.parse(line) {
                case .result(id: 1, let result)?: payload = DaemonWire.subscribedEnvelope(result)
                case .event(name: "envelope.changed", let data)?: payload = data
                case .result(id: 2, let data)?, .event(name: "inbox.changed", let data)?:
                    if let box = try? decoder.decode(Inbox.self, from: data) { onInbox(box) }
                    payload = nil
                case .event(name: "pr.changed", let data)?:
                    if let e = try? decoder.decode(PRChanged.self, from: data) { onPR(e) }
                    payload = nil
                case .event(name: "refresh.done", let data)?:
                    // Proof of life even when nothing changed, so the app
                    // stays quiet behind a healthy daemon and wakes for a
                    // failing one.
                    let o = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
                    onRefresh(o["ok"] as? Bool ?? false, o["measured_disk"] as? Bool ?? false)
                    payload = nil
                case .event(name: let name, _)?:
                    // task.changed, session.changed, agent.changed: the
                    // window reads the task and its runs again. The event
                    // says that something moved, the CLI says what.
                    onEvent(name)
                    payload = nil
                default: payload = nil
                }
                if let payload {
                    do { onEnvelope(try decoder.decode(Envelope.self, from: payload)) }
                    catch { NSLog("work-state: daemon sent an envelope this app cannot read: \(error)") }
                }
            }
        }
    }

    private static func connect(_ path: String) -> Int32? {
        var addr = sockaddr_un()
        let bytes = Array(path.utf8CString)
        guard bytes.count <= MemoryLayout.size(ofValue: addr.sun_path) else { return nil }
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        addr.sun_family = sa_family_t(AF_UNIX)
        addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        withUnsafeMutableBytes(of: &addr.sun_path) { dst in
            bytes.withUnsafeBytes { src in dst.copyMemory(from: src) }
        }
        let ok = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard ok == 0 else { Darwin.close(fd); return nil }
        // A daemon that dies mid-write must not take the app with it.
        var one: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
        return fd
    }

    private static func send(_ fd: Int32, _ data: Data) -> Bool {
        data.withUnsafeBytes { raw -> Bool in
            guard let base = raw.baseAddress else { return false }
            var off = 0
            while off < raw.count {
                let n = write(fd, base + off, raw.count - off)
                if n <= 0 { return false }
                off += n
            }
            return true
        }
    }
}
