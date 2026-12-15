import Foundation
import Observation
import os
#if os(iOS)
import UIKit
#elseif os(macOS)
import AppKit
#endif
import UserNotifications

private let notifyLog = Logger(subsystem: "com.personos.app", category: "notifications")

// MARK: - Markdown Stripping & Privacy-Safe Preview Sanitizer

enum NotificationTextSanitizer {
    private static let fencedCodeRE = try! NSRegularExpression(pattern: "```[\\s\\S]*?```", options: [])
    private static let xmlBlockRE = try! NSRegularExpression(pattern: "<(?:personos-context|closeout)\\b[^>]*>[\\s\\S]*?</(?:personos-context|closeout)>", options: [.caseInsensitive])
    private static let mdLinkRE = try! NSRegularExpression(pattern: "\\[([^\\]]+)\\]\\(([^)]+)\\)", options: [])
    private static let bareURLRE = try! NSRegularExpression(pattern: "(?:https?|file)://[^\\s)\\]\"'，。；：、]+", options: [.caseInsensitive])
    private static let unixPathRE = try! NSRegularExpression(pattern: "(?:~|/(?:Users|private|var|tmp|opt|etc|Volumes|Library))/[^\\s)\\]\"'，。；：、]+", options: [])
    private static let relCodePathRE = try! NSRegularExpression(pattern: "\\b[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\\.(?:py|swift|json|md|env|plist|sh|js|ts|txt|csv|pdf)\\b", options: [.caseInsensitive])
    private static let linePrefixRE = try! NSRegularExpression(pattern: "^\\s*(?:#{1,6}\\s+|>+\\s+|[-*•+]\\s+|\\d+\\.\\s+)", options: [])
    private static let dividerLineRE = try! NSRegularExpression(pattern: "^\\s*[-_=*`~|]{3,}\\s*$", options: [])
    private static let whitespaceRE = try! NSRegularExpression(pattern: "\\s+", options: [])

    private static let sensitiveRules: [NSRegularExpression] = [
        // Currency amounts & values (CNY / USD / HKD / etc.)
        try! NSRegularExpression(pattern: "(?:¥|￥|\\$|€|£|\\b(?:USD|CNY|HKD|RMB)\\b)\\s*\\d[\\d,]*(?:\\.\\d+)?(?:\\s*[万千百亿kKmMbB])?", options: [.caseInsensitive]),
        try! NSRegularExpression(pattern: "\\d[\\d,]*(?:\\.\\d+)?\\s*(?:万元|亿元|美元|港币|港元|人民币|块钱|元|块)", options: []),
        // Exact share/position/cost/price/balance/net-value figures
        try! NSRegularExpression(pattern: "\\d[\\d,]*(?:\\.\\d+)?\\s*(?:股|手|份)", options: []),
        try! NSRegularExpression(pattern: "(?:持仓|股数|持股|仓位金额|仓位数量|成本价|平均成本|持仓成本|成本|买入价|卖出价|成交价|均价|账户余额|可用余额|余额|总资产|总市值|市值|净值金额|净资产|现金余额|浮盈|浮亏|盈亏金额)\\s*[:：=约是]?\\s*[-+]?\\s*(?:¥|￥|\\$)?\\s*\\d", options: []),
        // Secrets, tokens, passwords, private keys
        try! NSRegularExpression(pattern: "Bearer\\s+[A-Za-z0-9._~+/-]{8,}", options: [.caseInsensitive]),
        try! NSRegularExpression(pattern: "\\b(?:pos_run_[0-9a-f]{8,}|sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{12,}|AIza[0-9A-Za-z_-]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{12,})\\b", options: []),
        try! NSRegularExpression(pattern: "(?:password|passwd|pwd|api[_-]?key|access[_-]?token|refresh[_-]?token|bearer[_-]?token|token|secret|private[_-]?key|私钥|密钥|口令|密码)\\s*(?:[:：=]|是|为)\\s*\\S+", options: [.caseInsensitive]),
        try! NSRegularExpression(pattern: "-----BEGIN [A-Z ]+PRIVATE KEY-----", options: []),
        // Bank card / account numbers
        try! NSRegularExpression(pattern: "(?<!\\d)\\d{16,19}(?!\\d)", options: []),
        try! NSRegularExpression(pattern: "(?<!\\d)(?:\\d{4}[\\s-]){3}\\d{4,7}(?!\\d)", options: []),
    ]

    static func containsSensitiveInfo(_ text: String) -> Bool {
        guard !text.isEmpty else { return false }
        let range = NSRange(text.startIndex..<text.endIndex, in: text)
        return sensitiveRules.contains { $0.firstMatch(in: text, options: [], range: range) != nil }
    }

    static func sanitizeTitle(_ raw: String, fallback: String, maxLength: Int = 24) -> String {
        let cleaned = stripMarkdown(raw)
        guard !cleaned.isEmpty, !containsSensitiveInfo(cleaned) else { return fallback }
        return truncate(cleaned, maxLength: maxLength)
    }

