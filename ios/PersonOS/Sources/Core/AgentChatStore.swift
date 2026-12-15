import Foundation
import Observation
import SwiftUI

/// Main-session Agent chat store (`@Observable`), backed by unified `HubHTTPClient`,
/// bounded `NSCache` image thumbnails, cached derived timeline arrays, and O(delta) streaming.
@MainActor
@Observable
final class AgentChatStore {
    static let shared = AgentChatStore()
    static let mainThreadID = "chat_main"
    static let mainThreadTitle = "PersonOS 主对话"

    let live = AgentStreamLiveState()
    let subagentLive = AgentStreamLiveState()

    var config: AgentHarnessConfig?
    var threads: [AgentThreadSummary] = []
    var activeThreadID: String? = AgentChatStore.mainThreadID
    var activeTitle = AgentChatStore.mainThreadTitle
    var messages: [AgentChatMessage] = [] { didSet { rebuildTimelineDerived() } }
    var archivedMessages: [AgentChatMessage] = [] { didSet { rebuildTimelineDerived() } }
    var hasMoreArchive = false
    var isLoadingArchive = false
    var isCompacting = false
    var isStartingNewMainChat = false
    var contextMeta: AgentContextMeta? { didSet { rebuildMarkersIndex() } }
    var memorySummary: AgentMemorySummary?
    var isLoadingMemory = false
    var isSavingMemory = false
    var isRunningDream = false
    var pendingPhotos: [PendingPhotoAttachment] = []
    var queuedMessages: [AgentQueuedMessage] = []
    var activeQuote: AgentQuote?
    var subagents: [AgentSubagent] = []
    var subagentsRunningCount = 0
    var inspectedSubagent: AgentSubagent?
    var isLoadingSubagentDetail = false
    var a2aSessions: [AgentA2ASession] = []
    var herdrStatus: AgentHerdrStatus?
    var selectedHarness = "agy"
    var selectedModel = ""
    var selectedEffort = ""
    var permissionMode = "workspace_write"
    var isStreaming = false
    var isLoadingConfig = false
    var statusText = ""
    var lastError: String?
    var runStartedAt: Date?
    var finishedFlashDurationMs: Int?

    private(set) var displayMessages: [AgentChatMessage] = []
    private(set) var edgeScrubEntries: [EdgeScrubEntry] = []
    private(set) var markersByAfter: [String: [AgentCompactionMarker]] = [:]

    @ObservationIgnored private let imageCache: NSCache<NSString, POSImage> = {
        let c = NSCache<NSString, POSImage>(); c.totalCostLimit = 20_000_000; return c
    }()
    @ObservationIgnored private var didHydrateDiskCache = false
    @ObservationIgnored private var pendingMainReceiptRefresh = false
    @ObservationIgnored private var activeRunID: String?
    @ObservationIgnored private var archiveNextBeforeID = ""
    @ObservationIgnored private var lastEventSeq = 0
    @ObservationIgnored private var streamGen = 0
    @ObservationIgnored private var threadNavSeq = 0
    @ObservationIgnored private var a2aSessionsReqSeq = 0
    @ObservationIgnored private var streamTask: Task<Void, Never>?
    @ObservationIgnored private var doneFlashTask: Task<Void, Never>?
    @ObservationIgnored private var subagentStreamTask: Task<Void, Never>?
    @ObservationIgnored private var subagentPollTask: Task<Void, Never>?
    @ObservationIgnored private var reloadSyncTask: Task<Void, Never>?
    @ObservationIgnored private var serverReloadBootID: String?
    @ObservationIgnored private var runMetaWaiters: [CheckedContinuation<Void, Never>] = []
    @ObservationIgnored private var intakeCardDoneItems: [String: Set<Int>] = [:]
    @ObservationIgnored private var intakeCardItemOpIDs: [String: [Int: UUID]] = [:]
    @ObservationIgnored private var intakeCardPinnedThread: [String: String] = [:]

    private static var isSimulatorTestHub: Bool {
        #if targetEnvironment(simulator)
        ProcessInfo.processInfo.environment["PERSONOS_SIM_HUB"]?.isEmpty == false
        #else
        false
        #endif
    }

    private var client: HubHTTPClient { SyncEngine.shared.httpClient }
    private func markOnline(_ via: String) { SyncEngine.shared.markOnline(via: via) }

    private func postJSONVoid(_ path: String, _ json: [String: Any]) async throws {
        let body = try JSONSerialization.data(withJSONObject: json)
        let (_, via) = try await client.requestData(path: path, method: "POST", body: body)
        markOnline(via)
    }

    // MARK: - Derived Timeline Caches & Cold-Start Hydration

    private func rebuildTimelineDerived() {
        if archivedMessages.isEmpty { displayMessages = messages }
        else {
            var seen = Set<String>(); var combined: [AgentChatMessage] = []; combined.reserveCapacity(archivedMessages.count + messages.count)
            for m in archivedMessages where seen.insert(m.id).inserted { combined.append(m) }
            for m in messages where seen.insert(m.id).inserted { combined.append(m) }
            displayMessages = combined
        }
        edgeScrubEntries = displayMessages.compactMap { m in
            guard m.role == "user", m.source == nil, m.receipt == nil else { return nil }
            let preview = m.content.replacingOccurrences(of: "\n", with: " ").trimmingCharacters(in: .whitespacesAndNewlines)
            return EdgeScrubEntry(id: m.id, preview: preview.isEmpty ? "照片/引用消息" : String(preview.prefix(64)))
        }
    }

    private func rebuildMarkersIndex() {
        markersByAfter = Dictionary(grouping: (contextMeta?.markers ?? []).filter { !($0.after_message_id ?? "").isEmpty }, by: { $0.after_message_id ?? "" })
    }

    func hydrateDiskCacheIfNeeded() async {
        guard !didHydrateDiskCache, !Self.isSimulatorTestHub else { return }
        didHydrateDiskCache = true
        let (cfg, main) = await Task.detached(priority: .userInitiated) { (LocalStore.loadChatConfig(), LocalStore.loadChatMain()) }.value
        if config == nil, let cfg { config = cfg; applyDefaultSelectionIfEmpty(cfg) }
        if messages.isEmpty, isViewingMainThread, let main {
            activeThreadID = main.id; activeTitle = main.title; contextMeta = main.context_meta
            hasMoreArchive = main.has_archive ?? main.context_meta?.has_archive ?? ((main.archived_count ?? 0) > 0)
            archiveNextBeforeID = main.messages.first?.id ?? ""; messages = main.messages; queuedMessages = main.queued_messages ?? []
        }
    }

    // MARK: - Runtime, Models & Stats

    var availableHarnesses: [HarnessItemInfo] {
        config?.harnesses ?? [
            .init(id: "agy", name: "Antigravity", short_name: "agy", version: nil, model_placeholder: nil, available: true, enabled: true, binary: "", model: "", effort: "", effort_options: nil, models: nil),
            .init(id: "claude", name: "Claude Code", short_name: "claude", version: nil, model_placeholder: nil, available: true, enabled: true, binary: "", model: "", effort: "", effort_options: nil, models: nil),
            .init(id: "codex", name: "Codex", short_name: "codex", version: nil, model_placeholder: nil, available: true, enabled: true, binary: "", model: "", effort: "", effort_options: nil, models: nil),
        ]
    }
    var currentHarnessInfo: HarnessItemInfo? { availableHarnesses.first(where: { $0.id == selectedHarness }) ?? availableHarnesses.first }
    var effectiveModelID: String { let p = selectedModel.trimmingCharacters(in: .whitespacesAndNewlines); return p.isEmpty ? (currentHarnessInfo?.model.trimmingCharacters(in: .whitespacesAndNewlines) ?? "") : p }
    var effectiveEffort: String { let p = selectedEffort.trimmingCharacters(in: .whitespacesAndNewlines); return p.isEmpty ? (currentHarnessInfo?.effort.trimmingCharacters(in: .whitespacesAndNewlines) ?? "") : p }
    var activeModelPillTitle: String {
        guard let h = currentHarnessInfo else { return selectedHarness }
        let mid = effectiveModelID
        return mid.isEmpty ? h.name : (h.models?.first(where: { $0.id == mid })?.displayName ?? mid)
    }
    var isWarmReadyForCurrentSelection: Bool {
        selectedHarness == "agy" && config?.warm_ready == true && effectiveModelID == (config?.harnesses.first(where: { $0.id == "agy" })?.model ?? "")
    }
    func modelBakesEffort(_ modelID: String, harness: String? = nil) -> Bool {
        (harness ?? selectedHarness) == "agy" && ["-low", "-medium", "-high", "-xhigh", "-max"].contains { modelID.lowercased().hasSuffix($0) }
    }
    var canRetryLastTurn: Bool { !isStreaming && messages.contains(where: { $0.role == "user" }) }
    var hasActiveBackgroundWork: Bool { isStreaming || subagentsRunningCount > 0 || subagents.contains(where: \.isLive) }
    var isViewingMainThread: Bool { activeThreadID == nil || activeThreadID == Self.mainThreadID }
    var legacyThreads: [AgentThreadSummary] { threads.filter { $0.id != Self.mainThreadID && $0.is_main != true } }
    var currentThreadDisplayTitle: String {
        if isViewingMainThread { let ep = contextMeta?.epochNumber ?? 1; return ep > 1 ? "PersonOS · 窗口 #\(ep)" : "PersonOS" }
        let t = activeTitle.trimmingCharacters(in: .whitespacesAndNewlines); return t.isEmpty ? "归档只读" : "归档 · \(t)"
    }
    var quickPrompts: [AgentQuickPrompt] {
        config?.quick_prompts ?? [
            .init(label: "今天怎么练", prompt: "结合今天的睡眠、HRV 和训练准入，给今天的具体训练与补给建议。"),
            .init(label: "梳理待处理", prompt: "帮我过一遍当前最紧急的待处理事项，按优先级给出下一步建议。"),
            .init(label: "复盘本周训练", prompt: "回顾我最近一周的骑行和力量执行情况，指出偏差和下周调整建议。"),
            .init(label: "近期投资复核", prompt: "检查哪些生意卡临近或已逾期复核，总结最需要关注的 3 个问题（只谈经营不谈仓位金额）。"),
        ]
    }

