import Observation
import SwiftUI
#if canImport(UIKit)
import UIKit
#endif

enum PersonaChatBox {
    static let user = POSTheme.dynamic(light: 0xE3EDFD, dark: 0x1C2F47)
    static let persona = POSTheme.dynamic(light: 0xF0F0F3, dark: 0x2A2A2E)
}

// MARK: - Isolated High-Frequency Streaming Views (@Observable, O(delta) Markdown)

/// Shared incremental live markdown renderer used by BOTH main chat streaming & subagent live inspector.
struct LiveMarkdownBlocksView: View {
    let live: AgentStreamLiveState
    let onQuote: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            if !live.frozenBlocks.isEmpty {
                LazyVStack(alignment: .leading, spacing: 11) {
                    ForEach(live.frozenBlocks) { block in
                        MarkdownSingleBlockView(block: block, chatReadingScale: true, onQuoteSelection: onQuote).equatable()
                    }
                }
            }
            if let fenceText = live.activeUnclosedFenceText, !fenceText.isEmpty {
                Text(fenceText)
                    .font(.system(.footnote, design: .monospaced)).foregroundStyle(.primary)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                    .background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .textSelection(.enabled)
            } else if !live.activeTailBlocks.isEmpty {
                VStack(alignment: .leading, spacing: 11) {
                    ForEach(live.activeTailBlocks) { block in
                        MarkdownSingleBlockView(block: block, chatReadingScale: true, onQuoteSelection: onQuote).equatable()
                    }
                }
            }
        }
    }
}

/// Observes ONLY `AgentStreamLiveState` so token deltas never redraw `AgentChatView` or historical rows.
struct LiveStreamingTurnView: View {
    let live: AgentStreamLiveState
    let fallbackMessage: AgentChatMessage
    let onQuoteSnippet: (AgentQuote) -> Void

    var body: some View {
        let isThisLive = (live.messageID == fallbackMessage.id)
        let steps = isThisLive ? live.steps : (fallbackMessage.steps ?? [])
        let thinking = isThisLive ? live.thinking : (fallbackMessage.thinking ?? "")
        let content = isThisLive ? live.content : fallbackMessage.content
        let hasWork = fallbackMessage.isPending == true || !steps.isEmpty || !thinking.isEmpty || ((fallbackMessage.usage?.thinking_tokens ?? 0) > 0)

        VStack(alignment: .leading, spacing: 10) {
            if hasWork {
                WorkStepsView(
                    steps: steps, isPending: fallbackMessage.isPending == true, hasContent: !content.isEmpty,
                    statusText: isThisLive ? live.statusText : "", startedAt: fallbackMessage.startedAt,
                    durationMs: fallbackMessage.duration_ms, thinking: thinking.isEmpty ? nil : thinking, usage: fallbackMessage.usage
                )
            }
            if !content.isEmpty {
                if isThisLive {
                    LiveMarkdownBlocksView(live: live) { snippet in
                        onQuoteSnippet(AgentQuote(text: snippet, message_id: fallbackMessage.id, role: "assistant"))
                    }
                } else {
                    MarkdownBlocksView(markdown: content, chatReadingScale: true) { snippet in
                        onQuoteSnippet(AgentQuote(text: snippet, message_id: fallbackMessage.id, role: "assistant"))
                    }
                }
            }
        }
    }
}

/// Non-animated 150ms-throttled scroll follower with trailing guarantee.
struct LiveScrollFollower: View {
    let live: AgentStreamLiveState
    let isNearBottom: Bool
    let onFollowBottom: () -> Void

    @State private var lastScrollAt: TimeInterval = 0
    @State private var trailingTask: Task<Void, Never>?

    var body: some View {
        Color.clear.frame(width: 0, height: 0)
            .onChange(of: live.revision) { _, _ in
                guard isNearBottom, live.messageID != nil else { return }
                let now = ProcessInfo.processInfo.systemUptime, elapsed = now - lastScrollAt
                if elapsed >= 0.15 {
                    trailingTask?.cancel(); trailingTask = nil; lastScrollAt = now; onFollowBottom()
                } else if trailingTask == nil {
                    let waitNs = UInt64(max(0.02, 0.15 - elapsed) * 1_000_000_000)
                    trailingTask = Task { @MainActor in
                        try? await Task.sleep(nanoseconds: waitNs)
                        trailingTask = nil
                        guard !Task.isCancelled, isNearBottom else { return }
                        lastScrollAt = ProcessInfo.processInfo.systemUptime; onFollowBottom()
                    }
                }
            }
            .onDisappear { trailingTask?.cancel(); trailingTask = nil }
    }
}

struct LiveRunningStatusDock: View {
    let live: AgentStreamLiveState
    let isStreaming: Bool
    let startedAt: Date?
    let finishedDurationMs: Int?