    static func preview(from raw: String, fallback: String, maxLength: Int = 90) -> String {
        guard !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return fallback }
        var text = replace(fencedCodeRE, in: raw, with: " ")
        text = replace(xmlBlockRE, in: text, with: " ")
        text = replaceMarkdownLinks(in: text)
        text = replace(bareURLRE, in: text, with: "")
        text = replace(unixPathRE, in: text, with: "")
        text = replace(relCodePathRE, in: text, with: "")

        var safeLines: [String] = []
        for rawLine in text.components(separatedBy: .newlines) {
            let trimmed = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty || matches(dividerLineRE, in: trimmed) { continue }
            let clean = stripMarkdown(trimmed)
            if clean.isEmpty || containsSensitiveInfo(clean) { continue }
            safeLines.append(clean)
            if safeLines.count >= 3 || safeLines.reduce(0, { $0 + $1.count }) >= maxLength + 20 { break }
        }

        let joined = collapseSpaces(safeLines.joined(separator: " "))
        guard !joined.isEmpty, !containsSensitiveInfo(joined) else { return fallback }
        return truncate(joined, maxLength: maxLength)
    }

    private static func stripMarkdown(_ line: String) -> String {
        var s = replace(linePrefixRE, in: line, with: "")
        for token in ["**", "__", "~~", "`", "|"] {
            s = s.replacingOccurrences(of: token, with: token == "|" ? " " : "")
        }
        s = s.replacingOccurrences(of: "*", with: "")
        return collapseSpaces(s)
    }

    private static func replaceMarkdownLinks(in text: String) -> String {
        let ns = text as NSString
        let matches = mdLinkRE.matches(in: text, options: [], range: NSRange(location: 0, length: ns.length))
        guard !matches.isEmpty else { return text }
        let out = NSMutableString(string: text)
        for m in matches.reversed() {
            let label = ns.substring(with: m.range(at: 1)).trimmingCharacters(in: .whitespacesAndNewlines)
            let target = ns.substring(with: m.range(at: 2)).trimmingCharacters(in: .whitespacesAndNewlines)
            let isPathLike = target.lowercased().hasPrefix("file://") || target.hasPrefix("/") || label.contains("/")
            let replacement = isPathLike ? (label.contains("/") ? "" : label) : label
            out.replaceCharacters(in: m.range, with: replacement)
        }
        return out as String
    }

    private static func replace(_ regex: NSRegularExpression, in text: String, with template: String) -> String {
        regex.stringByReplacingMatches(in: text, options: [], range: NSRange(text.startIndex..<text.endIndex, in: text), withTemplate: template)
    }

    private static func matches(_ regex: NSRegularExpression, in text: String) -> Bool {
        regex.firstMatch(in: text, options: [], range: NSRange(text.startIndex..<text.endIndex, in: text)) != nil
    }

    private static func collapseSpaces(_ text: String) -> String {
        replace(whitespaceRE, in: text, with: " ").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func truncate(_ text: String, maxLength: Int) -> String {
        guard text.count > maxLength, maxLength > 1 else { return text }
        return String(text.prefix(maxLength - 1)).trimmingCharacters(in: .whitespacesAndNewlines) + "…"
    }
}

#if os(macOS)
enum MacNotifyStreamState: Equatable {
    case disconnected
    case connecting
    case connected
    case reconnecting(Int)

    var isConnected: Bool { self == .connected }

    var label: String {
        switch self {
        case .disconnected: "未连接"
        case .connecting: "连接中…"
        case .connected: "已连接"
        case .reconnecting(let n): "重连中（第 \(n) 次）"
        }
    }
}

private struct MacNotifyStreamReadyPayload: Decodable {
    let latest_id: String?
}

private struct MacServerNotificationEvent: Decodable {
    let id: String
    let event_id: String?
    let dedup_key: String?
    let title: String
    let subtitle: String?
    let body: String
    let category: String?
    let level: String?
    let deeplink: String?
    let thread_id: String?
    let subagent_id: String?
}
#endif

// MARK: - UNUserNotificationCenterDelegate Proxy (avoids @Observable + NSObject macro clashes)

private final class NotificationCenterDelegateProxy: NSObject, UNUserNotificationCenterDelegate, @unchecked Sendable {
    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        #if os(macOS)
        let info = notification.request.content.userInfo
        let forceShow = (info["show_in_foreground"] as? Bool) == true
        let isChatRoute = (info["route"] as? String) == "chat" || (info["deeplink"] as? String)?.hasPrefix("personos://chat") == true
        if forceShow {
            completionHandler([.banner, .sound, .list])
            return
        }
        Task { @MainActor in
            let mgr = LocalNotificationManager.shared
            let activelyViewingChat = mgr.isForegroundActive && mgr.currentTab == .chat && !mgr.isSheetCoveringChat
            if isChatRoute && activelyViewingChat {
                completionHandler([])
            } else {
                completionHandler([.banner, .sound, .list])
            }
        }
        #else
        // iOS foreground chat completion is surfaced via lightweight in-app Toast when not on Chat tab.
        completionHandler([])
        #endif
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let info = response.notification.request.content.userInfo
        let deeplink = info["deeplink"] as? String
        let threadID = info["thread_id"] as? String
        let subagentID = info["subagent_id"] as? String
        Task { @MainActor in
            LocalNotificationManager.shared.handleNotificationTap(
                deeplink: deeplink,
                threadID: threadID,
                subagentID: subagentID
            )
        }
        completionHandler()
    }
}

