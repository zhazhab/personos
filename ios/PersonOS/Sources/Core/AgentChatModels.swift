import Foundation
import ImageIO
import Observation
import SwiftUI

// MARK: - String, Lossy Decoding & Off-MainActor Image Codec

extension String {
    /// Zero-allocation UTF-8 newline counter with early exit for message fold checks.
    func exceedsLineCount(_ limit: Int) -> Bool {
        var count = 1
        for b in utf8 where b == 0x0A { count += 1; if count > limit { return true } }
        return false
    }
}

@propertyWrapper
struct LossyStringArray: Decodable, Equatable, Sendable {
    var wrappedValue: [String]?
    init(wrappedValue: [String]? = nil) { self.wrappedValue = wrappedValue }
    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let arr = try? c.decode([String].self) { wrappedValue = arr }
        else if let s = try? c.decode(String.self), !s.isEmpty { wrappedValue = [s] }
        else { wrappedValue = nil }
    }
}

extension KeyedDecodingContainer {
    func decode(_ type: LossyStringArray.Type, forKey key: Key) throws -> LossyStringArray {
        (try decodeIfPresent(type, forKey: key)) ?? LossyStringArray(wrappedValue: nil)
    }
}

enum POSImageCodec {
    nonisolated static func downsample(data: Data, maxPixelSize: CGFloat = 288) -> POSImage? {
        guard let src = CGImageSourceCreateWithData(data as CFData, [kCGImageSourceShouldCache: false] as CFDictionary) else { return nil }
        let opts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceCreateThumbnailWithTransform: true, kCGImageSourceThumbnailMaxPixelSize: maxPixelSize,
        ]
        return CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary).map(POSImage.posFrom(cgImage:))
    }

    nonisolated static func prepareUpload(image: POSImage, maxSide: CGFloat = 1600, quality: CGFloat = 0.75) -> (thumbnail: POSImage, base64: String)? {
        let w = image.size.width, h = image.size.height
        guard w > 0, h > 0 else { return nil }
        let longest = max(w, h)
        let scaled: POSImage = if longest > maxSide {
            {
                let r = maxSide / longest, sz = CGSize(width: floor(w * r), height: floor(h * r))
                return image.posResized(to: sz)
            }()
        } else { image }
        guard let jpegData = scaled.posJPEGData(compressionQuality: quality) else { return nil }
        return (downsample(data: jpegData, maxPixelSize: 288) ?? scaled, jpegData.base64EncodedString())
    }
}

// MARK: - Unified Subagent Status & Work Step Category

enum SubagentStatus: String, Sendable {
    case queued, running, input_required, completed, failed, cancelled, unknown
    init(_ raw: String?) { self = SubagentStatus(rawValue: raw ?? "") ?? .unknown }
    var isLive: Bool { self == .queued || self == .running }
    var needsInput: Bool { self == .input_required }
    var label: String {
        switch self {
        case .queued: "排队中"; case .running: "运行中"; case .input_required: "待回复"
        case .completed: "已完成"; case .failed: "失败"; case .cancelled: "已取消"; case .unknown: "处理中"
        }
    }
    var color: Color {
        switch self {
        case .completed: POSTheme.good; case .input_required: POSTheme.caution
        case .failed: POSTheme.alert; case .cancelled: .gray; default: POSTheme.accent
        }
    }
    var icon: String {
        switch self {
        case .completed: "checkmark.circle.fill"; case .input_required: "questionmark.circle.fill"
        case .failed: "xmark.circle.fill"; default: "square.stack.3d.up.fill"
        }
    }
}