    struct SessionTokenStats: Equatable {
        let turns, inputTokens, outputTokens, thinkingTokens, totalTokens, avgDurationMs, contextWindow: Int
        var usedPercent: Int { totalTokens > 0 && contextWindow > 0 ? min(100, Int((Double(totalTokens) / Double(contextWindow) * 100.0).rounded())) : 0 }
        var warns: Bool { usedPercent >= 80 }
    }

    var sessionTokenStats: SessionTokenStats {
        var turns = 0, inp = 0, out = 0, think = 0, durSum = 0, durCnt = 0
        for m in messages {
            if m.role == "user" { turns += 1 }
            else if m.role == "assistant" {
                inp += m.usage?.input_tokens ?? 0; out += m.usage?.output_tokens ?? 0; think += m.usage?.thinking_tokens ?? 0
                if let d = m.duration_ms, d > 0 { durSum += d; durCnt += 1 }
            }
        }
        return SessionTokenStats(turns: turns, inputTokens: inp, outputTokens: out, thinkingTokens: think,
                                 totalTokens: inp + out + think, avgDurationMs: durCnt > 0 ? durSum / durCnt : 0, contextWindow: contextMeta?.contextLimit ?? 400_000)
    }

    func friendlyModelDisplayName(harnessID: String?, rawModelID: String?) -> String {
        let raw = (rawModelID ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return activeModelPillTitle }
        let hid = (harnessID ?? selectedHarness).trimmingCharacters(in: .whitespacesAndNewlines)
        if let hit = availableHarnesses.first(where: { $0.id == hid })?.models?.first(where: { $0.id == raw }) { return hit.displayName }
        for h in availableHarnesses { if let hit = h.models?.first(where: { $0.id == raw }) { return hit.displayName } }
        return availableHarnesses.first(where: { $0.id == hid }).map { "\($0.name)（历史模型）" } ?? "历史模型"
    }

    func selectRuntime(harness: String, model: String, effort: String? = nil, saveAsDefault: Bool = false) {
        let h = harness.trimmingCharacters(in: .whitespacesAndNewlines), m = model.trimmingCharacters(in: .whitespacesAndNewlines)
        let e = (effort ?? (h == selectedHarness ? selectedEffort : (availableHarnesses.first(where: { $0.id == h })?.effort ?? ""))).trimmingCharacters(in: .whitespacesAndNewlines)
        selectedHarness = h; selectedModel = m; selectedEffort = e
        if saveAsDefault || isViewingMainThread { Task { _ = await updateConfig(["default_harness": h, "harnesses": [h: ["model": m, "effort": e]]]) } }
    }

    private func applyDefaultSelectionIfEmpty(_ cfg: AgentHarnessConfig) {
        guard isViewingMainThread && messages.isEmpty else { return }
        selectedHarness = cfg.default_harness; let h = cfg.harnesses.first(where: { $0.id == cfg.default_harness })
        selectedModel = h?.model ?? ""; selectedEffort = h?.effort ?? ""; permissionMode = cfg.permission_mode
    }

    // MARK: - Photos (Off-MainActor + Bounded NSCache)

    func attachPhoto(_ image: POSImage) {
        guard pendingPhotos.count < 4 else { lastError = "单条消息最多附带 4 张照片"; return }
        Task { @MainActor [weak self] in
            let prepared = await Task.detached(priority: .userInitiated) { POSImageCodec.prepareUpload(image: image) }.value
            guard let self else { return }
            guard let prepared else { self.lastError = "照片编码失败"; return }
            guard self.pendingPhotos.count < 4 else { return }
            self.pendingPhotos.append(PendingPhotoAttachment(thumbnail: prepared.thumbnail, mime: "image/jpeg", base64: prepared.base64))
            POSHaptic.light()
        }
    }

    func removePendingPhoto(_ id: UUID) { pendingPhotos.removeAll { $0.id == id } }
    func cachedUploadedImage(id: String) -> POSImage? { imageCache.object(forKey: id as NSString) }

    func loadUploadedImage(id: String, maxPixelSize: CGFloat = 288) async -> POSImage? {
        let key = (maxPixelSize > 500 ? "full:\(id)" : id) as NSString
        if let hit = imageCache.object(forKey: key) { return hit }
        let path = HubHTTPClient.buildPath("/api/v1/agent/upload", query: [.init(name: "id", value: id)])
        guard let (data, via) = try? await client.requestData(path: path) else { return nil }
        markOnline(via)
        let img = await Task.detached(priority: .utility) { POSImageCodec.downsample(data: data, maxPixelSize: maxPixelSize) ?? POSImage(data: data) }.value
        if let img {
            imageCache.setObject(img, forKey: key, cost: img.posPixelCost)
        }
        return img
    }

    // MARK: - Config, Threads & Single Main Session

    func loadConfig(force: Bool = false) async {
        guard SyncEngine.shared.isConfigured else { return }
        isLoadingConfig = true; defer { isLoadingConfig = false }
        let path = force ? "/api/v1/agent/config?refresh=1" : "/api/v1/agent/config"
        do {
            let (decoded, raw, via): (AgentHarnessConfig, Data, String) = try await client.get(path)
            markOnline(via); config = decoded; if !Self.isSimulatorTestHub { LocalStore.saveChatConfigData(raw) }
            applyDefaultSelectionIfEmpty(decoded); lastError = nil
        } catch let tErr as TransportError where tErr.isTransientReloadFailure {
            let probe = await client.waitForHubReady(maxWaitSeconds: 15.0, previousBootID: serverReloadBootID)
            if probe.ready, let (decoded, raw, via): (AgentHarnessConfig, Data, String) = try? await client.get(path) {
                markOnline(via); config = decoded; if !Self.isSimulatorTestHub { LocalStore.saveChatConfigData(raw) }
                applyDefaultSelectionIfEmpty(decoded); lastError = nil
                return
            }
            lastError = tErr.localizedDescription
        } catch { lastError = error.localizedDescription }
    }

    func updateConfig(_ patch: [String: Any]) async -> String? {
        do {
            let (decoded, raw, via): (AgentHarnessConfig, Data, String) = try await client.postJSON("/api/v1/agent/config", json: patch)
            markOnline(via); config = decoded; if !Self.isSimulatorTestHub { LocalStore.saveChatConfigData(raw) }
            applyDefaultSelectionIfEmpty(decoded); lastError = nil; return nil
        } catch { lastError = error.localizedDescription; return error.localizedDescription }
    }

    func testHarness(id: String, model: String?) async -> HarnessTestResult {
        do {
            var payload: [String: Any] = ["harness": id]; if let model { payload["model"] = model }
            let (data, _, via) = try await client.requestRaw(path: "/api/v1/agent/test", method: "POST", body: try JSONSerialization.data(withJSONObject: payload), timeout: 45)
            markOnline(via); return try JSONCodec.decoder.decode(HarnessTestResult.self, from: data)
        } catch { return HarnessTestResult(ok: false, reply: nil, error: error.localizedDescription, duration_ms: nil) }
    }

    func setQuote(_ quote: AgentQuote) {
        let trimmed = quote.text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        var q = quote; q.text = String(trimmed.prefix(1200)); activeQuote = q; POSHaptic.selection()
    }
    func clearQuote() { activeQuote = nil }

    private func signalRunMetaReady() {
        guard !runMetaWaiters.isEmpty else { return }
        let waiters = runMetaWaiters; runMetaWaiters.removeAll(); waiters.forEach { $0.resume() }
    }

    private func waitForActiveRunMeta() async {
        guard isStreaming && (activeRunID == nil || activeThreadID == nil) else { return }
        await withCheckedContinuation { cont in
            runMetaWaiters.append(cont)
            Task { @MainActor [weak self] in try? await Task.sleep(nanoseconds: 2_500_000_000); self?.signalRunMetaReady() }
        }
    }

    private func detachLocalStream() {
        streamGen += 1; streamTask?.cancel(); streamTask = nil; doneFlashTask?.cancel(); doneFlashTask = nil; reloadSyncTask?.cancel(); reloadSyncTask = nil
        isStreaming = false; activeRunID = nil; lastEventSeq = 0; statusText = ""; runStartedAt = nil; finishedFlashDurationMs = nil
        live.finish(); signalRunMetaReady()
    }

    func loadThreads() async {
        guard SyncEngine.shared.isConfigured else { return }
        if let (resp, _, via): (AgentThreadsResponse, Data, String) = try? await client.get("/api/v1/agent/threads?limit=30") {
            markOnline(via); threads = resp.threads
        }
    }

    private func applyThreadDetail(_ detail: AgentThreadDetail, myNav: Int) {
        guard myNav == threadNavSeq else { return }
        activeThreadID = detail.id; activeTitle = detail.title; contextMeta = detail.context_meta; archivedMessages = []
        let archCount = detail.archived_count ?? detail.context_meta?.archivedTotal ?? 0
        hasMoreArchive = detail.has_archive ?? detail.context_meta?.has_archive ?? (archCount > 0)
        archiveNextBeforeID = detail.messages.first?.id ?? ""
        if detail.id == Self.mainThreadID && detail.messages.isEmpty, let cfg = config {
            selectedHarness = cfg.default_harness; let h = cfg.harnesses.first(where: { $0.id == cfg.default_harness })
            selectedModel = h?.model ?? ""; selectedEffort = h?.effort ?? ""; permissionMode = cfg.permission_mode
        } else {
            selectedHarness = detail.harness; let fb = config?.harnesses.first(where: { $0.id == detail.harness })
            selectedModel = (detail.model?.isEmpty == false) ? detail.model! : (fb?.model ?? "")
            selectedEffort = (detail.effort?.isEmpty == false) ? detail.effort! : (fb?.effort ?? "")
            permissionMode = detail.permission_mode ?? config?.permission_mode ?? "workspace_write"
        }
        messages = detail.messages; queuedMessages = detail.queued_messages ?? []
        activeQuote = nil; statusText = ""; lastError = nil; syncSubagentCardsFromList()
        if detail.id == Self.mainThreadID && LocalNotificationManager.shared.isForegroundActive {
            LocalNotificationManager.shared.markMainMessagesSeen(detail.messages)
        }
        if let rid = detail.active_run_id, !rid.isEmpty, myNav == threadNavSeq { attachToRun(runID: rid, userMessageToAppend: nil) }
    }

