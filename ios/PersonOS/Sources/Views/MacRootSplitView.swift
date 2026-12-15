#if os(macOS)
import AppKit
import Observation
import SwiftUI

/// Bridges AppKit lifecycle (Dock icon click, UNUserNotificationCenter tap, MenuBarExtra)
/// to SwiftUI's single-instance main `Window("PersonOS", id: "main")`.
@MainActor
final class PersonOSMacWindowBridge {
    static let shared = PersonOSMacWindowBridge()
    static let mainWindowID = "main"

    private var openWindowHandler: (() -> Void)?

    func register(openMainWindow: @escaping () -> Void) {
        self.openWindowHandler = openMainWindow
    }

    func openMainWindow() {
        NSApp.activate(ignoringOtherApps: true)
        if let existing = findMainWindow() {
            if existing.isMiniaturized { existing.deminiaturize(nil) }
            existing.makeKeyAndOrderFront(nil)
            return
        }
        openWindowHandler?()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) { [weak self] in
            NSApp.activate(ignoringOtherApps: true)
            if let win = self?.findMainWindow() {
                if win.isMiniaturized { win.deminiaturize(nil) }
                win.makeKeyAndOrderFront(nil)
            }
        }
    }

    private func findMainWindow() -> NSWindow? {
        let candidates = NSApp.windows.filter { win in
            let cls = NSStringFromClass(type(of: win))
            if cls.contains("StatusBar") || cls.contains("MenuBarExtra") || cls.contains("NSPopover") {
                return false
            }
            return win.canBecomeMain
        }
        if let byID = candidates.first(where: { ($0.identifier?.rawValue ?? "").contains(Self.mainWindowID) }) {
            return byID
        }
        return candidates.first(where: { $0.isVisible || $0.isMiniaturized }) ?? candidates.first
    }
}

/// Shared navigation and command router for macOS window, shortcuts (⌘1–4 / ⌘R / ⌘,), and MenuBarExtra.
@MainActor
@Observable
final class MacAppRouter {
    static let shared = MacAppRouter()

    var selectedTab: PersonOSTab = .chat
    var bodyScope: BodyScope = .vitals
    var bodyChartMode: BodyChartMode = .hrv
    var financeScope: FinanceScope = .overview
    var showSystemSheet = false
    var activeDoc: DocSheetRequest?
    var refreshNonce = 0

    func select(_ tab: PersonOSTab, activateWindow: Bool = true) {
        if activateWindow { PersonOSMacWindowBridge.shared.openMainWindow() }
        selectedTab = tab
    }

    func openSystemSettings() {
        PersonOSMacWindowBridge.shared.openMainWindow()
        showSystemSheet = true
    }

    func triggerRefresh() {
        refreshNonce &+= 1
        Task {
            await SyncEngine.shared.bootstrapLoopbackTokenIfNeeded()
            await SyncEngine.shared.fetchSnapshotOnly(silent: false)
            if SyncEngine.shared.isConfigured {
                async let _ = AgentChatStore.shared.loadConfig(force: false)
                async let _ = AgentChatStore.shared.loadSubagents(notifyCompletion: false)
                if AgentChatStore.shared.isViewingMainThread && !AgentChatStore.shared.isStreaming {
                    await AgentChatStore.shared.refreshMainThreadSilently()
                }
            }
        }
    }

    func open(route: PersonOSRoute, activateWindow: Bool = true) {
        if activateWindow { PersonOSMacWindowBridge.shared.openMainWindow() }
        switch route {
        case .chat:
            showSystemSheet = false; activeDoc = nil; selectedTab = .chat
        case .today:
            showSystemSheet = false; activeDoc = nil; selectedTab = .today
        case .body(let scope):
            showSystemSheet = false; activeDoc = nil
            if let scope, let parsed = BodyScope(routeKey: scope) { bodyScope = parsed }
            selectedTab = .body
        case .finance(let scope):
            showSystemSheet = false; activeDoc = nil
            if let scope, let parsed = FinanceScope(routeKey: scope) { financeScope = parsed }
            selectedTab = .finance
        case .routines:
            showSystemSheet = false; activeDoc = nil; selectedTab = .routines
        case .system:
            showSystemSheet = true
        case .logIntake(let kind, let amount):
            selectedTab = .today
            Task { await IntakeLogActions.log(kind: kind, amount: amount, engine: SyncEngine.shared, health: HealthKitManager.shared) }
        }
    }
}

// MARK: - Native macOS NavigationSplitView Shell

struct MacRootSplitView: View {
    @Environment(HealthKitManager.self) var health
    @Environment(SyncEngine.self) var engine
    @Environment(\.openWindow) private var openWindow
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var router = MacAppRouter.shared
    private var notifications = LocalNotificationManager.shared
    private var chatStore = AgentChatStore.shared

