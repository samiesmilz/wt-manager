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
    /// The whole-Mac report takes a minute, so it has a channel of its own:
    /// neither a cleanup nor the running servers wait behind it.
    private let spaceQueue = DispatchQueue(label: "wtmanager.engine.space", qos: .utility)
    private let spaceChild = EngineChild()
    func shutdown() { child.shutdown(); liveChild.shutdown(); spaceChild.shutdown() }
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
        ask(args, on: liveQueue, liveChild, timeout: timeout, progress: nil, completion: completion)
    }

    /// The whole-Mac report (`ws space`): measured now, or the last one again.
    /// `gentle` stays out of the way of other work, and so takes longer.
    func space(last: Bool, gentle: Bool = false, progress: ((Progress) -> Void)? = nil,
               completion: @escaping (Result<Data, Error>) -> Void) {
        ask(["--json"] + (last ? ["space", "--last"] : ["--progress", "space"] + (gentle ? ["--gentle", "--seconds", "240"] : [])),
            on: spaceQueue, spaceChild, timeout: last ? 25 : gentle ? 320 : 120, progress: progress, completion: completion)
    }

    /// `ws clear`. On the report's channel: clearing and measuring at once
    /// would make both wrong.
    func clear(_ args: [String], progress: ((Progress) -> Void)?, completion: @escaping (Result<Data, Error>) -> Void) {
        ask(["--json"] + (progress == nil ? [] : ["--progress"]) + args,
            on: spaceQueue, spaceChild, timeout: 1800, progress: progress, completion: completion)
    }

    private func ask(_ args: [String], on queue: DispatchQueue, _ child: EngineChild, timeout: TimeInterval,
                     progress: ((Progress) -> Void)?, completion: @escaping (Result<Data, Error>) -> Void) {
        queue.async {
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
            do { try child.launch(task) } catch {
                DispatchQueue.main.async { completion(.failure(error)) }
                return
            }
            defer { child.finished() }
            let (data, errData, timedOut) = Self.drain(task, out, err, timeout: timeout, progress: progress)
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
