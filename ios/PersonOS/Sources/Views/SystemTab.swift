import SwiftUI

struct SystemSheet: View {
    @Environment(HealthKitManager.self) var health
    @Environment(SyncEngine.self) var engine
    private var chatStore = AgentChatStore.shared
    private var eventKit = EventKitManager.shared
    private var notifications = LocalNotificationManager.shared
    @State private var pingResult = ""
    @State private var harnessStatusNote = ""
    @State private var testNotifyNote = ""
    @State private var isSendingTestNotify = false

    var body: some View {
        POSSheet(title: "设置") {
            Form {
                connectionSection
                harnessSection
                notificationSection
                healthAndSyncSection
            }
            .task {
                await notifications.refreshAuthorizationStatus()
                if engine.isConfigured { await chatStore.loadConfig(force: false) }
            }
        }
    }

    private var connectionSection: some View {
        @Bindable var eng = engine
        return Section {
            Picker("模式", selection: $eng.endpointConfig.mode) {
                ForEach(TransportMode.allCases) { Text($0.label).tag($0) }
            }
            if engine.endpointConfig.mode == .lan {
                #if os(macOS)
                urlField("本机 Hub 地址（默认 http://127.0.0.1:8790）", text: $eng.endpointConfig.lanPrimaryURL)
                urlField("备用地址（可选）", text: $eng.endpointConfig.lanFallbackURL)
                #else
                urlField("主地址，如 http://<Mac名>.local:8790", text: $eng.endpointConfig.lanPrimaryURL)
                urlField("备用地址 (IP / Tailscale)", text: $eng.endpointConfig.lanFallbackURL)
                #endif
            } else {
                urlField("远程服务端 URL", text: $eng.endpointConfig.remoteBaseURL)
            }
            #if os(macOS)
            SecureField(engine.isUsingLoopbackHub ? "Bearer Token（本机回环自动获取）" : "Bearer Token", text: $eng.bearerToken)
                .posNoAutocapitalization().autocorrectionDisabled()
            HStack {
                Button(engine.isBusy ? "测试中…" : "测试连接") { Task { pingResult = await engine.ping() } }.disabled(engine.isBusy)
                if !engine.isUsingLoopbackHub {
                    Spacer()
                    Button("恢复本机 127.0.0.1:8790") { engine.resetToLocalMacHub() }
                }
            }
            #else
            SecureField("Bearer Token", text: $eng.bearerToken).posNoAutocapitalization().autocorrectionDisabled()
            Button(engine.isBusy ? "测试中…" : "测试连接") { Task { pingResult = await engine.ping() } }.disabled(engine.isBusy)
            #endif
            if !pingResult.isEmpty { Text(pingResult).font(.footnote).foregroundStyle(.secondary) }
        } header: {
            Text("Mac Hub 连接")
        } footer: {
            #if os(macOS)
            Text("macOS 端默认直连本机 127.0.0.1:8790 并自动读取本机配对凭证，无需扫码配对。")
            #else
            EmptyView()
            #endif
        }
    }