// MARK: - Local Notification Manager (iOS Local + Background Keep-Alive & macOS Hub SSE Stream)

/// Local-only `UserNotifications` manager for both iOS (with short `beginBackgroundTask` keep-alive)
/// and macOS (with long-lived loopback `/api/notify/stream` SSE listener replacing osascript).
/// Compatible with free personal Apple ID signing and ad-hoc macOS builds (zero `aps-environment` push entitlements).
@MainActor
@Observable
final class LocalNotificationManager {
    static let shared = LocalNotificationManager()

    private enum Keys {
        static let enabled = "personos.notify.chatEnabled"
        static let promptedAfterSend = "personos.notify.promptedAfterSend"
        static let promptedOnMacLaunch = "personos.notify.promptedOnMacLaunch"
        static let sentIDs = "personos.notify.sentIDs"
        static let hasMainBaseline = "personos.notify.hasMainBaseline"
        static let hasSubagentBaseline = "personos.notify.hasSubagentBaseline"
    }

    private static let maxStoredSentIDs = 300

    var chatNotificationsEnabled: Bool {
        didSet { UserDefaults.standard.set(chatNotificationsEnabled, forKey: Keys.enabled) }
    }
    var authorizationStatus: UNAuthorizationStatus = .notDetermined
    var pendingChatOpenToken: Int = 0
    var pendingThreadID: String?
    var pendingRoute: PersonOSRoute?
    var pendingRouteToken: Int = 0