    var body: some View {
        if isStreaming || finishedDurationMs != nil {
            PersonaRunningStatusBar(isStreaming: isStreaming, phase: live.currentRunningPhase, startedAt: startedAt,
                                    stepCount: live.steps.count, finishedDurationMs: finishedDurationMs)
                .padding(.horizontal, POSSpace.l + 4)
                .transition(.opacity.combined(with: .move(edge: .bottom)))
        }
    }
}

// MARK: - Source Provenance & Task Receipt Cards

struct PersonaSourceMessageView: View {
    let message: AgentChatMessage
    let onOpenSubagent: (String) -> Void
    @State private var expanded = false

    private var needsFold: Bool { message.content.count > 240 || message.content.exceedsLineCount(3) }

    var body: some View {
        let label = message.source?.label ?? message.source?.title ?? message.source?.kind ?? "系统动态"
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text("@\(label)").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                Spacer(minLength: 4)
                if let sid = message.source?.subagent_id, !sid.isEmpty {
                    Button("查看任务") { POSHaptic.light(); onOpenSubagent(sid) }
                        .font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.accentText).buttonStyle(.plain)
                }
            }
            if !message.content.isEmpty {
                Text(MarkdownRenderCache.shared.inline(message.content))
                    .font(.subheadline).foregroundStyle(.primary).lineSpacing(4)
                    .lineLimit(needsFold && !expanded ? 3 : nil).fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }
            if needsFold {
                Button(expanded ? "收起" : "展开全文") { withAnimation(.easeOut(duration: 0.16)) { expanded.toggle() } }
                    .font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText).buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 11).frame(maxWidth: .infinity, alignment: .leading)
        .background(PersonaChatBox.persona, in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
    }
}

struct PersonaTaskReceiptCardView: View {
    let receipt: AgentTaskReceipt
    let fallbackContent: String
    let onOpenSubagent: (String) -> Void
    let onQuoteSubagent: (String, String) -> Void
    let onRunNextReply: (String) -> Void

    @State private var expanded = false

    private var statusMeta: (icon: String, tint: Color, wash: Color, verb: String) {
        switch (receipt.status ?? "done").lowercased() {
        case "failed": ("xmark.circle.fill", POSTheme.alert, POSTheme.alert.opacity(0.12), "执行失败")
        case "interrupted": ("exclamationmark.circle.fill", POSTheme.alert, POSTheme.alert.opacity(0.12), "已中断")
        case "stopped": ("clock.fill", .secondary, PersonaChatBox.persona, "已停止（未完成）")
        default: ("checkmark.circle.fill", POSTheme.good, POSTheme.good.opacity(0.12), "已完成")
        }
    }

    private var bodySummary: String {
        if let s = receipt.summary?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty { return s }
        if let did = receipt.did, !did.isEmpty { return did.map { "• \($0)" }.joined(separator: "\n") }
        return fallbackContent.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var needsExpand: Bool { bodySummary.count > 180 || bodySummary.exceedsLineCount(4) }

    var body: some View {
        let meta = statusMeta
        let title = (receipt.title?.isEmpty == false) ? receipt.title! : "后台任务"
        let durText = (receipt.duration_ms ?? 0) >= 1000 ? " · \(PersonaChatFormat.shortDuration(receipt.duration_ms!))" : ""

        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 8) {
                Image(systemName: meta.icon).font(.subheadline.weight(.semibold)).foregroundStyle(meta.tint)
                Text(title).font(.subheadline.weight(.semibold)).lineLimit(2)
                Spacer(minLength: 4)
                Text("\(meta.verb)\(durText)").font(.caption.weight(.medium)).foregroundStyle(.secondary).lineLimit(1)
            }
            if !bodySummary.isEmpty {
                Text(MarkdownRenderCache.shared.inline(bodySummary))
                    .font(.subheadline).lineSpacing(3).lineLimit(needsExpand && !expanded ? 4 : nil)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }
            if let v = receipt.verified, !v.isEmpty {
                Label("已验证：\(v)", systemImage: "checkmark.shield").font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            if let w = receipt.waiting, !w.isEmpty {
                Label("等待：\(w)", systemImage: "hourglass").font(.caption).foregroundStyle(POSTheme.cautionText).lineLimit(2)
            }
            if let arts = receipt.artifacts, !arts.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(arts.prefix(5), id: \.self) { art in
                            Text(art).font(.caption2.monospaced()).foregroundStyle(.secondary)
                                .padding(.horizontal, 7).padding(.vertical, 3)
                                .background(POSTheme.cardSurface.opacity(0.9), in: Capsule())
                        }
                    }
                }
            }
            HStack(spacing: 8) {
                if let sid = receipt.subagent_id, !sid.isEmpty {
                    Button { POSHaptic.light(); onOpenSubagent(sid) } label: {
                        Text("查看详情").font(.caption.weight(.semibold)).foregroundStyle(.primary)
                            .padding(.horizontal, 10).padding(.vertical, 5)
                            .background(POSTheme.cardSurface.opacity(0.85), in: Capsule())
                    }.buttonStyle(.plain)
                }
                if !bodySummary.isEmpty {
                    Button { POSHaptic.light(); onQuoteSubagent(title, bodySummary) } label: {
                        Label("引用", systemImage: "quote.opening").font(.caption.weight(.medium)).foregroundStyle(.secondary)
                            .padding(.horizontal, 8).padding(.vertical, 5)
                    }.buttonStyle(.plain)
                }
                if let next = receipt.next_reply, !next.isEmpty {
                    Button { POSHaptic.light(); onRunNextReply(next) } label: {
                        Text("继续").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                            .padding(.horizontal, 10).padding(.vertical, 5).background(POSTheme.accent.opacity(0.14), in: Capsule())
                    }.buttonStyle(.plain)
                }
                Spacer(minLength: 0)
                if needsExpand {
                    Button(expanded ? "收起" : "展开全部") { withAnimation(.easeOut(duration: 0.16)) { expanded.toggle() } }
                        .font(.caption.weight(.semibold)).foregroundStyle(.primary).buttonStyle(.plain)
                }
            }
        }
        .padding(14).frame(maxWidth: .infinity, alignment: .leading)
        .background(meta.wash, in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("chat.receiptCard")
    }
}