    private var harnessSection: some View {
        Section("本地引擎") {
            if let cfg = chatStore.config {
                Picker("默认 Harness", selection: Binding(
                    get: { cfg.default_harness },
                    set: { val in Task { harnessStatusNote = (await chatStore.updateConfig(["default_harness": val])) ?? "已切换默认 Harness 为 \(val)" } }
                )) { ForEach(cfg.harnesses) { Text("\($0.displayShort)\($0.available ? "" : " (未安装)")").tag($0.id) } }
                Picker("默认执行权限", selection: Binding(
                    get: { cfg.permission_mode },
                    set: { val in Task { harnessStatusNote = (await chatStore.updateConfig(["permission_mode": val])) ?? (val == "workspace_write" ? "已切为允许修改工作区" : "已切为严格只读") } }
                )) { Text("允许修改工作区").tag("workspace_write"); Text("严格只读").tag("read_only") }
                NavigationLink { HarnessSettingsView() } label: {
                    HStack {
                        Text("管理 agy / claude / codex"); Spacer()
                        Text("\(cfg.harnesses.filter { $0.available && $0.enabled }.count)/\(cfg.harnesses.count) 可用")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
            } else if chatStore.isLoadingConfig {
                HStack(spacing: 8) { ProgressView().controlSize(.small); Text("正在读取 Mac 本地 Harness…").font(.footnote).foregroundStyle(.secondary) }
            } else {
                Button("读取本地 Harness 状态") { Task { await chatStore.loadConfig(force: true) } }
            }
            if !harnessStatusNote.isEmpty { Text(harnessStatusNote).font(.footnote).foregroundStyle(.secondary) }
        }
    }

    private var notificationSection: some View {
        Section {
            Toggle("对话完成与任务提醒", isOn: Binding(
                get: { notifications.chatNotificationsEnabled },
                set: { val in Task { await notifications.setChatNotificationsEnabled(val) } }
            ))
            .accessibilityIdentifier("system.chatNotifyToggle")
            if notifications.chatNotificationsEnabled {
                LabeledContent("系统通知权限") {
                    Text(notifications.permissionStatusLabel)
                        .foregroundStyle(notifications.authorizationStatus == .denied ? POSTheme.cautionText : .secondary)
                }
                #if os(macOS)
                LabeledContent("本机推送流") {
                    HStack(spacing: 6) {
                        POSDot(color: notifications.macStreamState.isConnected ? POSTheme.good : POSTheme.caution, size: 7)
                        Text(notifications.macStreamState.label)
                            .foregroundStyle(.secondary)
                    }
                }
                #endif
                if notifications.authorizationStatus == .denied {
                    Button("前往系统设置开启通知") {
                        notifications.openSystemNotificationSettings()
                    }
                } else if notifications.authorizationStatus == .notDetermined {
                    Button("授权系统通知") {
                        Task { _ = await notifications.requestAuthorization() }
                    }
                }
                #if os(macOS)
                Button(isSendingTestNotify ? "正在发送…" : "发送测试通知") {
                    guard !isSendingTestNotify else { return }
                    isSendingTestNotify = true
                    Task {
                        let (_, msg) = await notifications.sendTestNotification()
                        testNotifyNote = msg
                        isSendingTestNotify = false
                    }
                }
                .disabled(isSendingTestNotify)
                .accessibilityIdentifier("system.sendTestNotifyButton")
                if !testNotifyNote.isEmpty {
                    Text(testNotifyNote).font(.footnote).foregroundStyle(.secondary)
                }
                #endif
            }
        } header: {
            Text("提醒")
        } footer: {
            #if os(macOS)
            Text("通过本机 Hub 通知流实时弹出带 PersonOS 图标的原生 macOS 通知（已取代脚本编辑器），点击通知可直接拉起对应页面。")
            #else
            Text("后台等待主对话回复或子任务完成时发送本机提醒，预览自动脱敏，不经过第三方推送。")
            #endif
        }
    }

    private var healthAndSyncSection: some View {
        @Bindable var eng = engine
        let ekConnected = eventKit.calendarAuthorized || eventKit.remindersAuthorized
        return Section("健康与同步") {
            Toggle("后台自动同步", isOn: $eng.autoSyncEnabled)
            LabeledContent("最近同步", value: engine.lastSyncText)
            if engine.pendingOutboxCount > 0 { LabeledContent("待传队列", value: "\(engine.pendingOutboxCount) 条") }
            #if os(iOS)
            LabeledContent("Apple 健康", value: health.isAuthorized ? "已授权" : "未授权")
            if !health.isAuthorized {
                Button("授权 Apple 健康") {
                    Task {
                        do {
                            try await health.requestAuthorization()
                            health.startBackgroundObservers {
                                guard engine.autoSyncEnabled, engine.isConfigured else { return }
                                await engine.syncAll(using: health, daysBack: 7, silent: true)
                            }
                        } catch { engine.errorMessage = error.localizedDescription }
                    }
                }
            }
            #else
            LabeledContent("Apple 健康", value: "由 iPhone 端同步")
            #endif
            LabeledContent("日历与提醒事项", value: ekConnected ? "已连接" : "未连接")
            Button(ekConnected ? "同步今日日程与提醒" : "连接 Apple 日历与提醒事项") {
                Task { let (_, msg) = await eventKit.requestAllAndSync(engine: engine); POSToastCenter.shared.show(msg, style: .info) }
            }
            NavigationLink("历史数据回填") { AdvancedSyncView() }
            if let sys = engine.snapshot?.system {
                NavigationLink { MacDiagnosticsView(sys: sys) } label: {
                    let errs = sys.error_count ?? 0, warns = sys.warning_count ?? 0
                    HStack {
                        Text("Mac 节点自检"); Spacer()
                        Text(errs > 0 ? "\(errs) 项异常" : (warns > 0 ? "\(warns) 项提示" : "全部正常"))
                            .font(.footnote).foregroundStyle(errs > 0 ? POSTheme.alertText : (warns > 0 ? POSTheme.cautionText : .secondary))
                    }
                }
            }
        }
    }

    private func urlField(_ placeholder: String, text: Binding<String>) -> some View {
        TextField(placeholder, text: text)
            .posKeyboardType(.URL).posNoAutocapitalization().autocorrectionDisabled()
    }
}

private struct MacDiagnosticsView: View {
    let sys: SystemDomainPayload

    var body: some View {
        List {
            Section {
                HStack {
                    MetricMini(title: "正常", value: "\(sys.ok_count ?? 0)")
                    MetricMini(title: "提示", value: "\(sys.warning_count ?? 0)", valueColor: (sys.warning_count ?? 0) > 0 ? POSTheme.cautionText : .primary)
                    MetricMini(title: "异常", value: "\(sys.error_count ?? 0)", valueColor: (sys.error_count ?? 0) > 0 ? POSTheme.alertText : .primary)
                }
            }
            Section {
                ForEach(sys.checks ?? []) { c in
                    let tone: POSTone = switch c.level { case "ok": .good; case "warn": .caution; case "error": .alert; default: .unknown }
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: tone.symbol).font(.footnote).foregroundStyle(tone.color).padding(.top, 1)
                        Text(c.message).font(.footnote).foregroundStyle(.secondary)
                    }
                }
            }
        }
        .navigationTitle(sys.host ?? "节点自检")
        .posNavTitleDisplayMode(.inline)
    }
}