enum WorkStepCategory: CaseIterable {
    case read, search, edit, command, other
    static func classify(_ label: String) -> WorkStepCategory {
        let l = label.lowercased()
        if l.contains("read") || l.contains("读") || l.contains("查看") { return .read }
        if l.contains("edit") || l.contains("write") || l.contains("写") || l.contains("改") { return .edit }
        if l.contains("bash") || l.contains("shell") || l.contains("命令") || l.contains("运行") || l.contains("exec") { return .command }
        if l.contains("search") || l.contains("grep") || l.contains("glob") || l.contains("web") || l.contains("fetch") || l.contains("检索") || l.contains("搜") || l.contains("查") || l.contains("food") { return .search }
        return .other
    }
    func runningPhrase(fallbackLabel: String) -> String {
        switch self {
        case .read: "正在查阅数据与文件…"; case .edit: "正在更新文件…"; case .command: "正在运行命令…"
        case .search: "正在检索信息…"; case .other: "正在\(fallbackLabel)…"
        }
    }
    func summaryCount(_ n: Int) -> String {
        switch self {
        case .read: "查阅 \(n) 个文件"; case .search: "检索 \(n) 次"; case .edit: "更新 \(n) 处"
        case .command: "运行 \(n) 条命令"; case .other: "\(n) 项操作"
        }
    }
}

// MARK: - Chat & Agent Decodable Models

struct EdgeScrubEntry: Equatable, Identifiable { let id, preview: String }

struct AgentModelOption: Decodable, Identifiable, Equatable, Sendable {
    let id, name: String; let efforts: [String]?; let custom: Bool?
    var displayName: String { let t = name.trimmingCharacters(in: .whitespacesAndNewlines); return t.isEmpty ? id : t }
}

struct HarnessItemInfo: Decodable, Identifiable, Equatable, Sendable {
    let id, name: String; let short_name, version, model_placeholder: String?
    let available: Bool; var enabled: Bool; var binary, model, effort: String
    let effort_options: [String]?; let models: [AgentModelOption]?
    var displayShort: String { short_name ?? id }
}

struct AgentQuickPrompt: Decodable, Identifiable, Equatable, Sendable { var id: String { label }; let label, prompt: String }
struct AgentHerdrStatus: Decodable, Equatable, Sendable { let available: Bool? }

struct AgentA2ASession: Decodable, Identifiable, Equatable, Sendable {
    var id: String { session_id }
    let machine_id, kind, title, harness, state, cwd, preview: String?; let session_id: String
    var displayTitle: String { let t = (title ?? "").trimmingCharacters(in: .whitespacesAndNewlines); return t.isEmpty ? session_id : t }
    var kindLabel: String { kind == "herdr" ? "Herdr" : "对话" }
    var stateLabel: String {
        switch (state ?? "").lowercased() {
        case "", "idle": "空闲"; case "running", "busy", "working": "运行中"; case "waiting", "input_required": "待回复"
        case "completed", "done": "已完成"; case "failed", "error": "失败"; case "cancelled": "已取消"; default: "就绪"
        }
    }
    var metaSubtitle: String { let h = (harness ?? "").trimmingCharacters(in: .whitespacesAndNewlines); return h.isEmpty ? stateLabel : "\(h) · \(stateLabel)" }
}

struct AgentA2ASessionsResponse: Decodable, Sendable { let sessions: [AgentA2ASession]; let herdr: AgentHerdrStatus? }

struct AgentHarnessConfig: Decodable, Equatable, Sendable {
    var default_harness, permission_mode: String; let warm_ready: Bool?
    let herdr: AgentHerdrStatus?; var harnesses: [HarnessItemInfo]; let quick_prompts: [AgentQuickPrompt]?
}

struct AgentThreadSummary: Decodable, Identifiable, Equatable, Sendable {
    let id, title, harness: String; let preview: String?; let is_main: Bool?
}

struct AgentCompactionMarker: Decodable, Identifiable, Equatable, Sendable {
    var id: String { "\(epoch)-\(mode ?? "")-\(after_message_id ?? "")-\(created_at ?? compacted_at ?? "")" }
    let epoch: Int; let after_message_id, compacted_at, created_at, reason_label, mode: String?
}

struct AgentContextMeta: Decodable, Equatable, Sendable {
    let epoch, epoch_turns, watermark_pct, compactions_count, archived_count, context_limit: Int?
    let usage_pct: Double?; let last_injected_intent_labels: [String]?; let rolling_summary: String?
    let compaction_markers: [AgentCompactionMarker]?; let has_archive: Bool?