    @State private var columnVisibility: NavigationSplitViewVisibility = .all
    @State private var handledChatOpenToken = 0
    @State private var handledRouteToken = 0

    private static let primaryTabs: [(tab: PersonOSTab, title: String, icon: String, tint: Color, shortcut: String)] = [
        (.chat, "对话", "bubble.left.and.bubble.right", POSTheme.accent, "⌘1"),
        (.today, "今天", "sun.max", POSTheme.caution, "⌘2"),
        (.body, "身体", "heart.text.square", POSTheme.body, "⌘3"),
        (.finance, "财务", "yensign.circle", POSTheme.investing, "⌘4"),
    ]

    private func launchChatPrompt(_ prompt: String) {
        router.showSystemSheet = false
        router.selectedTab = .chat
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) {
            AgentChatStore.shared.launchPrompt(prompt)
        }
    }

    var body: some View {
        @Bindable var r = router
        NavigationSplitView(columnVisibility: $columnVisibility) {
            sidebarView
                .navigationSplitViewColumnWidth(min: 196, ideal: 224, max: 268)
        } detail: {
            detailView
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(POSTheme.canvas)
                .overlay(alignment: .top) {
                    if let err = engine.errorMessage {
                        POSErrorBanner(
                            message: err,
                            onRetry: {
                                engine.errorMessage = nil
                                Task { await engine.fetchSnapshotOnly(silent: false) }
                            },
                            onDismiss: { engine.errorMessage = nil }
                        )
                        .padding(.top, POSSpace.s)
                        .transition(reduceMotion ? .opacity : .move(edge: .top).combined(with: .opacity))
                    }
                }
                .animation(reduceMotion ? nil : .easeOut(duration: 0.2), value: engine.errorMessage)
                .overlay { POSToastOverlay() }
        }
        .navigationSplitViewStyle(.balanced)
        .tint(POSTheme.accent)
        .sheet(item: $r.activeDoc) { MarkdownDocSheet(request: $0) }
        .sheet(isPresented: $r.showSystemSheet) { SystemSheet() }
        .onOpenURL { if let route = PersonOSRoute(url: $0) { router.open(route: route) } }
        .onChange(of: router.selectedTab) { _, next in
            notifications.currentTab = next
        }
        .onChange(of: router.showSystemSheet) { _, _ in syncChatVisibility() }
        .onChange(of: router.activeDoc != nil) { _, _ in syncChatVisibility() }
        .onChange(of: notifications.pendingChatOpenToken) { _, token in
            handlePendingChatNavigation(token)
        }
        .onChange(of: notifications.pendingRouteToken) { _, token in
            handlePendingRouteNavigation(token)
        }
        .onAppear {
            PersonOSMacWindowBridge.shared.register {
                openWindow(id: PersonOSMacWindowBridge.mainWindowID)
            }
            notifications.currentTab = router.selectedTab
            syncChatVisibility()
            handlePendingChatNavigation(notifications.pendingChatOpenToken)
            handlePendingRouteNavigation(notifications.pendingRouteToken)
        }
        .task {
            await engine.bootstrapLoopbackTokenIfNeeded()
            await engine.fetchSnapshotOnly(silent: true)
            await notifications.refreshAuthorizationStatus()
            notifications.startMacNotificationStream()
        }
    }

    private var sidebarView: some View {
        @Bindable var r = router
        return List(selection: Binding<PersonOSTab?>(
            get: { r.selectedTab },
            set: { if let next = $0 { r.selectedTab = next } }
        )) {
            Section {
                ForEach(Self.primaryTabs, id: \.tab) { item in
                    sidebarRow(tab: item.tab, title: item.title, icon: item.icon, tint: item.tint, badgeCount: item.tab == .chat ? activeChatBadgeCount : 0)
                        .tag(item.tab)
                }
            } header: {
                Text("工作区")
            }

            Section {
                sidebarRow(tab: .routines, title: "定时任务", icon: "clock.arrow.2.circlepath", tint: POSTheme.routines, badgeCount: pendingRoutineDraftCount)
                    .tag(PersonOSTab.routines)
            } header: {
                Text("自动化")
            }
        }
        .listStyle(.sidebar)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            sidebarFooter
        }
    }

    private func sidebarRow(tab: PersonOSTab, title: String, icon: String, tint: Color, badgeCount: Int) -> some View {
        HStack(spacing: 10) {
            ZStack {
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(tint.opacity(0.16))
                    .frame(width: 24, height: 24)
                Image(systemName: icon)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(tint)
            }
            Text(title)
                .font(.body)
                .foregroundStyle(.primary)
            Spacer(minLength: 4)
            if badgeCount > 0 {
                Text("\(badgeCount)")
                    .font(.system(.caption2, design: .rounded).monospacedDigit().weight(.semibold))
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(POSTheme.accent.opacity(0.18), in: Capsule())
                    .foregroundStyle(POSTheme.accentText)
            }
        }
        .padding(.vertical, 2)
    }

    private var sidebarFooter: some View {
        VStack(spacing: 0) {
            Divider()
            HStack(spacing: 10) {
                Button {
                    router.showSystemSheet = true
                } label: {
                    HStack(spacing: 8) {
                        POSDot(color: connectionDotColor, size: 8)
                        VStack(alignment: .leading, spacing: 1) {
                            Text("系统设置")
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(.primary)
                            Text(connectionStatusText)
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 4)
                        Image(systemName: "gearshape")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 9)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("系统设置 (⌘,)")
            }
        }
        .background(.bar)
    }

    @ViewBuilder
    private var detailView: some View {
        @Bindable var r = router
        switch router.selectedTab {
        case .chat:
            AgentChatView(selectedTab: $r.selectedTab, showSystemSheet: $r.showSystemSheet)
        case .today:
            TodayTab(
                selectedTab: $r.selectedTab,
                bodyScope: $r.bodyScope,
                bodyChartMode: $r.bodyChartMode,
                financeScope: $r.financeScope,
                activeDoc: $r.activeDoc,
                showSystemSheet: $r.showSystemSheet,
                onAskAI: launchChatPrompt
            )
        case .body:
            BodyTab(
                scope: $r.bodyScope,
                chartMode: $r.bodyChartMode,
                activeDoc: $r.activeDoc,
                showSystemSheet: $r.showSystemSheet
            )
        case .finance:
            FinanceTab(
                scope: $r.financeScope,
                activeDoc: $r.activeDoc,
                showSystemSheet: $r.showSystemSheet,
                onAskAI: launchChatPrompt
            )
        case .routines:
            RoutinesTab(
                activeDoc: $r.activeDoc,
                showSystemSheet: $r.showSystemSheet,
                isSheet: false,
                onAskAI: launchChatPrompt
            )
        }
    }

    private var activeChatBadgeCount: Int {
        chatStore.subagentsRunningCount + (chatStore.isStreaming ? 1 : 0)
    }

    private var pendingRoutineDraftCount: Int {
        engine.snapshot?.routines?.routines?.filter { $0.id != "memory_dream" && $0.latest_run?.awaiting_confirmation == true && $0.latest_run?.status == "ok" }.count ?? 0
    }

    private var connectionDotColor: Color {
        if (engine.snapshot?.system?.error_count ?? 0) > 0 { return POSTheme.alert }
        switch engine.connectionState {
        case .online: return POSTheme.good
        case .offlineCached: return POSTheme.caution
        case .unconfigured: return .gray
        }
    }

    private var connectionStatusText: String {
        switch engine.connectionState {
        case .online(let via): return "已连接 · \(via)"
        case .offlineCached: return "等待本机 Hub…"
        case .unconfigured: return "未配置 Hub"
        }
    }

    private func syncChatVisibility() {
        notifications.isSheetCoveringChat = router.showSystemSheet || router.activeDoc != nil
    }

    private func handlePendingChatNavigation(_ token: Int) {
        guard token != handledChatOpenToken, token > 0 else { return }
        handledChatOpenToken = token
        router.showSystemSheet = false
        router.activeDoc = nil
        router.selectedTab = .chat
        notifications.currentTab = .chat
        syncChatVisibility()
        PersonOSMacWindowBridge.shared.openMainWindow()
        Task { await AgentChatStore.shared.refreshFromNotificationTap() }
    }

    private func handlePendingRouteNavigation(_ token: Int) {
        guard token != handledRouteToken, token > 0, let route = notifications.pendingRoute else { return }
        handledRouteToken = token
        router.open(route: route, activateWindow: true)
        if case .chat = route {
            Task { await AgentChatStore.shared.refreshFromNotificationTap() }
        } else {
            Task { await engine.fetchSnapshotOnly(silent: true) }
        }
    }
}