struct AdvancedSyncView: View {
    @Environment(HealthKitManager.self) var health
    @Environment(SyncEngine.self) var engine

    var body: some View {
        List {
            Section {
                ForEach([(14, "同步最近 14 天"), (90, "回填最近 90 天"), (365, "完整回填 365 天")], id: \.0) { days, label in
                    Button(label) { Task { await engine.syncAll(using: health, daysBack: days, silent: false) } }.disabled(engine.isBusy)
                }
            } footer: { Text("日常无需手动操作，仅换机或首次安装时使用。") }
            if let err = engine.errorMessage { Section("状态") { Text(err).font(.footnote).foregroundStyle(.secondary) } }
        }
        .navigationTitle("历史回填")
        .posNavTitleDisplayMode(.inline)
    }
}

struct HarnessSettingsView: View {
    private var chatStore = AgentChatStore.shared
    @State private var testingID: String?
    @State private var testNotes: [String: (ok: Bool, text: String)] = [:]
    @State private var feedback = ""

    var body: some View {
        Form {
            ForEach(chatStore.availableHarnesses) { item in
                HarnessEditorSection(
                    item: item, isTesting: testingID == item.id, testNote: testNotes[item.id],
                    onSave: { en, mod, eff, bin in
                        Task {
                            let err = await chatStore.updateConfig(["harnesses": [item.id: ["enabled": en, "model": mod, "effort": eff, "binary": bin]]])
                            feedback = err ?? "已保存 \(item.displayShort) 配置"
                        }
                    },
                    onTest: { mod in
                        testingID = item.id
                        testNotes[item.id] = (true, "正在测试 \(item.displayShort)…")
                        Task {
                            let res = await chatStore.testHarness(id: item.id, model: mod)
                            testingID = nil
                            testNotes[item.id] = res.ok
                                ? (true, "测试通过 \(res.duration_ms.map { String(format: "%.1fs", Double($0) / 1000) } ?? "") · 回复「\(res.reply ?? "OK")」")
                                : (false, "测试失败：\(res.error ?? "未知错误")")
                        }
                    }
                )
            }
            if !feedback.isEmpty { Section { Text(feedback).font(.footnote).foregroundStyle(.secondary) } }
        }
        .navigationTitle("本地 Harness")
        .posNavTitleDisplayMode(.inline)
        .toolbar { ToolbarItem(placement: .posTopBarTrailing) { Button("刷新") { Task { await chatStore.loadConfig(force: true) } } } }
        .task { await chatStore.loadConfig(force: true) }
    }
}