// MARK: - Compact Task Dock Tray Above Composer

struct PersonaTaskDockTray: View {
    let subagents: [AgentSubagent]
    let onInspect: (String) -> Void
    let onAnswer: (String, String?, String) async -> Bool
    let onCancel: (String) -> Void

    @State private var expandedNeedsID: String?

    private var activeTasks: [AgentSubagent] {
        subagents.filter(\.needsInput) + subagents.filter(\.isLive)
    }

    var body: some View {
        let tasks = activeTasks
        if !tasks.isEmpty {
            VStack(spacing: 6) {
                ForEach(tasks.prefix(3)) { task in
                    let needsYou = task.needsInput, isExpanded = (expandedNeedsID == task.id)
                    VStack(alignment: .leading, spacing: 8) {
                        Button {
                            POSHaptic.light()
                            if needsYou { withAnimation(.easeOut(duration: 0.16)) { expandedNeedsID = isExpanded ? nil : task.id } }
                            else { onInspect(task.id) }
                        } label: {
                            HStack(spacing: 9) {
                                if needsYou { POSDot(color: POSTheme.caution, size: 8) }
                                else { ProgressView().controlSize(.mini).tint(POSTheme.accent).frame(width: 12, height: 12) }
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(task.title).font(.caption.weight(.semibold)).foregroundStyle(.primary).lineLimit(1)
                                    Text(needsYou ? (task.pending_question ?? task.status_text ?? "等你回复后继续执行") : (task.status_text ?? task.role ?? "后台执行中…"))
                                        .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                                }
                                Spacer(minLength: 6)
                                Text(needsYou ? "等你拍板" : (task.status == "queued" ? "排队中" : "执行中"))
                                    .font(.caption2.weight(.semibold)).foregroundStyle(needsYou ? POSTheme.cautionText : .secondary)
                                Image(systemName: needsYou && isExpanded ? "chevron.down" : "chevron.right")
                                    .font(.system(size: 10, weight: .semibold)).foregroundStyle(.tertiary)
                            }.contentShape(Rectangle())
                        }.buttonStyle(.plain)

                        if needsYou && isExpanded {
                            VStack(alignment: .leading, spacing: 8) {
                                if let q = task.pending_question, !q.isEmpty {
                                    Text(q).font(.caption).fixedSize(horizontal: false, vertical: true)
                                }
                                POSInlineReplyBar(placeholder: "输入回复并继续任务…") { ans in
                                    let ok = await onAnswer(task.id, task.a2a_task_id, ans)
                                    if ok {
                                        expandedNeedsID = nil
                                        POSToastCenter.shared.show("已回复，任务继续执行", style: .success)
                                    }
                                    return ok
                                }
                                HStack(spacing: 12) {
                                    Button("查看详情") { onInspect(task.id) }.font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.accentText).buttonStyle(.plain)
                                    Button("停止任务") { onCancel(task.id); expandedNeedsID = nil }.font(.caption2.weight(.medium)).foregroundStyle(POSTheme.alertText).buttonStyle(.plain)
                                    Spacer()
                                }
                            }.padding(.top, 2)
                        }
                    }
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(POSTheme.cardSurface.opacity(0.96), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(needsYou ? POSTheme.caution.opacity(0.55) : POSTheme.hairline.opacity(0.35), lineWidth: needsYou ? 1.2 : 0.5))
                }
            }
            .padding(.horizontal, POSSpace.m)
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("chat.taskDockTray")
        }
    }
}

// MARK: - Right-Edge Scrub Navigator

struct ChatEdgeScrubOverlay: View {
    let entries: [EdgeScrubEntry]
    let onJump: (String) -> Void

    @State private var activeIndex: Int?
    @State private var startIndex: Int?
    @State private var didMovePastThreshold = false