// MARK: - Lightweight macOS MenuBarExtra Popover

struct MacMenuBarPopoverView: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.openWindow) private var openWindow
    private var chatStore = AgentChatStore.shared
    private var notifications = LocalNotificationManager.shared
    private var router = MacAppRouter.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            headerSection
            Divider()
            statusSection
            if !liveSubagents.isEmpty || chatStore.isStreaming {
                Divider()
                activeWorkSection
            }
            Divider()
            actionsSection
        }
        .padding(14)
        .frame(width: 300)
        .background(POSTheme.canvas)
        .onAppear {
            PersonOSMacWindowBridge.shared.register {
                openWindow(id: PersonOSMacWindowBridge.mainWindowID)
            }
            Task {
                await notifications.refreshAuthorizationStatus()
                if engine.isConfigured {
                    await chatStore.loadSubagents(notifyCompletion: false)
                }
            }
        }
    }

    private var liveSubagents: [AgentSubagent] {
        chatStore.subagents.filter {
            $0.status == "running" || $0.status == "queued" || $0.status == "input_required"
        }
    }

    private var headerSection: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text("PersonOS")
                    .font(.headline)
                HStack(spacing: 6) {
                    POSDot(color: hubDotColor, size: 7)
                    Text(hubStatusText)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }
            Spacer()
            Button {
                router.triggerRefresh()
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("刷新数据 (⌘R)")
        }
    }

    private var statusSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label("系统通知", systemImage: notifications.isAuthorized ? "bell.badge.fill" : "bell.slash")
                    .font(.subheadline)
                    .foregroundStyle(.primary)
                Spacer()
                Text(notifications.chatNotificationsEnabled ? notifications.permissionStatusLabel : "已关闭")
                    .font(.caption.weight(.medium))
                    .foregroundStyle(notifications.isAuthorized && notifications.chatNotificationsEnabled ? POSTheme.goodText : POSTheme.cautionText)
            }
            HStack {
                Label("本机通知通道", systemImage: "dot.radiowaves.left.and.right")
                    .font(.subheadline)
                    .foregroundStyle(.primary)
                Spacer()
                Text(notifications.macStreamState.label)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(notifications.macStreamState.isConnected ? POSTheme.goodText : .secondary)
            }
            if let lastTitle = notifications.macLastEventTitle, let lastAt = notifications.macLastEventAt {
                Text("最近提醒：\(lastTitle) · \(POSDates.relative(lastAt))")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            if notifications.chatNotificationsEnabled && !notifications.isAuthorized {
                Button(notifications.authorizationStatus == .denied ? "在系统设置开启通知" : "授权原生系统通知") {
                    if notifications.authorizationStatus == .denied {
                        notifications.openSystemNotificationSettings()
                    } else {
                        Task { _ = await notifications.requestAuthorization() }
                    }
                }
                .font(.caption.weight(.semibold))
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
            }
        }
    }

    private var activeWorkSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("活跃任务")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            if chatStore.isStreaming {
                Button {
                    router.select(.chat)
                } label: {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.mini)
                        Text("主对话正在生成回复…")
                            .font(.caption)
                            .foregroundStyle(.primary)
                        Spacer()
                    }
                    .padding(.vertical, 3)
                }
                .buttonStyle(.plain)
            }
            ForEach(liveSubagents.prefix(3)) { sub in
                let st = SubagentStatus(sub.status)
                Button {
                    router.select(.chat)
                } label: {
                    HStack(spacing: 8) {
                        POSDot(color: st.color, size: 7)
                        Text(sub.title)
                            .font(.caption)
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                        Spacer()
                        Text(st.label)
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(st.color)
                    }
                    .padding(.vertical, 2)
                }
                .buttonStyle(.plain)
            }
        }
    }

    private var actionsSection: some View {
        VStack(spacing: 4) {
            menuRow(title: "打开 PersonOS 主窗口", icon: "macwindow") {
                PersonOSMacWindowBridge.shared.openMainWindow()
            }
            menuRow(title: "打开系统设置…", icon: "gearshape") {
                router.openSystemSettings()
            }
            Divider().padding(.vertical, 2)
            menuRow(title: "退出 PersonOS", icon: "power", role: .destructive) {
                NSApp.terminate(nil)
            }
        }
    }

    private func menuRow(title: String, icon: String, role: ButtonRole? = nil, action: @escaping () -> Void) -> some View {
        Button(role: role, action: action) {
            HStack(spacing: 8) {
                Image(systemName: icon)
                    .font(.subheadline)
                    .frame(width: 18)
                Text(title)
                    .font(.subheadline)
                Spacer()
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .foregroundStyle(role == .destructive ? POSTheme.alertText : .primary)
    }

    private var hubDotColor: Color {
        switch engine.connectionState {
        case .online: return POSTheme.good
        case .offlineCached: return POSTheme.caution
        case .unconfigured: return .gray
        }
    }

    private var hubStatusText: String {
        switch engine.connectionState {
        case .online(let via): return "已连接 · \(via)"
        case .offlineCached: return "未连上本机 Hub（已缓存）"
        case .unconfigured: return "尚未配置 Hub"
        }
    }
}
#endif
