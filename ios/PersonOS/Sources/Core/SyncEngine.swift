import CryptoKit
import Foundation
import Observation
#if os(iOS)
import WidgetKit
#endif

enum ConnectionBadgeState: Equatable {
    case online(via: String)
    case offlineCached
    case unconfigured
}

struct IntakeUndoToken: Sendable, Equatable {
    let opID: UUID
    let kind: String
    let amount: Double
    let healthSampleID: UUID?
    var loggedAt = Date()
    static let undoWindow: TimeInterval = 15 * 60
    var isUndoable: Bool { Date().timeIntervalSince(loggedAt) < Self.undoWindow }
}

struct IntakeLogResult: Sendable {
    enum Outcome: Sendable { case synced, queued, failed }
    let outcome: Outcome
    let message: String
    let undo: IntakeUndoToken
}

enum IntakeUndoResult: Sendable {
    case undone(String), queued(String), failed(String)
    var message: String {
        switch self { case .undone(let m), .queued(let m), .failed(let m): m }
    }
}

/// Central PersonOS iOS sync coordinator (`@Observable`, backed by `HubHTTPClient`).
@MainActor
@Observable
final class SyncEngine {
    static let shared = SyncEngine()

    var endpointConfig: EndpointConfig { didSet { persistConfig() } }
    var bearerToken: String {
        didSet {
            let tok = bearerToken
            Task.detached(priority: .utility) { POSKeychain.saveToken(tok) }
            syncWidgetConnection()
        }
    }
    var autoSyncEnabled: Bool { didSet { UserDefaults.standard.set(autoSyncEnabled, forKey: "bt.autoSync") } }

    var snapshot: PersonOSSnapshot?
    var connectionState: ConnectionBadgeState = .offlineCached
    var pendingOutboxCount: Int = 0
    private(set) var isBusy = false
    private(set) var isRefreshingFeed = false
    var isSyncingQuietly = false
    var lastSyncText: String
    var errorMessage: String?
    private(set) var hasLoadedCache = false
    private(set) var lastIntakeUndo: IntakeUndoToken?
    private(set) var runningRoutineId: String?
    private(set) var runningRoutineSync = false
    private(set) var confirmingRoutineId: String?

    @ObservationIgnored private var outbox: [OutboxOperation] = []
    @ObservationIgnored private var drainTask: Task<Void, Never>?
    @ObservationIgnored private var cacheLoadTask: Task<Void, Never>?
    @ObservationIgnored private var lastWidgetConn: WidgetConnectionInfo?
    @ObservationIgnored private var lastWidgetBrief: WidgetBriefPayload?
    @ObservationIgnored private var busyCount = 0 { didSet { isBusy = busyCount > 0 } }

    #if os(macOS)
    var macLoopbackBaseURL: String? {
        guard endpointConfig.mode == .lan else { return nil }
        return endpointConfig.candidateBases().first(where: { EndpointConfig.isLoopbackURL($0.base) })?.base
    }
    var isUsingLoopbackHub: Bool { macLoopbackBaseURL != nil }
    var isConfigured: Bool { !endpointConfig.candidateBases().isEmpty && (!bearerToken.isEmpty || isUsingLoopbackHub) }
    #else
    var isConfigured: Bool { !bearerToken.isEmpty && !endpointConfig.candidateBases().isEmpty }
    #endif
    var httpClient: HubHTTPClient { HubHTTPClient(config: endpointConfig, token: bearerToken) }

    init() {
        let defaults = UserDefaults.standard
        var primary = defaults.string(forKey: "personos.lanPrimaryURL") ?? defaults.string(forKey: "bt.serverURL") ?? ""
        var fallback = defaults.string(forKey: "personos.lanFallbackURL") ?? defaults.string(forKey: "bt.fallbackServerURL") ?? ""
        if !defaults.bool(forKey: "personos.migratedToHub8790") {
            if primary.hasSuffix(":8785") { primary = String(primary.dropLast(5)) + ":8790" }
            if fallback.hasSuffix(":8785") { fallback = String(fallback.dropLast(5)) + ":8790" }
            defaults.set(true, forKey: "personos.migratedToHub8790")
            defaults.set(primary, forKey: "personos.lanPrimaryURL")
            defaults.set(fallback, forKey: "personos.lanFallbackURL")
        }

        var mode = TransportMode(rawValue: defaults.string(forKey: "personos.transportMode") ?? "") ?? .lan
        var token = POSKeychain.loadToken()
        #if os(macOS)
        if primary.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            mode = .lan
            primary = EndpointConfig.defaultMacLoopbackURL
        }
        #endif
        #if targetEnvironment(simulator)
        let simEnv = ProcessInfo.processInfo.environment
        if let simURL = simEnv["PERSONOS_SIM_HUB"], !simURL.isEmpty { mode = .lan; primary = simURL; fallback = "" }
        if let simTok = simEnv["PERSONOS_SIM_TOKEN"], !simTok.isEmpty { token = simTok }
        #endif