    var body: some View {
        if entries.count >= 3 {
            GeometryReader { geo in
                let maxShown = min(entries.count, max(3, Int((geo.size.height - 40) / 8)))
                let visible = Array(entries.suffix(maxShown))
                ZStack(alignment: .trailing) {
                    if let idx = activeIndex, idx >= 0, idx < visible.count {
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("第 \(entries.count - visible.count + idx + 1) / \(entries.count) 条")
                                    .font(.caption2.weight(.semibold).monospacedDigit()).foregroundStyle(POSTheme.accentText)
                                Text(visible[idx].preview).font(.caption).lineLimit(2).frame(maxWidth: 210, alignment: .leading)
                            }
                            .padding(.horizontal, 12).padding(.vertical, 8)
                            .background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .shadow(color: .black.opacity(0.14), radius: 8, y: 3)

                            VStack(alignment: .trailing, spacing: tickGap(height: geo.size.height, count: visible.count)) {
                                ForEach(Array(visible.enumerated()), id: \.element.id) { i, _ in
                                    Capsule().fill(i == idx ? POSTheme.accent : Color.secondary.opacity(0.45))
                                        .frame(width: i == idx ? 22 : 10, height: i == idx ? 3 : 2)
                                }
                            }.padding(.trailing, 4)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .trailing)
                        .allowsHitTesting(false).transition(.opacity)
                    }

                    EdgeScrubTouchBand(
                        onBegan: { y in
                            let p = indexForY(y, height: geo.size.height, count: visible.count)
                            POSHaptic.light(); activeIndex = p; startIndex = p; didMovePastThreshold = false
                        },
                        onChanged: { y, dist in
                            if dist > 8 { didMovePastThreshold = true }
                            let p = indexForY(y, height: geo.size.height, count: visible.count)
                            if p != activeIndex { POSHaptic.selection(); activeIndex = p; didMovePastThreshold = true }
                        },
                        onEnded: {
                            if let idx = activeIndex, (didMovePastThreshold || idx != startIndex), idx >= 0, idx < visible.count {
                                onJump(visible[idx].id)
                            }
                            activeIndex = nil; startIndex = nil; didMovePastThreshold = false
                        },
                        onCancelled: { activeIndex = nil; startIndex = nil; didMovePastThreshold = false }
                    )
                    .frame(width: 12).frame(maxHeight: .infinity)
                }
            }
            .padding(.top, 64).padding(.bottom, 64)
        }
    }

    private func tickGap(height: CGFloat, count: Int) -> CGFloat {
        guard count > 1 else { return 8 }
        return min(14, max(5, max(60, height - 48) / CGFloat(count - 1) - 3))
    }

    private func indexForY(_ y: CGFloat, height: CGFloat, count: Int) -> Int {
        guard count > 1, height > 20 else { return 0 }
        let clamped = max(0, min(1, (y - 16) / max(1, height - 32)))
        return min(count - 1, max(0, Int((clamped * CGFloat(count - 1)).rounded())))
    }
}

#if os(iOS)
private struct EdgeScrubTouchBand: UIViewRepresentable {
    let onBegan: (CGFloat) -> Void, onChanged: (CGFloat, CGFloat) -> Void
    let onEnded: () -> Void, onCancelled: () -> Void

    func makeCoordinator() -> Coordinator { Coordinator(onBegan: onBegan, onChanged: onChanged, onEnded: onEnded, onCancelled: onCancelled) }

    func makeUIView(context: Context) -> UIView {
        let v = UIView(); v.backgroundColor = .clear
        let lp = UILongPressGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handle(_:)))
        lp.minimumPressDuration = 0.3; lp.allowableMovement = 8; lp.cancelsTouchesInView = false
        v.addGestureRecognizer(lp); return v
    }

    func updateUIView(_ uiView: UIView, context: Context) {
        context.coordinator.onBegan = onBegan; context.coordinator.onChanged = onChanged
        context.coordinator.onEnded = onEnded; context.coordinator.onCancelled = onCancelled
    }

    final class Coordinator: NSObject {
        var onBegan: (CGFloat) -> Void, onChanged: (CGFloat, CGFloat) -> Void
        var onEnded: () -> Void, onCancelled: () -> Void
        private var startY: CGFloat = 0

        init(onBegan: @escaping (CGFloat) -> Void, onChanged: @escaping (CGFloat, CGFloat) -> Void, onEnded: @escaping () -> Void, onCancelled: @escaping () -> Void) {
            self.onBegan = onBegan; self.onChanged = onChanged; self.onEnded = onEnded; self.onCancelled = onCancelled
        }

        @objc func handle(_ gr: UILongPressGestureRecognizer) {
            let y = gr.location(in: gr.view).y
            switch gr.state {
            case .began: startY = y; onBegan(y)
            case .changed: onChanged(y, abs(y - startY))
            case .ended: onEnded()
            case .cancelled, .failed: onCancelled()
            default: break
            }
        }
    }
}
#else
private struct EdgeScrubTouchBand: View {
    let onBegan: (CGFloat) -> Void, onChanged: (CGFloat, CGFloat) -> Void
    let onEnded: () -> Void, onCancelled: () -> Void
    var body: some View { Color.clear.allowsHitTesting(false) }
}
#endif