    #if os(macOS)
    var macStreamState: MacNotifyStreamState = .disconnected
    var macLastEventAt: Date?
    var macLastEventTitle: String?
    @ObservationIgnored private var macStreamTask: Task<Void, Never>?
    @ObservationIgnored private var macLastEventID: String = ""
    @ObservationIgnored private static let notifyStreamSession: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 90
        cfg.timeoutIntervalForResource = 7 * 24 * 3600
        cfg.waitsForConnectivity = false
        return URLSession(configuration: cfg)
    }()
    #endif

    @ObservationIgnored var currentTab: PersonOSTab = .chat
    @ObservationIgnored var isSheetCoveringChat = false
    @ObservationIgnored private let delegateProxy = NotificationCenterDelegateProxy()
    @ObservationIgnored private var delegateConfigured = false
    @ObservationIgnored private var sentKeysOrder: [String]
    @ObservationIgnored private var sentKeysSet: Set<String>
    @ObservationIgnored private var inFlightKeys: Set<String> = []
    @ObservationIgnored private var pendingDeliveryCount = 0
    @ObservationIgnored private var shouldEndKeepAliveAfterDeliveries = false
    @ObservationIgnored private var hasMainBaseline: Bool
    @ObservationIgnored private var hasSubagentBaseline: Bool
    #if os(iOS)
    @ObservationIgnored private var backgroundTaskID: UIBackgroundTaskIdentifier = .invalid
    @ObservationIgnored private var backgroundSafetyTask: Task<Void, Never>?
    #endif

    static var isUITestEnvironment: Bool {
        let env = ProcessInfo.processInfo.environment
        if env["XCTestConfigurationFilePath"] != nil || env["PERSONOS_UITEST"] == "1" {
            return true
        }
        #if targetEnvironment(simulator)
        if let simHub = env["PERSONOS_SIM_HUB"], !simHub.isEmpty {
            return true
        }
        #endif
        return false
    }

    var isForegroundActive: Bool {
        #if os(iOS)
        UIApplication.shared.applicationState == .active
        #else
        guard let app = NSApp, app.isActive else { return false }
        return app.windows.contains { win in
            let cls = NSStringFromClass(type(of: win))
            if cls.contains("StatusBar") || cls.contains("MenuBarExtra") || cls.contains("NSPopover") { return false }
            return win.isVisible && !win.isMiniaturized && win.canBecomeMain
        }
        #endif
    }

    var isAuthorized: Bool {
        switch authorizationStatus {
        case .authorized, .provisional, .ephemeral: true
        default: false
        }
    }

    var permissionStatusLabel: String {
        switch authorizationStatus {
        case .authorized, .provisional, .ephemeral: "已允许"
        case .denied: "已在系统设置关闭"
        case .notDetermined: "未申请"
        @unknown default: "未申请"
        }
    }

    var hasRecordedMainBaseline: Bool { hasMainBaseline }
    var hasRecordedSubagentBaseline: Bool { hasSubagentBaseline }

    private init() {
        let defaults = UserDefaults.standard
        self.chatNotificationsEnabled = defaults.object(forKey: Keys.enabled) as? Bool ?? true
        let stored = defaults.stringArray(forKey: Keys.sentIDs) ?? []
        self.sentKeysOrder = Array(stored.suffix(Self.maxStoredSentIDs))
        self.sentKeysSet = Set(self.sentKeysOrder)
        self.hasMainBaseline = defaults.bool(forKey: Keys.hasMainBaseline)
        self.hasSubagentBaseline = defaults.bool(forKey: Keys.hasSubagentBaseline)
    }

    func configureDelegate() {
        guard !delegateConfigured else { return }
        delegateConfigured = true
        UNUserNotificationCenter.current().delegate = delegateProxy
        Task { await refreshAuthorizationStatus() }
    }

    func refreshAuthorizationStatus() async {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        authorizationStatus = settings.authorizationStatus
    }

    func setChatNotificationsEnabled(_ enabled: Bool) async {
        chatNotificationsEnabled = enabled
        if enabled {
            await refreshAuthorizationStatus()
            if authorizationStatus == .notDetermined && !Self.isUITestEnvironment {
                _ = await requestAuthorization()
            }
            #if os(macOS)
            startMacNotificationStream()
            #endif
        } else {
            UNUserNotificationCenter.current().removeAllPendingNotificationRequests()
        }
    }

    @discardableResult
    func requestAuthorization() async -> Bool {
        guard !Self.isUITestEnvironment else { return false }
        do {
            _ = try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound])
        } catch {
            notifyLog.error("requestAuthorization failed: \(error.localizedDescription, privacy: .public)")
        }
        await refreshAuthorizationStatus()
        return isAuthorized
    }

    func requestAuthorizationAfterFirstSendIfNeeded() {
        guard chatNotificationsEnabled, !Self.isUITestEnvironment else { return }
        let defaults = UserDefaults.standard
        guard !defaults.bool(forKey: Keys.promptedAfterSend) else { return }
        defaults.set(true, forKey: Keys.promptedAfterSend)
        Task { @MainActor [weak self] in
            guard let self else { return }
            await self.refreshAuthorizationStatus()
            if self.authorizationStatus == .notDetermined {
                _ = await self.requestAuthorization()
            }
        }
    }

    #if os(macOS)
    func requestAuthorizationOnMacFirstLaunchIfNeeded() async {
        guard chatNotificationsEnabled, !Self.isUITestEnvironment else { return }
        await refreshAuthorizationStatus()
        guard authorizationStatus == .notDetermined else { return }
        let defaults = UserDefaults.standard
        guard !defaults.bool(forKey: Keys.promptedOnMacLaunch) else { return }
        defaults.set(true, forKey: Keys.promptedOnMacLaunch)
        _ = await requestAuthorization()
    }
    #endif

    func openSystemNotificationSettings() {
        #if os(iOS)
        guard let url = URL(string: UIApplication.openSettingsURLString) else { return }
        UIApplication.shared.open(url)
        #elseif os(macOS)
        if let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension") {
            NSWorkspace.shared.open(url)
        }
        #endif
    }

    func sendTestNotification() async -> (Bool, String) {
        guard !Self.isUITestEnvironment else {
            return (false, "当前为测试环境，已屏蔽真实系统弹窗。")
        }
        await refreshAuthorizationStatus()
        if authorizationStatus == .notDetermined {
            _ = await requestAuthorization()
        }
        if authorizationStatus == .denied {
            return (false, "通知权限已在系统设置中关闭，请点击「前往系统设置开启通知」。")
        }
        guard isAuthorized else {
            return (false, "尚未获得系统通知权限，请先允许 PersonOS 发送通知。")
        }

        let content = UNMutableNotificationContent()
        content.title = "PersonOS 通知测试"
        content.body = "原生系统通知已接通，对话完成、后台任务与例行提醒都将从这里送达。"
        content.sound = .default
        content.userInfo = [
            "route": "chat",
            "deeplink": "personos://chat",
            "thread_id": AgentChatStore.mainThreadID,
            "show_in_foreground": true,
        ]
        let req = UNNotificationRequest(identifier: "personos.test.\(UUID().uuidString)", content: content, trigger: nil)
        do {
            try await UNUserNotificationCenter.current().add(req)
            return (true, "已发送测试通知，请查看右上角系统通知横幅。")
        } catch {
            notifyLog.error("sendTestNotification failed: \(error.localizedDescription, privacy: .public)")
            return (false, "发送失败：\(error.localizedDescription)")
        }
    }

    // MARK: - Navigation Routing

    func handleNotificationTap(deeplink: String? = nil, threadID: String?, subagentID: String?) {
        #if os(macOS)
        NSApp.activate(ignoringOtherApps: true)
        PersonOSMacWindowBridge.shared.openMainWindow()
        #endif
        if let deeplink, let url = URL(string: deeplink), let route = PersonOSRoute(url: url), route != .chat {
            pendingRoute = route
            pendingRouteToken &+= 1
            return
        }
        pendingThreadID = (threadID?.isEmpty == false) ? threadID : AgentChatStore.mainThreadID
        pendingChatOpenToken &+= 1
    }

    func requestOpenChat() {
        #if os(macOS)
        NSApp.activate(ignoringOtherApps: true)
        PersonOSMacWindowBridge.shared.openMainWindow()
        #endif
        pendingThreadID = AgentChatStore.mainThreadID
        pendingChatOpenToken &+= 1
    }

    // MARK: - Baseline & Deduplication

    static func canonicalDedupKey(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.hasPrefix("chat_turn:") {
            return "msg:" + trimmed.dropFirst("chat_turn:".count)
        }
        if trimmed.hasPrefix("main_chat:") {
            return "msg:" + trimmed.dropFirst("main_chat:".count)
        }
        if trimmed.hasPrefix("subagent:") {
            return "sub:" + trimmed.dropFirst("subagent:".count)
        }
        return trimmed
    }

    func hasSent(_ key: String) -> Bool {
        let canon = Self.canonicalDedupKey(key)
        return sentKeysSet.contains(canon) || inFlightKeys.contains(canon)
    }

    @discardableResult
    private func recordSent(_ key: String) -> Bool {
        let canon = Self.canonicalDedupKey(key)
        guard !canon.isEmpty, !sentKeysSet.contains(canon) else { return false }
        sentKeysSet.insert(canon)
        sentKeysOrder.append(canon)
        if sentKeysOrder.count > Self.maxStoredSentIDs {
            let overflow = sentKeysOrder.count - Self.maxStoredSentIDs
            let removed = sentKeysOrder.prefix(overflow)
            sentKeysOrder.removeFirst(overflow)
            for r in removed { sentKeysSet.remove(r) }
        }
        UserDefaults.standard.set(sentKeysOrder, forKey: Keys.sentIDs)
        return true
    }

    func markMainMessagesSeen(_ messages: [AgentChatMessage]) {
        var changed = false
        for m in messages where m.role == "assistant" && m.isPending != true && !m.id.isEmpty {
            let key = "msg:\(m.id)"
            if !sentKeysSet.contains(key) && !inFlightKeys.contains(key) {
                sentKeysSet.insert(key)
                sentKeysOrder.append(key)
                changed = true
            }
        }
        if sentKeysOrder.count > Self.maxStoredSentIDs {
            let overflow = sentKeysOrder.count - Self.maxStoredSentIDs
            let removed = sentKeysOrder.prefix(overflow)
            sentKeysOrder.removeFirst(overflow)
            for r in removed { sentKeysSet.remove(r) }
        }
        if changed {
            UserDefaults.standard.set(sentKeysOrder, forKey: Keys.sentIDs)
        }
        if !hasMainBaseline {
            hasMainBaseline = true
            UserDefaults.standard.set(true, forKey: Keys.hasMainBaseline)
        }
    }

    func markSubagentsSeen(_ items: [AgentSubagent]) {
        var changed = false
        for s in items where ["completed", "input_required", "failed"].contains(s.status) {
            let key = "sub:\(s.id):\(s.status)"
            if !sentKeysSet.contains(key) && !inFlightKeys.contains(key) {
                sentKeysSet.insert(key)
                sentKeysOrder.append(key)
                changed = true
            }
        }
        if sentKeysOrder.count > Self.maxStoredSentIDs {
            let overflow = sentKeysOrder.count - Self.maxStoredSentIDs
            let removed = sentKeysOrder.prefix(overflow)
            sentKeysOrder.removeFirst(overflow)
            for r in removed { sentKeysSet.remove(r) }
        }
        if changed {
            UserDefaults.standard.set(sentKeysOrder, forKey: Keys.sentIDs)
        }
        if !hasSubagentBaseline {
            hasSubagentBaseline = true
            UserDefaults.standard.set(true, forKey: Keys.hasSubagentBaseline)
        }
    }

    // MARK: - macOS Loopback Notification SSE Stream (/api/notify/stream)

    #if os(macOS)
    func startMacNotificationStream() {
        guard !Self.isUITestEnvironment else { return }
        if macStreamTask != nil { return }
        macStreamTask = Task { @MainActor [weak self] in
            await self?.runMacNotificationStreamLoop()
        }
    }

    func stopMacNotificationStream() {
        macStreamTask?.cancel()
        macStreamTask = nil
        macStreamState = .disconnected
    }

    func restartMacNotificationStream() {
        stopMacNotificationStream()
        startMacNotificationStream()
    }

    private func runMacNotificationStreamLoop() async {
        var attempt = 0
        let backoffs: [UInt64] = [1, 2, 4, 8, 15, 30]
        while !Task.isCancelled {
            let base = SyncEngine.shared.macLoopbackBaseURL ?? EndpointConfig.defaultMacLoopbackURL
            guard let url = URL(string: base + "/api/notify/stream") else {
                macStreamState = .disconnected
                try? await Task.sleep(nanoseconds: 10_000_000_000)
                continue
            }

            macStreamState = attempt == 0 ? .connecting : .reconnecting(attempt)
            var req = URLRequest(url: url, timeoutInterval: 90)
            req.httpMethod = "GET"
            req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
            req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
            if !macLastEventID.isEmpty {
                req.setValue(macLastEventID, forHTTPHeaderField: "Last-Event-ID")
            }

            do {
                let (bytes, resp) = try await Self.notifyStreamSession.bytes(for: req)
                guard let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode) else {
                    throw URLError(.badServerResponse)
                }
                attempt = 0
                macStreamState = .connected

                var curID = ""
                var curEvent = "message"
                var curDataLines: [String] = []

                func flushFrame() {
                    guard !curDataLines.isEmpty else { curID = ""; curEvent = "message"; return }
                    let dataStr = curDataLines.joined(separator: "\n")
                    handleMacStreamFrame(id: curID, event: curEvent, data: dataStr)
                    curID = ""; curEvent = "message"; curDataLines.removeAll(keepingCapacity: true)
                }

                for try await rawLine in bytes.lines {
                    if Task.isCancelled { break }
                    let line = rawLine.hasSuffix("\r") ? String(rawLine.dropLast()) : rawLine
                    if line.isEmpty {
                        flushFrame()
                    } else if line.hasPrefix(":") {
                        // `: open` / `: ping` keepalive
                        if macStreamState != .connected { macStreamState = .connected }
                    } else if line.hasPrefix("id:") {
                        curID = line.dropFirst(3).trimmingCharacters(in: .whitespaces)
                    } else if line.hasPrefix("event:") {
                        curEvent = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
                    } else if line.hasPrefix("data:") {
                        let v = line.dropFirst(5)
                        curDataLines.append(v.hasPrefix(" ") ? String(v.dropFirst()) : String(v))
                    }
                }
                flushFrame()
            } catch is CancellationError {
                break
            } catch {
                notifyLog.debug("notify stream disconnected: \(error.localizedDescription, privacy: .public)")
            }

            if Task.isCancelled { break }
            attempt += 1
            macStreamState = .reconnecting(attempt)
            let secs = backoffs[min(attempt - 1, backoffs.count - 1)]
            try? await Task.sleep(nanoseconds: secs * 1_000_000_000)
        }
        macStreamState = .disconnected
    }

    private func handleMacStreamFrame(id: String, event: String, data: String) {
        if !id.isEmpty { macLastEventID = id }
        guard let rawData = data.data(using: .utf8) else { return }
        if event == "ready" {
            macStreamState = .connected
            if let ready = try? JSONCodec.decoder.decode(MacNotifyStreamReadyPayload.self, from: rawData),
               let latest = ready.latest_id, !latest.isEmpty, macLastEventID.isEmpty {
                macLastEventID = latest
            }
            return
        }
        guard event == "notification",
              let ev = try? JSONCodec.decoder.decode(MacServerNotificationEvent.self, from: rawData) else { return }
        if !ev.id.isEmpty { macLastEventID = ev.id }
        macLastEventAt = Date()
        macLastEventTitle = ev.title

        let dedupRaw = (ev.dedup_key?.isEmpty == false ? ev.dedup_key! : (ev.event_id?.isEmpty == false ? ev.event_id! : "stream:\(ev.id)"))
        let dedupKey = Self.canonicalDedupKey(dedupRaw)
        guard chatNotificationsEnabled, !Self.isUITestEnvironment, !hasSent(dedupKey) else { return }

        let safeTitle = NotificationTextSanitizer.sanitizeTitle(ev.title, fallback: "PersonOS 提醒", maxLength: 48)
        let safeBody = NotificationTextSanitizer.preview(from: ev.body, fallback: "打开 PersonOS 查看详情", maxLength: 110)
        var userInfo: [AnyHashable: Any] = [
            "event_id": ev.id,
            "route": (ev.category == "chat" || ev.deeplink?.hasPrefix("personos://chat") == true) ? "chat" : "route",
        ]
        if let sub = ev.subtitle, !sub.isEmpty { userInfo["subtitle"] = sub }
        if let dl = ev.deeplink, !dl.isEmpty { userInfo["deeplink"] = dl }
        if let tid = ev.thread_id, !tid.isEmpty { userInfo["thread_id"] = tid }
        if let sid = ev.subagent_id, !sid.isEmpty { userInfo["subagent_id"] = sid }

        scheduleSystemNotification(
            dedupKey: dedupKey,
            title: safeTitle,
            subtitle: ev.subtitle ?? "",
            body: safeBody,
            userInfo: userInfo
        )
    }
    #endif

    // MARK: - Chat & Subagent Notifications

    private func buildMainTurnPayload(messageID: String, content: String, error: String?) -> (dedupKey: String, title: String, body: String, isError: Bool) {
        let dedupKey = "msg:\(messageID)"
        let cleanErr = (error ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let isError = !cleanErr.isEmpty
        let title = isError ? "PersonOS 回复失败" : "PersonOS 回复已完成"
        let body = isError
            ? NotificationTextSanitizer.preview(from: cleanErr, fallback: "本轮回复执行失败，打开 PersonOS 查看详情", maxLength: 90)
            : NotificationTextSanitizer.preview(from: content, fallback: "新回复已就绪，打开 PersonOS 查看详情", maxLength: 90)
        return (dedupKey, title, body, isError)
    }

    private func buildSubagentPayload(_ sub: AgentSubagent) -> (dedupKey: String, title: String, body: String) {
        let dedupKey = "sub:\(sub.id):\(sub.status)"
        let (title, rawSource, fallbackBody): (String, String, String) = switch sub.status {
        case "input_required":
            ("后台任务待回复", sub.pending_question ?? sub.summary ?? "", "后台子任务需要补充输入，打开 PersonOS 回复后继续")
        case "failed":
            ("后台任务失败", sub.error ?? sub.summary ?? "", "后台子任务执行失败，打开 PersonOS 查看详情")
        default:
            ("后台任务已完成", sub.summary ?? sub.output ?? "", "后台子任务已完成，打开 PersonOS 查看结果")
        }
        let safeSubTitle = NotificationTextSanitizer.sanitizeTitle(sub.title, fallback: "", maxLength: 20)
        var body = NotificationTextSanitizer.preview(from: rawSource, fallback: fallbackBody, maxLength: 86)
        if !safeSubTitle.isEmpty && body != fallbackBody && !body.contains(safeSubTitle) {
            body = "「\(safeSubTitle)」\(body)"
            if body.count > 96 { body = String(body.prefix(95)) + "…" }
        } else if !safeSubTitle.isEmpty && body == fallbackBody {
            body = "「\(safeSubTitle)」\(fallbackBody)"
        }
        return (dedupKey, title, body)
    }

    func handleMainTurnCompleted(messageID: String, content: String, error: String?, isUserCancelled: Bool) {
        let cleanID = messageID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanID.isEmpty, !isUserCancelled else { return }
        let payload = buildMainTurnPayload(messageID: cleanID, content: content, error: error)

        if isForegroundActive {
            guard recordSent(payload.dedupKey) else { return }
            if currentTab != .chat || isSheetCoveringChat {
                if payload.isError {
                    POSToastCenter.shared.show("主对话生成失败", style: .failure, actionTitle: "查看") {
                        LocalNotificationManager.shared.requestOpenChat()
                    }
                } else {
                    let preview = NotificationTextSanitizer.preview(from: content, fallback: "已生成新回复", maxLength: 28)
                    POSToastCenter.shared.show("主对话已回复：\(preview)", style: .success, actionTitle: "查看") {
                        LocalNotificationManager.shared.requestOpenChat()
                    }
                }
            }
            return
        }

        guard chatNotificationsEnabled, !Self.isUITestEnvironment, !hasSent(payload.dedupKey) else { return }
        scheduleSystemNotification(
            dedupKey: payload.dedupKey,
            title: payload.title,
            body: payload.body,
            userInfo: ["route": "chat", "deeplink": "personos://chat", "thread_id": AgentChatStore.mainThreadID]
        )
    }

    func deliverBackgroundMainReply(messageID: String, content: String, error: String?, isUserCancelled: Bool) async {
        let cleanID = messageID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanID.isEmpty, !isUserCancelled, chatNotificationsEnabled, !Self.isUITestEnvironment else { return }
        let payload = buildMainTurnPayload(messageID: cleanID, content: content, error: error)
        guard !hasSent(payload.dedupKey) else { return }
        await deliverSystemNotificationNow(
            dedupKey: payload.dedupKey,
            title: payload.title,
            body: payload.body,
            userInfo: ["route": "chat", "deeplink": "personos://chat", "thread_id": AgentChatStore.mainThreadID]
        )
    }

    func handleSubagentEvent(_ sub: AgentSubagent) {
        guard ["completed", "input_required", "failed"].contains(sub.status) else { return }
        let payload = buildSubagentPayload(sub)

        if isForegroundActive {
            _ = recordSent(payload.dedupKey)
            return
        }

        guard chatNotificationsEnabled, !Self.isUITestEnvironment, !hasSent(payload.dedupKey) else { return }
        scheduleSystemNotification(
            dedupKey: payload.dedupKey,
            title: payload.title,
            body: payload.body,
            userInfo: ["route": "chat", "deeplink": "personos://chat", "thread_id": AgentChatStore.mainThreadID, "subagent_id": sub.id]
        )
    }

    func deliverBackgroundSubagentEvent(_ sub: AgentSubagent) async {
        guard ["completed", "input_required", "failed"].contains(sub.status),
              chatNotificationsEnabled, !Self.isUITestEnvironment else { return }
        let payload = buildSubagentPayload(sub)
        guard !hasSent(payload.dedupKey) else { return }
        await deliverSystemNotificationNow(
            dedupKey: payload.dedupKey,
            title: payload.title,
            body: payload.body,
            userInfo: ["route": "chat", "deeplink": "personos://chat", "thread_id": AgentChatStore.mainThreadID, "subagent_id": sub.id]
        )
    }

    private func scheduleSystemNotification(
        dedupKey: String,
        title: String,
        subtitle: String = "",
        body: String,
        userInfo: [AnyHashable: Any]
    ) {
        let canon = Self.canonicalDedupKey(dedupKey)
        guard !sentKeysSet.contains(canon), inFlightKeys.insert(canon).inserted else { return }
        pendingDeliveryCount += 1
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                self.inFlightKeys.remove(canon)
                self.pendingDeliveryCount = max(0, self.pendingDeliveryCount - 1)
                if self.pendingDeliveryCount == 0 && self.shouldEndKeepAliveAfterDeliveries {
                    self.shouldEndKeepAliveAfterDeliveries = false
                    self.endBackgroundKeepAlive()
                }
            }
            await self.deliverSystemNotificationCore(dedupKey: canon, title: title, subtitle: subtitle, body: body, userInfo: userInfo)
        }
    }

    private func deliverSystemNotificationNow(
        dedupKey: String,
        title: String,
        subtitle: String = "",
        body: String,
        userInfo: [AnyHashable: Any]
    ) async {
        let canon = Self.canonicalDedupKey(dedupKey)
        guard !sentKeysSet.contains(canon), inFlightKeys.insert(canon).inserted else { return }
        defer { inFlightKeys.remove(canon) }
        await deliverSystemNotificationCore(dedupKey: canon, title: title, subtitle: subtitle, body: body, userInfo: userInfo)
    }

    private func deliverSystemNotificationCore(
        dedupKey: String,
        title: String,
        subtitle: String = "",
        body: String,
        userInfo: [AnyHashable: Any]
    ) async {
        await refreshAuthorizationStatus()
        guard chatNotificationsEnabled, isAuthorized, !Self.isUITestEnvironment else { return }
        guard recordSent(dedupKey) else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        if !subtitle.isEmpty { content.subtitle = subtitle }
        content.body = body
        content.sound = .default
        content.userInfo = userInfo
        let request = UNNotificationRequest(identifier: dedupKey, content: content, trigger: nil)
        do {
            try await UNUserNotificationCenter.current().add(request)
        } catch {
            notifyLog.error("schedule local notification failed: \(error.localizedDescription, privacy: .public)")
        }
    }

    // MARK: - Short Background Keep-Alive (iOS only: ~25–30s via UIApplication.beginBackgroundTask)

    func beginBackgroundKeepAliveIfNeeded(hasActiveWork: Bool) {
        #if os(iOS)
        shouldEndKeepAliveAfterDeliveries = false
        guard hasActiveWork, backgroundTaskID == .invalid else { return }
        let taskID = UIApplication.shared.beginBackgroundTask(withName: "com.personos.ios.chat-keepalive") { [weak self] in
            Task { @MainActor in
                self?.endBackgroundKeepAlive()
            }
        }
        guard taskID != .invalid else { return }
        backgroundTaskID = taskID

        let remaining = UIApplication.shared.backgroundTimeRemaining
        let capSeconds: Double = (remaining.isFinite && remaining > 5.0 && remaining < 40.0)
            ? min(27.0, max(5.0, remaining - 3.0))
            : 27.0
        backgroundSafetyTask?.cancel()
        backgroundSafetyTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(capSeconds * 1_000_000_000))
            guard !Task.isCancelled else { return }
            self?.endBackgroundKeepAlive()
        }
        #endif
    }

    func endBackgroundKeepAliveIfIdle(hasActiveWork: Bool) {
        #if os(iOS)
        guard !hasActiveWork else { return }
        if pendingDeliveryCount > 0 {
            shouldEndKeepAliveAfterDeliveries = true
        } else {
            endBackgroundKeepAlive()
        }
        #endif
    }

    func endBackgroundKeepAlive() {
        #if os(iOS)
        shouldEndKeepAliveAfterDeliveries = false
        backgroundSafetyTask?.cancel()
        backgroundSafetyTask = nil
        guard backgroundTaskID != .invalid else { return }
        let id = backgroundTaskID
        backgroundTaskID = .invalid
        UIApplication.shared.endBackgroundTask(id)
        #endif
    }
}
