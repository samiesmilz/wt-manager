import AppKit
import SwiftUI
import WTManagerKit

/// An optional companion, with a direct window shortcut and a secondary context menu.
/// The window stays nonactivating so moving it never steals keyboard focus.
@MainActor
final class FloatingMascot {
    private let store: Store
    private let panel: NSPanel
    private let view: FloatingMascotView
    private var screenObserver: NSObjectProtocol?
    private var drawn: String?
    private var renderedWalking = false
    private var speech: NSPanel?
    private var spoken: String?
    private var wanderPlanner = MascotWander()
    private var wanderWork: DispatchWorkItem?
    private var gaitWork: DispatchWorkItem?
    private var walking = false
    private var walkFrame = 0
    private var firstWander = true
    private var facesLeft = false
    private var returningHome = false
    private var legsLeft = 0
    private var homeOrigin = NSPoint.zero
    private var rootedStartedAt: TimeInterval?
    private var movingFigure: String?
    private var speechOrigin: NSPoint?
    private var legStartedAt: TimeInterval = 0
    private var legOrigin = NSPoint.zero
    private var legDestination = NSPoint.zero
    private var legGoingHome = false
    private var legDistance: Double = 0
    private var userInteracting = false
    private let traceMovement = ProcessInfo.processInfo.environment["WT_MANAGER_TRACE_WANDER"] == "1"
    private let openWindow: () -> Void
    private let mainWindowIsVisible: () -> Bool
    private let positionKey = "wtmanager.floatingPosition.v1"
    /// Panel size scales with the user's chosen desktop companion size while
    /// preserving the bottom-left 10pt inset so saved positions stay anchored.
    private var currentScaleKey = "medium"
    private var size: NSSize = NSSize(width: 112, height: 184)
    private var forcedStroll = false
    private var petStartedAt: TimeInterval?
    private var settleStartedAt: TimeInterval?

    private static func layoutMetrics(for scale: String) -> (panel: NSSize, drawSide: CGFloat, fetchHeight: CGFloat) {
        switch scale {
        case "small":  return (NSSize(width: 96, height: 168), 48, 64)
        case "large":  return (NSSize(width: 144, height: 216), 96, 96)
        default:       return (NSSize(width: 112, height: 184), 64, 69)
        }
    }

    // The disk balloon. See `DiskBalloon` and `BalloonSwing`.
    private enum Content: Equatable { case none, measuring, unknown, value(Int) }
    private var content: Content = .none
    private var level: DiskBalloon.Level?
    private var swing = BalloonSwing(seed: UInt64(Date().timeIntervalSince1970))
    private var mirrored = false
    private var balloonTimer: Timer?
    private var screenAsleep = false
    private var sessionAway = false
    private var workspaceObservers: [NSObjectProtocol] = []
    private var lastTick: TimeInterval = 0
    private var lastOrigin: NSPoint?
    private var lastSpeed: CGFloat = 0
    private var tag: (text: String, colour: DiskBalloon.Colour, until: TimeInterval)?
    private var inflateUntil: TimeInterval = 0
    private var release: (start: TimeInterval, scene: BalloonScene)?
    private var freeFraction: Double?
    private var freeCheckedAt: TimeInterval = -.infinity
    private var pose = (frame: 0, walking: false, facesLeft: false)