// MARK: - Isolated Composer Bridge & Deck (@Observable)

@MainActor
@Observable
final class ChatComposerBridge {
    struct DraftCommand: Equatable { let id = UUID(); let text: String; let append: Bool }
    var pendingDraft: DraftCommand?
    var focusToken: UUID?

    func setDraft(_ text: String, append: Bool = false, focus: Bool = true) {
        pendingDraft = DraftCommand(text: text, append: append)
        if focus { focusToken = UUID() }
    }
    func requestFocus() { focusToken = UUID() }
}

struct ChatComposerDeck: View {
    @Environment(SyncEngine.self) var engine
    var store: AgentChatStore
    var bridge: ChatComposerBridge

    let isNearBottom: Bool
    let onJumpBottom: () -> Void
    let onOpenModelSheet: () -> Void
    let onOpenSubagentsSheet: () -> Void
    let onOpenInsightsSheet: () -> Void
    let onOpenMemorySheet: () -> Void
    let onShowCamera: () -> Void
    let onShowPhotoPicker: () -> Void
    let onScrollToBottomAfterSend: () -> Void

    @State private var draftText = ""
    @State private var showSlashForced = false
    @State private var queueExpanded = false
    @FocusState private var inputFocused: Bool

    private var activeSlashMatches: [PersonaSlashCommand] {
        let trimmed = draftText.trimmingCharacters(in: .whitespacesAndNewlines)
        if showSlashForced && trimmed.isEmpty { return PersonaSlashCommand.all }
        guard trimmed.hasPrefix("/"), !trimmed.contains(" "), !trimmed.contains("\n") else { return [] }
        let q = trimmed.lowercased()
        return PersonaSlashCommand.all.filter { $0.cmd.lowercased().contains(q) || $0.label.lowercased().contains(q) }
    }

    private func executeSlashCommand(_ item: PersonaSlashCommand) {
        POSHaptic.selection(); showSlashForced = false
        switch item.action {
        case .compact: draftText = ""; inputFocused = false; Task { await store.compactContext() }
        case .newMainChat: draftText = ""; inputFocused = false; Task { await store.startNewMainChat(carrySummary: true) }
        case .memory: draftText = ""; inputFocused = false; onOpenMemorySheet()
        case .subagent: draftText = ""; onOpenSubagentsSheet()
        case .fill(let prefix): draftText = prefix; inputFocused = true
        case .send(let prompt): draftText = ""; inputFocused = false; onScrollToBottomAfterSend(); store.send(prompt)
        }
    }

    private func sendCurrentDraft(overrideText: String? = nil) {
        let raw = overrideText ?? draftText, trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (!trimmed.isEmpty || !store.pendingPhotos.isEmpty || store.activeQuote != nil), engine.isConfigured else { return }
        showSlashForced = false
        if store.pendingPhotos.isEmpty && store.activeQuote == nil,
           let slash = PersonaSlashCommand.all.first(where: { $0.cmd.caseInsensitiveCompare(trimmed) == .orderedSame }) {
            executeSlashCommand(slash); return
        }
        draftText = ""; inputFocused = false; onScrollToBottomAfterSend(); POSHaptic.light(); store.send(raw)
    }