    var epochNumber: Int { max(1, epoch ?? 1) }
    var epochTurnsCount: Int { max(0, epoch_turns ?? 0) }
    var usagePercent: Double { max(0, usage_pct ?? 0) }
    var watermarkPercent: Int { max(1, watermark_pct ?? 75) }
    var contextLimit: Int { max(32_000, context_limit ?? 400_000) }
    var archivedTotal: Int { max(0, archived_count ?? 0) }
    var compactionsTotal: Int { max(0, compactions_count ?? 0) }
    var intentLabels: [String] { last_injected_intent_labels ?? [] }
    var rollingSummaryText: String { (rolling_summary ?? "").trimmingCharacters(in: .whitespacesAndNewlines) }
    var markers: [AgentCompactionMarker] { compaction_markers ?? [] }
    var warns: Bool { usagePercent >= Double(watermarkPercent) * 0.85 }
}

struct AgentArchiveResponse: Decodable, Sendable { let messages: [AgentChatMessage]; let has_more: Bool?; let next_before_id: String? }
struct AgentCompactResponse: Decodable, Sendable { let compacted: Bool?; let epoch: Int?; let context_meta: AgentContextMeta?; let thread: AgentThreadDetail? }
struct AgentNewMainChatResponse: Decodable, Sendable { let message: String?; let thread: AgentThreadDetail?; let context_meta: AgentContextMeta? }
struct AgentMemoryDraft: Decodable, Equatable, Sendable { let draft_id, status, proposed_body: String; let evidence_count: Int?; let highlights: [String]?; let diff_preview: String? }
struct AgentTaskOutcome: Decodable, Identifiable, Equatable, Sendable { let subagent_id, title, status: String; let did, verified: String?; let artifacts: [String]?; let duration_ms: Int?; var id: String { subagent_id } }
struct AgentMemoryDecision: Decodable, Identifiable, Equatable, Sendable { let id, title, decision, status: String; let review_date: String?; let is_due: Bool? }
struct AgentMemorySummary: Decodable, Equatable, Sendable {
    let preferences_text, preferences_version, user_profile_preview: String?; let preferences_mtime: Double?
    let pending_draft: AgentMemoryDraft?; let recent_outcomes: [AgentTaskOutcome]?; let decisions: [AgentMemoryDecision]?
}
struct AgentMemoryMutationResponse: Decodable, Sendable { let ok: Bool?; let status, error: String?; let memory: AgentMemorySummary? }
struct AgentThreadsResponse: Decodable, Sendable { let threads: [AgentThreadSummary] }

struct AgentQuote: Codable, Equatable, Sendable {
    var text: String; var message_id, role, source_title, session_id, machine_id, harness, cwd: String?