private struct HarnessEditorSection: View {
    let item: HarnessItemInfo
    let isTesting: Bool
    let testNote: (ok: Bool, text: String)?
    let onSave: (Bool, String, String, String) -> Void
    let onTest: (String) -> Void

    @State private var enabled: Bool
    @State private var model: String
    @State private var effort: String
    @State private var binary: String

    init(item: HarnessItemInfo, isTesting: Bool, testNote: (ok: Bool, text: String)?,
         onSave: @escaping (Bool, String, String, String) -> Void, onTest: @escaping (String) -> Void) {
        self.item = item; self.isTesting = isTesting; self.testNote = testNote; self.onSave = onSave; self.onTest = onTest
        _enabled = State(initialValue: item.enabled); _model = State(initialValue: item.model)
        _effort = State(initialValue: item.effort); _binary = State(initialValue: item.binary)
    }

    var body: some View {
        Section {
            HStack(spacing: 8) {
                POSDot(color: item.available ? (enabled ? POSTheme.good : .gray) : POSTheme.alert, size: 8)
                VStack(alignment: .leading, spacing: 2) {
                    Text("\(item.name) (\(item.id))").font(.subheadline.weight(.semibold))
                    Text(item.available ? (item.version?.isEmpty == false ? item.version! : "已安装") : "本机未找到该命令")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Toggle("", isOn: $enabled).labelsHidden()
            }
            if let discovered = item.models, !discovered.isEmpty {
                Picker("模型", selection: $model) {
                    Text("默认").tag("")
                    ForEach(discovered) { Text($0.displayName).tag($0.id) }
                    if !model.isEmpty && !discovered.contains(where: { $0.id == model }) { Text(model).tag(model) }
                }
            }
            TextField(item.model_placeholder ?? "自定义模型 ID（可选）", text: $model)
                .posNoAutocapitalization().autocorrectionDisabled().font(.subheadline)
            if let opts = item.effort_options, opts.count > 1 {
                Picker("思考档位", selection: $effort) { ForEach(opts, id: \.self) { Text($0.isEmpty ? "默认" : $0).tag($0) } }
            }
            TextField("自定义 CLI 路径（留空自动探测）", text: $binary).posNoAutocapitalization().autocorrectionDisabled()
            HStack {
                Button("保存配置") { onSave(enabled, model, effort, binary) }
                Spacer()
                Button(isTesting ? "测试中…" : "测试连通") { onTest(model) }.disabled(!item.available || isTesting)
            }
            if let note = testNote {
                Text(note.text).font(.footnote).foregroundStyle(note.ok ? POSTheme.goodText : POSTheme.alertText)
            }
        }
    }
}