    var body: some View {
        let hasPayload = !draftText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !store.pendingPhotos.isEmpty || store.activeQuote != nil
        let canSend = hasPayload && engine.isConfigured
        let slashMatches = activeSlashMatches

        VStack(spacing: 6) {
            if !isNearBottom && !store.displayMessages.isEmpty {
                Button { POSHaptic.light(); onJumpBottom() } label: {
                    Image(systemName: "arrow.down").font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
                        .frame(width: 34, height: 34).posGlass(in: Circle(), interactive: true)
                }
                .buttonStyle(POSScaleButtonStyle()).transition(.scale(scale: 0.85).combined(with: .opacity))
                .accessibilityLabel("回到底部").accessibilityIdentifier("chat.jumpBottom")
            }

            if !store.isViewingMainThread {
                HStack(spacing: 12) {
                    Text("历史多会话仅支持只读回看").font(.footnote).foregroundStyle(.secondary)
                    Spacer()
                    Button("回到主对话") { POSHaptic.light(); Task { await store.loadMainThread() } }
                        .font(.footnote.weight(.semibold)).foregroundStyle(.white)
                        .padding(.horizontal, 14).padding(.vertical, 8).background(POSTheme.accent, in: Capsule())
                }
                .padding(.horizontal, 14).padding(.vertical, 10)
                .posGlass(in: RoundedRectangle(cornerRadius: 20, style: .continuous), interactive: true)
                .padding(.horizontal, POSSpace.m).padding(.bottom, 8)
            } else {
                PersonaTaskDockTray(
                    subagents: store.subagents,
                    onInspect: { sid in onOpenSubagentsSheet(); Task { await store.openSubagentDetail(sid) } },
                    onAnswer: { sid, tid, ans in await store.answerSubagent(id: sid, taskID: tid, answer: ans) },
                    onCancel: { sid in Task { await store.cancelSubagent(sid) } }
                )
                LiveRunningStatusDock(live: store.live, isStreaming: store.isStreaming,
                                      startedAt: store.runStartedAt, finishedDurationMs: store.finishedFlashDurationMs)
                if !slashMatches.isEmpty {
                    PersonaSlashPalette(commands: slashMatches, onPick: executeSlashCommand) { showSlashForced = false }
                        .padding(.horizontal, POSSpace.m).transition(.opacity.combined(with: .move(edge: .bottom)))
                }

                VStack(alignment: .leading, spacing: 6) {
                    if !store.queuedMessages.isEmpty { queuedMessagesStrip }
                    if let quote = store.activeQuote { activeQuoteStrip(quote) }
                    if !store.pendingPhotos.isEmpty { pendingPhotosStrip }

                    TextField(store.isStreaming ? "执行中可继续输入…" : "问点什么，或输入 / 呼出指令…", text: $draftText, axis: .vertical)
                        .lineLimit(1...6).font(.body)
                        .padding(.horizontal, 14).padding(.top, 11).padding(.bottom, 2)
                        .focused($inputFocused).accessibilityIdentifier("chat.input")
                        .modifier(POSReturnSendsModifier(text: $draftText, canSend: canSend) { sendCurrentDraft(overrideText: $0) })

                    HStack(spacing: 8) {
                        attachmentButton
                        modelTitlePill
                        Spacer(minLength: 4)
                        if store.isStreaming {
                            Button { POSHaptic.light(); store.stopStreaming() } label: {
                                Image(systemName: "stop.fill").font(.caption.weight(.bold)).foregroundStyle(.white)
                                    .frame(width: hasPayload ? 28 : 32, height: hasPayload ? 28 : 32).background(Color.primary, in: Circle())
                            }
                            .buttonStyle(POSScaleButtonStyle()).transition(.scale(scale: 0.8).combined(with: .opacity))
                            .accessibilityLabel("停止生成").accessibilityIdentifier("chat.stopButton")
                        }
                        if !store.isStreaming || hasPayload {
                            Button { sendCurrentDraft() } label: {
                                Image(systemName: "arrow.up").font(.subheadline.weight(.bold)).foregroundStyle(.white)
                                    .frame(width: 32, height: 32).background(canSend ? POSTheme.accent : Color.secondary.opacity(0.28), in: Circle())
                            }
                            .buttonStyle(POSScaleButtonStyle()).disabled(!canSend)
                            .transition(.scale(scale: 0.8).combined(with: .opacity))
                            .accessibilityLabel(store.isStreaming ? "加入待发送队列" : "发送").accessibilityIdentifier("chat.sendButton")
                        }
                    }
                    .padding(.horizontal, 8).padding(.bottom, 7)
                }
                .posGlass(in: RoundedRectangle(cornerRadius: 22, style: .continuous), interactive: true)
                .padding(.horizontal, POSSpace.m).padding(.bottom, 8)
            }
        }
        .padding(.top, 8).frame(maxWidth: .infinity)
        .background(alignment: .bottom) {
            LinearGradient(
                stops: [.init(color: POSTheme.canvas.opacity(0), location: 0), .init(color: POSTheme.canvas.opacity(0.72), location: 0.45), .init(color: POSTheme.canvas.opacity(0.95), location: 1)],
                startPoint: .top, endPoint: .bottom
            ).ignoresSafeArea(edges: .bottom).allowsHitTesting(false)
        }
        .onChange(of: bridge.pendingDraft) { _, cmd in
            guard let cmd else { return }
            draftText = (cmd.append && !draftText.isEmpty) ? "\(draftText)\n\(cmd.text)" : cmd.text
            bridge.pendingDraft = nil
        }
        .onChange(of: bridge.focusToken) { _, token in if token != nil { inputFocused = true } }
    }

    private var modelTitlePill: some View {
        Menu {
            modelMenuContent
        } label: {
            HStack(spacing: 5) {
                if store.isWarmReadyForCurrentSelection { POSDot(color: POSTheme.good, size: 6) }
                Text(store.activeModelPillTitle).font(.caption.weight(.semibold)).foregroundStyle(.secondary).lineLimit(1).minimumScaleFactor(0.82)
                Image(systemName: "chevron.up.chevron.down").font(.system(size: 9, weight: .bold)).foregroundStyle(.tertiary)
            }
            .padding(.horizontal, 10).padding(.vertical, 6)
            .background(POSTheme.nestedSurface.opacity(0.9), in: Capsule())
            .frame(minHeight: 32).contentShape(Capsule())
        }
        .tint(.primary)
        .accessibilityLabel("切换引擎与模型")
        .accessibilityValue(store.activeModelPillTitle)
        .accessibilityIdentifier("chat.modelPill")
    }

