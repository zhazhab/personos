import SwiftUI

enum PersonOSTab: String, Hashable { case chat, today, body, finance, routines }

enum FinanceScope: String, CaseIterable, Identifiable {
    case overview = "总览", investing = "投资", cashflow = "收支"
    var id: String { rawValue }
    var routeKey: String {
        switch self { case .overview: "overview"; case .investing: "investing"; case .cashflow: "cashflow" }
    }
    init?(routeKey: String) {
        guard let m = Self.allCases.first(where: { $0.routeKey == routeKey }) else { return nil }
        self = m
    }
}

enum BodyScope: String, CaseIterable, Identifiable {
    case vitals = "趋势", cycling = "骑行", strength = "力量", schedule = "课表"
    var id: String { rawValue }
    var routeKey: String {
        switch self { case .vitals: "vitals"; case .cycling: "cycling"; case .strength: "strength"; case .schedule: "schedule" }
    }
    init?(routeKey: String) {
        guard let m = Self.allCases.first(where: { $0.routeKey == routeKey }) else { return nil }
        self = m
    }
}

struct RootTabView: View {
    @Environment(HealthKitManager.self) var health
    @Environment(SyncEngine.self) var engine
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private var notifications = LocalNotificationManager.shared

    @State private var selectedTab: PersonOSTab = .chat
    @State private var handledChatOpenToken = 0
    @State private var handledRouteToken = 0
    @State private var bodyScope: BodyScope = .vitals
    @State private var bodyChartMode: BodyChartMode = .hrv
    @State private var financeScope: FinanceScope = .overview
    @State private var activeDoc: DocSheetRequest?
    @State private var showSystemSheet = false
    @State private var showRoutinesSheet = false

    private var visibleTabBinding: Binding<PersonOSTab> {
        Binding(
            get: { selectedTab == .routines ? .today : selectedTab },
            set: { next in
                if next == .routines { selectedTab = .today; showRoutinesSheet = true }
                else { selectedTab = next }
            }
        )
    }

    private func launchChatPrompt(_ prompt: String) {
        showRoutinesSheet = false; showSystemSheet = false; selectedTab = .chat
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { AgentChatStore.shared.launchPrompt(prompt) }
    }

    var body: some View {
        TabView(selection: visibleTabBinding) {
            AgentChatView(selectedTab: $selectedTab, showSystemSheet: $showSystemSheet)
                .tabItem { Label("对话", systemImage: "bubble.left.and.bubble.right") }.tag(PersonOSTab.chat)

            TodayTab(selectedTab: visibleTabBinding, bodyScope: $bodyScope, bodyChartMode: $bodyChartMode,
                     financeScope: $financeScope, activeDoc: $activeDoc, showSystemSheet: $showSystemSheet, onAskAI: launchChatPrompt)
                .tabItem { Label("今天", systemImage: "sun.max") }.tag(PersonOSTab.today)

            BodyTab(scope: $bodyScope, chartMode: $bodyChartMode, activeDoc: $activeDoc, showSystemSheet: $showSystemSheet)
                .tabItem { Label("身体", systemImage: "heart.text.square") }.tag(PersonOSTab.body)

            FinanceTab(scope: $financeScope, activeDoc: $activeDoc, showSystemSheet: $showSystemSheet, onAskAI: launchChatPrompt)
                .tabItem { Label("财务", systemImage: "yensign.circle") }.tag(PersonOSTab.finance)
        }
        .onChange(of: selectedTab) { _, next in
            if next == .routines { selectedTab = .today; showRoutinesSheet = true }
            notifications.currentTab = (next == .routines ? .today : next)
        }
        .onChange(of: showSystemSheet) { _, _ in syncChatVisibility() }
        .onChange(of: showRoutinesSheet) { _, _ in syncChatVisibility() }
        .onChange(of: activeDoc != nil) { _, _ in syncChatVisibility() }
        .onChange(of: notifications.pendingChatOpenToken) { _, token in
            handlePendingChatNavigation(token)
        }
        .onChange(of: notifications.pendingRouteToken) { _, token in
            handlePendingRouteNavigation(token)
        }
        .onAppear {
            notifications.currentTab = (selectedTab == .routines ? .today : selectedTab)
            syncChatVisibility()
            handlePendingChatNavigation(notifications.pendingChatOpenToken)
            handlePendingRouteNavigation(notifications.pendingRouteToken)
        }
        .tint(POSTheme.accent)
        .overlay(alignment: .top) {
            if let err = engine.errorMessage {
                POSErrorBanner(
                    message: err,
                    onRetry: { engine.errorMessage = nil; Task { await engine.syncAll(using: health, daysBack: 14, silent: false) } },
                    onDismiss: { engine.errorMessage = nil }
                )
                .padding(.top, POSSpace.xs)
                .transition(reduceMotion ? .opacity : .move(edge: .top).combined(with: .opacity))
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.2), value: engine.errorMessage)
        .overlay { POSToastOverlay() }
        .sheet(item: $activeDoc) { MarkdownDocSheet(request: $0) }
        .sheet(isPresented: $showRoutinesSheet) {
            RoutinesTab(activeDoc: $activeDoc, showSystemSheet: $showSystemSheet, isSheet: true, onAskAI: launchChatPrompt)
                .presentationBackground(POSTheme.canvas)
        }
        .sheet(isPresented: $showSystemSheet) { SystemSheet() }
        .onOpenURL { if let r = PersonOSRoute(url: $0) { open(r) } }
        #if targetEnvironment(simulator)
        .onAppear {
            if let raw = ProcessInfo.processInfo.environment["PERSONOS_SIM_TAB"] {
                if raw == "investing" { financeScope = .investing; selectedTab = .finance }
                else if raw == "cashflow" { financeScope = .cashflow; selectedTab = .finance }
                else if let t = PersonOSTab(rawValue: raw) { selectedTab = t }
            }
        }
        #endif
    }

