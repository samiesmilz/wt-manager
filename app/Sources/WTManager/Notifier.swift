import AppKit
import UserNotifications
import WTManagerKit

/// Notification Center, for the one thing worth interrupting for: a pull
/// request merged, so a folder can go. Asked for only when the switch is
/// turned on, posted only while the window is not in front, and each merge
/// once. Clicking it opens the app; it never deletes anything.
enum Notifier {
    private static let seenKey = "wtmanager.notifiedMerges"
    private static let seenReviewKey = "wtmanager.notifiedReviews"

    /// `UNUserNotificationCenter.current()` throws an ObjC exception when the
    /// executable runs outside an `.app` bundle (e.g. `swift run`, CLI checks).
    static var center: UNUserNotificationCenter? {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return nil }
        return UNUserNotificationCenter.current()
    }

    static func requestPermission() {
        center?.requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    static func merged(_ nudge: MergeNudge) {
        guard let center else { return }
        let existing: [String] = UserDefaults.standard.stringArray(forKey: seenKey) ?? []
        guard !existing.contains(nudge.id) else { return }

        let content = UNMutableNotificationContent()
        content.title = "PR #\(nudge.number) merged"
        content.body = nudge.repo + ": its folder can be reviewed for deletion."
        let request = UNNotificationRequest(identifier: "merge-" + nudge.id, content: content, trigger: nil)
        let id = nudge.id
        center.add(request) { error in
            guard error == nil else { return }
            DispatchQueue.main.async {
                var seen: [String] = UserDefaults.standard.stringArray(forKey: seenKey) ?? []
                if !seen.contains(id) {
                    seen.append(id)
                    UserDefaults.standard.set(Array(seen.suffix(200)), forKey: seenKey)
                }
            }
        }
    }

    static func reviewed(_ nudge: ReviewNudge) {
        guard let center else { return }
        let existing: [String] = UserDefaults.standard.stringArray(forKey: seenReviewKey) ?? []
        guard !existing.contains(nudge.id) else { return }

        let content = UNMutableNotificationContent()
        content.title = "Review submitted on PR #\(nudge.number)"
        content.body = nudge.repo + ": its review checkout can be reviewed for deletion."
        let request = UNNotificationRequest(identifier: "review-" + nudge.id, content: content, trigger: nil)
        let id = nudge.id
        center.add(request) { error in
            guard error == nil else { return }
            DispatchQueue.main.async {
                var seen: [String] = UserDefaults.standard.stringArray(forKey: seenReviewKey) ?? []
                if !seen.contains(id) {
                    seen.append(id)
                    UserDefaults.standard.set(Array(seen.suffix(200)), forKey: seenReviewKey)
                }
            }
        }
    }
}

extension Store {
    /// Called after each scan. The in-app banner covers the window being
    /// open, so this speaks only when it is not the active app.
    func announceMerges() {
        guard systemNotifications, mergeNudges, !NSApp.isActive else { return }
        for nudge in prLifecycle.pending { Notifier.merged(nudge) }
    }

    func announceReviews() {
        guard systemNotifications, mergeNudges, !NSApp.isActive else { return }
        for nudge in prLifecycle.pendingReviews { Notifier.reviewed(nudge) }
    }
}