    func loadMainThread() async {
        guard SyncEngine.shared.isConfigured else { return }
        threadNavSeq += 1; let myNav = threadNavSeq; detachLocalStream()
        do {
            let (detail, raw, via): (AgentThreadDetail, Data, String) = try await client.get("/api/v1/agent/main")
            guard myNav == threadNavSeq else { return }
            markOnline(via); if !Self.isSimulatorTestHub { LocalStore.saveChatMainData(raw) }
            applyThreadDetail(detail, myNav: myNav)
        } catch let tErr as TransportError where tErr.isTransientReloadFailure {
            let probe = await client.waitForHubReady(maxWaitSeconds: 15.0, previousBootID: serverReloadBootID)
            guard myNav == threadNavSeq else { return }
            if probe.ready, let (detail, raw, via): (AgentThreadDetail, Data, String) = try? await client.get("/api/v1/agent/main"),
               myNav == threadNavSeq {
                markOnline(via); if !Self.isSimulatorTestHub { LocalStore.saveChatMainData(raw) }
                applyThreadDetail(detail, myNav: myNav)
                return
            }
            if myNav == threadNavSeq { lastError = tErr.localizedDescription }
        } catch { if myNav == threadNavSeq { lastError = error.localizedDescription } }
    }

    func loadEarlierArchive() async {
        guard !isLoadingArchive, hasMoreArchive, SyncEngine.shared.isConfigured else { return }
        let tid = activeThreadID ?? Self.mainThreadID, originNav = threadNavSeq
        isLoadingArchive = true; defer { isLoadingArchive = false }
        do {
            var q = [URLQueryItem(name: "id", value: tid), URLQueryItem(name: "limit", value: "60")]
            let cursor = archiveNextBeforeID.isEmpty ? (archivedMessages.first?.id ?? messages.first?.id ?? "") : archiveNextBeforeID
            if !cursor.isEmpty { q.append(.init(name: "before_id", value: cursor)) }
            let (resp, _, via): (AgentArchiveResponse, Data, String) = try await client.get("/api/v1/agent/thread/archive", query: q)
            guard originNav == threadNavSeq, (activeThreadID ?? Self.mainThreadID) == tid else { return }
            markOnline(via)
            let existing = Set(archivedMessages.map(\.id)).union(messages.map(\.id))
            let fresh = resp.messages.filter { !existing.contains($0.id) }
            if !fresh.isEmpty { archivedMessages = fresh + archivedMessages }
            hasMoreArchive = resp.has_more ?? false; archiveNextBeforeID = resp.next_before_id ?? archivedMessages.first?.id ?? ""
        } catch { POSToastCenter.shared.show("加载归档失败：\(error.localizedDescription)", style: .failure) }
    }

    func compactContext(force: Bool = true) async {
        guard !isCompacting, SyncEngine.shared.isConfigured else { return }
        if isStreaming { POSToastCenter.shared.show("当前正在生成回复，请等待完成后再整理上下文", style: .info); return }
        if !isViewingMainThread { await loadMainThread() }
        isCompacting = true; defer { isCompacting = false }
        do {
            let (resp, _, via): (AgentCompactResponse, Data, String) = try await client.postJSON(
                "/api/v1/agent/compact", json: ["thread_id": activeThreadID ?? Self.mainThreadID, "reason": "manual", "force": force]
            )
            markOnline(via)
            if let meta = resp.context_meta { contextMeta = meta }
            if let thr = resp.thread { messages = thr.messages; if let m = thr.context_meta { contextMeta = m } }
            if resp.compacted == true {
                POSHaptic.success(); POSToastCenter.shared.show("已整理上下文，开启第 \(resp.epoch ?? contextMeta?.epochNumber ?? 2) 窗口", style: .success)
            } else { POSToastCenter.shared.show("当前窗口暂无可压缩内容", style: .info) }
            await loadThreads()
        } catch { lastError = error.localizedDescription; POSToastCenter.shared.show("整理上下文失败：\(error.localizedDescription)", style: .failure) }
    }

    func startNewMainChat(carrySummary: Bool = true) async {
        guard !isStartingNewMainChat, SyncEngine.shared.isConfigured else { return }
        if isStreaming { POSToastCenter.shared.show("当前正在生成回复，请等待完成后再开启新对话", style: .info); return }
        isStartingNewMainChat = true; defer { isStartingNewMainChat = false }
        do {
            let (resp, _, via): (AgentNewMainChatResponse, Data, String) = try await client.postJSON(
                "/api/v1/agent/main/new", json: ["thread_id": Self.mainThreadID, "carry_summary": carrySummary, "client_request_id": "ios_new_\(UUID().uuidString)"]
            )
            markOnline(via)
            if let thr = resp.thread { threadNavSeq += 1; applyThreadDetail(thr, myNav: threadNavSeq) }
            else if let meta = resp.context_meta { contextMeta = meta }
            POSHaptic.success(); POSToastCenter.shared.show(resp.message ?? "已开启新主对话", style: .success); await loadThreads()
        } catch { lastError = error.localizedDescription; POSToastCenter.shared.show("开启新主对话失败：\(error.localizedDescription)", style: .failure) }
    }

    func refreshMainThreadSilently() async {
        guard SyncEngine.shared.isConfigured, isViewingMainThread, !isStreaming else { return }
        let originNav = threadNavSeq
        guard let (detail, raw, via): (AgentThreadDetail, Data, String) = try? await client.get("/api/v1/agent/main"),
              originNav == threadNavSeq, isViewingMainThread, !isStreaming else { return }
        markOnline(via); if !Self.isSimulatorTestHub { LocalStore.saveChatMainData(raw) }
        if detail.messages != messages { messages = detail.messages }
        if let meta = detail.context_meta { contextMeta = meta }
        if LocalNotificationManager.shared.isForegroundActive {
            LocalNotificationManager.shared.markMainMessagesSeen(detail.messages)
        }
        syncSubagentCardsFromList()
    }

    func handleAppDidBecomeActive() async {
        guard SyncEngine.shared.isConfigured else { return }
        if !isStreaming && isViewingMainThread {
            await refreshMainThreadSilently()
        }
        await loadSubagents(notifyCompletion: false)
    }

    func refreshFromNotificationTap() async {
        guard SyncEngine.shared.isConfigured else { return }
        if !isViewingMainThread {
            await loadMainThread()
        } else if !isStreaming {
            await refreshMainThreadSilently()
        }
        await loadSubagents(notifyCompletion: false)
    }

    /// Invoked by `BGAppRefreshTask`: fetches latest main thread & subagents and delivers
    /// deduplicated local notifications for any newly completed un-notified items.
    func pollBackgroundCompletionsForNotifications() async {
        let notifyMgr = LocalNotificationManager.shared
        guard SyncEngine.shared.isConfigured, notifyMgr.chatNotificationsEnabled, !LocalNotificationManager.isUITestEnvironment else { return }
        await notifyMgr.refreshAuthorizationStatus()
        guard notifyMgr.isAuthorized else { return }

        if let (detail, raw, via): (AgentThreadDetail, Data, String) = try? await client.get("/api/v1/agent/main") {
            markOnline(via)
            if !Self.isSimulatorTestHub { LocalStore.saveChatMainData(raw) }
            let mainReplies = detail.messages.filter {
                $0.role == "assistant" && $0.isPending != true && $0.receipt == nil
                    && $0.source?.kind != "handoff" && $0.source?.kind != "subagent_receipt"
            }
            if notifyMgr.hasRecordedMainBaseline, let latest = mainReplies.last, !notifyMgr.hasSent("msg:\(latest.id)") {
                await notifyMgr.deliverBackgroundMainReply(
                    messageID: latest.id,
                    content: latest.content,
                    error: latest.error,
                    isUserCancelled: latest.error == "已停止生成"
                )
            }
            notifyMgr.markMainMessagesSeen(detail.messages)
            if isViewingMainThread && !isStreaming && detail.messages != messages {
                messages = detail.messages
                if let meta = detail.context_meta { contextMeta = meta }
            }
        }

        if let (decoded, _, via): (AgentSubagentsListResponse, Data, String) = try? await client.get("/api/v1/agent/subagents?limit=20") {
            markOnline(via)
            if notifyMgr.hasRecordedSubagentBaseline {
                for item in decoded.subagents where ["completed", "input_required", "failed"].contains(item.status) {
                    if !notifyMgr.hasSent("sub:\(item.id):\(item.status)") {
                        await notifyMgr.deliverBackgroundSubagentEvent(item)
                    }
                }
            }
            notifyMgr.markSubagentsSeen(decoded.subagents)
            subagents = decoded.subagents
            subagentsRunningCount = decoded.running_count ?? decoded.subagents.filter(\.isLive).count
            syncSubagentCardsFromList()
        }
    }

    func launchPrompt(_ prompt: String) {
        let trimmed = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        guard !isViewingMainThread else { send(trimmed, ignoreDraftAttachments: true); return }
        Task { @MainActor [weak self] in
            guard let self else { return }
            let (p, q) = (self.pendingPhotos, self.activeQuote)
            await self.loadMainThread()
            self.pendingPhotos = p; self.activeQuote = q; self.send(trimmed, ignoreDraftAttachments: true)
        }
    }

    func openThread(_ id: String) async {
        if id == Self.mainThreadID { await loadMainThread(); return }
        threadNavSeq += 1; let myNav = threadNavSeq; detachLocalStream()
        do {
            let (detail, _, via): (AgentThreadDetail, Data, String) = try await client.get("/api/v1/agent/thread", query: [.init(name: "id", value: id)])
            guard myNav == threadNavSeq else { return }
            markOnline(via); applyThreadDetail(detail, myNav: myNav)
        } catch let tErr as TransportError where tErr.isTransientReloadFailure {
            let probe = await client.waitForHubReady(maxWaitSeconds: 15.0, previousBootID: serverReloadBootID)
            guard myNav == threadNavSeq else { return }
            if probe.ready, let (detail, _, via): (AgentThreadDetail, Data, String) = try? await client.get("/api/v1/agent/thread", query: [.init(name: "id", value: id)]),
               myNav == threadNavSeq {
                markOnline(via); applyThreadDetail(detail, myNav: myNav)
                return
            }
            if myNav == threadNavSeq { lastError = tErr.localizedDescription }
        } catch { if myNav == threadNavSeq { lastError = error.localizedDescription } }
    }