    private func open(_ route: PersonOSRoute) {
        switch route {
        case .today: selectedTab = .today
        case .body(let s): if let s, let sc = BodyScope(routeKey: s) { bodyScope = sc }; selectedTab = .body
        case .finance(let s): if let s, let sc = FinanceScope(routeKey: s) { financeScope = sc }; selectedTab = .finance
        case .routines: selectedTab = .today; showRoutinesSheet = true
        case .system: showSystemSheet = true
        case .chat: selectedTab = .chat
        case .logIntake(let k, let amt):
            selectedTab = .today
            Task { await IntakeLogActions.log(kind: k, amount: amt, engine: engine, health: health) }
        }
    }

    private func syncChatVisibility() {
        notifications.isSheetCoveringChat = showSystemSheet || showRoutinesSheet || activeDoc != nil
    }

    private func handlePendingChatNavigation(_ token: Int) {
        guard token != handledChatOpenToken, token > 0 else { return }
        handledChatOpenToken = token
        showSystemSheet = false
        showRoutinesSheet = false
        activeDoc = nil
        selectedTab = .chat
        notifications.currentTab = .chat
        syncChatVisibility()
        Task { await AgentChatStore.shared.refreshFromNotificationTap() }
    }

    private func handlePendingRouteNavigation(_ token: Int) {
        guard token != handledRouteToken, token > 0, let route = notifications.pendingRoute else { return }
        handledRouteToken = token
        showSystemSheet = false
        showRoutinesSheet = false
        activeDoc = nil
        open(route)
        Task { await engine.fetchSnapshotOnly(silent: true) }
    }
}

// MARK: - Shared UI Primitives & Cached Formatters

struct MetricMini: View {
    let title: String
    let value: String
    var valueColor: Color = .primary

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.caption).foregroundStyle(.secondary)
            Text(value)
                .font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.semibold))
                .foregroundStyle(valueColor).lineLimit(1).minimumScaleFactor(0.8).contentTransition(.numericText())
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

struct StatusPill: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text)
            .font(.caption2.weight(.semibold))
            .padding(.horizontal, POSSpace.s).padding(.vertical, 3)
            .background(color.opacity(0.18), in: Capsule())
            .foregroundStyle(.primary)
    }
}

struct ConnectionToolbarButton: View {
    @Environment(SyncEngine.self) var engine
    @Binding var showSystemSheet: Bool