        self.endpointConfig = EndpointConfig(
            mode: mode, lanPrimaryURL: primary, lanFallbackURL: fallback,
            remoteBaseURL: defaults.string(forKey: "personos.remoteBaseURL") ?? ""
        )
        self.bearerToken = token
        self.autoSyncEnabled = defaults.object(forKey: "bt.autoSync") as? Bool ?? true
        self.lastSyncText = defaults.string(forKey: "personos.lastSyncText") ?? defaults.string(forKey: "bt.lastSyncText") ?? "尚未同步"
        #if os(macOS)
        let initialConfigured = !self.endpointConfig.candidateBases().isEmpty && (!token.isEmpty || EndpointConfig.isLoopbackURL(primary))
        #else
        let initialConfigured = !token.isEmpty && !self.endpointConfig.candidateBases().isEmpty
        #endif
        self.connectionState = initialConfigured ? .offlineCached : .unconfigured

        // Offload ALL startup disk & Keychain I/O (snapshot + outbox + widget connection check) off @MainActor!
        #if os(iOS)
        let initialConn = WidgetConnectionInfo(lanPrimaryURL: primary, lanFallbackURL: fallback, bearerToken: token)
        #endif
        cacheLoadTask = Task { [weak self] in
            #if os(iOS)
            let (cachedSnap, cachedOutbox, existingConn, existingBrief) = await Task.detached(priority: .userInitiated) {
                (LocalStore.loadSnapshot(), LocalStore.loadOutbox(), SharedWidgetStore.loadConnection(), SharedWidgetStore.loadBrief())
            }.value
            #else
            let (cachedSnap, cachedOutbox) = await Task.detached(priority: .userInitiated) {
                (LocalStore.loadSnapshot(), LocalStore.loadOutbox())
            }.value
            #endif
            guard let self else { return }
            #if os(iOS)
            self.lastWidgetConn = existingConn
            self.lastWidgetBrief = existingBrief
            #endif
            if self.outbox.isEmpty && !cachedOutbox.isEmpty {
                self.outbox = cachedOutbox
                self.pendingOutboxCount = cachedOutbox.count
            }
            if self.snapshot == nil, let cachedSnap { self.snapshot = cachedSnap }
            self.hasLoadedCache = true
            #if os(iOS)
            if existingConn != initialConn { self.syncWidgetConnection() }
            #else
            await self.bootstrapLoopbackTokenIfNeeded()
            #endif
        }
    }

    #if os(macOS)
    func adoptAutoFetchedToken(_ token: String) {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, bearerToken != trimmed else { return }
        bearerToken = trimmed
    }

    @discardableResult
    func bootstrapLoopbackTokenIfNeeded(force: Bool = false) async -> Bool {
        guard let base = macLoopbackBaseURL else { return false }
        if !force && !bearerToken.isEmpty { return true }
        guard let fetched = await HubHTTPClient.fetchLoopbackPairingToken(base: base) else { return false }
        adoptAutoFetchedToken(fetched)
        return true
    }

    func resetToLocalMacHub() {
        endpointConfig = EndpointConfig(
            mode: .lan,
            lanPrimaryURL: EndpointConfig.defaultMacLoopbackURL,
            lanFallbackURL: "",
            remoteBaseURL: endpointConfig.remoteBaseURL
        )
        Task {
            _ = await bootstrapLoopbackTokenIfNeeded(force: true)
            await fetchSnapshotOnly(silent: false)
        }
    }
    #endif

    func ensureCacheLoaded() async { await cacheLoadTask?.value }

    private func persistConfig() {
        let d = UserDefaults.standard
        d.set(endpointConfig.mode.rawValue, forKey: "personos.transportMode")
        d.set(endpointConfig.lanPrimaryURL, forKey: "personos.lanPrimaryURL")
        d.set(endpointConfig.lanFallbackURL, forKey: "personos.lanFallbackURL")
        d.set(endpointConfig.remoteBaseURL, forKey: "personos.remoteBaseURL")
        syncWidgetConnection()
    }

    private func syncWidgetConnection() {
        #if os(iOS)
        let next = WidgetConnectionInfo(
            lanPrimaryURL: endpointConfig.lanPrimaryURL,
            lanFallbackURL: endpointConfig.lanFallbackURL,
            bearerToken: bearerToken
        )
        guard lastWidgetConn != next else { return }
        lastWidgetConn = next
        Task.detached(priority: .utility) { SharedWidgetStore.saveConnection(next) }
        #endif
    }

    private func syncWidgetStore(snapshotData: Data? = nil, briefOverride: WidgetBriefPayload? = nil) {
        #if os(iOS)
        Task.detached(priority: .utility) {
            guard let brief = briefOverride ?? snapshotData.flatMap({ WidgetBriefPayload.from(snapshotData: $0) }) else { return }
            var comparable = brief
            comparable.updatedAtText = ""
            guard let data = try? JSONCodec.sortedEncoder.encode(comparable) else { return }
            let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            let key = "personos.widgetBriefHash"
            await MainActor.run { SyncEngine.shared.lastWidgetBrief = brief }
            guard UserDefaults.standard.string(forKey: key) != digest else { return }
            SharedWidgetStore.saveBrief(brief)
            UserDefaults.standard.set(digest, forKey: key)
            WidgetCenter.shared.reloadAllTimelines()
        }
        #endif
    }

    func markOnline(via label: String) {
        guard isConfigured else { return }
        if case .online = connectionState { return }
        connectionState = .online(via: label)
        if let err = errorMessage, err.contains("离线") || err.contains("局域网") { errorMessage = nil }
        if snapshot == nil && !isBusy && !isSyncingQuietly {
            Task { await fetchSnapshotOnly(silent: true) }
        }
    }

    func shouldAutoSyncOnForeground() -> Bool {
        guard autoSyncEnabled, isConfigured else { return false }
        return Date().timeIntervalSince1970 - UserDefaults.standard.double(forKey: "personos.lastSyncEpoch") > 300 || !outbox.isEmpty
    }

    func ping() async -> String {
        #if os(macOS)
        if bearerToken.isEmpty && isUsingLoopbackHub {
            _ = await bootstrapLoopbackTokenIfNeeded(force: true)
        }
        #endif
        guard isConfigured else { return "请先填入 Mac Bearer Token（可在 Mac Studio 右上角「系统」复制）。" }
        busyCount += 1; errorMessage = nil; defer { busyCount -= 1 }
        let client = httpClient
        do {
            let (resp, _, via): (PingResponse, Data, String) = try await client.get("/api/v1/ping")
            adoptDiscoveredEndpoints(resp.endpoints)
            connectionState = .online(via: via)
            return resp.ok ? "连接成功 · \(via)（\(resp.service ?? "personos") \(resp.api_version ?? "v1")）" : "服务端未就绪"
        } catch let tErr as TransportError where tErr.isTransientReloadFailure {
            let probe = await client.waitForHubReady(maxWaitSeconds: 15.0)
            if probe.ready, let resp = probe.ping, let via = probe.via {
                adoptDiscoveredEndpoints(resp.endpoints)
                connectionState = .online(via: via)
                return resp.ok ? "连接成功 · \(via)（\(resp.service ?? "personos") \(resp.api_version ?? "v1")）" : "服务端未就绪"
            }
            connectionState = .offlineCached; errorMessage = tErr.localizedDescription
            return "连接失败：\(tErr.localizedDescription)"
        } catch {
            connectionState = .offlineCached; errorMessage = error.localizedDescription
            return "连接失败：\(error.localizedDescription)"
        }
    }

    func syncAll(using health: HealthKitManager, daysBack: Int = 14, silent: Bool = true) async {
        guard isConfigured else {
            connectionState = .unconfigured
            if !silent { errorMessage = "请先在「系统」页填入 Mac Hub 地址与 Bearer Token。" }
            return
        }
        guard !isBusy && !isSyncingQuietly else { return }
        if silent { isSyncingQuietly = true } else { busyCount += 1; errorMessage = nil }
        defer { if silent { isSyncingQuietly = false } else { busyCount -= 1 } }

        await ensureCacheLoaded()
        let client = httpClient
        await drainOutbox(using: client)

        if health.isAuthorized {
            do {
                let payload = try await health.collectPayload(daysBack: daysBack)
                let (res, raw, via): (SnapshotMutationResponse, Data, String) = try await client.post("/api/v1/body/health/push", body: payload, timeout: 25)
                if let snap = res.snapshot {
                    applySnapshot(snap, rawData: raw, via: via)
                } else {
                    let (snap, raw2, via2): (PersonOSSnapshot, Data, String) = try await client.get("/api/v1/snapshot")
                    applySnapshot(snap, rawData: raw2, via: via2)
                }
                return
            } catch let tErr as TransportError where tErr.isTransientReloadFailure {
                // Fall through to silent reload-aware snapshot recovery below without popping an error banner immediately.
            } catch {
                if !silent { errorMessage = error.localizedDescription }
            }
        }

        do {
            let (snap, raw, via): (PersonOSSnapshot, Data, String) = try await client.get("/api/v1/snapshot")
            applySnapshot(snap, rawData: raw, via: via)
        } catch let tErr as TransportError where tErr.isTransientReloadFailure {
            let probe = await client.waitForHubReady(maxWaitSeconds: 15.0)
            if probe.ready {
                await drainOutbox(using: client)
                if let (snap, raw, via): (PersonOSSnapshot, Data, String) = try? await client.get("/api/v1/snapshot") {
                    applySnapshot(snap, rawData: raw, via: via)
                    return
                }
            }
            connectionState = .offlineCached
            if !silent { errorMessage = "当前未连上 Mac 局域网，已保留本地缓存。" }
        } catch {
            if !silent { errorMessage = error.localizedDescription }
        }
    }

    func fetchSnapshotOnly(silent: Bool = true) async {
        guard isConfigured else { connectionState = .unconfigured; return }
        await ensureCacheLoaded()
        let client = httpClient
        await drainOutbox(using: client)
        do {
            let (snap, raw, via): (PersonOSSnapshot, Data, String) = try await client.get("/api/v1/snapshot")
            applySnapshot(snap, rawData: raw, via: via)
        } catch let tErr as TransportError where tErr.isTransientReloadFailure {
            let probe = await client.waitForHubReady(maxWaitSeconds: 15.0)
            if probe.ready {
                await drainOutbox(using: client)
                if let (snap, raw, via): (PersonOSSnapshot, Data, String) = try? await client.get("/api/v1/snapshot") {
                    applySnapshot(snap, rawData: raw, via: via)
                    return
                }
            }
            connectionState = .offlineCached
            if !silent { errorMessage = "当前离线，显示上次缓存数据。" }
        } catch {
            if !silent { errorMessage = error.localizedDescription }
        }
    }

    // MARK: - Intake & Check-in

    func logIntake(
        kind: String, amount: Double, health: HealthKitManager, opID: UUID = UUID(),
        skipHealthKit: Bool = false, note: String? = nil, foods: [FoodLogEntry]? = nil
    ) async -> IntakeLogResult {
        await ensureCacheLoaded()
        applyOptimisticIntake(kind: kind, delta: amount)
        let sampleID = skipHealthKit ? nil : await health.saveIntakeSample(kind: kind, amount: amount)
        let token = IntakeUndoToken(opID: opID, kind: kind, amount: amount, healthSampleID: sampleID)
        lastIntakeUndo = token
        #if os(macOS)
        let defaultNote = "PersonOS Mac"
        #else
        let defaultNote = "PersonOS iPhone"
        #endif
        let req = IntakeLogRequest(action: "log", id: opID.uuidString.lowercased(), kind: kind, amount: amount, note: note ?? defaultNote, foods: foods)
        let what = IntakeKind.formatAmount(kind: kind, amount: amount)

        guard isConfigured else {
            enqueue(.intake(id: opID, createdAt: Date(), payload: req))
            return IntakeLogResult(outcome: .queued, message: "已暂存 \(what)，配对 Mac 后自动上传", undo: token)
        }
        do {
            let (res, raw, via): (SnapshotMutationResponse, Data, String) = try await httpClient.post("/api/v1/body/intake", body: req, idempotencyKey: opID.uuidString)
            if let snap = res.snapshot { applySnapshot(snap, rawData: raw, via: via) }
            return IntakeLogResult(outcome: .synced, message: "已记录 \(what)", undo: token)
        } catch let tErr as TransportError where tErr.isConnectivityFailure {
            connectionState = .offlineCached
            enqueue(.intake(id: opID, createdAt: Date(), payload: req))
            return IntakeLogResult(outcome: .queued, message: "已暂存 \(what)，回到局域网自动上传", undo: token)
        } catch TransportError.serverError(400, let msg) {
            applyOptimisticIntake(kind: kind, delta: -amount)
            if let sid = sampleID { _ = await health.deleteIntakeSample(kind: kind, uuid: sid) }
            if lastIntakeUndo == token { lastIntakeUndo = nil }
            return IntakeLogResult(outcome: .failed, message: "记录失败：\(msg)", undo: token)
        } catch {
            enqueue(.intake(id: opID, createdAt: Date(), payload: req))
            return IntakeLogResult(outcome: .queued, message: "已暂存 \(what)，稍后自动重试", undo: token)
        }
    }

    func undoIntake(_ token: IntakeUndoToken, health: HealthKitManager) async -> IntakeUndoResult {
        if lastIntakeUndo == token { lastIntakeUndo = nil }
        guard token.isUndoable else { return .failed("只能撤销 15 分钟内的记录") }
        await drainTask?.value
        let what = IntakeKind.formatAmount(kind: token.kind, amount: token.amount)

        if outbox.contains(where: { $0.id == token.opID }) {
            removeFromOutbox(token.opID)
            applyOptimisticIntake(kind: token.kind, delta: -token.amount)
            if let sid = token.healthSampleID, !(await health.deleteIntakeSample(kind: token.kind, uuid: sid)) {
                return .failed("已取消待同步队列，但 Apple 健康样本删除失败")
            }
            return .undone("已撤销 \(what)")
        }

        let undoID = UUID()
        let req = IntakeLogRequest(action: "undo", id: token.opID.uuidString.lowercased(), kind: token.kind, amount: nil, note: nil)
        do {
            let (res, raw, via): (SnapshotMutationResponse, Data, String) = try await httpClient.post("/api/v1/body/intake", body: req, idempotencyKey: undoID.uuidString)
            let serverUndone = res.ok && (res.undone ?? true)
            if let snap = res.snapshot { applySnapshot(snap, rawData: raw, via: via) }
            else if serverUndone { applyOptimisticIntake(kind: token.kind, delta: -token.amount) }
            guard serverUndone else { return .failed("Mac 上未找到对应记录，未删除 Apple 健康样本") }
            if let sid = token.healthSampleID, !(await health.deleteIntakeSample(kind: token.kind, uuid: sid)) {
                return .failed("Mac 已撤销 \(what)，但 Apple 健康样本删除失败")
            }
            return .undone("已撤销 \(what)")
        } catch let tErr as TransportError where tErr.isConnectivityFailure {
            connectionState = .offlineCached
            enqueue(.intake(id: undoID, createdAt: Date(), payload: req))
            applyOptimisticIntake(kind: token.kind, delta: -token.amount)
            if let sid = token.healthSampleID { _ = await health.deleteIntakeSample(kind: token.kind, uuid: sid) }
            return .queued("已暂存撤销，回到局域网自动同步")
        } catch {
            return .failed("撤销失败：\(error.localizedDescription)")
        }
    }

    func submitCheckin(_ payload: CheckinPayload) async -> String {
        let opID = UUID()
        guard isConfigured else {
            enqueue(.checkin(id: opID, createdAt: Date(), payload: payload))
            return "已暂存本地队列，配置 Mac 后自动同步。"
        }
        busyCount += 1; errorMessage = nil; defer { busyCount -= 1 }
        do {
            let (res, raw, via): (SnapshotMutationResponse, Data, String) = try await httpClient.post("/api/v1/body/checkin", body: payload, idempotencyKey: opID.uuidString)
            if let snap = res.snapshot { applySnapshot(snap, rawData: raw, via: via) }
            return res.ok ? "已保存并刷新恢复准入与 W/kg。" : "保存未确认"
        } catch let tErr as TransportError where tErr.isConnectivityFailure {
            connectionState = .offlineCached
            enqueue(.checkin(id: opID, createdAt: Date(), payload: payload))
            return "当前离线，打卡已加入本地队列，回到局域网自动上传。"
        } catch {
            errorMessage = "打卡上传失败：\(error.localizedDescription)"
            return "上传失败：\(error.localizedDescription)"
        }
    }

    // MARK: - Domain Reads & Mutations

    func fetchDocument(domain: String, path: String) async -> (doc: PersonOSDocument?, fromCache: Bool, error: String?) {
        if isConfigured {
            do {
                let (doc, raw, via): (PersonOSDocument, Data, String) = try await httpClient.get(
                    "/api/v1/doc", query: [.init(name: "domain", value: domain), .init(name: "path", value: path)]
                )
                connectionState = .online(via: via)
                LocalStore.saveDocumentData(raw, domain: domain, path: path)
                return (doc, false, nil)
            } catch {
                if let cached = LocalStore.loadDocument(domain: domain, path: path) { return (cached, true, nil) }
                return (nil, false, error.localizedDescription)
            }
        }
        if let cached = LocalStore.loadDocument(domain: domain, path: path) { return (cached, true, nil) }
        return (nil, false, "未连接 Mac 且本地无此文档缓存。")
    }

    func fetchRideTelemetry(activityId: String) async -> (payload: RideTelemetryPayload?, fromCache: Bool, error: String?) {
        if let cached = LocalStore.loadRideTelemetry(activityId: activityId) { return (cached, true, nil) }
        guard isConfigured else { return (nil, false, "请先在「系统」页配对 Mac Hub。") }
        do {
            let (payload, raw, via): (RideTelemetryPayload, Data, String) = try await httpClient.get(
                "/api/v1/body/activity", query: [.init(name: "id", value: activityId)]
            )
            connectionState = .online(via: via)
            LocalStore.saveRideTelemetryData(raw, activityId: activityId)
            return (payload, false, nil)
        } catch {
            return (nil, false, error.localizedDescription)
        }
    }

    func runRoutine(id: String, sync: Bool) async -> (ok: Bool, message: String, docPath: String?, title: String?) {
        guard isConfigured else { return (false, "请先在「系统」页配对 Mac Hub。", nil, nil) }
        guard runningRoutineId == nil else { return (false, "已有定时任务正在运行，请稍候。", nil, nil) }
        runningRoutineId = id; runningRoutineSync = sync; busyCount += 1; errorMessage = nil
        defer { runningRoutineId = nil; runningRoutineSync = false; busyCount -= 1 }
        do {
            let (resp, raw, via): (RoutineRunResponse, Data, String) = try await httpClient.post(
                "/api/v1/routines/run", body: RoutineRunRequest(id: id, sync: sync, offline: false), timeout: sync ? 90 : 45
            )
            if let snap = resp.snapshot { applySnapshot(snap, rawData: raw, via: via) }
            if id == "__due__" {
                let n = resp.result?.executed_count ?? 0
                return (resp.ok, n > 0 ? "已补跑 \(n) 项到期任务" : "当前没有待补跑任务", nil, nil)
            }
            let title = resp.result?.title ?? id
            return (resp.ok, resp.ok ? "已完成：\(title)" : (resp.error ?? "运行失败"), resp.result?.doc_path, title)
        } catch let tErr as TransportError where tErr.isConnectivityFailure {
            connectionState = .offlineCached
            return (false, "当前未连上 Mac，回到局域网后再触发运行。", nil, nil)
        } catch {
            return (false, error.localizedDescription, nil, nil)
        }
    }

    func updateRoutine(id: String, enabled: Bool? = nil, schedule: RoutineSchedule? = nil) async -> (Bool, String) {
        guard isConfigured else { return (false, "请先在「系统」页配对 Mac Hub。") }
        busyCount += 1; errorMessage = nil; defer { busyCount -= 1 }
        return await mutateSnapshot(
            "/api/v1/routines/update",
            body: try? JSONCodec.encoder.encode(RoutineUpdateRequest(id: id, enabled: enabled, schedule: schedule)),
            okMsg: "排期设置已保存并立即生效", offlineMsg: "当前未连上 Mac，无法修改排期。"
        )
    }

    func fetchCashflowTransactions(month: String?, category: String?, q: String?, limit: Int = 100) async -> CashflowTransactionsResponse? {
        guard isConfigured else { return nil }
        var items = [URLQueryItem(name: "limit", value: "\(limit)")]
        if let month, !month.isEmpty { items.append(.init(name: "month", value: month)) }
        if let category, !category.isEmpty { items.append(.init(name: "category", value: category)) }
        if let q, !q.isEmpty { items.append(.init(name: "q", value: q)) }
        guard let (resp, _, via): (CashflowTransactionsResponse, Data, String) = try? await httpClient.get("/api/v1/cashflow/transactions", query: items) else { return nil }
        markOnline(via: via)
        return resp
    }

    func rebuildCashflow() async -> (Bool, String) {
        guard isConfigured else { return (false, "请先在设置中配对 Mac Hub。") }
        busyCount += 1; defer { busyCount -= 1 }
        return await mutateSnapshot("/api/v1/cashflow/rebuild", body: Data("{}".utf8), timeout: 45, okMsg: "账单分析已更新", offlineMsg: "当前未连上 Mac，无法重算账单分析。")
    }

    func fetchFinanceOverview() async -> FinanceOverviewPayload? {
        guard isConfigured,
              let (ov, _, via): (FinanceOverviewPayload, Data, String) = try? await httpClient.get("/api/v1/finance/overview")
        else { return nil }
        markOnline(via: via)
        return ov
    }

    func upsertFinanceAccount(payload: [String: Any]) async -> (ok: Bool, message: String, finance: FinanceOverviewPayload?) {
        guard isConfigured else { return (false, "请先配对 Mac Hub", nil) }
        guard JSONSerialization.isValidJSONObject(payload) else { return (false, "账户参数格式无效", nil) }
        do {
            let (resp, raw, via): (FinanceMutationResponse, Data, String) = try await httpClient.postJSON("/api/v1/finance/accounts", json: payload, timeout: 25)
            if let snap = resp.snapshot { applySnapshot(snap, rawData: raw, via: via) } else { markOnline(via: via) }
            if resp.ok { return (true, "账户已保存", resp.finance) }
            return (false, resp.error ?? "保存失败", resp.finance)
        } catch let tErr as TransportError where tErr.isConnectivityFailure {
            connectionState = .offlineCached
            return (false, "当前未连上 Mac Hub，无法保存账户。", nil)
        } catch {
            return (false, error.localizedDescription, nil)
        }
    }

    func recordFinanceBalance(accountId: String, balanceCny: Double, asOf: String, note: String = "") async -> (ok: Bool, message: String, finance: FinanceOverviewPayload?) {
        guard isConfigured else { return (false, "请先配对 Mac Hub", nil) }
        #if os(macOS)
        let source = "macos_manual"
        #else
        let source = "ios_manual"
        #endif
        var payload: [String: Any] = [
            "account_id": accountId,
            "balance_cny": balanceCny,
            "as_of": asOf,
            "source": source,
        ]
        let trimmedNote = note.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedNote.isEmpty { payload["note"] = trimmedNote }
        do {
            let (resp, raw, via): (FinanceMutationResponse, Data, String) = try await httpClient.postJSON("/api/v1/finance/balance", json: payload, timeout: 25)
            if let snap = resp.snapshot { applySnapshot(snap, rawData: raw, via: via) } else { markOnline(via: via) }
            if resp.ok { return (true, "余额已校准", resp.finance) }
            return (false, resp.error ?? "校准失败", resp.finance)
        } catch let tErr as TransportError where tErr.isConnectivityFailure {
            connectionState = .offlineCached
            return (false, "当前未连上 Mac Hub，无法校准余额。", nil)
        } catch {
            return (false, error.localizedDescription, nil)
        }
    }

    func dismissFinanceAttention(id: String, rawAlertId: String? = nil, action: String = "dismiss") async -> (ok: Bool, message: String, finance: FinanceOverviewPayload?) {
        guard isConfigured else { return (false, "请先配对 Mac Hub", nil) }
        var payload: [String: Any] = ["id": id, "action": action]
        if let rawAlertId, !rawAlertId.isEmpty { payload["extra_ids"] = [rawAlertId] }
        do {
            let (resp, raw, via): (FinanceMutationResponse, Data, String) = try await httpClient.postJSON("/api/v1/finance/attention/action", json: payload, timeout: 25)
            if let snap = resp.snapshot { applySnapshot(snap, rawData: raw, via: via) } else { markOnline(via: via) }
            if resp.ok { return (true, resp.message ?? "已标记处理", resp.finance) }
            return (false, resp.error ?? "操作失败", resp.finance)
        } catch let tErr as TransportError where tErr.isConnectivityFailure {
            connectionState = .offlineCached
            return (false, "当前未连上 Mac Hub，无法处理提醒。", nil)
        } catch {
            return (false, error.localizedDescription, nil)
        }
    }

    func fetchPortfolioDashboard() async -> PortfolioDashboardData? {
        guard isConfigured, let (dash, _, via): (PortfolioDashboardData, Data, String) = try? await httpClient.get("/api/v1/portfolio/dashboard") else { return nil }
        markOnline(via: via)
        return dash
    }

    func fetchPortfolioComparison(benchmarkId: String) async -> [PortfolioComparisonSeries] {
        guard isConfigured, !benchmarkId.isEmpty,
              let (series, _, via): ([PortfolioComparisonSeries], Data, String) = try? await httpClient.get(
                "/api/v1/portfolio/comparison", query: [.init(name: "ids", value: benchmarkId)]
              ) else { return [] }
        markOnline(via: via)
        return series
    }

    func refreshPortfolioMarket() async -> (ok: Bool, message: String, dashboard: PortfolioDashboardData?) {
        guard isConfigured else { return (false, "请先配对 Mac Hub", nil) }
        do {
            let (decoded, _, via): (PortfolioActionResponse, Data, String) = try await httpClient.postRaw("/api/v1/portfolio/refresh", timeout: 60)
            markOnline(via: via)
            let fresh: PortfolioDashboardData? = if let d = decoded.dashboard { d } else { await fetchPortfolioDashboard() }
            let errs = decoded.errors?.count ?? 0
            return (true, errs > 0 ? "已更新，\(errs) 项失败" : "行情与今日净值已更新", fresh)
        } catch {
            return (false, error.localizedDescription, nil)
        }
    }

    func submitPortfolioTrade(subpath: String, payload: [String: Any]) async -> (ok: Bool, message: String, dashboard: PortfolioDashboardData?) {
        guard isConfigured else { return (false, "请先配对 Mac Hub", nil) }
        guard JSONSerialization.isValidJSONObject(payload) else { return (false, "交易参数格式无效", nil) }
        do {
            let (decoded, _, via): (PortfolioActionResponse, Data, String) = try await httpClient.postJSON("/api/v1/portfolio\(subpath)", json: payload, timeout: 30)
            markOnline(via: via)
            return (true, "已保存并重算净值", decoded.dashboard)
        } catch {
            return (false, error.localizedDescription, nil)
        }
    }

    func fetchCompanyDetail(slug: String) async -> (detail: CompanyCard?, error: String?) {
        guard isConfigured else { return (nil, "请先配对 Mac Hub") }
        do {
            let (resp, _, via): (CompanyDetailResponse, Data, String) = try await httpClient.get(
                "/api/v1/investing/company", query: [.init(name: "slug", value: slug)]
            )
            markOnline(via: via)
            return (resp.company, resp.error)
        } catch {
            return (nil, error.localizedDescription)
        }
    }

    func performTriageAction(id: String, action: String, days: Int = 3) async -> Bool {
        await mutateSnapshot("/api/v1/triage/action", json: ["id": id, "action": action, "days": days], okMsg: "").0
    }

    func syncCalendarPayload(events: [CalendarEventItem], reminders: [ReminderItem]) async {
        struct CalBody: Encodable { let source: String; let events: [CalendarEventItem]; let reminders: [ReminderItem] }
        #if os(macOS)
        let source = "macos_eventkit"
        #else
        let source = "ios_eventkit"
        #endif
        _ = await mutateSnapshot("/api/v1/calendar/sync", body: try? JSONCodec.encoder.encode(CalBody(source: source, events: events, reminders: reminders)), okMsg: "")
    }

    func savePromptRoutine(payload: [String: Any]) async -> (Bool, String) {
        await mutateSnapshot("/api/v1/routines/prompt_task", json: payload, okMsg: "已保存定时任务")
    }

    func skipRoutine(id: String, clear: Bool) async -> (Bool, String) {
        await mutateSnapshot("/api/v1/routines/skip", json: ["id": id, "clear": clear], okMsg: clear ? "已恢复下一次定时执行" : "已跳过下一次执行")
    }

    func confirmRoutineDraft(routineId: String, runId: String? = nil, action: String = "confirm", applyXunji: Bool = true) async -> (Bool, String) {
        guard isConfigured else { return (false, "请先在「系统」页配对 Mac Hub。") }
        guard confirmingRoutineId == nil else { return (false, "正在确认草稿，请稍候…") }
        confirmingRoutineId = routineId; busyCount += 1; errorMessage = nil
        defer { confirmingRoutineId = nil; busyCount -= 1 }
        var payload: [String: Any] = ["id": routineId, "action": action, "apply_xunji": applyXunji]
        if let runId, !runId.isEmpty { payload["run_id"] = runId }
        return await mutateSnapshot(
            "/api/v1/routines/confirm",
            json: payload,
            timeout: 50,
            okMsg: action == "dismiss" ? "已忽略本次草稿" : "已确认计划",
            offlineMsg: "当前未连上 Mac，回到局域网后再确认。"
        )
    }

    func refreshFeed() async -> (Bool, String) {
        guard isConfigured else { return (false, "请先配对 Mac Hub") }
        guard !isRefreshingFeed else { return (false, "正在拉取最新内容…") }
        isRefreshingFeed = true; defer { isRefreshingFeed = false }
        let (ok, err) = await mutateSnapshot("/api/v1/feed/refresh", body: Data("{}".utf8), timeout: 55, okMsg: "")
        let cnt = snapshot?.feed?.summary?.visible_count ?? 0
        return (ok, ok ? "已更新精选内容（\(cnt) 条）" : err)
    }

    func performFeedAction(id: String, action: String) async -> (Bool, String) {
        let msg = switch action {
        case "save": "已收藏"
        case "unsave": "已取消收藏"
        case "dismiss": "已隐藏该条"
        case "restore_all": "已恢复全部内容"
        default: "已更新"
        }
        return await mutateSnapshot("/api/v1/feed/action", json: ["id": id, "action": action], okMsg: msg)
    }

    func manageFeedSource(payload: [String: Any]) async -> (Bool, String) {
        await mutateSnapshot("/api/v1/feed/source", json: payload, okMsg: "内容源已更新")
    }

    // MARK: - Private Helpers

    private func mutateSnapshot(
        _ path: String, json: [String: Any]? = nil, body: Data? = nil,
        timeout: TimeInterval? = nil, okMsg: String, offlineMsg: String? = nil
    ) async -> (Bool, String) {
        guard isConfigured else { return (false, "请先配对 Mac Hub") }
        let data: Data
        if let body { data = body }
        else if let json, JSONSerialization.isValidJSONObject(json), let d = try? JSONSerialization.data(withJSONObject: json) { data = d }
        else { return (false, "参数格式无效") }
        let client = httpClient
        do {
            let (resp, raw, via): (SnapshotMutationResponse, Data, String) = try await client.postRaw(path, body: data, timeout: timeout)
            if let snap = resp.snapshot { applySnapshot(snap, rawData: raw, via: via) } else { markOnline(via: via) }
            let resolvedOk = (resp.message?.isEmpty == false) ? (resp.message ?? okMsg) : okMsg
            return (resp.ok, resp.ok ? resolvedOk : (resp.error ?? "操作失败"))
        } catch TransportError.serverError(503, _) {
            let probe = await client.waitForHubReady(maxWaitSeconds: 15.0)
            if probe.ready,
               let (resp, raw, via): (SnapshotMutationResponse, Data, String) = try? await client.postRaw(path, body: data, timeout: timeout) {
                if let snap = resp.snapshot { applySnapshot(snap, rawData: raw, via: via) } else { markOnline(via: via) }
                let resolvedOk = (resp.message?.isEmpty == false) ? (resp.message ?? okMsg) : okMsg
                return (resp.ok, resp.ok ? resolvedOk : (resp.error ?? "操作失败"))
            }
            return (false, "服务正在升级，请稍后重试")
        } catch let tErr as TransportError where tErr.isConnectivityFailure {
            connectionState = .offlineCached
            return (false, offlineMsg ?? tErr.localizedDescription)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    private func applySnapshot(_ snap: PersonOSSnapshot, rawData: Data, via: String) {
        snapshot = snap
        adoptDiscoveredEndpoints(snap.endpoints)
        connectionState = .online(via: via)
        errorMessage = nil
        LocalStore.saveSnapshotData(rawData)
        lastSyncText = "\(POSDates.monthDayTime.string(from: Date())) · \(via)"
        UserDefaults.standard.set(lastSyncText, forKey: "personos.lastSyncText")
        UserDefaults.standard.set(Date().timeIntervalSince1970, forKey: "personos.lastSyncEpoch")
        syncWidgetStore(snapshotData: rawData)
    }

    private func adoptDiscoveredEndpoints(_ endpoints: HubEndpoints?) {
        guard let endpoints else { return }
        #if os(macOS)
        // macOS desktop stays pinned to its configured loopback Hub (127.0.0.1:8790) unless user explicitly points elsewhere.
        if isUsingLoopbackHub { return }
        #endif
        var updated = endpointConfig
        if let ts = endpoints.tailscale_url?.trimmingCharacters(in: .whitespacesAndNewlines), ts.hasPrefix("https://") {
            let cur = updated.lanFallbackURL.trimmingCharacters(in: .whitespacesAndNewlines)
            if (cur.isEmpty || cur.hasPrefix("http://") || cur.contains(".ts.net")) && cur != ts { updated.lanFallbackURL = ts }
            if updated.remoteBaseURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { updated.remoteBaseURL = ts }
        }
        let curPrimary = updated.lanPrimaryURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if let bonjour = endpoints.bonjour_url?.trimmingCharacters(in: .whitespacesAndNewlines), !bonjour.isEmpty, curPrimary.isEmpty {
            updated.lanPrimaryURL = bonjour
        } else if let lanIP = endpoints.lan_ip_url?.trimmingCharacters(in: .whitespacesAndNewlines), !lanIP.isEmpty,
                  (curPrimary.hasPrefix("http://192.168.") || curPrimary.hasPrefix("http://10.") || curPrimary.hasPrefix("http://172.")),
                  curPrimary != lanIP {
            updated.lanPrimaryURL = lanIP
        }
        if updated != endpointConfig { endpointConfig = updated }
    }

    private func applyOptimisticIntake(kind: String, delta: Double) {
        guard var snap = snapshot, var body = snap.body, var it = body.intake, let k = IntakeKind(rawValue: kind) else { return }
        switch k {
        case .water: it.water_ml = max(0, (it.water_ml ?? 0) + delta)
        case .protein: it.protein_g = max(0, it.protein_g + delta)
        case .carbs: it.carbs_g = max(0, (it.carbs_g ?? 0) + delta)
        case .calories: it.calories_kcal = max(0, (it.calories_kcal ?? 0) + delta)
        }
        body.intake = it; snap.body = body; snapshot = snap
        if var brief = lastWidgetBrief {
            brief.applyIntakeDelta(kind: k, delta: delta)
            syncWidgetStore(briefOverride: brief)
        }
    }

    private func enqueue(_ op: OutboxOperation) {
        outbox.append(op); pendingOutboxCount = outbox.count; LocalStore.saveOutbox(outbox)
    }

    private func drainOutbox(using client: HubHTTPClient) async {
        if let running = drainTask { await running.value; return }
        guard !outbox.isEmpty else { return }
        let task = Task { @MainActor in
            for op in self.outbox {
                do {
                    switch op {
                    case .intake(let id, _, let p):
                        let _: (SnapshotMutationResponse, Data, String) = try await client.post("/api/v1/body/intake", body: p, idempotencyKey: id.uuidString)
                    case .checkin(let id, _, let p):
                        let _: (SnapshotMutationResponse, Data, String) = try await client.post("/api/v1/body/checkin", body: p, idempotencyKey: id.uuidString)
                    }
                    self.removeFromOutbox(op.id)
                } catch let tErr as TransportError where tErr.isConnectivityFailure {
                    break
                } catch TransportError.serverError(400, _) {
                    self.removeFromOutbox(op.id)
                } catch {}
            }
            self.drainTask = nil
        }
        drainTask = task
        await task.value
    }

    private func removeFromOutbox(_ id: UUID) {
        outbox.removeAll { $0.id == id }; pendingOutboxCount = outbox.count; LocalStore.saveOutbox(outbox)
    }
}