    var sourceLabel: String {
        switch role ?? "assistant" {
        case "user": return "引用我的消息"
        case "subagent":
            let t = (source_title ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return t.isEmpty ? "引用后台子任务" : "引用子任务「\(t)」"
        case "session":
            let t = (source_title ?? session_id ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return t.isEmpty ? "引用其他会话" : "引用会话「\(t)」"
        default: return "引用助手回复"
        }
    }

    func toJSONObject() -> [String: Any] {
        var obj: [String: Any] = ["text": text, "role": role ?? "assistant"]
        for (k, v) in [("message_id", message_id), ("source_title", source_title), ("session_id", session_id), ("machine_id", machine_id), ("harness", harness), ("cwd", cwd)] {
            if let v, !v.isEmpty { obj[k] = v }
        }
        return obj
    }
}

struct AgentQueuedMessage: Decodable, Identifiable, Equatable, Sendable { let id, prompt: String; let quote: AgentQuote?; let images_count: Int? }

struct AgentSubagent: Decodable, Identifiable, Equatable, Sendable {
    let id, title: String; let a2a_task_id, backend, herdr_pane_id, goal, role, harness, model: String?
    var status: String; var status_text, pending_question, summary, error, output: String?
    var steps: [AgentWorkStep]?; var steps_count, duration_ms: Int?; var live: Bool?

    var statusValue: SubagentStatus { SubagentStatus(status) }
    var isLive: Bool { statusValue.isLive || live == true }
    var needsInput: Bool { statusValue.needsInput }
    var statusDisplayLabel: String { statusValue == .unknown ? status : statusValue.label }
}

struct AgentSubagentsListResponse: Decodable, Sendable { let subagents: [AgentSubagent]; let running_count: Int?; let herdr: AgentHerdrStatus? }
struct AgentWorkStep: Decodable, Identifiable, Equatable, Sendable { let id: String; var tool, label, state: String; var detail, input_preview, output_preview: String?; var duration_ms: Int? }
struct AgentTokenUsage: Decodable, Equatable, Sendable { var input_tokens, output_tokens, thinking_tokens: Int? }
struct AgentIntakeItem: Decodable, Identifiable, Equatable, Sendable { var id: String { "\(kind)-\(label)" }; var kind, label: String; var amount: Int; enum CodingKeys: String, CodingKey { case kind, amount, label } }

struct AgentActionCard: Decodable, Identifiable, Equatable, Sendable {
    let id: String; var type: String
    var note, subagent_id, a2a_task_id, backend, herdr_pane_id, title, goal, role, status, status_text, pending_question, summary, error: String?
    var domain, decision, rationale, review_date, question, selected_option: String?
    var items: [AgentIntakeItem]?; var foods: [FoodLogEntry]?
    var confirmed, price_blind_safe: Bool?; var duration_ms, steps_count: Int?
    var assumptions, falsification_criteria, linked_metrics, options: [String]?
    var safeItems: [AgentIntakeItem] { items ?? [] }
    var isConfirmed: Bool { confirmed ?? false }
}

struct AgentImageRef: Decodable, Identifiable, Equatable, Sendable { let id: String; let mime: String? }
struct PendingPhotoAttachment: Identifiable, @unchecked Sendable { let id = UUID(); let thumbnail: POSImage; let mime, base64: String }
struct AgentMessageSource: Decodable, Equatable, Sendable { let kind, label, title, subagent_id: String? }
struct AgentTaskReceipt: Decodable, Equatable, Sendable {
    let subagent_id, title, status, verified, waiting, next_reply, summary: String?
    @LossyStringArray var did: [String]?; let artifacts: [String]?; let duration_ms: Int?
}

struct AgentChatMessage: Decodable, Identifiable, Equatable, @unchecked Sendable {
    var id: String; let role: String; var content: String
    var thinking, harness, model, permission_mode, error: String?
    var usage: AgentTokenUsage?; var quote: AgentQuote?; var images: [AgentImageRef]?
    var steps: [AgentWorkStep]?; var cards: [AgentActionCard]?
    var source: AgentMessageSource?; var receipt: AgentTaskReceipt?
    var duration_ms: Int?; var warm, isPending: Bool?; var startedAt: Date?
    var localThumbnails: [POSImage]?

    enum CodingKeys: String, CodingKey {
        case id, role, content, thinking, usage, quote, images, steps, cards, source, receipt, harness, model, permission_mode, duration_ms, warm, error
    }

    init(
        id: String = UUID().uuidString, role: String, content: String,
        thinking: String? = nil, usage: AgentTokenUsage? = nil, quote: AgentQuote? = nil,
        images: [AgentImageRef]? = nil, steps: [AgentWorkStep]? = nil, cards: [AgentActionCard]? = nil,
        source: AgentMessageSource? = nil, receipt: AgentTaskReceipt? = nil,
        harness: String? = nil, model: String? = nil, permission_mode: String? = nil,
        duration_ms: Int? = nil, warm: Bool? = nil, error: String? = nil,
        isPending: Bool = false, startedAt: Date? = nil, localThumbnails: [POSImage]? = nil
    ) {
        self.id = id; self.role = role; self.content = content; self.thinking = thinking
        self.usage = usage; self.quote = quote; self.images = images; self.steps = steps
        self.cards = cards; self.source = source; self.receipt = receipt; self.harness = harness
        self.model = model; self.permission_mode = permission_mode; self.duration_ms = duration_ms
        self.warm = warm; self.error = error; self.isPending = isPending; self.startedAt = startedAt
        self.localThumbnails = localThumbnails
    }
}

struct AgentThreadDetail: Decodable, Sendable {
    let id, title, harness: String; let model, effort, permission_mode, active_run_id: String?
    let messages: [AgentChatMessage]; let queued_messages: [AgentQueuedMessage]?
    let archived_count: Int?; let has_archive: Bool?; let context_meta: AgentContextMeta?
}
struct HarnessTestResult: Decodable, Sendable { let ok: Bool; let reply, error: String?; let duration_ms: Int? }
struct AgentQueueResponse: Decodable, Sendable {
    let ok, queued, steering, draining: Bool?; let position: Int?; let run_id, active_run_id, boot_id: String?
    let queued_messages: [AgentQueuedMessage]?; let user_message: AgentChatMessage?
}
struct AgentSpawnResponse: Decodable, Sendable { let subagent: AgentSubagent; let thread_id: String? }
struct AgentSSEEnvelope: Decodable, Sendable {
    struct MsgID: Decodable, Sendable { let id: String? }
    let seq, duration_ms, retry_after_ms: Int?; let run_id, thread_id, title, user_message_id, model, text, content, thinking, error, next_run_id, boot_id: String?
    let warm, draining: Bool?; let context_meta: AgentContextMeta?; let queued_messages: [AgentQueuedMessage]?
    let next_user_message: AgentChatMessage?; let message: MsgID?; let usage: AgentTokenUsage?; let steps: [AgentWorkStep]?
}
struct AgentSubagentSSEEnvelope: Decodable, Sendable {
    let status, text, pending_question, output, summary, error, boot_id: String?; let duration_ms: Int?; let draining: Bool?
}

// MARK: - Isolated High-Frequency Streaming State (@Observable, 50ms coalesce, O(delta) Markdown)

@MainActor
@Observable
final class AgentStreamLiveState {
    var messageID: String?
    var content = ""
    var frozenBlocks: [MarkdownBlock] = []
    var activeTailBlocks: [MarkdownBlock] = []
    var activeUnclosedFenceText: String?
    var thinking = ""
    var steps: [AgentWorkStep] = []
    var statusText = ""
    var revision = 0

    @ObservationIgnored private var rawContent = ""
    @ObservationIgnored private var rawThinking = ""
    @ObservationIgnored private var rawStatus = ""
    @ObservationIgnored private var rawSteps: [AgentWorkStep] = []
    @ObservationIgnored private var contentDirty = false
    @ObservationIgnored private var thinkingDirty = false
    @ObservationIgnored private var stepsDirty = false
    @ObservationIgnored private var statusDirty = false
    @ObservationIgnored private var flushTask: Task<Void, Never>?
    @ObservationIgnored private var frozenEndOffset = 0
    @ObservationIgnored private var scanOffset = 0
    @ObservationIgnored private var lastProcessedLen = 0
    @ObservationIgnored private var scanInFence = false

    func begin(messageID: String, initialStatus: String, seedOutput: String = "", seedSteps: [AgentWorkStep] = []) {
        resetBuffers()
        rawContent = seedOutput; rawSteps = seedSteps; rawStatus = initialStatus
        self.messageID = messageID; self.content = seedOutput; self.steps = seedSteps; self.statusText = initialStatus
        if !seedOutput.isEmpty { advanceIncrementalMarkdown() }
        revision &+= 1
    }

    func appendDelta(_ text: String) { guard !text.isEmpty else { return }; rawContent += text; contentDirty = true; scheduleFlush() }
    func appendThinking(_ text: String) { guard !text.isEmpty else { return }; rawThinking += text; thinkingDirty = true; scheduleFlush() }
    func setStatus(_ text: String) { guard rawStatus != text else { return }; rawStatus = text; statusDirty = true; flushNow() }
    func snapshot() -> (content: String, thinking: String, steps: [AgentWorkStep]) { (rawContent, rawThinking, rawSteps) }

    func upsertStep(_ step: AgentWorkStep) {
        if let idx = rawSteps.firstIndex(where: { $0.id == step.id }) { rawSteps[idx] = step } else { rawSteps.append(step) }
        stepsDirty = true; flushNow()
    }

    func flushNow() {
        flushTask?.cancel(); flushTask = nil
        var changed = false
        if contentDirty { contentDirty = false; content = rawContent; advanceIncrementalMarkdown(); changed = true }
        if thinkingDirty { thinkingDirty = false; thinking = rawThinking; changed = true }
        if stepsDirty { stepsDirty = false; steps = rawSteps; changed = true }
        if statusDirty { statusDirty = false; statusText = rawStatus; changed = true }
        if changed { revision &+= 1 }
    }

    func finish() {
        resetBuffers()
        messageID = nil; content = ""; frozenBlocks = []; activeTailBlocks = []
        activeUnclosedFenceText = nil; thinking = ""; steps = []; statusText = ""
    }

    var currentRunningPhase: String {
        if let r = steps.last(where: { $0.state == "running" }) { return WorkStepCategory.classify(r.label).runningPhrase(fallbackLabel: r.label) }
        if !content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "正在回复…" }
        if !thinking.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "正在思考…" }
        return statusText.isEmpty ? "正在思考…" : statusText
    }

