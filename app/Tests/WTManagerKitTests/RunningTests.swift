import XCTest
@testable import WTManagerKit

final class RunningTests: XCTestCase {
    private let full = """
    {"version":"0.13.0","error":null,
     "worktrees":[{"path":"/Users/me/dev/storefront-web/.claude/worktrees/cart-drawer","name":"cart-drawer",
       "repo":"storefront-web","branch":"worktree-cart-drawer","primary":false,"behind":3,"base":"origin/main",
       "env":[{"folder":"apps/web","present":[".env.local"],"missing":[]},
              {"folder":"apps/admin","present":[],"missing":[".env.local"]}],
       "servers":[{"pid":4101,"command":"node","started":"Fri Nov 20 09:14:02 2026","ports":[3000],
         "cwd":"/Users/me/dev/storefront-web/.claude/worktrees/cart-drawer/apps/web","folder":"apps/web",
         "stoppable":true,
         "also":[{"pid":4099,"command":"sh","started":"Fri Nov 20 09:14:01 2026"},
                 {"pid":4090,"command":"node","started":"Fri Nov 20 09:14:00 2026"}]}]}],
     "other":[{"pid":800,"command":"ControlCenter","started":"Wed Nov 18 06:00:00 2026","ports":[5000,7000],"cwd":"/"}]}
    """

    func testDecodesWhatTheEngineSends() throws {
        let env = try JSONDecoder().decode(RunningEnvelope.self, from: Data(full.utf8))
        XCTAssertEqual(env.serverCount, 1)
        XCTAssertEqual(env.headline, "1 server running in 1 worktree")
        let wt = try XCTUnwrap(env.worktrees.first)
        XCTAssertEqual(wt.behindLabel(), "3 behind origin/main · as of last fetch")
        XCTAssertEqual(wt.behindLabel(0), "Up to date with origin/main · as of last fetch")
        XCTAssertEqual(wt.env.map(\.label), ["web", "admin"])
        XCTAssertEqual(wt.env.map(\.complete), [true, false])
        let server = try XCTUnwrap(wt.servers.first)
        XCTAssertEqual(server.portLabel, ":3000")
        XCTAssertEqual(server.url?.absoluteString, "http://localhost:3000")
        XCTAssertEqual(env.other.first?.portLabel, ":5000 :7000")
    }

    func testAnOlderEngineMissingFieldsStillDecodesAndOffersNoStop() throws {
        let old = #"{"worktrees":[{"path":"/w/a","servers":[{"pid":7}]}]}"#
        let env = try JSONDecoder().decode(RunningEnvelope.self, from: Data(old.utf8))
        let wt = try XCTUnwrap(env.worktrees.first)
        XCTAssertEqual(wt.name, "a")
        XCTAssertNil(wt.behindLabel())
        XCTAssertEqual(wt.servers.first?.stoppable, false)
        XCTAssertNil(wt.servers.first?.url)
        XCTAssertTrue(env.other.isEmpty)
        XCTAssertEqual(env.headline, "1 server running in 1 worktree")
    }

    func testStopCarriesTheWholeIdentityNotJustThePid() throws {
        let env = try JSONDecoder().decode(RunningEnvelope.self, from: Data(full.utf8))
        let server = try XCTUnwrap(env.worktrees.first?.servers.first)
        XCTAssertEqual(server.stopArguments(),
                       ["--json", "stop", "--pid", "4101", "--started", "Fri Nov 20 09:14:02 2026", "--command", "node"])
        XCTAssertEqual(server.stopArguments(force: true).last, "--force")
        XCTAssertNotEqual(server.id, "4101")
    }

    func testTheConfirmationNamesEverythingThatWillBeSignalled() throws {
        let env = try JSONDecoder().decode(RunningEnvelope.self, from: Data(full.utf8))
        let server = try XCTUnwrap(env.worktrees.first?.servers.first)
        let detail = server.stopDetail(in: "cart-drawer")
        XCTAssertTrue(detail.contains("node (pid 4101) is running in cart-drawer/apps/web"))
        XCTAssertTrue(detail.contains("sh (pid 4099) and node (pid 4090)"))
        XCTAssertTrue(detail.contains("they stop too"))
    }