    @ViewBuilder
    private var modelMenuContent: some View {
        modelListMenuSection
        harnessMenuSection
        effortMenuSection
    }

    @ViewBuilder
    private var modelListMenuSection: some View {
        if let currentH = store.currentHarnessInfo {
            let activeModel = store.effectiveModelID
            let models: [AgentModelOption] = Array((currentH.models ?? []).prefix(10))
            Section(currentH.name) {
                POSCheckMenuItem(title: "默认模型", selected: activeModel.isEmpty) {
                    POSHaptic.selection(); store.selectRuntime(harness: currentH.id, model: "")
                }
                ForEach(models) { m in
                    POSCheckMenuItem(title: m.displayName, selected: activeModel == m.id) {
                        POSHaptic.selection(); store.selectRuntime(harness: currentH.id, model: m.id)
                    }
                }
                Button { POSHaptic.light(); onOpenModelSheet() } label: { Label("搜索全部模型…", systemImage: "magnifyingglass") }
            }
        }
    }

    private var harnessMenuSection: some View {
        let enabledHarnesses: [HarnessItemInfo] = store.availableHarnesses.filter { $0.available && $0.enabled }
        return Section("切换引擎") {
            ForEach(enabledHarnesses) { h in
                POSCheckMenuItem(title: h.name, selected: store.selectedHarness == h.id) {
                    POSHaptic.selection(); store.selectRuntime(harness: h.id, model: h.model)
                }
            }
        }
    }

    @ViewBuilder
    private var effortMenuSection: some View {
        let activeModel = store.effectiveModelID
        let activeEffort = store.effectiveEffort
        if !store.modelBakesEffort(activeModel), let efforts = store.currentHarnessInfo?.effort_options, efforts.count > 1 {
            Section {
                Menu {
                    ForEach(efforts, id: \.self) { eff in
                        POSCheckMenuItem(title: eff.isEmpty ? "默认" : eff.uppercased(), selected: activeEffort == eff) {
                            POSHaptic.selection(); store.selectRuntime(harness: store.selectedHarness, model: activeModel, effort: eff)
                        }
                    }
                } label: { Label("思考档位：\(activeEffort.isEmpty ? "默认" : activeEffort.uppercased())", systemImage: "brain") }
            }
        }
    }