    private func resetBuffers() {
        flushTask?.cancel(); flushTask = nil
        rawContent = ""; rawThinking = ""; rawSteps = []; rawStatus = ""
        contentDirty = false; thinkingDirty = false; stepsDirty = false; statusDirty = false
        frozenEndOffset = 0; scanOffset = 0; scanInFence = false; lastProcessedLen = 0
    }

    private func scheduleFlush() {
        guard flushTask == nil else { return }
        flushTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 50_000_000)
            guard let self, !Task.isCancelled else { return }
            self.flushTask = nil
            if self.contentDirty || self.thinkingDirty || self.stepsDirty || self.statusDirty { self.flushNow() }
        }
    }

    private func advanceIncrementalMarkdown() {
        let totalUTF8 = rawContent.utf8.count
        guard totalUTF8 != lastProcessedLen else { return }
        if totalUTF8 < frozenEndOffset { frozenEndOffset = 0; scanOffset = 0; scanInFence = false; frozenBlocks = [] }
        let utf8 = rawContent.utf8
        var cursor = utf8.index(utf8.startIndex, offsetBy: scanOffset), newSafeEnd = frozenEndOffset
        while cursor < utf8.endIndex, let nl = utf8[cursor...].firstIndex(of: 0x0A) {
            let trimmed = rawContent[cursor..<nl].trimmingCharacters(in: .whitespaces)
            let afterNL = utf8.index(after: nl)
            let afterOff = utf8.distance(from: utf8.startIndex, to: afterNL)
            if trimmed.hasPrefix("```") { scanInFence.toggle(); if !scanInFence { newSafeEnd = afterOff } }
            else if !scanInFence && trimmed.isEmpty { newSafeEnd = afterOff }
            cursor = afterNL; scanOffset = afterOff
        }
        if newSafeEnd > frozenEndOffset {
            let s = utf8.index(utf8.startIndex, offsetBy: frozenEndOffset), e = utf8.index(utf8.startIndex, offsetBy: newSafeEnd)
            let parsed = MarkdownRenderCache.parseBlocks(String(rawContent[s..<e]), startID: frozenBlocks.count)
            if !parsed.isEmpty { frozenBlocks.append(contentsOf: parsed) }
            frozenEndOffset = newSafeEnd
        }
        let tail = String(rawContent[utf8.index(utf8.startIndex, offsetBy: frozenEndOffset)...])
        if tail.isEmpty { activeTailBlocks = []; activeUnclosedFenceText = nil }
        else if scanInFence && tail.count > 300 { activeTailBlocks = []; activeUnclosedFenceText = tail }
        else { activeUnclosedFenceText = nil; activeTailBlocks = MarkdownRenderCache.parseBlocks(tail, startID: 1_000_000) }
        lastProcessedLen = totalUTF8
    }
}
