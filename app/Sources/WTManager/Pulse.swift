import AppKit
import Combine
import Foundation

/// The animation clock, deliberately not part of the store.
///
/// The tick used to be `@Published` on `Store`, which every view in the window
/// observes — so moving a tail invalidated the whole tree, fifty-odd rows and
/// all, twice a second. A clock of its own means only the two views that
/// actually draw Wity are woken by it.
///
/// It runs at 0.22s rather than the old 0.55s because the blink needs the
/// finer grain: an eye held shut for half a second is not a blink, it is a
/// wince. The wag takes every third tick, so it still turns over at about two
/// thirds of a second a frame — the tail's speed did not change, only the
/// resolution underneath it.
@MainActor
final class Pulse: ObservableObject {
    static let shared = Pulse()

    private(set) var tick = 0
    /// Who in the window is looking. The menu bar and the desktop companion
    /// draw themselves from `tickNote`; views redraw only when told, and a
    /// closed window is not told.
    enum Audience { case nobody, everyPicture, everyTick }
    var audience: () -> Audience = { .everyTick }
    private var timer: Timer?

    static let interval: TimeInterval = 0.22
    /// Ticks per animation frame. Two, not three: the art went from four
    /// frames to eight so a pose could be *held* for a beat, and at three
    /// ticks each that is a five-second loop — long enough that nobody sees
    /// the same character twice. 0.44s a frame puts a full cycle at three
    /// and a half seconds, which is a breeze in a tree and a chicken that
    /// pecks about as often as a chicken does.
    static let wagEvery = 2
    /// One full blink cycle, and the two ticks in it where the eyes are shut:
    /// a double blink and then a long look, because a single evenly-spaced
    /// blink reads as a metronome and a pair followed by a pause is what an
    /// idle face actually does.
    ///
    /// Blinking is the whole of the idle animation. A periodic glance aside
    /// was tried and removed: the eyes are two pixels wide, so "looking" is
    /// one white pixel moving one column, which at rest reads less as a
    /// glance than as a flicker — and it competes with the expression, which
    /// is the channel that is actually carrying something.
    ///
    /// Not tick 0. A clock that has never been started sits at 0 — which is
    /// exactly the state the offscreen snapshot renders in — and a character
    /// whose every portrait has its eyes shut is one nobody can see the face
    /// of.
    static let blinkCycle = 112
    static let blinkAt: Set<Int> = [13, 15, 47, 79, 81]

    var blinking: Bool { !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion && Self.blinkAt.contains(tick % Self.blinkCycle) }

    var wag: Int { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? 0 : tick / Self.wagEvery }

    /// The one name the menu bar listens on. AppKit draws the status item by
    /// hand, so it cannot observe the clock the way a SwiftUI view does — but
    /// it must not run a second timer of its own either, or the tail in the
    /// menu bar and the tail in the window drift apart within a minute.
    static let tickNote = Notification.Name("wtmanager.tick")

    /// Whether the clock should be running at all. Something always shows
    /// the character — the menu bar does — so it never stops for a closed
    /// window. It stops when nobody can see any screen: the displays are
    /// asleep, or the session is switched away or locked. Four redraws a
    /// second of a picture on a dark screen is power spent on nothing.
    private var wanted = false
    private var dark = false
    private var away = false
    private var observers: [NSObjectProtocol] = []

    func start() {
        wanted = true
        if observers.isEmpty { watchVisibility() }
        resume()
    }

    private func resume() {
        guard wanted, !dark, !away, !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion, timer == nil else { return }
        timer = Timer.scheduledTimer(withTimeInterval: Self.interval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                let before = (self.wag, self.blinking)
                self.tick += 1
                let seen = self.audience()
                if seen == .everyTick || seen == .everyPicture && before != (self.wag, self.blinking) {
                    self.objectWillChange.send()
                }
                NotificationCenter.default.post(name: Pulse.tickNote, object: nil)
            }
        }
        // Coalesced with the system's other wakeups; an animation clock does
        // not need to fire on the exact millisecond.
        timer?.tolerance = Self.interval * 0.2
    }

    private func pause() {
        timer?.invalidate()
        timer = nil
    }

    private func watchVisibility() {
        let center = NSWorkspace.shared.notificationCenter
        func on(_ name: Notification.Name, _ change: @escaping (Pulse) -> Void) {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    change(self)
                    if self.dark || self.away || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
                        self.pause()
                    } else {
                        self.resume()
                    }
                }
            })
        }
        on(NSWorkspace.screensDidSleepNotification) { $0.dark = true }
        on(NSWorkspace.screensDidWakeNotification) { $0.dark = false }
        on(NSWorkspace.sessionDidResignActiveNotification) { $0.away = true }
        on(NSWorkspace.sessionDidBecomeActiveNotification) { $0.away = false }
        on(NSWorkspace.accessibilityDisplayOptionsDidChangeNotification) { _ in }
    }
}