    private var queuedMessagesStrip: some View {
        let total = store.queuedMessages.count
        let shown = (total > 4 && !queueExpanded) ? Array(store.queuedMessages.prefix(3)) : store.queuedMessages
        let hidden = total - shown.count

        return VStack(alignment: .leading, spacing: 5) {
            HStack {
                Label("待发送队列（\(total)）", systemImage: "text.badge.plus").font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
                Spacer()
                if total > 4 {
                    Button(queueExpanded ? "收起" : "展开全部") { withAnimation(.easeOut(duration: 0.15)) { queueExpanded.toggle() } }
                        .font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                } else { Text("当前回复结束后自动发").font(.caption2).foregroundStyle(.tertiary) }
            }
            ForEach(Array(shown.enumerated()), id: \.element.id) { idx, q in
                HStack(spacing: 6) {
                    POSDot(color: POSTheme.accent.opacity(0.7), size: 5)
                    Text("\(q.quote != nil ? "❝ " : "")\(q.prompt.isEmpty ? "引用回复" : q.prompt)").font(.caption).lineLimit(1)
                    Spacer(minLength: 4)
                    if (q.images_count ?? 0) == 0 {
                        Button {
                            Task {
                                if let pulled = await store.takeBackQueuedMessage(q), !pulled.isEmpty {
                                    draftText = draftText.isEmpty ? pulled : "\(draftText)\n\(pulled)"; inputFocused = true
                                }
                            }
                        } label: {
                            Image(systemName: "pencil").font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
                                .frame(width: 24, height: 22).contentShape(Rectangle())
                        }.buttonStyle(.plain).accessibilityLabel("撤回到输入框编辑")
                    }
                    Button { Task { await store.steerQueuedMessage(q.id) } } label: {
                        Text("插队").font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                            .padding(.horizontal, 7).padding(.vertical, 3).background(POSTheme.accent.opacity(0.14), in: Capsule())
                    }.buttonStyle(.plain).accessibilityIdentifier("chat.queueSteer.\(idx)")

                    Button { Task { await store.cancelQueuedMessage(q.id) } } label: {
                        Image(systemName: "xmark.circle.fill").font(.caption).foregroundStyle(.secondary)
                    }.buttonStyle(.plain).accessibilityLabel("取消排队").accessibilityIdentifier("chat.queueCancel.\(idx)")
                }
            }
            if hidden > 0 {
                Button("还有 \(hidden) 条待发送…") { withAnimation(.easeOut(duration: 0.15)) { queueExpanded = true } }
                    .font(.caption2.weight(.medium)).foregroundStyle(POSTheme.accentText)
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
        .background(POSTheme.nestedSurface.opacity(0.9), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .padding(.horizontal, 8).padding(.top, 6)
        .accessibilityElement(children: .contain).accessibilityIdentifier("chat.queueStrip")
    }

    private func activeQuoteStrip(_ quote: AgentQuote) -> some View {
        HStack(alignment: .center, spacing: 8) {
            RoundedRectangle(cornerRadius: 2).fill(POSTheme.accent).frame(width: 3)
            VStack(alignment: .leading, spacing: 2) {
                Text(quote.sourceLabel).font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                Text(quote.text).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 4)
            Button { POSHaptic.light(); store.clearQuote() } label: {
                Image(systemName: "xmark.circle.fill").font(.subheadline).foregroundStyle(.secondary)
            }.buttonStyle(.plain).accessibilityLabel("取消引用").accessibilityIdentifier("chat.quoteClear")
        }
        .fixedSize(horizontal: false, vertical: true).padding(.horizontal, 10).padding(.vertical, 7)
        .background(POSTheme.nestedSurface.opacity(0.9), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .padding(.horizontal, 8).padding(.top, 6)
        .accessibilityElement(children: .contain).accessibilityIdentifier("chat.quotePreview")
    }

    private var pendingPhotosStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 10) {
                ForEach(store.pendingPhotos) { item in
                    ZStack(alignment: .topTrailing) {
                        Image(posImage: item.thumbnail).resizable().scaledToFill()
                            .frame(width: 56, height: 56).clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        Button { store.removePendingPhoto(item.id) } label: {
                            Image(systemName: "xmark.circle.fill").font(.subheadline).foregroundStyle(.white, Color.black.opacity(0.7))
                        }.offset(x: 5, y: -5)
                    }.padding(.top, 5)
                }
            }.padding(.horizontal, 12).padding(.top, 6)
        }
    }

    private var attachmentButton: some View {
        let trimmed = draftText.trimmingCharacters(in: .whitespacesAndNewlines)
        return Menu {
            Section("快捷、记忆与上下文") {
                Button { POSHaptic.light(); showSlashForced.toggle() } label: { Label("快捷指令（/）", systemImage: "command") }
                Button { POSHaptic.light(); onOpenMemorySheet() } label: { Label("长期记忆与偏好", systemImage: "brain.head.profile") }
                Button { POSHaptic.light(); onOpenInsightsSheet() } label: { Label("主会话上下文统计", systemImage: "chart.bar.doc.horizontal") }
            }
            Section("后台长程任务与 A2A") {
                Button {
                    POSHaptic.light()
                    if trimmed.isEmpty { onOpenSubagentsSheet() }
                    else { draftText = ""; inputFocused = false; Task { await store.spawnSubagent(goal: trimmed) } }
                } label: {
                    Label(trimmed.isEmpty ? "派发新后台子 Agent…" : "以子 Agent 后台运行当前内容", systemImage: "square.stack.3d.up.fill")
                }
                Button {
                    POSHaptic.light(); Task { await store.loadA2ASessions() }; onOpenSubagentsSheet()
                } label: {
                    let r = store.subagentsRunningCount
                    Label(r > 0 ? "查看后台任务与 Herdr 会话（\(r) 进行中）" : "查看后台任务 / @ 引用会话", systemImage: "list.bullet.rectangle")
                }
            }
            Section("照片与饮食") {
                #if os(iOS)
                if UIImagePickerController.isSourceTypeAvailable(.camera) { Button { onShowCamera() } label: { Label("拍照", systemImage: "camera") } }
                #endif
                Button { onShowPhotoPicker() } label: { Label("从相册选择照片", systemImage: "photo.on.rectangle") }
            }
            Section("执行权限") {
                POSCheckMenuItem(title: "允许修改工作区", selected: store.permissionMode == "workspace_write", unselectedIcon: "pencil.and.outline") {
                    POSHaptic.selection(); store.permissionMode = "workspace_write"; Task { _ = await store.updateConfig(["permission_mode": "workspace_write"]) }
                }
                POSCheckMenuItem(title: "严格只读模式", selected: store.permissionMode == "read_only", unselectedIcon: "lock") {
                    POSHaptic.selection(); store.permissionMode = "read_only"; Task { _ = await store.updateConfig(["permission_mode": "read_only"]) }
                }
            }
        } label: {
            Image(systemName: "plus").font(.system(size: 16, weight: .semibold)).foregroundStyle(.secondary)
                .frame(width: 32, height: 32).background(POSTheme.nestedSurface.opacity(0.9), in: Circle())
        }
        .accessibilityLabel("更多操作与子 Agent").accessibilityIdentifier("chat.attachButton")
    }
}
