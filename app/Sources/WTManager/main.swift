import AppKit
import SwiftUI
import UserNotifications
import WTManagerKit

/// work-state — an ambient reading of what you are in the middle of.
///
/// The window, menu bar, and optional draggable companion all read one Store.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate, NSWindowDelegate, UNUserNotificationCenterDelegate {
    private var store: Store!
    private var statusItem: NSStatusItem!
    private var floating: FloatingMascot?
    private var window: NSWindow?
    private var observer: NSObjectProtocol?
    private var announced = false
    private var keyMonitor: Any?

    func applicationDidFinishLaunching(_ note: Notification) {
        Self.capLog()
        let mascot = Self.loadMascot()
        Self.adoptOldSettings()
        NSLog("work-state: launching, mascot=\(mascot == nil ? "MISSING" : "loaded")")
        store = Store(mascot: mascot)

        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        // Primary click opens immediately; secondary click keeps maintenance actions.
        statusItem.button?.target = self
        statusItem.button?.action = #selector(statusMascotClicked(_:))
        statusItem.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])

        // Redrawing the status item is the one thing SwiftUI does not do for us.
        observer = NotificationCenter.default.addObserver(
            forName: Pulse.tickNote, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.drawStatusItem(); self?.floating?.sync() }
            }

        floating = FloatingMascot(store: store, openWindow: { [weak self] in self?.openWindow() },
            mainWindowIsVisible: { [weak self] in self?.window?.isVisible == true }) { [weak self] in
            guard let self else { return NSMenu() }
            let menu = NSMenu(); menu.autoenablesItems = false; menu.delegate = self
            self.menuNeedsUpdate(menu)
            return menu
        }
        store.onPetMascot = { [weak self] in self?.petFloating() }
        store.onStrollNow = { [weak self] in self?.strollFloating() }
        store.onResetMascotPosition = { [weak self] in self?.resetFloating() }
        Pulse.shared.audience = { [weak self] in
            guard let self, let w = self.window, w.isVisible, w.occlusionState.contains(.visible) else { return .nobody }
            return self.store.page == .mascots ? .everyTick : .everyPicture
        }
        installKeyboardShortcuts()
        Notifier.center?.delegate = self
        store.start()
        drawStatusItem()
        floating?.sync()
        openWindow()
        startTestAffordances()
    }

    /// For checking a scratch copy from a shell, where a menu-bar app's
    /// window cannot be screenshotted or clicked: `WS_APP_PAGE=space` opens
    /// on that page, and `WS_APP_SNAPSHOT=/path.png` writes the window's own
    /// drawing there every two seconds (no screen-recording permission needed),
    /// `WS_APP_FOCUS=/path` opens one folder's detail. All off unless set.
    private func startTestAffordances() {
        let env = ProcessInfo.processInfo.environment
        // `WS_APP_CLICK=640,266;747,566`: clicks in the window, in points from
        // its top left, a second and a half apart once the page has loaded.
        for (i, at) in (env["WS_APP_CLICK"] ?? "").split(separator: ";").enumerated() {
            let p = at.split(separator: ",").compactMap { Double($0) }
            guard p.count == 2 else { continue }
            DispatchQueue.main.asyncAfter(deadline: .now() + 7 + 1.5 * Double(i)) { [weak self] in
                guard let w = self?.window else { return }
                // Pressed for a moment, as a hand does: a tap on a row needs that.
                for (i, type) in [NSEvent.EventType.leftMouseDown, .leftMouseUp].enumerated() {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.08 * Double(i)) {
                        if let e = NSEvent.mouseEvent(with: type, location: NSPoint(x: p[0], y: w.frame.height - p[1]), modifierFlags: [],
                                                      timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: w.windowNumber,
                                                      context: nil, eventNumber: 0, clickCount: 1, pressure: type == .leftMouseDown ? 1 : 0) {
                            NSApp.postEvent(e, atStart: false)
                        }
                    }
                }
            }
        }
        switch env["WS_APP_PAGE"] {
        case "space"?: store.page = .space
        case "folders"?: store.page = .folders
        case "running"?: store.page = .running
        case "kept"?: store.page = .kept
        case "mascots"?: store.page = .mascots
        default: break
        }
        // `WS_APP_TAB=look` picks one of that page's tabs.
        if let tab = Store.Tab(rawValue: env["WS_APP_TAB"] ?? "") { store.go(store.page, tab) }
        // `WS_APP_MEASURE=1` presses "Measure this Mac" once the window is up.
        if env["WS_APP_MEASURE"] == "1" {
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in self?.store.readSpace(measure: true) }
        }
        // `WS_APP_CLEAR=npm,yarn` opens the review for those caches, and
        // `WS_APP_SETTINGS=1` opens Settings.
        if let names = env["WS_APP_CLEAR"], !names.isEmpty {
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
                self?.store.reviewClear(names.split(separator: ",").map(String.init))
            }
            // `WS_APP_CLEAR_YES=1` then really clears them: made-up homes only.
            if env["WS_APP_CLEAR_YES"] == "1" {
                DispatchQueue.main.asyncAfter(deadline: .now() + 7) { [weak self] in self?.store.commitClear() }
            }
        }
        if env["WS_APP_SETTINGS"] == "1" { store.showingSettings = true }
        // `WS_APP_FOCUS=/path/to/worktree` opens that folder's detail on
        // the Folders page.
        if let focus = env["WS_APP_FOCUS"], !focus.isEmpty {
            store.go(.folders, .folders)
            store.focusPath = focus
            // `WS_APP_REVIEW=delete` opens that folder's delete review, and
            // `WS_APP_RETURN=1` then presses Return on the sheet: what a stray
            // keystroke would do. Nothing on the sheet should act on it.
            if env["WS_APP_REVIEW"] == "delete" {
                DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
                    self?.store.preview(Store.Action(kind: .reap, paths: [focus], folders: true))
                }
                if env["WS_APP_RETURN"] == "1" {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self] in
                        guard let sheet = self?.window?.attachedSheet,
                              let ev = NSEvent.keyEvent(
                                with: .keyDown, location: .zero, modifierFlags: [],
                                timestamp: ProcessInfo.processInfo.systemUptime,
                                windowNumber: sheet.windowNumber, context: nil,
                                characters: "\r", charactersIgnoringModifiers: "\r",
                                isARepeat: false, keyCode: 36)
                        else { NSLog("ws-test: no sheet to press Return on"); return }
                        let handled = sheet.performKeyEquivalent(with: ev)
                        if !handled { sheet.sendEvent(ev) }
                        NSLog("ws-test: Return sent to sheet, key equivalent handled: \(handled)")
                    }
                }
            }
        }
        guard let path = env["WS_APP_SNAPSHOT"], !path.isEmpty else { return }
        let t = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let view = self?.window?.contentView,
                      let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
                view.cacheDisplay(in: view.bounds, to: rep)
                try? rep.representation(using: .png, properties: [:])?
                    .write(to: URL(fileURLWithPath: path), options: .atomic)
                // So is a popover.
                if let pop = NSApp.windows.first(where: { $0.isVisible && $0.className.contains("Popover") })?.contentView,
                   let prep = pop.bitmapImageRepForCachingDisplay(in: pop.bounds) {
                    pop.cacheDisplay(in: pop.bounds, to: prep)
                    try? prep.representation(using: .png, properties: [:])?
                        .write(to: URL(fileURLWithPath: path.replacingOccurrences(of: ".png", with: "-pop.png")), options: .atomic)
                }
                // A confirm sheet is its own window: written beside it.
                if let sheet = self?.window?.attachedSheet?.contentView,
                   let srep = sheet.bitmapImageRepForCachingDisplay(in: sheet.bounds) {
                    sheet.cacheDisplay(in: sheet.bounds, to: srep)
                    try? srep.representation(using: .png, properties: [:])?
                        .write(to: URL(fileURLWithPath: path.replacingOccurrences(of: ".png", with: "-sheet.png")),
                               options: .atomic)
                }
            }
        }
        t.tolerance = 0.2
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        DispatchQueue.main.async { [weak self] in
            self?.openWindow()
            completionHandler()
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        store.prepareToQuit() ? .terminateNow : .terminateCancel
    }

    /// An accessory app has no menu bar to hang key equivalents on, so the
    /// shortcuts are matched here — and only while our own window has focus, or
    /// they would fire over whatever the person is actually typing in.
    private func installKeyboardShortcuts() {
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
                .subtracting([.function, .numericPad, .capsLock])
            guard let self, let window = self.window, window.isKeyWindow else { return event }
            let key = event.charactersIgnoringModifiers?.lowercased()
            // A sheet owns its keys: nothing here may act behind a confirm.
            if window.attachedSheet != nil { return event }
            // The arrows turn a page, unless someone is typing.
            if mods.isEmpty, !(window.firstResponder is NSText), let step = [123: -1, 124: 1][Int(event.keyCode)] {
                self.store.turn.send(step); return nil
            }
            guard mods == .command else { return event }
            switch key {
            case "q": self.store.quit(); return nil
            case "w": window.orderOut(nil); return nil
            case "r": self.store.refresh(measureDisk: true); return nil
            case "f": self.store.focusTheFilter(); return nil
            case "1": self.store.go(.space); return nil
            case "2": self.store.go(.folders); return nil
            case "3": self.store.go(.running); return nil
            case "4": self.store.go(.kept); return nil
            case ",": self.store.showingSettings = true; return nil
            default: return event
            }
        }
    }

    /// launchd appends every launch's output to one file and never rotates
    /// it. Keep the tail. launchd opened the file with O_APPEND, so writes after
    /// the truncate land at the new end rather than at a stale offset.
    /// Each rename moved the bundle id — com.samiesmilz.wtmanager, then
    /// com.samiesmilz.workstation, now com.samiesmilz.workstate — and each
    /// move gives the app a fresh, empty defaults domain. Copy the old ones
    /// across once, newest first, so a key the person changed after the
    /// previous rename wins over its older value: history, PR lifecycle,
    /// mascot, apps. Keys keep their `wtmanager.` prefix; only the domain
    /// they live in changed. Earlier renames' "already adopted" flags are
    /// left behind; they meant nothing outside their own domain.
    static func adoptOldSettings() {
        let d = UserDefaults.standard
        let flag = "workstate.adoptedOldSettings"
        guard !d.bool(forKey: flag) else { return }
        for (domain, name) in [("com.samiesmilz.workstation", "work-station"),
                               ("com.samiesmilz.wtmanager", "wt-manager")] {
            guard let old = d.persistentDomain(forName: domain) else { continue }
            var copied = 0
            for (k, v) in old where !k.hasSuffix(".adoptedWtManagerSettings") && d.object(forKey: k) == nil {
                d.set(v, forKey: k); copied += 1
            }
            NSLog("work-state: adopted \(copied) settings from \(name)")
        }
        d.set(true, forKey: flag)
    }

    static func capLog(limit: UInt64 = 512 * 1024, keep: Int = 128 * 1024) {
        let path = NSString(string: "~/Library/Logs/work-state.log").expandingTildeInPath
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: path),
              let size = attrs[.size] as? UInt64, size > limit,
              let fh = FileHandle(forUpdatingAtPath: path) else { return }
        defer { try? fh.close() }
        guard let _ = try? fh.seek(toOffset: size - UInt64(keep)),
              let tail = try? fh.readToEnd() else { return }
        // Start on a whole line.
        let cut = tail.firstIndex(of: 0x0a).map { tail.index(after: $0) } ?? tail.startIndex
        try? fh.truncate(atOffset: 0)
        try? fh.seek(toOffset: 0)
        try? fh.write(contentsOf: tail[cut...])
        NSLog("work-state: log capped from \(size) bytes")
    }

    private static func loadMascot() -> Mascot? {
        if let url = Bundle.main.url(forResource: "mascot", withExtension: "json"),
           let m = Mascot.load(url) { return m }
        NSLog("work-state: mascot.json not found in bundle, trying the checkout")
        let dev = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("Resources/mascot.json")
        return Mascot.load(dev)
    }

    // MARK: - menu bar

    /// What the status item last drew. The clock ticks at 0.22s so the blink
    /// has somewhere to happen, but the *picture* only changes on one tick in
    /// three (the wag) and two in twenty-seven (the blink) — rasterising the
    /// same 22x23 sprite the other three times a second is work nobody sees.
    private var drawn: String?

    private func drawStatusItem() {
        guard let button = statusItem.button else { return }
        // Only what needs you: folders with work saved nowhere else.
        let n = store.folderRows.filter { $0.folder?.verdict == "unsaved" }.count
        let wag = Pulse.shared.wag, blinking = Pulse.shared.blinking
        let key = "\(store.face?.gauge ?? -1)/\(blinking ? "shut" : store.face?.eyes ?? "")"
            + "/\(wag)/\(store.skin)/\(store.figure)/\(store.face?.tint ?? "")/\(store.face?.mood ?? "working")/\(n)"
        if key == drawn { return }
        drawn = key
        if let image = store.image(height: NSStatusBar.system.thickness,
                                   frame: wag, blinking: blinking, showSignal: false) {
            image.isTemplate = false
            button.image = image
            button.title = n > 0 ? " \(n)" : ""
            if !announced {
                announced = true
                NSLog("work-state: status item drawn, image \(Int(image.size.width))x\(Int(image.size.height))pt")
            }
        } else {
            // Never leave the button with neither an image nor a title: it then
            // has zero width and is simply not there, which from outside looks
            // exactly like the app having failed to start.
            button.image = nil
            button.title = n > 0 ? "ws \(n)" : "ws"
        }
        button.toolTip = "\(store.error ?? store.face?.meaning ?? "work-state") · click to open; right-click for more actions"
    }

    @objc private func statusMascotClicked(_ sender: NSStatusBarButton) {
        if NSApp.currentEvent?.type == .rightMouseUp {
            let menu = NSMenu(); menu.autoenablesItems = false
            menuNeedsUpdate(menu)
            menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.minY), in: sender)
        } else {
            openWindow()
        }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        // The summary, as the design draws it: what could be freed, then each
        // verdict with folders in it.
        let rows: [Worktree] = store.folderRows
        func count(_ verdict: String) -> Int { rows.filter { $0.folder?.verdict == verdict }.count }
        var lines: [(String, Color, Int, Bool)] = []
        if count("unsaved") > 0 { lines.append(("Unsaved work", Palette.riskInk, count("unsaved"), true)) }
        if count("agent") > 0 { lines.append(("Agent running", Palette.agentInk, count("agent"), false)) }
        if count("safe") > 0 { lines.append(("Safe to delete", Palette.safeInk, count("safe"), false)) }
        let free: String? = store.freeable.flatMap { $0.totalKb > 0 ? Store.human($0.totalKb) : nil }
        if free != nil || !lines.isEmpty {
            let summary = NSMenuItem()
            let host = NSHostingView(rootView: MenuSummary(free: free, rows: lines))
            host.frame = NSRect(origin: .zero, size: host.fittingSize)
            summary.view = host
            menu.addItem(summary)
            menu.addItem(.separator())
        } else if let f = store.face {
            let m = NSMenuItem(title: f.meaning, action: nil, keyEquivalent: "")
            m.isEnabled = false
            menu.addItem(m)
            menu.addItem(.separator())
        }
        if store.diskNotifications, let nudge = store.watch.current {
            let m = item(nudge.title, #selector(followNudge), key: "")
            menu.addItem(m)
            menu.addItem(.separator())
        }
        if store.mergeNudges, let nudge = store.prLifecycle.pending.first {
            let name: String = nudge.paths.first.map { URL(fileURLWithPath: $0).lastPathComponent } ?? nudge.repo
            menu.addItem(item("PR #\(nudge.number) merged · \(name) · Review", #selector(openWindow), key: ""))
            menu.addItem(.separator())
        } else if store.mergeNudges, let review = store.prLifecycle.pendingReviews.first {
            let name: String = review.paths.first.map { URL(fileURLWithPath: $0).lastPathComponent } ?? review.repo
            menu.addItem(item("Reviewed PR #\(review.number) · \(name) · Clean up", #selector(openWindow), key: ""))
            menu.addItem(.separator())
        }
        menu.addItem(item("Open work-state", #selector(openWindow), key: "o"))
        menu.addItem(item("Refresh", #selector(refresh), key: "r"))
        menu.addItem(item("Settings…", #selector(watchedFolders), key: ","))
        menu.addItem(.separator())
        let floatingItem = item("Show floating mascot", #selector(toggleFloating), key: "")
        floatingItem.state = store.floatingMascot ? .on : .off
        menu.addItem(floatingItem)
        let wanderItem = item("Let the mascot wander", #selector(toggleWandering), key: "")
        wanderItem.state = store.mascotWanders ? .on : .off
        menu.addItem(wanderItem)
        if store.floatingMascot {
            menu.addItem(item("Pet \(store.currentMascotName)", #selector(petFloating), key: ""))
            let strollTitle = MascotWander.staysRooted(figure: store.figure) ? "Catch a breeze" : "Take a stroll now"
            menu.addItem(item(strollTitle, #selector(strollFloating), key: ""))
        }
        menu.addItem(item("Reset mascot position", #selector(resetFloating), key: ""))
        menu.addItem(item("Check for updates…", #selector(checkUpdates), key: ""))
        let updateState = NSMenuItem(title: store.updates.status, action: nil, keyEquivalent: "")
        updateState.isEnabled = false
        menu.addItem(updateState)
        if let url = store.updates.availableURL {
            let release = NSMenuItem(title: "Open update instructions…", action: #selector(openUpdate), keyEquivalent: "")
            release.representedObject = url; release.target = self; menu.addItem(release)
        }
        menu.addItem(.separator())
        let quitItem = item("Quit", #selector(quitApp), key: "q")
        quitItem.isEnabled = !store.working
        menu.addItem(quitItem)
    }

    @objc private func followNudge() { openWindow(); store.watch.current.map(store.follow) }
    @objc private func toggleFloating() { store.floatingMascot.toggle(); floating?.sync() }
    @objc private func toggleWandering() { store.mascotWanders.toggle(); floating?.sync() }
    @objc private func petFloating() { store.floatingMascot = true; floating?.pet() }
    @objc private func strollFloating() { store.floatingMascot = true; floating?.strollNow() }
    @objc private func resetFloating() { store.floatingMascot = true; floating?.resetPosition(); floating?.sync() }
    @objc private func quitApp() { store.quit() }
    @objc private func checkUpdates() { store.updates.check(manual: true) }
    @objc private func openUpdate() { if let url = store.updates.availableURL { NSWorkspace.shared.open(url) } }

    /// The window's own numbers, for a glance from the menu bar: what could
    /// be freed, then each verdict that has folders in it.
    private func statusLines() -> [String] {
        var lines: [String] = []
        if let free = store.freeable, free.totalKb > 0 {
            lines.append(Store.human(free.totalKb) + " you could free")
        }
        let rows: [Worktree] = store.folderRows
        func count(_ verdict: String) -> Int { rows.filter { $0.folder?.verdict == verdict }.count }
        let unsaved: Int = count("unsaved"), agents: Int = count("agent"), safe: Int = count("safe")
        if unsaved > 0 { lines.append("Unsaved work: \(unsaved)") }
        if agents > 0 { lines.append("Agent running: \(agents)") }
        if safe > 0 { lines.append("Safe to delete: \(safe)") }
        return lines
    }

    private func item(_ title: String, _ action: Selector, key: String,
                      target: AnyObject? = nil) -> NSMenuItem {
        let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
        i.target = target ?? self
        return i
    }

    // MARK: - window

    // MARK: sizing
    //
    // The rule: never wider than half the screen, never taller than the screen,
    // and no taller than the content needs. Expressed against the screen the
    // window is on, not as constants, because an external display changes
    // every number. Measured before this existed: the window opened at 980pt
    // (57% of a 1728pt screen), its minimum was 860 (50%, so nothing to
    // spare), and its height ratcheted 660 -> 2215 across restarts - a
    // resize request to 600 tall was ignored outright, because the hosting
    // view's intrinsic height was a required constraint. Once the window is
    // taller than the screen its bottom edge and resize grip are unreachable,
    // and a window the person cannot recover is a bug however it got there.

    struct Limits {
        let min: NSSize
        let max: NSSize
        let ideal: NSSize
    }

    static func limits(for screen: NSScreen?, contentNeeds: CGFloat) -> Limits {
        let vf = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 850)
        let margin: CGFloat = 48
        // Narrow enough for one column; below it the bar's tabs would be cut.
        let minW: CGFloat = 660
        let maxW = max(minW, floor(vf.width - 16))
        let maxH = max(600, floor(vf.height - margin))
        // Short of this a page would have to scroll.
        let minH: CGFloat = 600
        // A ceiling is not a default: comfortably under it, so there is room
        // to drag either way.
        let idealW = Swift.min(Swift.max(minW, 1180), maxW)
        let idealH = Swift.min(Swift.max(800, ceil(contentNeeds)), maxH)
        return Limits(min: NSSize(width: minW, height: minH),
                      max: NSSize(width: maxW, height: maxH),
                      ideal: NSSize(width: idealW, height: idealH))
    }

    /// Whether a person can still grab this frame: enough of its title bar is
    /// on some screen. Lying wholly inside one screen is the wrong test. A
    /// window on its way to a second display straddles both, and one parked
    /// half off an edge was put there on purpose. The frames this exists to
    /// catch - 961pt below the screen - have no title bar on any screen at all.
    private static func reachable(_ frame: NSRect) -> Bool {
        let bar = NSRect(x: frame.minX, y: frame.maxY - 28, width: frame.width, height: 28)
        return NSScreen.screens.contains {
            let i = $0.visibleFrame.intersection(bar)
            return !i.isNull && i.width >= 80
        }
    }

    /// Apply the limits of the screen the window is on. A frame too big for it
    /// shrinks in place, top edge kept; only a frame nobody can reach is moved,
    /// back to the middle at the ideal size. A saved frame is honoured whenever
    /// it can be grabbed.
    private func clamp(_ w: NSWindow, contentNeeds: CGFloat) {
        let screen = w.screen ?? NSScreen.main
        let lim = Self.limits(for: screen, contentNeeds: contentNeeds)
        w.contentMinSize = lim.min
        w.contentMaxSize = lim.max
        let vf = screen?.visibleFrame ?? .zero
        let content = w.contentRect(forFrameRect: w.frame)
        let lost = !Self.reachable(w.frame)
        let sized = content.width <= lim.max.width && content.height <= lim.max.height
            && content.width >= lim.min.width && content.height >= lim.min.height
        if sized && !lost { return }
        if lost {
            w.setContentSize(lim.ideal)
            w.center()
        } else {
            let size = NSSize(width: Swift.min(Swift.max(content.width, lim.min.width), lim.max.width),
                              height: Swift.min(Swift.max(content.height, lim.min.height), lim.max.height))
            var f = w.frameRect(forContentRect: NSRect(origin: .zero, size: size))
            f.origin = NSPoint(x: w.frame.minX, y: w.frame.maxY - f.height)
            if vf != .zero {
                f.origin.y = Swift.min(Swift.max(f.origin.y, vf.minY), vf.maxY - f.height)
            }
            w.setFrame(f, display: true)
        }
        NSLog("work-state: window frame clamped to \(Int(w.frame.width))x\(Int(w.frame.height)) "
              + "(screen \(Int(vf.width))x\(Int(vf.height)), \(lost ? "recentred" : "kept in place"))")
    }

    /// Waits for the hand to let go before correcting anything.
    ///
    /// `windowDidChangeScreen` fires the moment a dragged window is more on
    /// the other display than on this one, mid-drag. Resizing and centring it
    /// there fought the drag: the window jumped back under the cursor, and
    /// moving it to a second screen did not work at all.
    private var settling: Timer?

    private func clampWhenSettled() {
        settling?.invalidate()
        settling = Timer.scheduledTimer(withTimeInterval: 0.15, repeats: true) { [weak self] t in
            guard NSEvent.pressedMouseButtons == 0 else { return }
            t.invalidate()
            Task { @MainActor in
                guard let self, let w = self.window else { return }
                self.clamp(w, contentNeeds: w.contentRect(forFrameRect: w.frame).height)
            }
        }
    }

    /// The window's own buttons on the top bar's line. AppKit puts them back
    /// on every resize, so this is asked again after each.
    private func seatButtons() {
        guard let w = window, !w.styleMask.contains(.fullScreen),
              let close = w.standardWindowButton(.closeButton), let bar = close.superview?.superview else { return }
        bar.frame = NSRect(x: 0, y: w.frame.height - TopBar.height, width: w.frame.width, height: TopBar.height)
        for kind in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] {
            guard let b = w.standardWindowButton(kind) else { continue }
            b.setFrameOrigin(NSPoint(x: b.frame.minX, y: ((TopBar.height - b.frame.height) / 2).rounded()))
        }
    }

    func windowDidResize(_ notification: Notification) { seatButtons() }

    func windowDidBecomeKey(_ notification: Notification) {
        seatButtons()
        store.catchUp()
    }

    func windowDidChangeScreen(_ notification: Notification) {
        clampWhenSettled()
    }

    @objc private func openWindow() {
        if window == nil {
            let lim = Self.limits(for: NSScreen.main, contentNeeds: 0)
            let w = NSWindow(contentRect: NSRect(origin: .zero, size: lim.ideal),
                             styleMask: [.titled, .closable, .miniaturizable, .resizable,
                                         .fullSizeContentView],
                             backing: .buffered, defer: false)
            w.title = "work-state"   // shown in Mission Control and the window list
            w.titlebarAppearsTransparent = true
            w.titleVisibility = .hidden
            // RootView paints opaque grounds across the full window; keeping
            // the window opaque avoids paying WindowServer blur compositing.
            w.isOpaque = true
            w.isReleasedWhenClosed = false          // reopened, not rebuilt
            w.delegate = self

            let backdrop = NSView()
            let host = NSHostingView(rootView: RootView(store: store))
            // Constraints rather than a frame copied from `backdrop.bounds`:
            // the backdrop has no size until it becomes the content view, so
            // copying its bounds here pins the content at the wrong size and
            // autoresizing then scales the mistake. That is what clipped the
            // left edge and the counts on the right.
            host.translatesAutoresizingMaskIntoConstraints = false
            // The host must never size the window. Its default sizing options
            // report the SwiftUI content's *ideal* size as an intrinsic size,
            // and a ScrollView's ideal height is the height of everything in
            // it - so with the host pinned to the content view, each card that
            // arrived made the window taller. Measured: 717pt at launch, 2041pt
            // three minutes later, on a 1084pt screen, origin at y = -957. The
            // window owns its size; the content scrolls inside whatever it gets.
            host.sizingOptions = []
            // No safe area. A titled window reports its title bar as a top
            // safe-area inset even with `fullSizeContentView`, and SwiftUI
            // honours it — so the header sat 28pt below a title bar that is
            // not drawn, under traffic lights the layout was already making
            // room for. Measured before this: 40pt of nothing above Wity.
            // The top bar leaves room for the lights and sits on their line.
            backdrop.addSubview(host)
            NSLayoutConstraint.activate([
                host.leadingAnchor.constraint(equalTo: backdrop.leadingAnchor),
                host.trailingAnchor.constraint(equalTo: backdrop.trailingAnchor),
                host.topAnchor.constraint(equalTo: backdrop.topAnchor),
                host.bottomAnchor.constraint(equalTo: backdrop.bottomAnchor),
            ])
            w.contentView = backdrop
            if let close = w.standardWindowButton(.closeButton) {
                let f = close.convert(close.bounds, to: nil)
                NSLog("work-state: traffic lights occupy y \(Int(w.frame.height - f.maxY))–\(Int(w.frame.height - f.minY)) from the top, x to \(Int(f.maxX))")
            }
            // Measured on both sides of the fix, because the whole diagnosis
            // of "40pt of nothing above Wity" rests on this number being the
            // title bar rather than a padding somebody typed.
            NSLog("work-state: safe area top before \(host.safeAreaInsets.top)")
            // 13.3 is where `safeAreaRegions` arrived. Below it the window
            // keeps the phantom inset; the alternative is a negative padding
            // guessed against a title bar height we would not be reading.
            if #available(macOS 13.3, *) { host.safeAreaRegions = [] }
            host.layoutSubtreeIfNeeded()
            NSLog("work-state: safe area top after \(host.safeAreaInsets.top)")
            // What the content asks for right now - the header and the first
            // card, before any envelope - is the honest default height. Once
            // data arrives the content scrolls; the window does not follow it.
            host.layoutSubtreeIfNeeded()
            let needs = host.fittingSize.height
            w.setContentSize(Self.limits(for: NSScreen.main, contentNeeds: needs).ideal)
            w.center()
            // Bumped three times: v2 for a frame narrower than the layout; v3
            // for frames saved by a window that had grown itself off screen;
            // v4 for the screen-relative limits, so no earlier frame is
            // restored unclamped; v6 for two panes again.
            w.setFrameAutosaveName("wtmanager.window.v6")
            clamp(w, contentNeeds: needs)
            window = w
            seatButtons()
        }
        // `WS_APP_HIDDEN=1` (scratch checks only): drawn, snapshotted, never
        // seen or clicked. A visible test window opens under the owner's
        // pointer, and a click meant for something else lands in it.
        if ProcessInfo.processInfo.environment["WS_APP_HIDDEN"] == "1", let w = window {
            w.alphaValue = 0
            w.ignoresMouseEvents = true
            // `WS_APP_TALL=1`: the whole page in one picture.
            if ProcessInfo.processInfo.environment["WS_APP_TALL"] == "1" {
                w.contentMaxSize = NSSize(width: 1040, height: 2600)
                w.setContentSize(NSSize(width: 1040, height: 2600))
            }
            // `WS_APP_SIZE=700x900`: how the page sits in that window.
            let asked = (ProcessInfo.processInfo.environment["WS_APP_SIZE"] ?? "").split(separator: "x").compactMap { Double($0) }
            if asked.count == 2 {
                w.contentMaxSize = NSSize(width: 4000, height: 4000)
                w.setContentSize(NSSize(width: asked[0], height: asked[1]))
            }
            // A hidden window does not pick up the chosen theme by itself.
            if store.theme == "dark" { w.appearance = NSAppearance(named: .darkAqua) }
            w.orderFront(nil)
            return
        }
        NSApp.activate(ignoringOtherApps: true)
        if window?.isMiniaturized == true { window?.deminiaturize(nil) }
        window?.makeKeyAndOrderFront(nil)
    }

    private func toggleWindow() {
        if let w = window, w.isVisible, w.isKeyWindow { w.orderOut(nil) } else { openWindow() }
    }

    /// Closing hides. An agent app has no Dock icon to reopen from, so a window
    /// that truly closed would leave the menu bar as the only way back.
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    @objc private func refresh() { store.refresh(measureDisk: true) }
    @objc private func watchedFolders() {
        openWindow()
        store.showingSettings = true
    }
}

private var delegateAssocKey: UInt8 = 0

// The delegate is main-actor isolated, so the entry point has to be too.
@MainActor
func start() {
    let app = NSApplication.shared
    let delegate = AppDelegate()
    app.delegate = delegate
    // .accessory: a status item and floating panels, no Dock icon and no menu
    // bar of its own.
    app.setActivationPolicy(.accessory)
    // NSApplication does not retain its delegate, and nothing else here holds
    // it, so without this it deallocates and takes the store with it.
    objc_setAssociatedObject(app, &delegateAssocKey, delegate, .OBJC_ASSOCIATION_RETAIN)
    app.run()
}

// Top-level code already runs on the main thread; Swift 6 just needs telling.
MainActor.assumeIsolated { start() }
