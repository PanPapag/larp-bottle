// Shows one notification with the bottle icon and a water sound: notifier show <title> <text>
// macOS opens it again when a notification is clicked; then, or without arguments, it opens the dashboard.
import AppKit
import UserNotifications

func quit(_ code: Int32, _ message: String? = nil) -> Never {
    if let message { FileHandle.standardError.write(Data((message + "\n").utf8)) }
    exit(code)
}

final class Notifier: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    let center = UNUserNotificationCenter.current()

    func applicationWillFinishLaunching(_: Notification) { center.delegate = self }

    func applicationDidFinishLaunching(_: Notification) {
        let args = CommandLine.arguments
        guard args.count == 4, args[1] == "show" else { return openDashboard() }
        // Quitting takes the permission request off the screen, and macOS counts that as a no. Give it time.
        DispatchQueue.main.asyncAfter(deadline: .now() + 600) { quit(1, "macOS is still waiting for permission to show notifications") }
        center.requestAuthorization(options: [.alert, .sound]) { allowed, error in
            guard allowed else { quit(1, error?.localizedDescription ?? "notifications are turned off for LARP bottle in System Settings") }
            let content = UNMutableNotificationContent()
            content.title = args[2]
            content.body = args[3]
            content.sound = UNNotificationSound(named: UNNotificationSoundName("water.wav"))
            self.center.add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)) { error in
                if let error { quit(1, error.localizedDescription) }
                DispatchQueue.main.asyncAfter(deadline: .now() + 2) { quit(0) }
            }
        }
    }

    func openDashboard() {
        NSWorkspace.shared.open(URL(string: "http://localhost:8737")!)
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { quit(0) }
    }

    func userNotificationCenter(_: UNUserNotificationCenter, willPresent _: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .list, .sound])
    }

    // Clicked. If that is what started us, the dashboard is already opening.
    func userNotificationCenter(_: UNUserNotificationCenter, didReceive _: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        if CommandLine.arguments.count == 4 { openDashboard() }
        done()
    }
}

let notifier = Notifier()
NSApplication.shared.delegate = notifier
NSApplication.shared.run()