    init(store: Store, openWindow: @escaping () -> Void,
         mainWindowIsVisible: @escaping () -> Bool, menu: @escaping () -> NSMenu) {
        self.openWindow = openWindow
        self.mainWindowIsVisible = mainWindowIsVisible
        self.store = store
        currentScaleKey = store.mascotScale
        let metrics = Self.layoutMetrics(for: currentScaleKey)
        size = metrics.panel
        panel = NSPanel(contentRect: NSRect(origin: .zero, size: size),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.title = "work-station floating mascot"
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        view = FloatingMascotView(frame: NSRect(origin: .zero, size: size))
        view.drawSide = metrics.drawSide
        panel.contentView = view
        view.makeMenu = menu
        view.openWindow = openWindow
        view.didMove = { [weak self] in
            self?.keepReachableAndSave(userInitiated: true)
            self?.triggerLandingSettle()
        }
        view.interactionBegan = { [weak self] point, local in
            self?.interruptForUser(globalPoint: point, localPoint: local)
        }
        view.interactionEnded = { [weak self] in self?.userInteracting = false }
        view.balloonClicked = { [weak self] in
            self?.store.showFreeable()
            self?.openWindow()
        }
        view.onPet = { [weak self] in self?.pet() }
        view.onHoverChanged = { [weak self] in self?.sync() }
        // Only the character and its balloon catch the mouse; see
        // `updateClickThrough`.
        view.setAccessibilityElement(true)
        view.setAccessibilityRole(.button)
        view.setAccessibilityLabel("Open work-station")
        view.setAccessibilityHelp("Click to open work-station. Drag to move. Optional strolls can be interrupted with a click or drag.")
        restorePosition()
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.stopWander(at: nil)
                    self?.keepReachableAndSave(userInitiated: false)
                }
            }
        let ws = NSWorkspace.shared.notificationCenter
        func watch(_ name: Notification.Name, _ update: @escaping (FloatingMascot) -> Void) {
            workspaceObservers.append(ws.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    update(self)
                    self.updateBalloonTimer()
                }
            })
        }
        watch(NSWorkspace.screensDidSleepNotification) { $0.screenAsleep = true }
        watch(NSWorkspace.screensDidWakeNotification) { $0.screenAsleep = false }
        watch(NSWorkspace.sessionDidResignActiveNotification) { $0.sessionAway = true }
        watch(NSWorkspace.sessionDidBecomeActiveNotification) { $0.sessionAway = false }
    }

    deinit {
        balloonTimer?.invalidate()
        wanderWork?.cancel()
        gaitWork?.cancel()
        if let screenObserver { NotificationCenter.default.removeObserver(screenObserver) }
        let ws = NSWorkspace.shared.notificationCenter
        for obs in workspaceObservers { ws.removeObserver(obs) }
    }

    func sync() {
        guard store.floatingMascot else {
            stopWander(at: nil)
            balloonTimer?.invalidate()
            balloonTimer = nil
            panel.orderOut(nil)
            speech?.orderOut(nil)
            return
        }
        if currentScaleKey != store.mascotScale {
            currentScaleKey = store.mascotScale
            let metrics = Self.layoutMetrics(for: currentScaleKey)
            size = metrics.panel
            view.drawSide = metrics.drawSide
            let origin = panel.frame.origin
            let frame = FloatingPlacement.frame(origin: origin, size: size,
                                                screens: NSScreen.screens.map(\.visibleFrame))
            panel.setFrame(frame, display: true)
            view.frame = NSRect(origin: .zero, size: size)
            drawn = nil
        }
        if let movingFigure, movingFigure != store.figure { stopWander(at: nil); firstWander = true }
        let pulse = Pulse.shared
        syncWander()
        let frame = walking ? walkFrame : pulse.wag
        let petting = petStartedAt != nil
        // Looks up when the balloon drifts over its head, or perks up when hovered.
        let glancing = !walking && !petting && !reduceMotion
            && ((view.balloon?.hand != nil && swing.angle < -15) || view.isHovered)
        let metrics = Self.layoutMetrics(for: currentScaleKey)
        let key = "\(store.figure)/\(store.skin)/\(currentScaleKey)/\(store.face?.gauge ?? 0)/\(store.face?.eyes ?? "shut")/\(store.face?.tint ?? "")/\(store.face?.mood ?? "working")/\(frame)/\(pulse.blinking)/\(glancing)/\(petting)/\(walking)/\(facesLeft)"
        if key != drawn {
            drawn = key
            let transition = renderedWalking != walking && !userInteracting
                && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
            // The balloon replaces the status badge here; the menu bar and the
            // window still carry the mood.
            view.setImage(store.image(height: metrics.fetchHeight, frame: frame,
                blinking: !petting && pulse.blinking, glancing: glancing,
                detailed: true, showSignal: false, walking: walking, facesLeft: facesLeft),
                transitioning: transition)
            renderedWalking = walking
            view.needsDisplay = true
        }
        view.isSleepy = (store.face?.mood == "asleep") && !walking && !reduceMotion
        pose = (frame, walking, facesLeft)
        syncBalloon()
        if !panel.isVisible { panel.orderFrontRegardless() }
        updateClickThrough()
        syncSpeech()
    }

    // MARK: - the disk balloon

    private var reduceMotion: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }

    private func readContent() -> Content {
        guard let env = store.envelope, !env.unconfigured else { return store.envelope == nil ? .measuring : .none }
        if let kb = DiskBalloon.freeableKb(env.worktrees) { return kb < DiskBalloon.emptyKb ? .none : .value(kb) }
        return store.disk == nil ? .measuring : .unknown
    }

    /// How full the disk holding the user's files is, checked once a minute.
    private func refreshFreeFraction(_ now: TimeInterval) {
        guard now - freeCheckedAt > 60 else { return }
        freeCheckedAt = now
        let url = URL(fileURLWithPath: NSHomeDirectory())
        let v = try? url.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey, .volumeTotalCapacityKey])
        if let free = v?.volumeAvailableCapacityForImportantUsage, let total = v?.volumeTotalCapacity, total > 0 {
            freeFraction = Double(free) / Double(total)
        }
    }

    private func syncBalloon() {
        let now = ProcessInfo.processInfo.systemUptime
        refreshFreeFraction(now)
        let next = readContent()
        if next != content {
            switch (content, next) {
            case (.value(let old), .value(let new)):
                if DiskBalloon.crossedStep(from: old, to: new) {
                    let grew = new > old
                    tag = (DiskBalloon.delta(from: old, to: new), grew ? (level?.colour ?? .green) : .green, now + 2.2)
                    if grew { inflateUntil = now + 0.35 }
                }
            case (.value, .none), (.measuring, .none), (.unknown, .none):
                // Nothing left to free: let go, rather than simply vanishing.
                if let scene = scene(now: now), !reduceMotion { release = (now, scene) }
            case (.none, .value):
                swing.settle(); inflateUntil = now + 0.35; release = nil
            default: break
            }
            content = next
        }
        if case .value(let kb) = content {
            level = DiskBalloon.level(gb: Double(kb) / DiskBalloon.gb, freeFraction: freeFraction, previous: level)
            let l = DiskBalloon.label(kb: kb)
            let f = store.freeable
            let parts = f.map { " (\(Store.human($0.finishedKb)) in folders safe to delete, \(Store.human($0.cachesKb)) rebuildable)" } ?? ""
            setToolTip("\(l.number) \(l.unit) you could free\(parts) · click the balloon to see where · click the character to open work-station; drag to move; right-click for more")
        } else {
            setToolTip("\(store.face?.meaning ?? "Reading your repos") · click to open work-station; drag to move; right-click for more actions")
        }
        // Walking left draws everything mirrored; keep the balloon where it is.
        let shouldMirror = pose.walking && pose.facesLeft
        if shouldMirror != mirrored { swing.mirror(); mirrored = shouldMirror }
        if reduceMotion { swing.settle() }
        setBalloon(scene(now: now))
        updateBalloonTimer(now: now)
    }

    private func updateBalloonTimer(now: TimeInterval = ProcessInfo.processInfo.systemUptime) {
        let reactive = petStartedAt != nil || settleStartedAt != nil || view.isSleepy
        let animating = (view.balloon != nil || release != nil || reactive) && !reduceMotion
            && store.floatingMascot && !screenAsleep && !sessionAway
        if animating, balloonTimer == nil {
            lastTick = now
            let t = Timer.scheduledTimer(withTimeInterval: 1.0 / 15, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.tickBalloon() }
            }
            t.tolerance = 0.02
            balloonTimer = t
        } else if !animating, let t = balloonTimer {
            t.invalidate(); balloonTimer = nil
        }
    }

    /// Happy hop + pixel hearts reaction when petted or poked.
    func pet() {
        guard store.floatingMascot else { return }
        let now = ProcessInfo.processInfo.systemUptime
        petStartedAt = now
        if !reduceMotion {
            // Give the balloon a playful little tug too.
            swing.step(dt: 0.06, accel: 120, drift: 0, limits: swingLimits())
        }
        sync()
        updateBalloonTimer(now: now)
    }

    /// Trigger an immediate stroll (or gust sway for Coco), even if autonomous wandering is off.
    func strollNow() {
        guard store.floatingMascot, !reduceMotion, store.plan?.stage != .committing else { return }
        stopWander(at: nil)
        forcedStroll = true
        legsLeft = 1
        returningHome = false
        firstWander = false
        startNextLeg()
    }

    private func triggerLandingSettle() {
        guard !reduceMotion else { return }
        let now = ProcessInfo.processInfo.systemUptime
        settleStartedAt = now
        updateBalloonTimer(now: now)
    }

    /// One step of the swing, driven by the breeze and by how the window moved.
    private func tickBalloon() {
        let now = ProcessInfo.processInfo.systemUptime
        let dt = min(0.1, max(0.001, now - lastTick))
        lastTick = now
        let origin = panel.frame.origin
        let speed = lastOrigin.map { (origin.x - $0.x) / CGFloat(dt) } ?? 0
        let accel = (speed - lastSpeed) / CGFloat(dt)
        lastOrigin = origin; lastSpeed = speed
        // Update hop / hearts / landing settle / sleepy z's.
        var effectsChanged = false
        if let start = petStartedAt {
            let t = now - start
            if t >= 1.15 {
                petStartedAt = nil
                view.hopOffset = 0
                view.petProgress = nil
                drawn = nil
                effectsChanged = true
            } else {
                let hopT = min(1, t / 0.52)
                view.hopOffset = CGFloat(sin(hopT * .pi) * 12)
                view.petProgress = CGFloat(t / 1.15)
                effectsChanged = true
            }
        } else if let start = settleStartedAt {
            let t = now - start
            if t >= 0.24 {
                settleStartedAt = nil
                view.hopOffset = 0
                effectsChanged = true
            } else {
                view.hopOffset = CGFloat(sin((t / 0.24) * .pi) * 4)
                effectsChanged = true
            }
        }
        if view.isSleepy {
            view.sleepPhase = now
            effectsChanged = true
        }
        if effectsChanged { view.needsDisplay = true }
        if case .value = content {
            let limits = swingLimits()
            swing.step(dt: dt, accel: Double(mirrored ? -accel : accel), drift: pose.walking ? -14 : 0,
                       straining: level?.colour == .orange, limits: limits)
        } else if content != .none {
            swing.step(dt: dt, accel: Double(mirrored ? -accel : accel), drift: pose.walking ? -14 : 0,
                       limits: swingLimits())
        }
        if let r = release, now - r.start > 2.6 { release = nil }
        setBalloon(scene(now: now))
        updateClickThrough()
        if view.balloon == nil && release == nil && petStartedAt == nil && settleStartedAt == nil && !view.isSleepy {
            balloonTimer?.invalidate(); balloonTimer = nil
        }
    }

    /// Setting a tooltip rebuilds its tracking, so only when the text changes.
    private func setToolTip(_ text: String) { if view.toolTip != text { view.toolTip = text } }

    /// Redraw only when a pixel would change.
    private func setBalloon(_ next: BalloonScene?) {
        let changed = next?.drawnKey != view.balloon?.drawnKey
        view.balloon = next
        if changed { view.needsDisplay = true }
    }

    /// The hand, in view points.
    private func handPoint() -> NSPoint {
        let rect = view.mascotRect
        let p = store.mascot?.hand(figure: store.figure, frame: pose.frame, walking: pose.walking,
                                   facesLeft: pose.facesLeft, imageSize: rect.size)
            ?? NSPoint(x: rect.width - 4, y: rect.height * 0.4)
        return NSPoint(x: rect.minX + p.x, y: rect.minY + p.y)
    }

    private func pixels() -> (w: Int, h: Int) {
        if case .value = content, let level { return level.size.pixels }
        return DiskBalloon.Size.small.pixels
    }

    /// The angles this window has room for, in the swing's own frame.
    private func swingLimits() -> ClosedRange<Double> {
        let hand = handPoint(), L = BalloonPainter.stringLength
        let half = CGFloat(max(pixels().w, pixels().h)) * BalloonPainter.pixel / 2 + 3
        func deg(_ x: CGFloat) -> Double { Double(asin(max(-1, min(1, x)))) * 180 / .pi }
        let right = deg((view.bounds.width - half - hand.x) / L)
        let left = deg((half - hand.x) / L)
        let screen = max(left, BalloonSwing.range.lowerBound)...min(right, BalloonSwing.range.upperBound)
        let r = mirrored ? (-screen.upperBound)...(-screen.lowerBound) : screen
        return r.lowerBound <= r.upperBound ? r : (r.lowerBound...r.lowerBound)
    }

    private func scene(now: TimeInterval) -> BalloonScene? {
        if let r = release {
            // Let go: it drifts up, sways, and fades before the window's edge.
            let t = now - r.start
            var s = r.scene
            s.center.y += CGFloat(36 * t + 14 * t * t)
            s.center.x += CGFloat(6 * sin(t * 2.4))
            s.angle = 6 * sin(t * 3)
            s.hand = nil
            s.tag = nil
            s.alpha = CGFloat(max(0, 1 - t / 2.6))
            return s
        }
        let number: String, unit: String, colour: DiskBalloon.Colour
        switch content {
        case .none: return nil
        case .measuring: (number, unit, colour) = ("…", "", .grey)
        case .unknown: (number, unit, colour) = ("?", "", .grey)
        case .value(let kb):
            let l = DiskBalloon.label(kb: kb)
            (number, unit, colour) = (l.number, l.unit, level?.colour ?? .green)
        }
        var px = pixels()
        if now < inflateUntil { px = (px.w + 2, px.h + 2) }
        let angle = mirrored ? -swing.angle : swing.angle
        let hand = handPoint(), L = BalloonPainter.stringLength, rad = CGFloat(angle * .pi / 180)
        var s = BalloonScene(center: NSPoint(x: hand.x + L * sin(rad), y: hand.y + L * cos(rad)),
                             angle: angle, pixels: px, colour: colour, number: number, unit: unit,
                             hand: hand)
        s.bow = CGFloat(max(-6, min(6, (mirrored ? swing.velocity : -swing.velocity) * 0.12)))
        if let t = tag {
            if now < t.until {
                s.tag = (t.text, t.colour, CGFloat(min(1, (t.until - now) / 0.5)))
            } else { tag = nil }
        }
        return s
    }

    /// Let clicks through everywhere but the character and its balloon.
    ///
    /// Everything else in this window is empty air over whatever is behind
    /// it, and a 112x184 window that swallowed clicks there would be a hole in
    /// the desktop. Polled from the balloon's clock and the pulse rather than
    /// from a mouse-moved monitor: a global monitor has every pointer movement
    /// on the screen delivered to this app, which cost more than the whole
    /// balloon did.
    private func updateClickThrough() {
        guard panel.isVisible else { return }
        let m = NSEvent.mouseLocation, f = panel.frame
        let inside = view.isInteractive(NSPoint(x: m.x - f.minX, y: m.y - f.minY))
            || NSEvent.pressedMouseButtons != 0 && panel.ignoresMouseEvents == false
        if panel.ignoresMouseEvents == inside { panel.ignoresMouseEvents = !inside }
    }

    private func syncSpeech() {
        guard store.mergeNudges, !mainWindowIsVisible(), store.plan?.stage != .committing else {
            speech?.orderOut(nil); return
        }
        let mergeNudge = store.prLifecycle.pending.first
        let reviewNudge = mergeNudge == nil ? store.prLifecycle.pendingReviews.first : nil
        guard mergeNudge != nil || reviewNudge != nil else { speech?.orderOut(nil); return }
        if speech == nil {
            let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 320, height: 180),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
            p.title = "work-station speech"
            // The bubble draws its own shadow; a window shadow would square it off.
            p.isOpaque = false; p.backgroundColor = .clear; p.hasShadow = false
            p.level = .floating; p.hidesOnDeactivate = false; p.isReleasedWhenClosed = false
            p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
            speech = p
        }
        guard let speech else { return }
        let speechKey: String
        let rootView: AnyView
        if let nudge = mergeNudge {
            speechKey = "merge/\(nudge.id)/\(nudge.paths)/\(nudge.occupiedKb ?? -1)/\(nudge.blocked)"
            rootView = AnyView(MergeSpeechBanner(store: store, nudge: nudge, compact: true, onReview: openWindow))
        } else if let nudge = reviewNudge {
            speechKey = "review/\(nudge.id)/\(nudge.paths)/\(nudge.occupiedKb ?? -1)"
            rootView = AnyView(ReviewSpeechBanner(store: store, nudge: nudge, compact: true, onReview: openWindow))
        } else {
            return
        }
        if spoken != speechKey {
            spoken = speechKey
            speechOrigin = nil
            let host = NSHostingView(rootView: rootView)
            // The panel is the bubble's size, no more: a fixed box left a
            // blank rectangle around it.
            let fit: NSSize = host.fittingSize
            host.sizingOptions = []
            speech.setContentSize(fit)
            host.frame = NSRect(origin: .zero, size: fit)
            host.autoresizingMask = [.width, .height]
            speech.contentView = host
        }
        // Keep an unread banner still and readable while the mascot explores.
        if speechOrigin == nil { speechOrigin = NSPoint(x: panel.frame.maxX - 2, y: panel.frame.minY + 4) }
        let origin = speechOrigin!
        speech.setFrame(FloatingPlacement.frame(origin: origin, size: speech.frame.size,
                        screens: NSScreen.screens.map(\.visibleFrame)), display: true)
        if !speech.isVisible { speech.orderFrontRegardless() }
    }

    func resetPosition() {
        stopWander(at: nil)
        UserDefaults.standard.removeObject(forKey: positionKey)
        restorePosition()
        sync()
    }

    private func restorePosition() {
        let stored = UserDefaults.standard.array(forKey: positionKey) as? [Double]
        let origin = stored.flatMap { $0.count == 2 ? CGPoint(x: $0[0], y: $0[1]) : nil }
        let frame = FloatingPlacement.frame(origin: origin, size: size,
                           screens: NSScreen.screens.map(\.visibleFrame))
        panel.setFrame(frame, display: true)
        homeOrigin = frame.origin
    }

    private func keepReachableAndSave(userInitiated: Bool) {
        let frame = FloatingPlacement.frame(origin: panel.frame.origin, size: size,
                           screens: NSScreen.screens.map(\.visibleFrame))
        panel.setFrame(frame, display: true)
        guard userInitiated else { return }
        homeOrigin = frame.origin
        UserDefaults.standard.set([Double(homeOrigin.x), Double(homeOrigin.y)], forKey: positionKey)
    }

    private var mayWander: Bool {
        return MascotWander.isEnabled(wandering: store.mascotWanders || forcedStroll, floating: store.floatingMascot,
            committing: store.plan?.stage == .committing,
            reduceMotion: NSWorkspace.shared.accessibilityDisplayShouldReduceMotion,
            interacting: userInteracting)
    }

    /// The existing clock advances character poses. One delayed action starts
    /// each trip; each planted push advances the window and pose together.
    private func syncWander() {
        guard mayWander else { stopWander(at: nil); return }
        guard !walking, wanderWork == nil else { return }
        let delay = firstWander ? wanderPlanner.firstPause()
            : (returningHome || legsLeft > 0 ? wanderPlanner.pauseAtWaypoint() : wanderPlanner.restAfterTrip())
        scheduleWander(after: delay)
    }

    private func scheduleWander(after delay: TimeInterval) {
        guard mayWander, wanderWork == nil else { return }
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.wanderWork = nil
            self.startNextLeg()
        }
        wanderWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func startNextLeg() {
        guard mayWander else { return }
        movingFigure = store.figure
        if MascotWander.staysRooted(figure: store.figure) {
            facesLeft = false
            if traceMovement { NSLog("work-station wander: rooted gesture started at %@", NSStringFromPoint(panel.frame.origin)) }
            firstWander = false
            walking = true
            walkFrame = 0
            rootedStartedAt = ProcessInfo.processInfo.systemUptime
            scheduleGaitFrame()
            return
        }
        if !returningHome && legsLeft == 0 { legsLeft = wanderPlanner.tripLength() }
        firstWander = false
        let current = panel.frame
        let displays = NSScreen.screens.map(\.visibleFrame)
        let goingHome = returningHome
        let destination: CGPoint?
        if goingHome {
            destination = FloatingPlacement.frame(origin: homeOrigin, size: size, screens: displays).origin
        } else {
            destination = wanderPlanner.destination(from: current, size: size, displays: displays)
        }
        guard let destination else {
            legsLeft = 0; returningHome = false
            scheduleWander(after: wanderPlanner.restAfterTrip())
            return
        }
        let target = NSRect(origin: destination, size: size)
        guard hypot(target.minX-current.minX, target.minY-current.minY) > 6 else {
            if goingHome { legsLeft = 0; returningHome = false } else {
                legsLeft -= 1
                if legsLeft == 0 { returningHome = true }
            }
            scheduleWander(after: goingHome || returningHome
                ? wanderPlanner.restAfterTrip() : wanderPlanner.pauseAtWaypoint())
            return
        }
        facesLeft = MascotWander.facesLeft(from: current.origin, to: destination)
        walking = true
        walkFrame = 0
        drawn = nil
        legStartedAt = ProcessInfo.processInfo.systemUptime
        legOrigin = current.origin
        legDestination = destination
        legGoingHome = goingHome
        legDistance = hypot(destination.x-current.minX, destination.y-current.minY)
        if traceMovement { NSLog("work-station wander: stroll from %@ to %@", NSStringFromPoint(current.origin), NSStringFromPoint(destination)) }
        sync()
        scheduleGaitFrame()
    }

    private func finishLeg() {
        if traceMovement { NSLog("work-station wander: arrived at %@", NSStringFromPoint(panel.frame.origin)) }
        walking = false
        facesLeft = false
        gaitWork = nil
        drawn = nil
        if legGoingHome { legsLeft = 0; returningHome = false; forcedStroll = false }
        else {
            legsLeft -= 1
            if legsLeft == 0 { returningHome = true }
        }
        if mayWander {
            scheduleWander(after: legGoingHome
                ? wanderPlanner.restAfterTrip() : wanderPlanner.pauseAtWaypoint())
        }
        sync()
    }

    /// One low-frequency clock owns both the pixel pose and window position.
    /// Each alternating pose advances the body. No background travel animation
    /// can carry the body forward while its feet are waiting.
    private func scheduleGaitFrame() {
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.walking else { return }
            if let start = self.rootedStartedAt {
                if ProcessInfo.processInfo.systemUptime - start >= MascotWander.gustDuration {
                    if self.traceMovement { NSLog("work-station wander: rooted recovery at %@", NSStringFromPoint(self.panel.frame.origin)) }
                    self.walking = false
                    self.rootedStartedAt = nil
                    self.forcedStroll = false
                    self.gaitWork = nil
                    self.drawn = nil
                    if self.mayWander {
                        self.scheduleWander(after: self.wanderPlanner.restAfterTrip())
                    }
                    self.sync()
                    return
                }
            }
            self.gaitWork = nil
            if self.rootedStartedAt != nil {
                self.walkFrame = (self.walkFrame + 1) % 8
            } else {
                let sample = MascotWander.stepSample(distance: self.legDistance,
                    elapsed: ProcessInfo.processInfo.systemUptime - self.legStartedAt, figure: self.store.figure)
                self.walkFrame = sample.frame
                let fraction = self.legDistance > 0 ? sample.travelled / self.legDistance : 1
                self.panel.setFrameOrigin(NSPoint(
                    x: self.legOrigin.x + (self.legDestination.x - self.legOrigin.x) * fraction,
                    y: self.legOrigin.y + (self.legDestination.y - self.legOrigin.y) * fraction))
                if sample.finished { self.finishLeg(); return }
            }
            self.sync()
            if self.walking { self.scheduleGaitFrame() }
        }
        gaitWork = work
        let now = ProcessInfo.processInfo.systemUptime
        let interval = MascotWander.poseInterval(figure: store.figure)
        let delay = rootedStartedAt != nil ? MascotWander.gustFrameInterval
            : max(0.001, interval - (now - legStartedAt).truncatingRemainder(dividingBy: interval))
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private func stopWander(at origin: NSPoint?) {
        guard walking || wanderWork != nil || returningHome || legsLeft != 0 else { return }
        wanderWork?.cancel()
        wanderWork = nil
        if walking { panel.setFrameOrigin(origin ?? panel.frame.origin) }
        gaitWork?.cancel(); gaitWork = nil
        walking = false
        firstWander = true
        rootedStartedAt = nil
        movingFigure = nil
        view.cancelTransition()
        view.needsDisplay = true
        returningHome = false
        forcedStroll = false
        legsLeft = 0
        drawn = nil
    }

    private func interruptForUser(globalPoint: NSPoint, localPoint: NSPoint) {
        userInteracting = true
        let origin = NSPoint(x: globalPoint.x-localPoint.x, y: globalPoint.y-localPoint.y)
        stopWander(at: origin)
        // Being clicked or put somewhere counts as a rest, not a fresh start:
        // the quick first stroll walked off a few seconds after a drag.
        firstWander = false
    }
}