    var body: some View {
        let attention = attentionLabel
        let dot = dotColor
        Button { POSHaptic.light(); showSystemSheet = true } label: {
            buttonLabel(attention: attention, dot: dot)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("系统与同步设置")
        .accessibilityIdentifier("system.gearButton")
        .accessibilityValue(attention ?? engine.endpointConfig.mode.shortBadge)
    }

    private func buttonLabel(attention: String?, dot: Color) -> some View {
        HStack(spacing: 5) {
            if let text = attention {
                POSDot(color: dot, size: 6)
                Text(text).font(.caption.weight(.medium)).foregroundStyle(.secondary)
            }
            ZStack(alignment: .topTrailing) {
                if engine.isSyncingQuietly || engine.isBusy {
                    ProgressView().controlSize(.mini).frame(width: 22, height: 22)
                } else {
                    Image(systemName: "gearshape").font(.body).foregroundStyle(.primary).frame(width: 24, height: 24)
                    if attention == nil { Circle().fill(dot).frame(width: 6, height: 6).offset(x: 1, y: 0) }
                }
            }
        }
        .frame(minWidth: 36, minHeight: 44)
        .contentShape(Rectangle())
    }

    private var dotColor: Color {
        if (engine.snapshot?.system?.error_count ?? 0) > 0 { return POSTheme.alert }
        if engine.pendingOutboxCount > 0 { return POSTheme.caution }
        switch engine.connectionState {
        case .online: return POSTheme.good
        case .offlineCached: return POSTheme.caution
        case .unconfigured: return .gray
        }
    }

    private var attentionLabel: String? {
        if engine.pendingOutboxCount > 0 { return "待传 \(engine.pendingOutboxCount)" }
        switch engine.connectionState {
        case .online: return nil
        case .offlineCached: return "离线"
        case .unconfigured: return "配对"
        }
    }
}

enum POSFormat {
    private static func makeDecimalFormatter(maxDigits: Int) -> NumberFormatter {
        let f = NumberFormatter()
        f.numberStyle = .decimal
        f.maximumFractionDigits = maxDigits
        f.groupingSeparator = ","
        return f
    }

    private static let grouped0 = makeDecimalFormatter(maxDigits: 0)
    private static let grouped2 = makeDecimalFormatter(maxDigits: 2)

    static func num(_ value: Double?, _ unit: String = "", digits: Int = 1) -> String {
        guard let value, value.isFinite else { return "—" }
        return String(format: "%.\(digits)f%@", value, unit.isEmpty ? "" : " " + unit)
    }

    static func hrv(_ value: Double?) -> String { num(value, "ms", digits: 0) }

    static func signed(_ value: Double?, _ unit: String = "", digits: Int = 1) -> String {
        guard let value, value.isFinite else { return "—" }
        return String(format: "%@%.\(digits)f%@", value > 0 ? "+" : "", value, unit.isEmpty ? "" : " " + unit)
    }

    static func signedPct(_ value: Double?, digits: Int = 1) -> String {
        guard let value, value.isFinite else { return "—" }
        return String(format: "%@%.\(digits)f%%", value >= 0 ? "+" : "", value)
    }

    static func cny(_ value: Double?) -> String {
        guard let value, value.isFinite else { return "—" }
        let n = Int(value.rounded())
        let body = grouped0.string(from: NSNumber(value: abs(n))) ?? "\(abs(n))"
        return n < 0 ? "-¥\(body)" : "¥\(body)"
    }

    static func compactCNY(_ value: Double) -> String {
        let absVal = abs(value), sign = value < 0 ? "-" : ""
        return absVal >= 10000 ? String(format: "%@¥%.1f万", sign, absVal / 10000.0) : "\(sign)¥\(Int(absVal.rounded()))"
    }

    static func portfolioAmount(_ value: Double, exact: Bool, signed: Bool = false) -> String {
        let absVal = abs(value)
        let sign = value < 0 ? "-" : (signed && value > 0 ? "+" : "")
        if exact || absVal < 1000 {
            let fmt = absVal >= 1000 ? grouped0 : grouped2
            return "\(sign)¥\(fmt.string(from: NSNumber(value: absVal)) ?? "\(Int(absVal.rounded()))")"
        }
        return absVal >= 1_000_000 ? String(format: "%@¥%.2fM", sign, absVal / 1_000_000.0) : String(format: "%@¥%.1fK", sign, absVal / 1_000.0)
    }

    static func daysLeft(_ d: Int) -> String {
        d > 0 ? "还有 \(d) 天" : (d == 0 ? "今天" : "已逾期 \(abs(d)) 天")
    }

    static func tone(forDaysLeft d: Int) -> POSTone { d < 0 ? .alert : (d <= 14 ? .caution : .info) }

    static func targetRange(_ raw: String?) -> (mid: Double, label: String)? {
        guard let raw, !raw.isEmpty else { return nil }
        let parts = raw.replacingOccurrences(of: "—", with: "–").replacingOccurrences(of: "~", with: "–")
            .split(whereSeparator: { $0 == "–" || $0 == "-" })
            .compactMap { Double($0.trimmingCharacters(in: .whitespaces)) }
        guard let first = parts.first else { return nil }
        return (parts.count >= 2 ? (first + parts[1]) / 2 : first, raw)
    }
}