    func testNothingRunningIsSaidPlainly() throws {
        let env = try JSONDecoder().decode(RunningEnvelope.self, from: Data(#"{"worktrees":[],"other":[]}"#.utf8))
        XCTAssertEqual(env.headline, "Nothing is running in your worktrees")
    }

    func testStopResultsReadAsOneSentence() throws {
        func result(_ json: String) throws -> StopResult {
            try JSONDecoder().decode(StopResult.self, from: Data(json.utf8))
        }
        let stopped = try result(#"{"status":"stopped","reason":"","stopped":[{"pid":2,"command":"sh"},{"pid":3,"command":"node"}],"remaining":[]}"#)
        XCTAssertTrue(stopped.ended)
        XCTAssertEqual(stopped.sentence, "Stopped sh, node.")
        let deaf = try result(#"{"status":"still_running","reason":"did not exit when asked","stopped":[],"remaining":[{"pid":3,"command":"node"}]}"#)
        XCTAssertFalse(deaf.ended)
        XCTAssertTrue(deaf.canForce)
        XCTAssertEqual(deaf.sentence, "node did not exit when asked.")
        let refused = try result(#"{"status":"refused","reason":"process 3 is now vim, started later"}"#)
        XCTAssertFalse(refused.canForce)
        XCTAssertEqual(refused.sentence, "Process 3 is now vim, started later.")
        XCTAssertTrue(try result(#"{"status":"gone"}"#).ended)
    }

    // MARK: tasks (M4)

    func testATaskWorktreeCarriesItsSessionAndOpenArguments() throws {
        let json = #"""
        {"worktrees":[{"path":"/w/demo","servers":[],
          "task":{"id":"demo","session":"ws-demo","session_alive":true,"windows":["shell","server"],
                  "log_path":"/d/logs/demo.log","port":3101}}]}
        """#
        let env = try JSONDecoder().decode(RunningEnvelope.self, from: Data(json.utf8))
        let task = try XCTUnwrap(env.worktrees.first?.task)
        XCTAssertEqual(task.label, "task demo · tmux ws-demo, 2 windows")
        XCTAssertEqual(task.logPath, "/d/logs/demo.log")
        XCTAssertEqual(task.openArguments(terminal: "com.apple.Terminal"),
                       ["--json", "task", "open", "demo", "--terminal", "com.apple.Terminal"])
        XCTAssertEqual(env.headline, "1 task session open, no servers")
    }

    func testAnEngineWithoutTasksOrWithAnUnreadableOneStillDecodes() throws {
        let none = #"{"worktrees":[{"path":"/w/a","servers":[]}]}"#
        XCTAssertNil(try JSONDecoder().decode(RunningEnvelope.self, from: Data(none.utf8)).worktrees.first?.task)
        let odd = #"{"worktrees":[{"path":"/w/a","servers":[],"task":{"session":"ws-a"}}]}"#
        let env = try JSONDecoder().decode(RunningEnvelope.self, from: Data(odd.utf8))
        XCTAssertEqual(env.worktrees.count, 1)
        XCTAssertNil(env.worktrees.first?.task, "a task without an id is dropped, the page is not")
        let gone = #"{"id":"a","session":"ws-a","session_alive":false}"#
        XCTAssertEqual(try JSONDecoder().decode(RunningTask.self, from: Data(gone.utf8)).label,
                       "task a · its tmux session is gone")
    }

    func testTaskOpenResultDefaults() throws {
        let r = try JSONDecoder().decode(TaskOpenResult.self, from: Data(#"{"ok":true}"#.utf8))
        XCTAssertTrue(r.ok)
        XCTAssertEqual(r.note, "")
    }
}
