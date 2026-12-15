import SwiftUI
#if os(iOS)
import BackgroundTasks
import UIKit

final class PersonOSAppDelegate: NSObject, UIApplicationDelegate {
    func application(_ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        MainActor.assumeIsolated {
            LocalNotificationManager.shared.configureDelegate()
        }
        Task { @MainActor in
            HealthKitManager.shared.startBackgroundObservers {
                let engine = SyncEngine.shared
                guard engine.autoSyncEnabled, engine.isConfigured else { return }
                await engine.syncAll(using: HealthKitManager.shared, daysBack: 7, silent: true)
            }
        }
        return true
    }
}

@main
struct PersonOSApp: App {
    @UIApplicationDelegateAdaptor(PersonOSAppDelegate.self) private var appDelegate
    @State private var health = HealthKitManager.shared
    @State private var engine = SyncEngine.shared
    @Environment(\.scenePhase) private var scenePhase
    @State private var lastForegroundSyncAt: Date = .distantPast

    private static let bgTaskID = "com.personos.ios.refresh"

    init() { registerBackgroundRefresh() }

    var body: some Scene {
        WindowGroup {
            RootTabView()
                .environment(health)
                .environment(engine)
                .task {
                    health.startBackgroundObservers {
                        guard engine.autoSyncEnabled, engine.isConfigured else { return }
                        await engine.syncAll(using: health, daysBack: 7, silent: true)
                    }
                    await runForegroundSync()
                }
                .onChange(of: scenePhase) { _, newPhase in
                    if newPhase == .active {
                        LocalNotificationManager.shared.endBackgroundKeepAlive()
                        Task {
                            await LocalNotificationManager.shared.refreshAuthorizationStatus()
                            await runForegroundSync()
                            await AgentChatStore.shared.handleAppDidBecomeActive()
                        }
                    } else if newPhase == .background {
                        let hasActiveWork = AgentChatStore.shared.hasActiveBackgroundWork
                        if hasActiveWork {
                            LocalNotificationManager.shared.beginBackgroundKeepAliveIfNeeded(hasActiveWork: true)
                        }
                        Self.scheduleBackgroundRefresh(hasPendingChatWork: hasActiveWork)
                    }
                }
        }
    }

    @MainActor
    private func runForegroundSync() async {
        let now = Date()
        guard now.timeIntervalSince(lastForegroundSyncAt) >= 3.0 else { return }
        lastForegroundSyncAt = now
        if engine.shouldAutoSyncOnForeground() {
            await engine.syncAll(using: health, daysBack: 14, silent: true)
        } else {
            await engine.fetchSnapshotOnly(silent: true)
        }
    }

    private func registerBackgroundRefresh() {
        BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.bgTaskID, using: nil) { task in
            guard let refreshTask = task as? BGAppRefreshTask else { task.setTaskCompleted(success: false); return }
            Self.scheduleBackgroundRefresh()
            let work = Task { @MainActor in
                let eng = SyncEngine.shared
                var ok = true
                if eng.isConfigured {
                    await AgentChatStore.shared.pollBackgroundCompletionsForNotifications()
                }
                if !Task.isCancelled && eng.autoSyncEnabled && eng.isConfigured {
                    await eng.syncAll(using: HealthKitManager.shared, daysBack: 7, silent: true)
                    if eng.errorMessage != nil { ok = false }
                }
                refreshTask.setTaskCompleted(success: ok)
            }
            refreshTask.expirationHandler = { work.cancel() }
        }
    }

    private static func scheduleBackgroundRefresh(hasPendingChatWork: Bool = false) {
        let req = BGAppRefreshTaskRequest(identifier: bgTaskID)
        req.earliestBeginDate = Date(timeIntervalSinceNow: hasPendingChatWork ? 15 * 60 : 2 * 3600)
        try? BGTaskScheduler.shared.submit(req)
    }
}
#elseif os(macOS)
import AppKit

final class PersonOSMacAppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        MainActor.assumeIsolated {
            LocalNotificationManager.shared.configureDelegate()
            LocalNotificationManager.shared.startMacNotificationStream()
            Task {
                await LocalNotificationManager.shared.requestAuthorizationOnMacFirstLaunchIfNeeded()
            }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        // Keep MenuBarExtra & /api/notify/stream alive in background when the main window is closed.
        false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            MainActor.assumeIsolated {
                PersonOSMacWindowBridge.shared.openMainWindow()
            }
        }
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        MainActor.assumeIsolated {
            LocalNotificationManager.shared.stopMacNotificationStream()
        }
    }
}

@main
struct PersonOSApp: App {
    @NSApplicationDelegateAdaptor(PersonOSMacAppDelegate.self) private var appDelegate
    @State private var health = HealthKitManager.shared
    @State private var engine = SyncEngine.shared
    private var chatStore = AgentChatStore.shared
    private var router = MacAppRouter.shared

    var body: some Scene {
        Window("PersonOS", id: PersonOSMacWindowBridge.mainWindowID) {
            MacRootSplitView()
                .environment(health)
                .environment(engine)
                .frame(minWidth: 860, minHeight: 580)
        }
        .defaultSize(width: 1140, height: 760)
        .commands {
            CommandGroup(replacing: .appSettings) {
                Button("设置…") {
                    router.openSystemSettings()
                }
                .keyboardShortcut(",", modifiers: .command)
            }
            CommandMenu("前往") {
                Button("对话") { router.select(.chat) }.keyboardShortcut("1", modifiers: .command)
                Button("今天") { router.select(.today) }.keyboardShortcut("2", modifiers: .command)
                Button("身体") { router.select(.body) }.keyboardShortcut("3", modifiers: .command)
                Button("财务") { router.select(.finance) }.keyboardShortcut("4", modifiers: .command)
                Divider()
                Button("定时任务") { router.select(.routines) }.keyboardShortcut("5", modifiers: .command)
                Divider()
                Button("刷新数据") { router.triggerRefresh() }.keyboardShortcut("r", modifiers: .command)
            }
        }

        MenuBarExtra {
            MacMenuBarPopoverView()
                .environment(engine)
        } label: {
            Image(systemName: menuBarIconName)
                .accessibilityLabel("PersonOS")
        }
        .menuBarExtraStyle(.window)
    }

    private var menuBarIconName: String {
        if chatStore.subagentsRunningCount > 0 || chatStore.isStreaming {
            return "sparkles"
        }
        if case .online = engine.connectionState {
            return "circle.circle.fill"
        }
        return "circle.dashed"
    }
}
#endif