@MainActor
private final class FloatingMascotView: NSView {
    private var image: NSImage?
    private var previousImage: NSImage?
    private var transitionProgress: CGFloat = 1
    private var transitionWork: DispatchWorkItem?

    func setImage(_ next: NSImage?, transitioning: Bool) {
        if transitioning, let image {
            transitionWork?.cancel()
            previousImage = image
            transitionProgress = 0
            advanceTransition()
        }
        image = next
        needsDisplay = true
    }

    func cancelTransition() {
        transitionWork?.cancel(); transitionWork = nil
        previousImage = nil; transitionProgress = 1
    }

    private func advanceTransition() {
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.transitionProgress = min(1, self.transitionProgress + 0.25)
            self.needsDisplay = true
            if self.transitionProgress < 1 { self.advanceTransition() }
            else { self.cancelTransition() }
        }
        transitionWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.04, execute: work)
    }
    var makeMenu: (() -> NSMenu)?
    var openWindow: (() -> Void)?
    var didMove: (() -> Void)?
    var interactionBegan: ((NSPoint, NSPoint) -> Void)?
    var interactionEnded: (() -> Void)?
    var balloonClicked: (() -> Void)?
    var onPet: (() -> Void)?
    var onHoverChanged: (() -> Void)?
    var balloon: BalloonScene?
    var drawSide: CGFloat = 64
    var hopOffset: CGFloat = 0
    var petProgress: CGFloat?
    var isSleepy = false
    var sleepPhase: TimeInterval = 0
    private(set) var isHovered = false
    private var trackingArea: NSTrackingArea?
    private var rubLastX: CGFloat?
    private var rubLastDir: Int = 0
    private var rubReversals = 0
    private var rubWindowStart: TimeInterval = 0
    private var pressPoint: NSPoint?
    private var pressOrigin: NSPoint?
    private var pressedBalloon = false
    private var moved = false
    override var acceptsFirstResponder: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let trackingArea { removeTrackingArea(trackingArea) }
        let area = NSTrackingArea(rect: bounds,
                                  options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways, .inVisibleRect],
                                  owner: self, userInfo: nil)
        addTrackingArea(area)
        trackingArea = area
    }

    override func mouseEntered(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        let over = mascotRect.insetBy(dx: -4, dy: -4).contains(p)
        if over != isHovered { isHovered = over; onHoverChanged?() }
    }

    override func mouseExited(with event: NSEvent) {
        rubLastX = nil; rubLastDir = 0; rubReversals = 0
        if isHovered { isHovered = false; onHoverChanged?() }
    }

    override func mouseMoved(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        let over = mascotRect.insetBy(dx: -4, dy: -4).contains(p)
        if over != isHovered { isHovered = over; onHoverChanged?() }
        guard over, pressPoint == nil else { rubLastX = nil; rubReversals = 0; return }
        let now = ProcessInfo.processInfo.systemUptime
        if now - rubWindowStart > 1.2 { rubWindowStart = now; rubReversals = 0; rubLastDir = 0 }
        if let prevX = rubLastX {
            let dx = p.x - prevX
            if abs(dx) >= 5 {
                let dir = dx > 0 ? 1 : -1
                if rubLastDir != 0 && dir != rubLastDir {
                    rubReversals += 1
                    if rubReversals >= 3 {
                        rubReversals = 0; rubLastDir = 0; rubLastX = nil
                        onPet?()
                        return
                    }
                }
                rubLastDir = dir
                rubLastX = p.x
            }
        } else {
            rubLastX = p.x
        }
    }

    /// The character's 10-point inset, where it sat in the old 84-point window.
    static let inset = NSPoint(x: 10, y: 10)
    private func rect(for image: NSImage) -> NSRect {
        let h = drawSide
        let w = image.size.height > 0 ? (image.size.width / image.size.height) * h : h
        return NSRect(x: Self.inset.x, y: Self.inset.y + hopOffset, width: w, height: h)
    }
    var mascotRect: NSRect {
        image.map(rect(for:)) ?? NSRect(x: Self.inset.x, y: Self.inset.y + hopOffset, width: drawSide, height: drawSide)
    }

    /// Whether this point should take the mouse: the character or its balloon.
    func isInteractive(_ p: NSPoint) -> Bool {
        if mascotRect.insetBy(dx: -2, dy: -2).contains(p) { return true }
        if let b = balloon, b.hand != nil, b.frame.contains(p) { return true }
        return false
    }
    override func hitTest(_ point: NSPoint) -> NSView? {
        let p = convert(point, from: superview)
        return isInteractive(p) ? self : nil
    }

    override func draw(_ dirtyRect: NSRect) {
        NSGraphicsContext.current?.imageInterpolation = .none
        // Grounded pixel contact shadow beneath the mascot's feet (shrinks slightly as it hops).
        let baseRect = mascotRect
        let liftFactor = max(0.55, 1.0 - hopOffset / 28.0)
        let shadowW = (baseRect.width * 0.62 * liftFactor / 2).rounded() * 2
        let shadowH: CGFloat = 6
        let shadowRect = NSRect(x: ((baseRect.midX - shadowW / 2) / 2).rounded() * 2,
                                y: Self.inset.y - 3, width: shadowW, height: shadowH)
        NSColor.black.withAlphaComponent(0.18 * liftFactor).setFill()
        NSBezierPath(ovalIn: shadowRect).fill()

        // Balloon behind, character over it, string in front of both: the
        // string has to stay visible from the hand to the knot, or a balloon
        // drifting over the head looks like it floats on its own.
        if let b = balloon { BalloonPainter.drawBody(b) }
        if let previousImage {
            previousImage.draw(in: rect(for: previousImage), from: .zero, operation: .sourceOver,
                               fraction: 1-transitionProgress)
        }
        if let image {
            image.draw(in: rect(for: image), from: .zero, operation: .sourceOver, fraction: transitionProgress)
        }
        if let b = balloon {
            let knot = BalloonPainter.knot(b)
            if let hand = b.hand {
                BalloonPainter.drawString(from: knot, to: hand, bow: b.bow, alpha: b.alpha)
            } else {
                // Let go: a short loose end trails from the knot.
                BalloonPainter.drawString(from: knot, to: NSPoint(x: knot.x - 3, y: knot.y - 22),
                                          bow: 4, alpha: b.alpha)
            }
            if let t = b.tag { BalloonPainter.drawTag(t.text, colour: t.colour, alpha: t.alpha, near: b, within: bounds) }
        }
        if let p = petProgress { drawPixelHearts(progress: p, above: baseRect) }
        if isSleepy { drawSleepyZs(phase: sleepPhase, above: baseRect) }
    }

    /// Tiny crisp 2pt-grid pixel hearts floating up when the mascot is petted.
    private func drawPixelHearts(progress: CGFloat, above r: NSRect) {
        let heart = ["01010", "11111", "11111", "01110", "00100"]
        let specs: [(dx: CGFloat, delay: CGFloat, rise: CGFloat, sway: CGFloat)] = [
            (-14, 0.00, 26, -4),
            (  4, 0.14, 34,  5),
            ( 16, 0.28, 22,  3),
        ]
        let colour = NSColor(srgbRed: 0.91, green: 0.35, blue: 0.45, alpha: 1)
        for s in specs {
            let local = (progress - s.delay) / max(0.01, 1 - s.delay)
            guard local > 0, local < 1 else { continue }
            let alpha = min(1, local * 4) * min(1, (1 - local) * 2.5)
            let bx = ((r.midX + s.dx + sin(local * .pi * 2) * s.sway) / 2).rounded() * 2
            let by = ((r.maxY - 2 + local * s.rise) / 2).rounded() * 2
            colour.withAlphaComponent(alpha).setFill()
            for (rowIdx, line) in heart.enumerated() {
                for (colIdx, ch) in line.enumerated() where ch == "1" {
                    NSRect(x: bx + CGFloat(colIdx) * 2, y: by + CGFloat(4 - rowIdx) * 2, width: 2, height: 2).fill()
                }
            }
        }
    }

    /// Tiny crisp pixel `z`s drifting up when the mascot is asleep.
    private func drawSleepyZs(phase: TimeInterval, above r: NSRect) {
        let glyph = ["1111", "0010", "0100", "1111"]
        let ink = NSColor(srgbRed: 0.48, green: 0.56, blue: 0.68, alpha: 1)
        for i in 0..<2 {
            let t = CGFloat((phase * 0.42 + Double(i) * 0.5).truncatingRemainder(dividingBy: 1.0))
            let alpha = sin(t * .pi) * 0.85
            let bx = ((r.maxX - 10 + CGFloat(i) * 4 + sin(t * .pi * 2) * 3) / 2).rounded() * 2
            let by = ((r.maxY - 4 + t * 24) / 2).rounded() * 2
            ink.withAlphaComponent(alpha).setFill()
            for (rowIdx, line) in glyph.enumerated() {
                for (colIdx, ch) in line.enumerated() where ch == "1" {
                    NSRect(x: bx + CGFloat(colIdx) * 2, y: by + CGFloat(3 - rowIdx) * 2, width: 2, height: 2).fill()
                }
            }
        }
    }

    override func mouseDown(with event: NSEvent) {
        let current = NSEvent.mouseLocation
        pressPoint = current
        let local = event.locationInWindow
        let origin = NSPoint(x: current.x-local.x, y: current.y-local.y)
        pressedBalloon = !mascotRect.contains(convert(local, from: nil))
            && balloon.map { $0.frame.contains(convert(local, from: nil)) } == true
        interactionBegan?(current, local)
        pressOrigin = origin
        moved = false
    }
    override func mouseDragged(with event: NSEvent) {
        guard let pressPoint, let pressOrigin else { return }
        let current = NSEvent.mouseLocation
        let dx = current.x - pressPoint.x, dy = current.y - pressPoint.y
        guard moved || hypot(dx, dy) >= 4 else { return }
        moved = true
        window?.setFrameOrigin(NSPoint(x: pressOrigin.x + dx, y: pressOrigin.y + dy))
    }
    override func mouseUp(with event: NSEvent) {
        if moved { didMove?() } else if pressedBalloon, let balloonClicked { balloonClicked() } else { openWindow?() }
        pressPoint = nil; pressOrigin = nil
        interactionEnded?()
    }
    override func rightMouseDown(with event: NSEvent) {
        let current = NSEvent.mouseLocation
        interactionBegan?(current, event.locationInWindow)
        showMenu(event)
        interactionEnded?()
    }
    override func accessibilityPerformPress() -> Bool {
        guard let openWindow else { return false }
        interactionBegan?(window?.frame.origin ?? .zero, .zero)
        openWindow()
        interactionEnded?()
        return true
    }
    private func showMenu(_ event: NSEvent) {
        guard let menu = makeMenu?() else { return }
        NSMenu.popUpContextMenu(menu, with: event, for: self)
    }
}