    func deleteThread(_ id: String) async {
        guard id != Self.mainThreadID else { return }
        if activeThreadID == id { detachLocalStream() }
        do {
            try await postJSONVoid("/api/v1/agent/thread/delete", ["id": id])
            if activeThreadID == id { await loadMainThread() }
            await loadThreads()
        } catch { lastError = error.localizedDescription }
    }

    // MARK: - Persona One-Memory Management

    func loadMemory() async {
        guard SyncEngine.shared.isConfigured else { return }
        isLoadingMemory = true; defer { isLoadingMemory = false }
        do {
            let (summary, _, via): (AgentMemorySummary, Data, String) = try await client.get("/api/v1/memory")
            markOnline(via); memorySummary = summary
        } catch { lastError = error.localizedDescription }
    }

    private func mutateMemory(path: String, payload: [String: Any], timeout: TimeInterval = 20, failPrefix: String, onSuccess: (AgentMemoryMutationResponse?) -> Void) async -> String? {
        guard SyncEngine.shared.isConfigured else { return "请先配对 Mac Hub" }
        do {
            let (data, http, via) = try await client.requestRaw(path: path, method: "POST", body: try JSONSerialization.data(withJSONObject: payload), timeout: timeout)
            markOnline(via)
            let decoded = try? JSONCodec.decoder.decode(AgentMemoryMutationResponse.self, from: data)
            if !(200...299).contains(http.statusCode) || decoded?.ok == false {
                let err = decoded?.error ?? "\(failPrefix)（HTTP \(http.statusCode)）"
                POSToastCenter.shared.show(err, style: .failure); return err
            }
            if let mem = decoded?.memory { memorySummary = mem } else { await loadMemory() }
            onSuccess(decoded); return nil
        } catch { POSToastCenter.shared.show("\(failPrefix)：\(error.localizedDescription)", style: .failure); return error.localizedDescription }
    }

    func savePreferences(_ bodyText: String) async -> String? {
        isSavingMemory = true; defer { isSavingMemory = false }
        var p: [String: Any] = ["body": bodyText]
        if let ver = memorySummary?.preferences_version, !ver.isEmpty { p["expected_version"] = ver }
        else if let mt = memorySummary?.preferences_mtime { p["expected_mtime"] = mt }
        return await mutateMemory(path: "/api/v1/memory/preferences", payload: p, failPrefix: "保存偏好失败") { _ in
            POSHaptic.success(); POSToastCenter.shared.show("长期偏好已保存", style: .success)
        }
    }

    func triggerMemoryDream(offline: Bool = false, force: Bool = false) async -> String? {
        isRunningDream = true; defer { isRunningDream = false }
        return await mutateMemory(path: "/api/v1/memory/dream", payload: ["offline": offline, "force": force], timeout: 60, failPrefix: "记忆整理失败") { resp in
            switch resp?.status {
            case "draft_ready": POSHaptic.success(); POSToastCenter.shared.show("已整理出新的偏好候选，请审阅确认", style: .success)
            case "no_new_evidence": POSToastCenter.shared.show("暂无新的对话记录需要整理", style: .info)
            default: POSToastCenter.shared.show("近期对话暂无新增长期偏好", style: .info)
            }
        }
    }

    func confirmMemoryDream(draftID: String?, editedBody: String? = nil) async -> String? {
        isSavingMemory = true; defer { isSavingMemory = false }
        var p: [String: Any] = [:]
        if let did = draftID, !did.isEmpty { p["draft_id"] = did }
        if let edited = editedBody { p["body"] = edited }
        return await mutateMemory(path: "/api/v1/memory/dream/confirm", payload: p, failPrefix: "写入记忆失败") { _ in
            POSHaptic.success(); POSToastCenter.shared.show("已采纳并写入长期偏好", style: .success)
        }
    }

    func discardMemoryDream(draftID: String?) async {
        var p: [String: Any] = [:]; if let did = draftID, !did.isEmpty { p["draft_id"] = did }
        _ = await mutateMemory(path: "/api/v1/memory/dream/discard", payload: p, failPrefix: "操作失败") { _ in
            POSHaptic.light(); POSToastCenter.shared.show("已忽略该候选记忆", style: .info)
        }
    }

    // MARK: - Subagents & A2A

    private func syncSubagentCardsFromList() {
        guard !subagents.isEmpty, !messages.isEmpty else { return }
        let byID = Dictionary(uniqueKeysWithValues: subagents.map { ($0.id, $0) })
        for mi in messages.indices {
            guard var cards = messages[mi].cards, !cards.isEmpty else { continue }
            var changed = false
            for ci in cards.indices where cards[ci].type == "subagent" {
                guard let sid = cards[ci].subagent_id, let s = byID[sid] else { continue }
                if cards[ci].status != s.status || cards[ci].status_text != s.status_text || cards[ci].summary != s.summary
                    || cards[ci].error != s.error || cards[ci].pending_question != s.pending_question
                    || cards[ci].backend != s.backend || cards[ci].duration_ms != s.duration_ms {
                    cards[ci].status = s.status; cards[ci].status_text = s.status_text; cards[ci].summary = s.summary
                    cards[ci].error = s.error; cards[ci].pending_question = s.pending_question
                    cards[ci].a2a_task_id = s.a2a_task_id ?? cards[ci].a2a_task_id; cards[ci].backend = s.backend ?? cards[ci].backend
                    cards[ci].herdr_pane_id = s.herdr_pane_id ?? cards[ci].herdr_pane_id
                    cards[ci].duration_ms = s.duration_ms; cards[ci].steps_count = s.steps_count; changed = true
                }
            }
            if changed { messages[mi].cards = cards }
        }
    }

    private func ensureSubagentPolling() {
        let anyLive = subagentsRunningCount > 0 || subagents.contains(where: \.isLive)
        if anyLive && subagentPollTask == nil {
            subagentPollTask = Task { @MainActor [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 2_800_000_000)
                    guard let self, !Task.isCancelled else { break }
                    await self.loadSubagents(notifyCompletion: true)
                    if self.subagentsRunningCount == 0 && !self.subagents.contains(where: \.isLive) { break }
                }
                self?.subagentPollTask = nil
            }
        } else if !anyLive { subagentPollTask?.cancel(); subagentPollTask = nil }
    }

    func loadSubagents(notifyCompletion: Bool = false) async {
        guard SyncEngine.shared.isConfigured else { return }
        let prev = Dictionary(uniqueKeysWithValues: subagents.map { ($0.id, $0.status) })
        guard let (decoded, _, via): (AgentSubagentsListResponse, Data, String) = try? await client.get("/api/v1/agent/subagents?limit=30") else { return }
        markOnline(via); subagents = decoded.subagents
        subagentsRunningCount = decoded.running_count ?? decoded.subagents.filter(\.isLive).count
        if let h = decoded.herdr { herdrStatus = h }
        var anyTerminal = false
        let notifyMgr = LocalNotificationManager.shared
        if notifyCompletion {
            let inForeground = notifyMgr.isForegroundActive
            for item in decoded.subagents where prev[item.id] == "queued" || prev[item.id] == "running" {
                switch item.status {
                case "completed":
                    anyTerminal = true
                    if inForeground {
                        POSHaptic.success(); POSToastCenter.shared.show("后台子任务已完成：\(item.title)", style: .success)
                    }
                    notifyMgr.handleSubagentEvent(item)
                case "input_required":
                    if inForeground {
                        POSHaptic.warning(); POSToastCenter.shared.show("后台任务等待补充输入：\(item.title)", style: .info)
                    }
                    notifyMgr.handleSubagentEvent(item)
                case "failed", "cancelled":
                    anyTerminal = true
                    if inForeground {
                        POSHaptic.warning(); POSToastCenter.shared.show("后台子任务\(item.status == "cancelled" ? "已停止" : "失败")：\(item.title)", style: .failure)
                    }
                    if item.status == "failed" { notifyMgr.handleSubagentEvent(item) }
                default: break
                }
            }
        } else if notifyMgr.isForegroundActive {
            notifyMgr.markSubagentsSeen(decoded.subagents)
        }
        syncSubagentCardsFromList()
        if anyTerminal { if isStreaming { pendingMainReceiptRefresh = true } else { await refreshMainThreadSilently() } }
        ensureSubagentPolling()
        notifyMgr.endBackgroundKeepAliveIfIdle(hasActiveWork: hasActiveBackgroundWork)
    }

    func loadA2ASessions() async {
        guard SyncEngine.shared.isConfigured else { return }
        a2aSessionsReqSeq += 1; let reqSeq = a2aSessionsReqSeq, reqThreadID = activeThreadID
        let q: [URLQueryItem] = (reqThreadID?.isEmpty == false)
            ? [.init(name: "caller_session_id", value: reqThreadID!), .init(name: "include_self", value: "0")]
            : [.init(name: "include_self", value: "1")]
        guard let (decoded, _, via): (AgentA2ASessionsResponse, Data, String) = try? await client.get("/api/v1/a2a/sessions", query: q),
              reqSeq == a2aSessionsReqSeq, reqThreadID == activeThreadID else { return }
        markOnline(via); a2aSessions = decoded.sessions; if let h = decoded.herdr { herdrStatus = h }
    }

    func quoteSession(_ s: AgentA2ASession) {
        let preview = (s.preview ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        activeQuote = AgentQuote(text: preview.isEmpty ? "\(s.kindLabel) · \(s.harness ?? "")" : String(preview.prefix(400)),
                                 role: "session", source_title: s.displayTitle, session_id: s.session_id,
                                 machine_id: s.machine_id, harness: s.harness, cwd: s.cwd)
        POSHaptic.selection(); POSToastCenter.shared.show("已引用会话「\(s.displayTitle)」", style: .info)
    }

    @discardableResult
    func answerSubagent(id: String, taskID: String? = nil, answer rawAnswer: String) async -> Bool {
        let clean = rawAnswer.trimmingCharacters(in: .whitespacesAndNewlines); guard !clean.isEmpty else { return false }
        var p: [String: Any] = ["id": id, "answer": clean]; if let tid = taskID, !tid.isEmpty { p["task_id"] = tid }
        do {
            try await postJSONVoid("/api/v1/agent/subagents/answer", p)
            POSHaptic.success(); POSToastCenter.shared.show("已提交补充输入，子任务继续执行", style: .info)
            await loadSubagents(notifyCompletion: false); if inspectedSubagent?.id == id { await openSubagentDetail(id) }
            return true
        } catch { lastError = error.localizedDescription; POSToastCenter.shared.show("提交回答失败：\(error.localizedDescription)", style: .failure); return false }
    }

    @discardableResult
    func spawnSubagent(goal rawGoal: String, title: String = "", permissionMode overridePerm: String? = nil) async -> AgentSubagent? {
        let cleanGoal = rawGoal.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanGoal.isEmpty else { return nil }
        guard SyncEngine.shared.isConfigured else { lastError = "请先在右上角「系统」页配对 Mac Hub。"; return nil }
        var p: [String: Any] = [
            "goal": cleanGoal, "title": title.trimmingCharacters(in: .whitespacesAndNewlines),
            "harness": selectedHarness, "model": effectiveModelID, "effort": effectiveEffort,
            "permission_mode": overridePerm ?? permissionMode, "attach_to_thread": true,
            "thread_id": isViewingMainThread ? Self.mainThreadID : (activeThreadID ?? Self.mainThreadID),
        ]
        if let q = activeQuote { p["quote"] = q.toJSONObject() }
        do {
            let (decoded, _, via): (AgentSpawnResponse, Data, String) = try await client.postJSON("/api/v1/agent/subagents/spawn", json: p)
            markOnline(via); activeQuote = nil; POSHaptic.success()
            POSToastCenter.shared.show("已派发后台子任务「\(decoded.subagent.title)」", style: .info)
            await loadSubagents(notifyCompletion: false)
            if let tid = decoded.thread_id, !tid.isEmpty, !isStreaming { await openThread(tid) } else { await loadThreads() }
            return decoded.subagent
        } catch { lastError = error.localizedDescription; POSToastCenter.shared.show("派发子任务失败：\(error.localizedDescription)", style: .failure); return nil }
    }

    func openSubagentDetail(_ id: String) async {
        subagentStreamTask?.cancel(); subagentStreamTask = nil; subagentLive.finish()
        isLoadingSubagentDetail = true; defer { isLoadingSubagentDetail = false }
        do {
            let (detail, _, via): (AgentSubagent, Data, String) = try await client.get("/api/v1/agent/subagent", query: [.init(name: "id", value: id)])
            markOnline(via); inspectedSubagent = detail; if detail.isLive { startSubagentLiveStream(sub: detail) }
        } catch { lastError = error.localizedDescription }
    }

    func closeSubagentDetail() { subagentStreamTask?.cancel(); subagentStreamTask = nil; subagentLive.finish(); inspectedSubagent = nil }

    private func startSubagentLiveStream(sub: AgentSubagent) {
        let subID = sub.id; subagentStreamTask?.cancel()
        subagentLive.begin(messageID: subID, initialStatus: sub.status_text ?? "正在后台执行…", seedOutput: sub.output ?? "", seedSteps: sub.steps ?? [])
        subagentStreamTask = Task { @MainActor [weak self] in
            guard let self else { return }
            var gotTerminal = false
            var sawReload = false
            var reloadBoot: String? = nil
            do {
                let (bytes, resp, via) = try await self.client.openStream(path: "/api/v1/agent/subagent/events?id=\(subID)&after=0")
                self.markOnline(via)
                guard let http = resp as? HTTPURLResponse else { return }
                if !(200...299).contains(http.statusCode) {
                    if http.statusCode == 502 || http.statusCode == 503 || http.statusCode == 504 { sawReload = true }
                    else { return }
                } else {
                    for try await item in Self.readSSEEvents(from: bytes) {
                        if Task.isCancelled || self.inspectedSubagent?.id != subID { break }
                        guard let d = item.data.data(using: .utf8) else { continue }
                        switch item.event {
                        case "server_reloading":
                            sawReload = true
                            if let e = try? JSONCodec.decoder.decode(AgentSubagentSSEEnvelope.self, from: d) {
                                reloadBoot = e.boot_id
                            }
                        case "step": if let step = try? JSONCodec.decoder.decode(AgentWorkStep.self, from: d) { self.subagentLive.upsertStep(step) }
                        case "delta": if let e = try? JSONCodec.decoder.decode(AgentSubagentSSEEnvelope.self, from: d), let t = e.text { self.subagentLive.appendDelta(t) }
                        case "status":
                            if let e = try? JSONCodec.decoder.decode(AgentSubagentSSEEnvelope.self, from: d) {
                                if let st = e.status { self.inspectedSubagent?.status = st }
                                if let txt = e.text { self.inspectedSubagent?.status_text = txt; self.subagentLive.setStatus(txt) }
                                if let pq = e.pending_question { self.inspectedSubagent?.pending_question = pq }
                            }
                        case "done", "error":
                            gotTerminal = true
                            self.subagentLive.flushNow(); let snap = self.subagentLive.snapshot()
                            let e = try? JSONCodec.decoder.decode(AgentSubagentSSEEnvelope.self, from: d)
                            self.inspectedSubagent?.status = e?.status ?? (item.event == "done" ? "completed" : "failed")
                            self.inspectedSubagent?.live = false; self.inspectedSubagent?.steps = snap.steps
                            if item.event == "done" { self.inspectedSubagent?.output = e?.output ?? snap.content }
                            else { if !snap.content.isEmpty { self.inspectedSubagent?.output = snap.content }; self.inspectedSubagent?.error = e?.error ?? "执行失败" }
                            if let pq = e?.pending_question { self.inspectedSubagent?.pending_question = pq }
                            if let sum = e?.summary { self.inspectedSubagent?.summary = sum }
                            if let dur = e?.duration_ms { self.inspectedSubagent?.duration_ms = dur }
                            self.subagentLive.finish(); Task { await self.loadSubagents(notifyCompletion: false) }
                        default: break
                        }
                    }
                    if !gotTerminal && !Task.isCancelled { sawReload = true }
                }
            } catch let tErr as TransportError where tErr.isTransientReloadFailure {
                sawReload = true
            } catch {}
            if !gotTerminal && !Task.isCancelled && sawReload && self.inspectedSubagent?.id == subID {
                let probe = await self.client.waitForHubReady(maxWaitSeconds: 15.0, previousBootID: reloadBoot)
                if probe.ready && !Task.isCancelled && self.inspectedSubagent?.id == subID {
                    if let via = probe.via { self.markOnline(via) }
                    await self.loadSubagents(notifyCompletion: false)
                    await self.openSubagentDetail(subID)
                }
            }
        }
    }

    func cancelSubagent(_ id: String) async {
        do {
            try await postJSONVoid("/api/v1/agent/subagents/cancel", ["id": id])
            POSHaptic.light(); POSToastCenter.shared.show("已停止后台子任务", style: .info)
            await loadSubagents(notifyCompletion: false); if inspectedSubagent?.id == id { await openSubagentDetail(id) }
        } catch { lastError = error.localizedDescription }
    }

    func deleteSubagent(_ id: String) async {
        do {
            try await postJSONVoid("/api/v1/agent/subagents/delete", ["id": id])
            if inspectedSubagent?.id == id { closeSubagentDetail() }
            await loadSubagents(notifyCompletion: false)
        } catch { lastError = error.localizedDescription }
    }

    // MARK: - Action Cards, Mid-Run Queue & Streaming Chat

    func confirmIntakeCard(messageID: String, cardID: String, items: [AgentIntakeItem], foods: [FoodLogEntry]? = nil, note: String? = nil, health: HealthKitManager) async -> String {
        let engine = SyncEngine.shared
        if intakeCardPinnedThread[cardID] == nil, let tid = activeThreadID { intakeCardPinnedThread[cardID] = tid }
        var doneSet = intakeCardDoneItems[cardID] ?? [], opMap = intakeCardItemOpIDs[cardID] ?? [:]
        var summaries: [String] = [], anyFailed = false, foodsSent = false
        for (idx, item) in items.enumerated() where item.amount > 0 {
            let label = IntakeKind.formatAmount(kind: item.kind, amount: Double(item.amount))
            if doneSet.contains(idx) { summaries.append(label); continue }
            let opID = opMap[idx] ?? UUID(); opMap[idx] = opID; intakeCardItemOpIDs[cardID] = opMap
            let sendFoods: [FoodLogEntry]? = (!foodsSent && (foods?.isEmpty == false)) ? foods : nil
            let res = await engine.logIntake(kind: item.kind, amount: Double(item.amount), health: health, opID: opID, note: note, foods: sendFoods)
            if res.outcome == .failed { anyFailed = true }
            else { if sendFoods != nil { foodsSent = true }; doneSet.insert(idx); intakeCardDoneItems[cardID] = doneSet; summaries.append(label) }
        }
        if anyFailed { POSHaptic.warning(); return "部分记录写入失败，点击重试将仅补录未完成项" }
        if let tid = intakeCardPinnedThread[cardID] {
            do { try await postJSONVoid("/api/v1/agent/card/confirm", ["thread_id": tid, "card_id": cardID]) }
            catch { POSHaptic.warning(); return "饮食已记入，但对话卡片状态同步失败，请再点确认（不会重复记账）" }
        }
        mutateCard(messageID: messageID, cardID: cardID) { $0.items = items; $0.confirmed = true }
        intakeCardDoneItems.removeValue(forKey: cardID); intakeCardItemOpIDs.removeValue(forKey: cardID); intakeCardPinnedThread.removeValue(forKey: cardID)
        POSHaptic.success(); return "已记入：" + summaries.joined(separator: " + ")
    }

    func selectAskOption(messageID: String, cardID: String, option: String) async {
        let clean = option.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty, SyncEngine.shared.isConfigured else { if !SyncEngine.shared.isConfigured { lastError = "请先在右上角「系统」页配对 Mac Hub。" }; return }
        guard let mi = messages.firstIndex(where: { $0.id == messageID }), let ci = messages[mi].cards?.firstIndex(where: { $0.id == cardID }),
              messages[mi].cards?[ci].isConfirmed == false else { return }
        let originTid = activeThreadID
        mutateCard(messageID: messageID, cardID: cardID) { $0.confirmed = true; $0.selected_option = clean }
        POSHaptic.selection(); send(clean, ignoreDraftAttachments: true)
        if let tid = originTid, !tid.isEmpty { try? await postJSONVoid("/api/v1/agent/card/confirm", ["thread_id": tid, "card_id": cardID, "selected_option": clean]) }
    }

    @discardableResult
    func confirmDecisionCard(messageID: String, card: AgentActionCard) async -> Bool {
        guard !card.isConfirmed else { return true }
        var p: [String: Any] = [
            "domain": card.domain ?? "general", "title": card.title ?? "", "decision": card.decision ?? "",
            "rationale": card.rationale ?? "", "assumptions": card.assumptions ?? [], "falsification_criteria": card.falsification_criteria ?? [],
            "review_date": card.review_date ?? "", "linked_metrics": card.linked_metrics ?? [], "source_card_id": card.id,
        ]
        if let pb = card.price_blind_safe { p["price_blind_safe"] = pb }
        do {
            try await postJSONVoid("/api/v1/memory/decisions/create", p)
            if let tid = activeThreadID { try? await postJSONVoid("/api/v1/agent/card/confirm", ["thread_id": tid, "card_id": card.id]) }
            mutateCard(messageID: messageID, cardID: card.id) { $0.confirmed = true }
            POSHaptic.success(); POSToastCenter.shared.show("已记入决策账本：\(card.title ?? "决策")", style: .success); return true
        } catch { lastError = error.localizedDescription; POSToastCenter.shared.show("记入决策失败：\(error.localizedDescription)", style: .failure); return false }
    }

    private func mutateCard(messageID: String, cardID: String, _ mutate: (inout AgentActionCard) -> Void) {
        guard let mi = messages.firstIndex(where: { $0.id == messageID }), var cards = messages[mi].cards,
              let ci = cards.firstIndex(where: { $0.id == cardID }) else { return }
        mutate(&cards[ci]); messages[mi].cards = cards
    }

    func takeBackQueuedMessage(_ item: AgentQueuedMessage) async -> String? {
        if (item.images_count ?? 0) > 0 { POSToastCenter.shared.show("含图片的排队消息暂不支持撤回编辑，请先取消后重发", style: .info); return nil }
        let originTid = activeThreadID, originNav = threadNavSeq
        guard await cancelQueuedMessage(item.id), originTid == activeThreadID, originNav == threadNavSeq else {
            POSToastCenter.shared.show("该消息已开始执行，无法撤回编辑", style: .info); return nil
        }
        if let q = item.quote, !q.text.isEmpty { activeQuote = q }
        return item.prompt
    }

    func retryLastTurn() {
        guard !isStreaming, let idx = messages.lastIndex(where: { $0.role == "user" }) else { return }
        let prompt = messages[idx].content; messages.removeSubrange(idx..<messages.count); send(prompt)
    }

    @discardableResult
    func cancelQueuedMessage(_ queueID: String) async -> Bool {
        guard let tid = activeThreadID else { return false }
        let originNav = threadNavSeq
        do {
            let (resp, _, via): (AgentQueueResponse, Data, String) = try await client.postJSON("/api/v1/agent/queue/cancel", json: ["thread_id": tid, "queue_id": queueID])
            guard activeThreadID == tid, threadNavSeq == originNav else { return false }
            markOnline(via); if let q = resp.queued_messages { queuedMessages = q }
            if resp.ok == true { POSHaptic.light() }
            return resp.ok ?? false
        } catch { lastError = error.localizedDescription; return false }
    }

    func steerQueuedMessage(_ queueID: String) async {
        guard let tid = activeThreadID else { return }
        do {
            let (resp, _, via): (AgentQueueResponse, Data, String) = try await client.postJSON("/api/v1/agent/queue/steer", json: ["thread_id": tid, "queue_id": queueID])
            markOnline(via); if let q = resp.queued_messages { queuedMessages = q }
            if resp.steering == true { POSHaptic.selection(); POSToastCenter.shared.show("已插队，正在切换为该消息…", style: .info) }
            else if let rid = resp.run_id, !rid.isEmpty { attachToRun(runID: rid, userMessageToAppend: resp.user_message) }
        } catch { lastError = error.localizedDescription }
    }

    func stopStreaming() {
        guard isStreaming else { return }
        if let rid = activeRunID { Task { try? await postJSONVoid("/api/v1/agent/cancel", ["run_id": rid]) } }
        else { streamTask?.cancel() }
    }

    func send(_ rawText: String, ignoreDraftAttachments: Bool = false) {
        let prompt = rawText.trimmingCharacters(in: .whitespacesAndNewlines)
        let attached = ignoreDraftAttachments ? [] : pendingPhotos, quote = ignoreDraftAttachments ? nil : activeQuote
        guard !prompt.isEmpty || !attached.isEmpty || quote != nil else { return }
        guard SyncEngine.shared.isConfigured else { lastError = "请先在右上角「系统」页配对 Mac Hub。"; return }
        LocalNotificationManager.shared.requestAuthorizationAfterFirstSendIfNeeded()
        let reqID = "ios_" + UUID().uuidString.lowercased(), h = selectedHarness, m = effectiveModelID, e = effectiveEffort, p = permissionMode
        if !ignoreDraftAttachments { pendingPhotos = []; activeQuote = nil }
        if isStreaming { enqueueMidRun(prompt: prompt, rawText: rawText, attached: attached, quote: quote, ignoreDraftAttachments: ignoreDraftAttachments, harness: h, model: m, effort: e, perm: p, clientRequestID: reqID); return }

        threadNavSeq += 1
        let tid = isViewingMainThread ? Self.mainThreadID : (activeThreadID ?? Self.mainThreadID)
        activeThreadID = tid; if isViewingMainThread { activeTitle = Self.mainThreadTitle }
        let thumbs = attached.map(\.thumbnail)
        messages.append(AgentChatMessage(role: "user", content: prompt.isEmpty ? (quote != nil ? "针对引用内容继续追问" : "识别饮食与补水") : prompt,
                                         quote: quote, harness: h, model: m, permission_mode: p, localThumbnails: thumbs.isEmpty ? nil : thumbs))
        messages.append(AgentChatMessage(role: "assistant", content: "", steps: [], cards: [], harness: h, model: m, permission_mode: p, isPending: true, startedAt: Date()))

        var payload: [String: Any] = ["prompt": prompt, "thread_id": tid, "harness": h, "model": m, "effort": e, "permission_mode": p, "mode": "queue", "stream": true, "client_request_id": reqID]
        if let quote { payload["quote"] = quote.toJSONObject() }
        if !attached.isEmpty { payload["images"] = attached.map { ["mime": $0.mime, "data": $0.base64] } }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else { return }
        startStreamLoop(initialBody: body, attachRunID: nil, clientRequestID: reqID, assistantIndex: messages.count - 1, initialStatus: attached.isEmpty ? "正在连接 \(h)…" : "正在上传照片并识别…")
    }

    private func enqueueMidRun(prompt: String, rawText: String, attached: [PendingPhotoAttachment], quote: AgentQuote?, ignoreDraftAttachments: Bool, harness: String, model: String, effort: String, perm: String, clientRequestID: String) {
        let originNav = threadNavSeq, originGen = streamGen
        Task { @MainActor [weak self] in
            guard let self else { return }
            await self.waitForActiveRunMeta()
            guard originNav == self.threadNavSeq, originGen == self.streamGen else { return }
            if self.isStreaming && self.activeThreadID == nil {
                if !ignoreDraftAttachments { self.pendingPhotos = attached; self.activeQuote = quote }
                POSToastCenter.shared.show("首轮会话正在建立，请稍等 1 秒再发送", style: .info); return
            }
            guard self.isStreaming, let tid = self.activeThreadID else {
                if !ignoreDraftAttachments { self.pendingPhotos = attached; self.activeQuote = quote }
                self.send(rawText, ignoreDraftAttachments: ignoreDraftAttachments); return
            }
            var payload: [String: Any] = ["prompt": prompt, "thread_id": tid, "harness": harness, "model": model, "effort": effort, "permission_mode": perm, "client_request_id": clientRequestID]
            if let quote { payload["quote"] = quote.toJSONObject() }
            if !attached.isEmpty { payload["images"] = attached.map { ["mime": $0.mime, "data": $0.base64] } }
            do {
                let (resp, _, via): (AgentQueueResponse, Data, String) = try await {
                    do {
                        return try await self.client.postJSON("/api/v1/agent/queue", json: payload, idempotencyKey: clientRequestID)
                    } catch let tErr as TransportError where tErr.isTransientReloadFailure {
                        let probe = await self.client.waitForHubReady(maxWaitSeconds: 15.0, previousBootID: self.serverReloadBootID)
                        guard probe.ready else { throw tErr }
                        return try await self.client.postJSON("/api/v1/agent/queue", json: payload, idempotencyKey: clientRequestID)
                    }
                }()
                guard originNav == self.threadNavSeq else { return }
                self.markOnline(via)
                if resp.queued == true {
                    if let q = resp.queued_messages { self.queuedMessages = q }
                    if resp.draining == true {
                        self.serverReloadBootID = resp.boot_id ?? self.serverReloadBootID ?? ""
                        if !self.isStreaming { self.scheduleReloadReconnect(previousBootID: self.serverReloadBootID, expectQueuedResume: true) }
                    } else {
                        POSHaptic.light(); POSToastCenter.shared.show("已加入待发送队列（第 \(resp.position ?? self.queuedMessages.count) 条）", style: .queued)
                    }
                    await self.loadThreads()
                } else if let rid = resp.run_id, !rid.isEmpty { self.attachToRun(runID: rid, userMessageToAppend: nil) }
            } catch { self.lastError = error.localizedDescription; POSToastCenter.shared.show("入队失败：\(error.localizedDescription)", style: .failure) }
        }
    }

    private func scheduleReloadReconnect(previousBootID: String?, expectQueuedResume: Bool) {
        reloadSyncTask?.cancel()
        let prevBoot = previousBootID
        let originNav = threadNavSeq
        reloadSyncTask = Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.reloadSyncTask = nil }
            let probe = await self.client.waitForHubReady(maxWaitSeconds: 15.0, previousBootID: prevBoot)
            guard probe.ready, !Task.isCancelled, originNav == self.threadNavSeq, !self.isStreaming else { return }
            if let via = probe.via { self.markOnline(via) }
            self.serverReloadBootID = nil
            await self.syncActiveThreadPreservingDraft(expectQueuedResume: expectQueuedResume)
        }
    }

    private func syncActiveThreadPreservingDraft(expectQueuedResume: Bool) async {
        guard SyncEngine.shared.isConfigured, !isStreaming else { return }
        let originNav = threadNavSeq
        let tid = activeThreadID ?? Self.mainThreadID
        let result: (AgentThreadDetail, Data, String)? = if tid == Self.mainThreadID {
            try? await client.get("/api/v1/agent/main")
        } else {
            try? await client.get("/api/v1/agent/thread", query: [.init(name: "id", value: tid)])
        }
        guard let (detail, raw, via) = result, originNav == threadNavSeq, !isStreaming else { return }
        markOnline(via)
        if tid == Self.mainThreadID && !Self.isSimulatorTestHub { LocalStore.saveChatMainData(raw) }
        messages = detail.messages
        queuedMessages = detail.queued_messages ?? []
        if let meta = detail.context_meta { contextMeta = meta }
        lastError = nil
        syncSubagentCardsFromList()
        if tid == Self.mainThreadID && LocalNotificationManager.shared.isForegroundActive {
            LocalNotificationManager.shared.markMainMessagesSeen(detail.messages)
        }
        if let rid = detail.active_run_id, !rid.isEmpty, originNav == threadNavSeq {
            attachToRun(runID: rid, userMessageToAppend: nil)
        } else if expectQueuedResume && !queuedMessages.isEmpty && originNav == threadNavSeq {
            try? await Task.sleep(nanoseconds: 450_000_000)
            if originNav == threadNavSeq && !isStreaming {
                await syncActiveThreadPreservingDraft(expectQueuedResume: false)
            }
        }
        await loadSubagents(notifyCompletion: false)
    }

    private func attachToRun(runID: String, userMessageToAppend: AgentChatMessage?) {
        if let u = userMessageToAppend, !messages.contains(where: { $0.id == u.id }) { messages.append(u) }
        messages.append(AgentChatMessage(role: "assistant", content: "", steps: [], cards: [], harness: selectedHarness, model: effectiveModelID, permission_mode: permissionMode, isPending: true, startedAt: Date()))
        startStreamLoop(initialBody: nil, attachRunID: runID, clientRequestID: nil, assistantIndex: messages.count - 1, initialStatus: "正在续接实时输出…")
    }

    nonisolated private static func readSSEEvents(from bytes: URLSession.AsyncBytes) -> AsyncThrowingStream<(event: String, data: String, seq: Int?), Error> {
        AsyncThrowingStream { cont in
            let task = Task.detached(priority: .userInitiated) {
                var event = "message", seq: Int? = nil, lines: [String] = [], buf: [UInt8] = []; buf.reserveCapacity(1024)
                func emit() { guard !lines.isEmpty else { return }; cont.yield((event, lines.joined(separator: "\n"), seq)); lines.removeAll(keepingCapacity: true); event = "message"; seq = nil }
                func process(_ raw: String) {
                    let l = raw.hasSuffix("\r") ? String(raw.dropLast()) : raw
                    if l.isEmpty { emit(); return }
                    if l.hasPrefix(":") { return }
                    if l.hasPrefix("id:") { seq = Int(l.dropFirst(3).trimmingCharacters(in: .whitespaces)) }
                    else if l.hasPrefix("event:") { if !lines.isEmpty { emit() }; event = String(l.dropFirst(6)).trimmingCharacters(in: .whitespaces) }
                    else if l.hasPrefix("data:") { lines.append(String(l.dropFirst(5)).trimmingCharacters(in: .whitespaces)) }
                }
                do {
                    for try await b in bytes {
                        if Task.isCancelled { break }
                        if b == 0x0A { process(String(decoding: buf, as: UTF8.self)); buf.removeAll(keepingCapacity: true) } else { buf.append(b) }
                    }
                    if !buf.isEmpty { process(String(decoding: buf, as: UTF8.self)) }
                    emit(); cont.finish()
                } catch { cont.finish(throwing: error) }
            }
            cont.onTermination = { _ in task.cancel() }
        }
    }

    private func startStreamLoop(initialBody: Data?, attachRunID: String?, clientRequestID: String?, assistantIndex: Int, initialStatus: String) {
        streamGen += 1; let myGen = streamGen; streamTask?.cancel(); doneFlashTask?.cancel(); reloadSyncTask?.cancel()
        isStreaming = true; activeRunID = attachRunID; lastEventSeq = 0; lastError = nil
        statusText = initialStatus; runStartedAt = Date(); finishedFlashDurationMs = nil
        let preSendMsgCount = initialBody != nil ? max(0, messages.count - 2) : max(0, messages.count - 1)
        live.begin(messageID: assistantIndex < messages.count ? messages[assistantIndex].id : UUID().uuidString, initialStatus: initialStatus)

        streamTask = Task { @MainActor [weak self] in
            guard let self else { return }
            var nextRunID: String?, nextUserMsg: AgentChatMessage?, finished = false, reconnects = 0
            var accepted = false, drainingDone = false, waitReloadQueue = false, reloadBootHint: String? = nil, didRetrySend = false, replacedMessages = false
            defer {
                if self.streamGen == myGen {
                    self.finalizeStreamTurn(
                        assistantIndex: assistantIndex,
                        nextRunID: nextRunID,
                        nextUserMsg: nextUserMsg,
                        waitReloadQueue: waitReloadQueue,
                        reloadBootHint: reloadBootHint,
                        replacedMessages: replacedMessages
                    )
                }
            }

            while !finished && !Task.isCancelled && self.streamGen == myGen {
                do {
                    let (bytes, resp, via): (URLSession.AsyncBytes, URLResponse, String)
                    if let rid = self.activeRunID, (attachRunID != nil || reconnects > 0) {
                        if reconnects > 0 { self.statusText = "正在重连服务…"; self.live.setStatus("正在重连服务…") }
                        (bytes, resp, via) = try await self.client.openStream(path: "/api/v1/agent/events?run_id=\(rid)&after=\(self.lastEventSeq)")
                    } else if let body = initialBody {
                        (bytes, resp, via) = try await self.client.openStream(path: "/api/v1/agent/chat", method: "POST", body: body, idempotencyKey: clientRequestID)
                    } else { break }
                    self.markOnline(via)
                    guard let http = resp as? HTTPURLResponse else { throw TransportError.unreachable("服务端返回无效响应") }
                    if http.statusCode == 401 { throw TransportError.unauthorized }
                    if !(200...299).contains(http.statusCode) {
                        var errBytes = Data(); for try await b in bytes { errBytes.append(b) }
                        let msg = (try? JSONSerialization.jsonObject(with: errBytes) as? [String: Any])?["error"] as? String
                        throw TransportError.serverError(http.statusCode, msg ?? "请求失败")
                    }
                    accepted = true
                    if (http.value(forHTTPHeaderField: "Content-Type") ?? "").contains("application/json") {
                        var jsonBytes = Data(); for try await b in bytes { jsonBytes.append(b) }
                        if let qr = try? JSONCodec.decoder.decode(AgentQueueResponse.self, from: jsonBytes), qr.queued == true {
                            if let q = qr.queued_messages { self.queuedMessages = q }
                            if assistantIndex < self.messages.count {
                                self.messages.remove(at: assistantIndex)
                                if assistantIndex > 0 && assistantIndex - 1 < self.messages.count { self.messages.remove(at: assistantIndex - 1) }
                            }
                            if qr.draining == true {
                                self.serverReloadBootID = qr.boot_id ?? self.serverReloadBootID ?? ""
                                reloadBootHint = self.serverReloadBootID
                                waitReloadQueue = true
                            }
                            replacedMessages = true; nextRunID = qr.active_run_id; finished = true; break
                        }
                    }
                    for try await item in Self.readSSEEvents(from: bytes) {
                        if Task.isCancelled || self.streamGen != myGen { break }
                        if let s = item.seq, s > self.lastEventSeq { self.lastEventSeq = s; reconnects = 0 }
                        self.applySSEEvent(name: item.event, payload: item.data, assistantIndex: assistantIndex,
                                           finished: &finished, drainingDone: &drainingDone, reconnects: &reconnects, nextRunID: &nextRunID, nextUserMsg: &nextUserMsg)
                    }
                    if finished {
                        if (drainingDone || self.serverReloadBootID != nil) && nextRunID == nil && !self.queuedMessages.isEmpty {
                            waitReloadQueue = true
                            reloadBootHint = self.serverReloadBootID
                        }
                        break
                    }
                    if !Task.isCancelled && self.streamGen == myGen {
                        throw TransportError.unreachable("连接暂时中断")
                    }
                    break
                } catch is CancellationError { break }
                catch {
                    guard self.streamGen == myGen, !Task.isCancelled else { break }
                    let isReload404: Bool = if case TransportError.serverError(404, _) = error {
                        self.serverReloadBootID != nil || self.activeRunID != nil
                    } else { false }
                    let isTransient = ((error as? TransportError)?.isTransientReloadFailure ?? false) || isReload404
                    if isTransient {
                        self.statusText = "正在重连服务…"; self.live.setStatus("正在重连服务…")
                        let prevBoot = self.serverReloadBootID
                        let probe = await self.client.waitForHubReady(maxWaitSeconds: 15.0, previousBootID: prevBoot)
                        guard self.streamGen == myGen, !Task.isCancelled else { break }
                        if probe.ready {
                            if let via = probe.via { self.markOnline(via) }
                            let sameProcess = !isReload404 && self.activeRunID != nil && self.serverReloadBootID == nil
                                && (prevBoot == nil || prevBoot?.isEmpty == true || probe.ping?.boot_id == prevBoot)
                            if sameProcess && reconnects < 6 {
                                reconnects += 1
                                continue
                            }
                            self.serverReloadBootID = nil
                            let tid = self.activeThreadID ?? Self.mainThreadID
                            let fetched: (AgentThreadDetail, Data, String)? = if tid == Self.mainThreadID {
                                try? await self.client.get("/api/v1/agent/main")
                            } else {
                                try? await self.client.get("/api/v1/agent/thread", query: [.init(name: "id", value: tid)])
                            }
                            guard self.streamGen == myGen, !Task.isCancelled else { break }
                            if let (detail, raw, via) = fetched {
                                self.markOnline(via)
                                if tid == Self.mainThreadID && !Self.isSimulatorTestHub { LocalStore.saveChatMainData(raw) }
                                if let rid = detail.active_run_id, !rid.isEmpty {
                                    self.messages = detail.messages
                                    self.queuedMessages = detail.queued_messages ?? []
                                    if let meta = detail.context_meta { self.contextMeta = meta }
                                    replacedMessages = true; nextRunID = rid; finished = true; break
                                }
                                let lastSrv = detail.messages.last
                                if accepted || (detail.messages.count > preSendMsgCount && lastSrv?.role == "assistant") {
                                    self.messages = detail.messages
                                    self.queuedMessages = detail.queued_messages ?? []
                                    if let meta = detail.context_meta { self.contextMeta = meta }
                                    if !self.queuedMessages.isEmpty { waitReloadQueue = true }
                                    replacedMessages = true; finished = true; break
                                }
                                if !accepted && initialBody != nil && !didRetrySend {
                                    didRetrySend = true
                                    continue
                                }
                                self.messages = detail.messages
                                self.queuedMessages = detail.queued_messages ?? []
                                if let meta = detail.context_meta { self.contextMeta = meta }
                                if !self.queuedMessages.isEmpty { waitReloadQueue = true }
                                replacedMessages = true; finished = true; break
                            }
                        }
                    }
                    if !finished, self.streamGen == myGen, let tid = self.activeThreadID, await self.recoverCompletedThread(tid) { replacedMessages = true; finished = true; break }
                    if self.streamGen == myGen && assistantIndex < self.messages.count { self.messages[assistantIndex].error = error.localizedDescription }
                    break
                }
            }
        }
    }

    private func applySSEEvent(name: String, payload: String, assistantIndex: Int, finished: inout Bool, drainingDone: inout Bool, reconnects: inout Int, nextRunID: inout String?, nextUserMsg: inout AgentChatMessage?) {
        guard let d = payload.data(using: .utf8) else { return }
        if name == "step" { if let s = try? JSONCodec.decoder.decode(AgentWorkStep.self, from: d) { live.upsertStep(s) }; return }
        if name == "card" {
            if let card = try? JSONCodec.decoder.decode(AgentActionCard.self, from: d), assistantIndex < messages.count {
                var arr = messages[assistantIndex].cards ?? []
                if !arr.contains(where: { $0.id == card.id }) { arr.append(card); messages[assistantIndex].cards = arr }
                if card.type == "subagent" { Task { await self.loadSubagents(notifyCompletion: false) } }
            }
            return
        }
        guard let env = try? JSONCodec.decoder.decode(AgentSSEEnvelope.self, from: d) else { return }
        if let seq = env.seq, seq > lastEventSeq { lastEventSeq = seq; reconnects = 0 }
        switch name {
        case "server_reloading":
            serverReloadBootID = env.boot_id ?? serverReloadBootID ?? ""
        case "meta":
            if let rid = env.run_id { activeRunID = rid }; if let tid = env.thread_id { activeThreadID = tid }
            if let t = env.title, !t.isEmpty { activeTitle = t }
            if let uid = env.user_message_id, !uid.isEmpty, assistantIndex > 0, assistantIndex - 1 < messages.count, messages[assistantIndex - 1].role == "user" { messages[assistantIndex - 1].id = uid }
            if let cm = env.context_meta { contextMeta = cm }; if let q = env.queued_messages { queuedMessages = q }
            if assistantIndex < messages.count { if let m = env.model, !m.isEmpty { messages[assistantIndex].model = m }; if let w = env.warm { messages[assistantIndex].warm = w } }
            signalRunMetaReady()
        case "queue": if let q = env.queued_messages { queuedMessages = q }
        case "status": if let t = env.text { live.setStatus(t) }
        case "thinking": if let t = env.text { live.appendThinking(t) }
        case "delta": if let t = env.text { live.appendDelta(t) }
        case "done", "error":
            finished = true
            if env.draining == true { drainingDone = true }
            if let q = env.queued_messages { queuedMessages = q }
            if let nrid = env.next_run_id, !nrid.isEmpty { nextRunID = nrid; nextUserMsg = env.next_user_message }
            if let cm = env.context_meta { contextMeta = cm }; if let tid = env.thread_id { activeThreadID = tid }
            let snap = live.snapshot()
            if assistantIndex < messages.count {
                messages[assistantIndex].isPending = false
                if name == "done" {
                    if let mid = env.message?.id, !mid.isEmpty { messages[assistantIndex].id = mid }
                    if let c = env.content, !c.isEmpty { messages[assistantIndex].content = c } else if !snap.content.isEmpty { messages[assistantIndex].content = snap.content }
                    if let t = env.thinking, !t.isEmpty { messages[assistantIndex].thinking = t } else if !snap.thinking.isEmpty { messages[assistantIndex].thinking = snap.thinking }
                    if let u = env.usage { messages[assistantIndex].usage = u }
                    if let st = env.steps, !st.isEmpty { messages[assistantIndex].steps = st } else if !snap.steps.isEmpty { messages[assistantIndex].steps = snap.steps }
                    if let m = env.model, !m.isEmpty { messages[assistantIndex].model = m }
                    if let dur = env.duration_ms { messages[assistantIndex].duration_ms = dur }
                    if let w = env.warm { messages[assistantIndex].warm = w }
                } else {
                    if let mid = env.message?.id, !mid.isEmpty { messages[assistantIndex].id = mid }
                    if !snap.content.isEmpty && messages[assistantIndex].content.isEmpty { messages[assistantIndex].content = snap.content }
                    if !snap.steps.isEmpty && (messages[assistantIndex].steps ?? []).isEmpty { messages[assistantIndex].steps = snap.steps }
                    messages[assistantIndex].error = env.error ?? "执行失败"
                }
            }
        default: break
        }
    }

    private func finalizeStreamTurn(assistantIndex: Int, nextRunID: String?, nextUserMsg: AgentChatMessage?, waitReloadQueue: Bool = false, reloadBootHint: String? = nil, replacedMessages: Bool = false) {
        signalRunMetaReady(); let snap = live.snapshot(); var completedCleanly = false, finalDurMs = 0
        var finishedMsg: AgentChatMessage?
        if !replacedMessages && assistantIndex < messages.count {
            if !snap.content.isEmpty && messages[assistantIndex].content.isEmpty { messages[assistantIndex].content = snap.content }
            if !snap.thinking.isEmpty && (messages[assistantIndex].thinking ?? "").isEmpty { messages[assistantIndex].thinking = snap.thinking }
            if !snap.steps.isEmpty && (messages[assistantIndex].steps ?? []).isEmpty { messages[assistantIndex].steps = snap.steps }
            messages[assistantIndex].isPending = false
            let m = messages[assistantIndex]
            finishedMsg = m
            completedCleanly = (m.error ?? "").isEmpty && !m.content.isEmpty
            finalDurMs = m.duration_ms ?? Int((runStartedAt.map { Date().timeIntervalSince($0) } ?? 0) * 1000)
        } else if replacedMessages && nextRunID == nil, let m = messages.last, m.role == "assistant" {
            finishedMsg = m
            completedCleanly = (m.error ?? "").isEmpty && !m.content.isEmpty
            finalDurMs = m.duration_ms ?? Int((runStartedAt.map { Date().timeIntervalSince($0) } ?? 0) * 1000)
        }
        live.finish()
        if let m = finishedMsg, isViewingMainThread || activeThreadID == Self.mainThreadID,
           !m.content.isEmpty || !(m.error ?? "").isEmpty {
            LocalNotificationManager.shared.handleMainTurnCompleted(
                messageID: m.id,
                content: m.content,
                error: m.error,
                isUserCancelled: m.error == "已停止生成"
            )
        }
        if let nextRID = nextRunID, !nextRID.isEmpty { attachToRun(runID: nextRID, userMessageToAppend: nextUserMsg) }
        else {
            isStreaming = false; activeRunID = nil; statusText = ""; runStartedAt = nil
            if completedCleanly {
                finishedFlashDurationMs = max(0, finalDurMs); doneFlashTask?.cancel()
                doneFlashTask = Task { @MainActor [weak self] in
                    try? await Task.sleep(nanoseconds: 1_300_000_000); guard !Task.isCancelled else { return }
                    self?.finishedFlashDurationMs = nil
                }
            }
            if waitReloadQueue {
                scheduleReloadReconnect(previousBootID: reloadBootHint ?? serverReloadBootID, expectQueuedResume: true)
            }
            LocalNotificationManager.shared.endBackgroundKeepAliveIfIdle(hasActiveWork: hasActiveBackgroundWork)
        }
        let needsRefresh = pendingMainReceiptRefresh; if needsRefresh { pendingMainReceiptRefresh = false }
        Task {
            async let _ = self.loadThreads(); async let _ = self.loadSubagents(notifyCompletion: false)
            if needsRefresh { await self.refreshMainThreadSilently() }
        }
    }

    private func recoverCompletedThread(_ threadID: String) async -> Bool {
        guard let (detail, _, via): (AgentThreadDetail, Data, String) = try? await client.get("/api/v1/agent/thread", query: [.init(name: "id", value: threadID)]),
              let last = detail.messages.last, last.role == "assistant" else { return false }
        markOnline(via); messages = detail.messages; activeTitle = detail.title
        if let meta = detail.context_meta { contextMeta = meta }
        if threadID == Self.mainThreadID {
            LocalNotificationManager.shared.handleMainTurnCompleted(
                messageID: last.id,
                content: last.content,
                error: last.error,
                isUserCancelled: last.error == "已停止生成"
            )
        }
        return true
    }
}
