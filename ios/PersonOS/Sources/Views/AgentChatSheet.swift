import PhotosUI
import SwiftUI
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif

/// Flagship iOS Chatbot View: full-bleed scroll beneath floating Liquid Glass composer,
/// parallel cold-start hydration, unified sheet routing, cached timeline & O(delta) streaming.
struct AgentChatView: View {
    @Environment(SyncEngine.self) var engine
    @Environment(HealthKitManager.self) var health
    private var store = AgentChatStore.shared

    @Binding var selectedTab: PersonOSTab
    @Binding var showSystemSheet: Bool

    private enum ChatSheet: Identifiable {
        case model, history, subagents, insights, memory, quote(AgentChatMessage), preview(PreviewImageBox)
        var id: String {
            switch self {
            case .model: "m"; case .history: "h"; case .subagents: "s"; case .insights: "i"; case .memory: "mem"
            case .quote(let m): "q-\(m.id)"; case .preview(let b): "p-\(b.id.uuidString)"
            }
        }
    }

    @State private var composerBridge = ChatComposerBridge()
    @State private var activeSheet: ChatSheet?
    @State private var showPhotoPicker = false
    @State private var showCameraPicker = false
    @State private var photoItems: [PhotosPickerItem] = []
    @State private var isNearBottom = true

    private var needsConnectionAttention: Bool {
        if !engine.isConfigured { return true }
        if case .offlineCached = engine.connectionState { return true }
        return false
    }

    var body: some View {
        NavigationStack {
            chatScrollContent
                .background(POSTheme.canvas.ignoresSafeArea())
                .posNavTitleDisplayMode(.inline)
                .posNavigationBarToolbarBackground()
                .toolbar { chatToolbar }
                .photosPicker(isPresented: $showPhotoPicker, selection: $photoItems, maxSelectionCount: 4, matching: .images)
                .onChange(of: photoItems) { _, items in handlePickedPhotos(items) }
                #if os(iOS)
                .fullScreenCover(isPresented: $showCameraPicker) {
                    CameraPickerView { if let img = $0 { store.attachPhoto(img) } }.ignoresSafeArea()
                }
                #endif
                .sheet(item: $activeSheet, onDismiss: { store.closeSubagentDetail() }) { sheetView($0) }
                .task { await initialLoad() }
        }
    }

    @ViewBuilder
    private func sheetView(_ sheet: ChatSheet) -> some View {
        switch sheet {
        case .model: AssistantModelSheet().posSheetPresentation()
        case .history:
            ChatHistorySheet(
                onOpenSystem: { activeSheet = nil; DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { showSystemSheet = true } },
                onOpenSubagents: { activeSheet = nil; DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { activeSheet = .subagents } }
            ).posSheetPresentation()
        case .subagents:
            SubagentsSheet { title, summary in
                store.setQuote(AgentQuote(text: summary, message_id: nil, role: "subagent", source_title: title))
                activeSheet = nil; DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { composerBridge.requestFocus() }
            }.posSheetPresentation()
        case .insights:
            SessionInsightsSheet { activeSheet = nil; DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { activeSheet = .memory } }
                .posSheetPresentation([.large, .medium])
        case .memory: MemoryManageSheet().posSheetPresentation([.large, .medium])
        case .quote(let msg):
            QuoteSelectionSheet(message: msg) { snippet in
                store.setQuote(AgentQuote(text: snippet, message_id: msg.id, role: msg.role))
                activeSheet = nil; DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { composerBridge.requestFocus() }
            }.posSheetPresentation()
        case .preview(let box):
            NavigationStack {
                Image(posImage: box.image).resizable().scaledToFit().padding().background(Color.black.ignoresSafeArea())
                    .toolbar { ToolbarItem(placement: .posSheetTrailing) { Button("完成") { activeSheet = nil }.foregroundStyle(.white) } }
            }
            #if os(macOS)
            .frame(minWidth: 640, minHeight: 480)
            #endif
        }
    }

    private func handlePickedPhotos(_ newItems: [PhotosPickerItem]) {
        guard !newItems.isEmpty else { return }
        let picked = newItems; photoItems = []
        Task { for item in picked { if let d = try? await item.loadTransferable(type: Data.self), let img = POSImage(data: d) { store.attachPhoto(img) } } }
    }

    private func initialLoad() async {
        guard engine.isConfigured else { return }
        await store.hydrateDiskCacheIfNeeded()
        async let c: Void = store.loadConfig(force: false)
        async let m: Void = loadInitialThread()
        async let t: Void = store.loadThreads()
        async let s: Void = store.loadSubagents(notifyCompletion: false)
        _ = await (c, m, t, s)
    }

    private func loadInitialThread() async {
        #if targetEnvironment(simulator)
        if let targetID = ProcessInfo.processInfo.environment["PERSONOS_SIM_THREAD_ID"], !targetID.isEmpty {
            await store.openThread(targetID); return
        }
        #endif
        await store.loadMainThread()
    }

    @ToolbarContentBuilder
    private var chatToolbar: some ToolbarContent {
        ToolbarItem(placement: .posTopBarLeading) {
            Button { POSHaptic.light(); activeSheet = .history } label: {
                Image(systemName: "sidebar.left").font(.body).frame(minWidth: 36, minHeight: 44)
            }.accessibilityLabel("对话记录").accessibilityIdentifier("chat.historyButton")
        }
        ToolbarItem(placement: .principal) {
            Button { POSHaptic.light(); activeSheet = .insights } label: {
                HStack(spacing: 6) {
                    if case .offlineCached = engine.connectionState {
                        POSDot(color: POSTheme.caution, size: 7); Text("等待连接…").font(.subheadline.weight(.semibold)).foregroundStyle(.secondary)
                    } else if case .unconfigured = engine.connectionState {
                        Text("尚未配对 Mac").font(.subheadline.weight(.semibold)).foregroundStyle(.secondary)
                    } else {
                        Text(store.currentThreadDisplayTitle).font(.subheadline.weight(.semibold))
                            .foregroundStyle(store.displayMessages.isEmpty && store.isViewingMainThread ? .secondary : .primary).lineLimit(1)
                    }
                }.frame(maxWidth: 210)
            }.buttonStyle(.plain).accessibilityLabel("主会话上下文与统计").accessibilityIdentifier("chat.titleButton")
        }
        ToolbarItem(placement: .posTopBarTrailing) {
            if needsConnectionAttention { ConnectionToolbarButton(showSystemSheet: $showSystemSheet) }
            else if !store.isViewingMainThread {
                Button("返回主对话") { POSHaptic.light(); Task { await store.loadMainThread() } }
                    .font(.subheadline.weight(.semibold)).accessibilityIdentifier("chat.backMainButton")
            } else {
                Button { POSHaptic.light(); Task { await store.compactContext() } } label: {
                    Group {
                        if store.isCompacting { ProgressView().controlSize(.small) } else { Image(systemName: "rectangle.compress.vertical").font(.body) }
                    }.frame(minWidth: 36, minHeight: 44)
                }.disabled(store.isStreaming || store.isCompacting).accessibilityLabel("整理上下文").accessibilityIdentifier("chat.compactButton")
            }
        }
    }

    private func dismissKeyboard() {
        #if os(iOS)
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
        #endif
    }

    private var chatScrollContent: some View {
        ScrollViewReader { proxy in
            ScrollView {
                if !engine.isConfigured {
                    POSEmptyState(title: "尚未配对 Mac", systemImage: "link.badge.plus",
                                  message: "配对后即可开始对话与拍照记饮食。", actionTitle: "去配对") { showSystemSheet = true }.padding(.top, 80)
                } else if store.isViewingMainThread && store.displayMessages.isEmpty && !store.hasMoreArchive {
                    VStack(spacing: 0) { subagentsTopPill; welcomeView }.contentShape(Rectangle()).onTapGesture { dismissKeyboard() }
                } else { messagesStack }
            }
            .modifier(ChatNearBottomScrollTracker(isNearBottom: $isNearBottom))
            .posScrollDismissesKeyboardInteractively()
            .overlay(alignment: .trailing) { ChatEdgeScrubOverlay(entries: store.edgeScrubEntries) { isNearBottom = false; proxy.scrollTo($0, anchor: .center) } }
            .background(LiveScrollFollower(live: store.live, isNearBottom: isNearBottom) { proxy.scrollTo("chat-bottom", anchor: .bottom) })
            .safeAreaInset(edge: .bottom, spacing: 0) {
                ChatComposerDeck(
                    store: store, bridge: composerBridge, isNearBottom: isNearBottom,
                    onJumpBottom: { isNearBottom = true; proxy.scrollTo("chat-bottom", anchor: .bottom) },
                    onOpenModelSheet: { activeSheet = .model }, onOpenSubagentsSheet: { activeSheet = .subagents },
                    onOpenInsightsSheet: { activeSheet = .insights }, onOpenMemorySheet: { activeSheet = .memory },
                    onShowCamera: { showCameraPicker = true }, onShowPhotoPicker: { showPhotoPicker = true },
                    onScrollToBottomAfterSend: { isNearBottom = true; proxy.scrollTo("chat-bottom", anchor: .bottom) }
                )
            }
            .onChange(of: store.messages.count) { _, _ in isNearBottom = true; proxy.scrollTo("chat-bottom", anchor: .bottom) }
            .onChange(of: store.queuedMessages.count) { _, _ in if isNearBottom { proxy.scrollTo("chat-bottom", anchor: .bottom) } }
        }
    }

    private var messagesStack: some View {
        let timeline = store.displayMessages, markersByAfter = store.markersByAfter
        let remaining = max(0, (store.contextMeta?.archivedTotal ?? 0) - store.archivedMessages.count)
        return LazyVStack(alignment: .leading, spacing: 22) {
            if !store.isViewingMainThread {
                HStack(spacing: 10) {
                    Image(systemName: "clock.arrow.circlepath").font(.footnote.weight(.semibold)).foregroundStyle(POSTheme.caution)
                    Text("正在只读回看旧历史对话").font(.footnote.weight(.medium)); Spacer()
                    Button("返回主对话") { POSHaptic.light(); Task { await store.loadMainThread() } }.font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                }.padding(.horizontal, 12).padding(.vertical, 9).background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            subagentsTopPill
            if store.hasMoreArchive {
                HStack {
                    Spacer()
                    Button { POSHaptic.light(); Task { await store.loadEarlierArchive() } } label: {
                        HStack(spacing: 6) {
                            if store.isLoadingArchive { ProgressView().controlSize(.mini) } else { Image(systemName: "clock.arrow.circlepath").font(.caption.weight(.semibold)) }
                            Text(store.isLoadingArchive ? "正在加载归档…" : (remaining > 0 ? "加载更早归档记录（还有 \(remaining) 条）" : "加载更早归档记录")).font(.caption.weight(.semibold))
                        }.foregroundStyle(POSTheme.accentText).padding(.horizontal, 14).padding(.vertical, 8).background(POSTheme.cardSurface, in: Capsule())
                    }.buttonStyle(.plain).disabled(store.isLoadingArchive).accessibilityIdentifier("chat.loadArchiveButton")
                    Spacer()
                }
            }
            ForEach(Array(timeline.enumerated()), id: \.element.id) { idx, msg in
                chatRow(index: idx, totalCount: timeline.count, msg: msg).id(msg.id)
                if let markers = markersByAfter[msg.id] { ForEach(markers) { CompactionDividerView(marker: $0) } }
            }
            Color.clear.frame(height: 8).id("chat-bottom")
        }
        .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m).contentShape(Rectangle()).onTapGesture { dismissKeyboard() }
    }

    private func chatRow(index: Int, totalCount: Int, msg: AgentChatMessage) -> some View {
        let isLastAssistant = (msg.role == "assistant" && index == totalCount - 1)
        return ChatTurnRow(
            message: msg, isLatestAssistant: isLastAssistant, canRetry: isLastAssistant && store.canRetryLastTurn,
            onPreviewImage: { activeSheet = .preview(PreviewImageBox(image: $0)) },
            onEditUserPrompt: { composerBridge.setDraft($0, append: false, focus: true) },
            onQuoteSnippet: { store.setQuote($0); composerBridge.requestFocus() },
            onOpenQuoteSheet: { activeSheet = .quote($0) },
            onOpenSubagent: { sid in activeSheet = .subagents; Task { await store.openSubagentDetail(sid) } },
            onCancelSubagent: { sid in Task { await store.cancelSubagent(sid) } },
            onQuoteSubagent: { t, s in store.setQuote(AgentQuote(text: s, message_id: nil, role: "subagent", source_title: t)); composerBridge.requestFocus() },
            onRunNextReply: { isNearBottom = true; store.launchPrompt($0) },
            onRetry: { store.retryLastTurn() },
            onConfirmIntake: { cardID, items, foods, note in
                let text = await store.confirmIntakeCard(messageID: msg.id, cardID: cardID, items: items, foods: foods, note: note, health: health)
                POSToastCenter.shared.show(text, style: .success)
            }
        ).equatable()
    }

    @ViewBuilder
    private var subagentsTopPill: some View {
        if !store.subagents.isEmpty {
            let running = store.subagentsRunningCount
            Button { POSHaptic.light(); activeSheet = .subagents } label: {
                HStack(spacing: 8) {
                    if running > 0 { ProgressView().controlSize(.mini).tint(POSTheme.accent); Text("\(running) 个后台子任务运行中").font(.footnote.weight(.semibold)).foregroundStyle(POSTheme.accentText) }
                    else { Image(systemName: "square.stack.3d.up.fill").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accent); Text("后台子任务（\(store.subagents.count)）").font(.footnote.weight(.medium)) }
                    Spacer(); Text("查看").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                    Image(systemName: "chevron.right").font(.caption2.weight(.semibold)).foregroundStyle(.tertiary)
                }.padding(.horizontal, 14).padding(.vertical, 9).background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            .buttonStyle(.plain).padding(.horizontal, store.messages.isEmpty ? POSSpace.l : 0).padding(.top, store.messages.isEmpty ? POSSpace.s : 0)
            .accessibilityIdentifier("chat.subagentsBanner")
        }
    }

    private var welcomeView: some View {
        let h = Calendar.current.component(.hour, from: Date())
        let greeting = switch h { case 5..<12: "早上好"; case 12..<18: "下午好"; case 18..<23: "晚上好"; default: "夜深了" }
        return VStack(spacing: 24) {
            Spacer(minLength: 96); Text(greeting).font(.title.weight(.semibold))
            if let err = store.lastError { Text(err).font(.footnote).foregroundStyle(POSTheme.alertText).multilineTextAlignment(.center).padding(.horizontal, POSSpace.xl) }
            FlowGlassPrompts(
                onCamera: {
                    #if os(iOS)
                    if UIImagePickerController.isSourceTypeAvailable(.camera) { showCameraPicker = true } else { showPhotoPicker = true }
                    #else
                    showPhotoPicker = true
                    #endif
                },
                prompts: Array(store.quickPrompts.filter { !$0.label.contains("餐盘") }.prefix(3)), onTapPrompt: { store.send($0) }
            ).padding(.horizontal, POSSpace.xl)
            Spacer(minLength: 48)
        }.frame(maxWidth: .infinity)
    }
}

// MARK: - Return-Key Sends & Near-Bottom Tracker

struct POSReturnSendsModifier: ViewModifier {
    @Binding var text: String; let canSend: Bool; let onSend: (String?) -> Void
    @State private var allowLineBreak = false

    func body(content: Content) -> some View {
        content.submitLabel(.send)
            .onKeyPress(.return, phases: .down) { press in
                guard !Self.isComposingMarkedText() else { return .ignored }
                let mods = press.modifiers.subtracting([.capsLock, .numericPad])
                if !mods.isEmpty { allowLineBreak = mods.contains(.shift) || mods.contains(.option); return .ignored }
                let live = Self.activeInputText() ?? text, cleaned = live.hasSuffix("\n") ? String(live.dropLast()) : live
                if canSend || !cleaned.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { Self.clearActiveInputText(); text = ""; onSend(cleaned) }
                return .handled
            }
            .onChange(of: text) { old, new in
                let keepBreak = allowLineBreak; allowLineBreak = false
                guard !keepBreak, let cleaned = Self.extractReturnSubmittedText(from: old, to: new), !Self.isComposingMarkedText() else { return }
                if Self.activeInputText() == new { Self.clearActiveInputText() }
                text = ""
                if canSend || !cleaned.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { onSend(cleaned) }
            }
    }

    private static func extractReturnSubmittedText(from old: String, to new: String) -> String? {
        if singleReturnTyped(from: old, to: new) { return old }
        guard new.hasSuffix("\n"), !new.hasSuffix("\n\n"), new.count > old.count, new.hasPrefix(old),
              !new.dropFirst(old.count).dropLast().contains("\n") else { return nil }
        return String(new.dropLast())
    }

    private static func singleReturnTyped(from old: String, to new: String) -> Bool {
        let o = old.utf8, n = new.utf8; guard n.count == o.count + 1 else { return false }
        var i = o.startIndex, j = n.startIndex
        while i != o.endIndex, o[i] == n[j] { o.formIndex(after: &i); n.formIndex(after: &j) }
        guard j != n.endIndex, n[j] == 0x0A else { return false }
        return n[n.index(after: j)...].elementsEqual(o[i...])
    }

    #if os(iOS)
    private static func activeFirstResponder() -> UIResponder? {
        for s in UIApplication.shared.connectedScenes {
            guard let ws = s as? UIWindowScene else { continue }
            for w in ws.windows where w.isKeyWindow { if let hit = findFirstResponder(in: w) { return hit } }
        }
        return nil
    }
    private static func findFirstResponder(in view: UIView) -> UIResponder? {
        if view.isFirstResponder { return view }
        for sub in view.subviews { if let hit = findFirstResponder(in: sub) { return hit } }
        return nil
    }
    private static func activeInputText() -> String? {
        switch activeFirstResponder() { case let tv as UITextView: tv.text; case let tf as UITextField: tf.text; default: nil }
    }
    private static func clearActiveInputText() {
        switch activeFirstResponder() { case let tv as UITextView: tv.text = ""; case let tf as UITextField: tf.text = ""; default: break }
    }
    private static func isComposingMarkedText() -> Bool { (activeFirstResponder() as? UITextInput)?.markedTextRange != nil }
    #else
    private static func activeTextView() -> NSTextView? {
        NSApp?.keyWindow?.firstResponder as? NSTextView
    }
    private static func activeInputText() -> String? {
        activeTextView()?.string
    }
    private static func clearActiveInputText() {
        activeTextView()?.string = ""
    }
    private static func isComposingMarkedText() -> Bool {
        activeTextView()?.hasMarkedText() == true
    }
    #endif
}

private struct ChatNearBottomScrollTracker: ViewModifier {
    @Binding var isNearBottom: Bool
    func body(content: Content) -> some View {
        if #available(iOS 18.0, macOS 15.0, *) {
            content.onScrollGeometryChange(for: Bool.self) { $0.contentSize.height - $0.visibleRect.maxY <= 80 } action: { _, near in
                if isNearBottom != near { isNearBottom = near }
            }
        } else { content }
    }
}

// MARK: - Starter Pills, Compaction Divider, ChatTurnRow & WorkStepsView

private struct FlowGlassPrompts: View {
    let onCamera: () -> Void; let prompts: [AgentQuickPrompt]; let onTapPrompt: (String) -> Void
    var body: some View {
        VStack(spacing: 10) {
            HStack(spacing: 10) {
                pill(icon: "camera.fill", tint: POSTheme.water, title: "拍照记饮食", action: onCamera)
                if let f = prompts.first { pill(icon: meta(f.label).0, tint: meta(f.label).1, title: f.label) { onTapPrompt(f.prompt) } }
            }
            if prompts.count > 1 {
                HStack(spacing: 10) {
                    ForEach(prompts.dropFirst().prefix(2)) { qp in pill(icon: meta(qp.label).0, tint: meta(qp.label).1, title: qp.label) { onTapPrompt(qp.prompt) } }
                }
            }
        }
    }
    private func pill(icon: String, tint: Color, title: String, action: @escaping () -> Void) -> some View {
        Button { POSHaptic.light(); action() } label: {
            HStack(spacing: 7) { Image(systemName: icon).font(.footnote.weight(.semibold)).foregroundStyle(tint); Text(title).font(.subheadline.weight(.medium)).foregroundStyle(.primary).lineLimit(1) }
                .padding(.horizontal, 15).frame(minHeight: 42).posGlass(in: Capsule(), interactive: true)
        }.buttonStyle(POSScaleButtonStyle())
    }
    private func meta(_ label: String) -> (String, Color) {
        if label.contains("复盘") { return ("chart.line.uptrend.xyaxis", POSTheme.recovery) }
        if label.contains("练") { return ("figure.outdoor.cycle", POSTheme.body) }
        if label.contains("待处理") { return ("checklist", POSTheme.caution) }
        if label.contains("投资") || label.contains("复核") { return ("chart.pie", POSTheme.investing) }
        return ("sparkles", POSTheme.accent)
    }
}

private struct CompactionDividerView: View {
    let marker: AgentCompactionMarker
    var body: some View {
        let isInPlace = marker.mode == "in_place"
        let reason = (marker.reason_label ?? "").isEmpty ? (isInPlace ? "自动原地压缩" : "整理上下文") : marker.reason_label!
        let label = isInPlace
            ? "已原地压缩上下文 · 保留第 \(marker.epoch) 窗口（\(reason)）"
            : "已整理上下文 · 开启第 \(marker.epoch) 窗口（\(reason)）"
        HStack(spacing: 8) {
            Rectangle().fill(Color.secondary.opacity(0.22)).frame(height: 0.5)
            HStack(spacing: 5) {
                Image(systemName: "rectangle.compress.vertical").font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.accent)
                Text(label).font(.caption2.weight(.medium)).foregroundStyle(.secondary).lineLimit(1).minimumScaleFactor(0.82)
            }.padding(.horizontal, 10).padding(.vertical, 5).background(POSTheme.cardSurface, in: Capsule())
            Rectangle().fill(Color.secondary.opacity(0.22)).frame(height: 0.5)
        }.padding(.vertical, 2).accessibilityElement(children: .combine).accessibilityIdentifier("chat.compactionDivider.\(marker.epoch)")
    }
}

private struct ChatTurnRow: View, Equatable {
    private var store: AgentChatStore { AgentChatStore.shared }
    let message: AgentChatMessage; let isLatestAssistant, canRetry: Bool
    let onPreviewImage: (POSImage) -> Void; let onEditUserPrompt: (String) -> Void
    let onQuoteSnippet: (AgentQuote) -> Void; let onOpenQuoteSheet: (AgentChatMessage) -> Void
    let onOpenSubagent: (String) -> Void; let onCancelSubagent: (String) -> Void
    let onQuoteSubagent: (String, String) -> Void; let onRunNextReply: (String) -> Void
    let onRetry: () -> Void; let onConfirmIntake: (String, [AgentIntakeItem], [FoodLogEntry]?, String?) async -> Void

    static func == (lhs: ChatTurnRow, rhs: ChatTurnRow) -> Bool {
        lhs.message == rhs.message && lhs.isLatestAssistant == rhs.isLatestAssistant && lhs.canRetry == rhs.canRetry
    }
    @State private var userExpanded = false; @State private var showUsageSheet = false
    private var userNeedsFold: Bool { message.content.count > 240 || message.content.exceedsLineCount(8) }

    var body: some View {
        if let receipt = message.receipt {
            PersonaTaskReceiptCardView(receipt: receipt, fallbackContent: message.content, onOpenSubagent: onOpenSubagent, onQuoteSubagent: onQuoteSubagent, onRunNextReply: onRunNextReply)
        } else if message.source != nil { PersonaSourceMessageView(message: message, onOpenSubagent: onOpenSubagent) }
        else if message.role == "user" { userBubble }
        else { assistantTurn }
    }

    private var userBubble: some View {
        VStack(alignment: .trailing, spacing: 6) {
            userPhotosStrip
            if let q = message.quote, !q.text.isEmpty {
                HStack {
                    Spacer(minLength: 52)
                    HStack(alignment: .top, spacing: 7) {
                        RoundedRectangle(cornerRadius: 2).fill(POSTheme.accent).frame(width: 2.5)
                        Text(q.text).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                    }.fixedSize(horizontal: false, vertical: true).padding(.horizontal, 10).padding(.vertical, 6)
                    .background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous)).accessibilityIdentifier("chat.userQuote")
                }
            }
            if !message.content.isEmpty {
                HStack {
                    Spacer(minLength: 52)
                    VStack(alignment: .leading, spacing: 6) {
                        Text(message.content).font(.body).lineLimit(userNeedsFold && !userExpanded ? 8 : nil).fixedSize(horizontal: false, vertical: true)
                        if userNeedsFold {
                            Button(userExpanded ? "收起" : "展开全文") { withAnimation(.easeOut(duration: 0.16)) { userExpanded.toggle() } }
                                .font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText).buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 15).padding(.vertical, 10)
                    .background(PersonaChatBox.user, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                    .contextMenu {
                        Button { onQuoteSnippet(AgentQuote(text: message.content, message_id: message.id, role: "user")) } label: { Label("引用回复", systemImage: "quote.opening") }
                        Button { onOpenQuoteSheet(message) } label: { Label("选择片段引用…", systemImage: "text.quote") }
                        Button { POSClipboard.copy(message.content); POSHaptic.selection() } label: { Label("复制", systemImage: "doc.on.doc") }
                        Button { onEditUserPrompt(message.content) } label: { Label("放入输入框修改", systemImage: "pencil") }
                    }
                }
            }
        }
    }

    private var assistantTurn: some View {
        VStack(alignment: .leading, spacing: 10) {
            if message.isPending == true { LiveStreamingTurnView(live: store.live, fallbackMessage: message, onQuoteSnippet: onQuoteSnippet) }
            else {
                if !(message.steps ?? []).isEmpty || !(message.thinking ?? "").isEmpty || ((message.usage?.thinking_tokens ?? 0) > 0) {
                    WorkStepsView(steps: message.steps ?? [], isPending: false, hasContent: !message.content.isEmpty, statusText: "",
                                  startedAt: message.startedAt, durationMs: message.duration_ms, thinking: message.thinking, usage: message.usage)
                }
                if !message.content.isEmpty {
                    MarkdownBlocksView(markdown: message.content, chatReadingScale: true) {
                        onQuoteSnippet(AgentQuote(text: $0, message_id: message.id, role: "assistant"))
                    }.equatable()
                }
            }
            if let cards = message.cards, !cards.isEmpty { ForEach(cards) { actionCardView($0) } }
            if let err = message.error, !err.isEmpty {
                HStack(spacing: 10) {
                    Image(systemName: "exclamationmark.circle.fill").foregroundStyle(POSTheme.alert)
                    Text(err).font(.footnote).foregroundStyle(POSTheme.alertText).frame(maxWidth: .infinity, alignment: .leading)
                    if canRetry { Button("重试") { POSHaptic.light(); onRetry() }.font(.footnote.weight(.semibold)).padding(.horizontal, 10).padding(.vertical, 5).background(POSTheme.fill, in: Capsule()).buttonStyle(.plain) }
                }.padding(11).background(POSTheme.alert.opacity(0.1), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            if message.isPending != true && !message.content.isEmpty { replyFooterBar }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .sheet(isPresented: $showUsageSheet) { ReplyUsageDetailSheet(message: message, store: store).posSheetPresentation([.medium]) }
    }

    @ViewBuilder
    private func actionCardView(_ card: AgentActionCard) -> some View {
        switch card.type {
        case "intake": IntakeConfirmCardView(card: card) { await onConfirmIntake(card.id, $0, card.foods, card.note) }
        case "ask": AskQuestionCardView(card: card) { p in Task { await store.selectAskOption(messageID: message.id, cardID: card.id, option: p) } }
        case "decision": DecisionConfirmCardView(card: card) { await store.confirmDecisionCard(messageID: message.id, card: card) }
        case "subagent":
            SubagentCardView(
                card: card,
                onInspect: { if let sid = card.subagent_id { onOpenSubagent(sid) } },
                onCancel: { if let sid = card.subagent_id { onCancelSubagent(sid) } },
                onQuote: { let t = (card.summary?.isEmpty == false) ? card.summary! : (card.goal ?? ""); if !t.isEmpty { onQuoteSubagent(card.title ?? "后台子任务", t) } },
                onAnswer: { ans in guard let sid = card.subagent_id else { return false }; return await store.answerSubagent(id: sid, taskID: card.a2a_task_id, answer: ans) }
            )
        default: EmptyView()
        }
    }

    private var replyFooterBar: some View {
        let totalTok = (message.usage?.input_tokens ?? 0) + (message.usage?.output_tokens ?? 0) + (message.usage?.thinking_tokens ?? 0)
        let usageParts = [totalTok > 0 ? "\(PersonaChatFormat.compactTokens(totalTok)) tok" : nil,
                          (message.duration_ms ?? 0) >= 500 ? PersonaChatFormat.shortDuration(message.duration_ms!) : nil].compactMap { $0 }
        return HStack(spacing: 12) {
            POSCopyButton(text: message.content, accessibilityTitle: "复制回复")
            Button { POSHaptic.light(); onOpenQuoteSheet(message) } label: {
                Image(systemName: "quote.opening").font(.caption).foregroundStyle(.secondary).frame(width: 28, height: 28).contentShape(Rectangle())
            }.buttonStyle(.plain).accessibilityLabel("选择片段引用回复").accessibilityIdentifier("chat.quoteButton")
            if canRetry {
                Button { POSHaptic.light(); onRetry() } label: {
                    Image(systemName: "arrow.clockwise").font(.caption).foregroundStyle(.secondary).frame(width: 28, height: 28).contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityLabel("重新生成")
            }
            Spacer(minLength: 4)
            if !usageParts.isEmpty {
                Button { POSHaptic.light(); showUsageSheet = true } label: {
                    Text(usageParts.joined(separator: " · ")).font(.system(.caption2, design: .rounded).monospacedDigit()).foregroundStyle(.tertiary)
                        .padding(.horizontal, 7).padding(.vertical, 3).background(POSTheme.fill.opacity(0.7), in: Capsule())
                }.buttonStyle(.plain).accessibilityLabel("查看回复用量详情").accessibilityIdentifier("chat.reply-usage")
            }
        }.padding(.top, -2)
    }

    @ViewBuilder
    private var userPhotosStrip: some View {
        if let thumbs = message.localThumbnails, !thumbs.isEmpty {
            HStack(spacing: 6) {
                Spacer(minLength: 52)
                ForEach(Array(thumbs.enumerated()), id: \.offset) { _, img in
                    Button { onPreviewImage(img) } label: {
                        Image(posImage: img).resizable().scaledToFill().frame(width: 96, height: 96).clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }.buttonStyle(.plain)
                }
            }
        } else if let refs = message.images, !refs.isEmpty {
            HStack(spacing: 6) { Spacer(minLength: 52); ForEach(refs) { RemotePhotoThumbView(imageID: $0.id, onPreview: onPreviewImage) } }
        }
    }
}

private struct RemotePhotoThumbView: View {
    let imageID: String; let onPreview: (POSImage) -> Void; @State private var image: POSImage?
    var body: some View {
        if let img = image ?? AgentChatStore.shared.cachedUploadedImage(id: imageID) {
            Button { Task { onPreview(await AgentChatStore.shared.loadUploadedImage(id: imageID, maxPixelSize: 1600) ?? img) } } label: {
                Image(posImage: img).resizable().scaledToFill().frame(width: 96, height: 96).clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
            }.buttonStyle(.plain)
        } else {
            RoundedRectangle(cornerRadius: 14, style: .continuous).fill(POSTheme.fill).frame(width: 96, height: 96)
                .overlay(ProgressView().controlSize(.small)).task(id: imageID) { image = await AgentChatStore.shared.loadUploadedImage(id: imageID, maxPixelSize: 288) }
        }
    }
}

struct WorkStepsView: View {
    let steps: [AgentWorkStep]; let isPending: Bool; var hasContent = false
    let statusText: String; let startedAt: Date?; let durationMs: Int?
    var thinking: String? = nil; var usage: AgentTokenUsage? = nil

    @State private var expanded = false; @State private var thinkingExpanded = false; @State private var expandedStepIDs: Set<String> = []
    private var cleanThinking: String { (thinking ?? "").trimmingCharacters(in: .whitespacesAndNewlines) }
    private var canExpand: Bool { !steps.isEmpty || !cleanThinking.isEmpty }

    private var aggregatedSummary: String {
        var counts: [WorkStepCategory: Int] = [:]
        for s in steps { counts[WorkStepCategory.classify(s.label), default: 0] += 1 }
        return WorkStepCategory.allCases.compactMap { cat in counts[cat].map { cat.summaryCount($0) } }.joined(separator: "、")
    }

    private var headline: String {
        if isPending {
            if let r = steps.last(where: { $0.state == "running" }) { return "正在\(r.label)…" }
            if !steps.isEmpty { return "\(aggregatedSummary)…" }
            return !cleanThinking.isEmpty ? "正在思考…" : (statusText.isEmpty ? "正在思考…" : statusText)
        }
        return steps.isEmpty ? "已思考" : (aggregatedSummary.isEmpty ? "已完成 \(steps.count) 步" : aggregatedSummary)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button { if canExpand { withAnimation(.easeOut(duration: 0.18)) { expanded.toggle() } } } label: {
                HStack(spacing: 6) {
                    if isPending { Image(systemName: "sparkles").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accent).symbolEffect(.pulse, options: .repeating) }
                    else { Image(systemName: "checkmark.circle.fill").font(.caption2).foregroundStyle(POSTheme.good) }
                    Text(headline).font(.footnote).foregroundStyle(.secondary).lineLimit(1)
                    if isPending, let start = startedAt {
                        TimelineView(.periodic(from: start, by: 1.0)) { ctx in
                            let secs = max(0, Int(ctx.date.timeIntervalSince(start)))
                            if secs > 0 { Text("\(secs)s").font(.system(.caption2, design: .rounded).monospacedDigit()).foregroundStyle(.tertiary).contentTransition(.numericText()) }
                        }
                    } else if let ms = durationMs, ms >= 500 {
                        Text("· \(PersonaChatFormat.shortDuration(ms))").font(.system(.caption2, design: .rounded).monospacedDigit()).foregroundStyle(.tertiary)
                    }
                    if !isPending, let ttok = usage?.thinking_tokens, ttok > 0 {
                        Text("· 思考 \(PersonaChatFormat.compactTokens(ttok)) tok").font(.system(.caption2, design: .rounded).monospacedDigit()).foregroundStyle(.tertiary)
                    }
                    if canExpand { Image(systemName: expanded ? "chevron.down" : "chevron.right").font(.caption2.weight(.semibold)).foregroundStyle(.tertiary) }
                }.padding(.vertical, 3).contentShape(Rectangle())
            }.buttonStyle(.plain)

            if expanded && canExpand {
                VStack(alignment: .leading, spacing: 6) {
                    if !cleanThinking.isEmpty { thinkingRow }
                    ForEach(steps) { actionStepRow($0) }
                }.padding(.horizontal, 10).padding(.vertical, 8).background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            if isPending && !hasContent { PersonaLiveThinkingDots(label: steps.last(where: { $0.state == "running" }) != nil ? "正在执行" : "正在思考") }
        }
    }

    private var thinkingRow: some View {
        let text = thinkingExpanded ? cleanThinking : cleanThinking.replacingOccurrences(of: "\n", with: " ")
        return Button { withAnimation(.easeOut(duration: 0.15)) { thinkingExpanded.toggle() } } label: {
            HStack(alignment: thinkingExpanded ? .top : .center, spacing: 6) {
                Image(systemName: "sparkles").font(.caption2).foregroundStyle(.secondary).frame(width: 14).padding(.top, thinkingExpanded ? 2 : 0)
                Text(MarkdownRenderCache.shared.inline(text)).font(.caption).italic().foregroundStyle(.secondary)
                    .lineLimit(thinkingExpanded ? nil : 1).multilineTextAlignment(.leading).frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: thinkingExpanded ? "chevron.down" : "chevron.right").font(.caption2).foregroundStyle(.tertiary)
            }.padding(.vertical, 3).contentShape(Rectangle())
        }.buttonStyle(.plain)
    }

    private func actionStepRow(_ s: AgentWorkStep) -> some View {
        let inP = (s.input_preview ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let outP = (s.output_preview ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let hasIO = !inP.isEmpty || !outP.isEmpty, isOpen = expandedStepIDs.contains(s.id)
        let (verb, subject): (String, String) = {
            if let idx = s.label.firstIndex(where: { $0 == ":" || $0 == "：" }) {
                let v = String(s.label[..<idx]).trimmingCharacters(in: .whitespaces), sub = String(s.label[s.label.index(after: idx)...]).trimmingCharacters(in: .whitespaces)
                if !v.isEmpty && !sub.isEmpty { return (v, sub) }
            }
            return (s.label, "")
        }()
        return VStack(alignment: .leading, spacing: 4) {
            Button {
                guard hasIO else { return }
                withAnimation(.easeOut(duration: 0.15)) { if isOpen { expandedStepIDs.remove(s.id) } else { expandedStepIDs.insert(s.id) } }
            } label: {
                HStack(spacing: 6) {
                    if s.state == "running" { ProgressView().controlSize(.mini).frame(width: 14) }
                    else { POSDot(color: s.state == "error" ? POSTheme.alert : POSTheme.good, size: 6).frame(width: 14) }
                    Text(verb).font(.caption.weight(.medium)).lineLimit(1)
                    if !subject.isEmpty {
                        Text(subject).font(.caption2.monospaced()).foregroundStyle(.secondary).lineLimit(1)
                            .padding(.horizontal, 5).padding(.vertical, 1).background(POSTheme.fill, in: RoundedRectangle(cornerRadius: 4, style: .continuous))
                    }
                    Spacer(minLength: 4)
                    if let ms = s.duration_ms, ms > 0 { Text(PersonaChatFormat.shortDuration(ms)).font(.system(.caption2, design: .rounded).monospacedDigit()).foregroundStyle(.tertiary) }
                    if hasIO { Image(systemName: isOpen ? "chevron.down" : "chevron.right").font(.caption2).foregroundStyle(.tertiary) }
                }.padding(.vertical, 2).contentShape(Rectangle())
            }.buttonStyle(.plain)
            if isOpen && hasIO {
                VStack(alignment: .leading, spacing: 4) {
                    if !inP.isEmpty { Text("输入：\(inP)").font(.caption2.monospaced()).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }
                    if !outP.isEmpty { Text("输出：\(outP)").font(.caption2.monospaced()).foregroundStyle(s.state == "error" ? POSTheme.alertText : .secondary).fixedSize(horizontal: false, vertical: true) }
                }.padding(8).frame(maxWidth: .infinity, alignment: .leading).background(POSTheme.nestedSurface, in: RoundedRectangle(cornerRadius: 8, style: .continuous)).padding(.leading, 18)
            }
        }
    }
}

enum PersonaChatFormat {
    static func compactTokens(_ n: Int) -> String { n >= 1_000_000 ? String(format: "%.1fM", Double(n) / 1e6) : n >= 1_000 ? String(format: "%.1fk", Double(n) / 1e3) : "\(max(0, n))" }
    static func shortDuration(_ ms: Int) -> String { ms <= 0 ? "" : ms < 1_000 ? "\(ms)ms" : ms < 60_000 ? String(format: "%.1fs", Double(ms) / 1000) : "\(ms / 60_000)m \((ms % 60_000) / 1000)s" }
    static func clockDuration(_ seconds: Int) -> String { let c = max(0, seconds); return String(format: "%dm %02ds", c / 60, c % 60) }
}

struct PersonaSlashCommand: Identifiable {
    enum Action { case fill(String), send(String), subagent, compact, newMainChat, memory }
    var id: String { cmd }; let cmd, label, desc, icon: String; let action: Action
    static let all: [PersonaSlashCommand] = [
        .init(cmd: "/diet", label: "记录饮食与卡路里", desc: "优先查个人食物库估算热量、蛋白和碳水", icon: "fork.knife", action: .fill("帮我记录一下刚吃的食物，优先查个人食物库估算卡路里、蛋白和碳水：")),
        .init(cmd: "/portfolio", label: "复盘投资持仓与净值", desc: "资产曲线、基准对比与持仓风险", icon: "chart.line.uptrend.xyaxis", action: .send("帮我复盘一下最近的资产净值走势、与基准对比，以及持仓集中度风险。")),
        .init(cmd: "/cashflow", label: "账单支出与订阅复核", desc: "本月净支出、异常扣款与即将续费", icon: "creditcard", action: .send("帮我总结最近账单的支出结构、需要处理的异常扣款和即将续费的订阅。")),
        .init(cmd: "/review", label: "今日身体与待办简报", desc: "结合恢复状态、训练与待办给建议", icon: "checklist", action: .send("结合今日恢复状态、训练安排和待处理事项，给我今天最该关注的三件事。")),
        .init(cmd: "/subagent", label: "派发后台长程任务", desc: "打开后台子 Agent 面板（不阻塞主会话）", icon: "square.stack.3d.up", action: .subagent),
        .init(cmd: "/compact", label: "整理上下文", desc: "提炼脱敏滚动摘要并开启干净新窗口", icon: "rectangle.compress.vertical", action: .compact),
        .init(cmd: "/new", label: "新开主对话（携带摘要）", desc: "归档当前消息并携带滚动摘要进入干净新窗口", icon: "sparkles.rectangle.stack", action: .newMainChat),
        .init(cmd: "/memory", label: "长期记忆与偏好", desc: "查看编辑 preferences.md 与审阅记忆候选", icon: "brain.head.profile", action: .memory),
    ]
}

struct PersonaRunningStatusBar: View {
    let isStreaming: Bool, phase: String, startedAt: Date?, stepCount: Int, finishedDurationMs: Int?
    var body: some View {
        HStack(spacing: 8) {
            if isStreaming {
                POSDot(color: POSTheme.accent, size: 7)
                Text(phase).font(.caption.weight(.medium)).foregroundStyle(.secondary).lineLimit(1); Spacer(minLength: 4)
                if stepCount > 0 { Text("\(stepCount) 步").font(.caption2).foregroundStyle(.tertiary) }
                if let start = startedAt {
                    TimelineView(.periodic(from: start, by: 1.0)) { ctx in
                        Text(PersonaChatFormat.clockDuration(max(0, Int(ctx.date.timeIntervalSince(start)))))
                            .font(.system(.caption2, design: .monospaced).monospacedDigit()).foregroundStyle(.secondary).contentTransition(.numericText())
                    }
                }
            } else if let dur = finishedDurationMs {
                Image(systemName: "checkmark.circle.fill").font(.caption).foregroundStyle(POSTheme.good)
                Text(dur >= 500 ? "已完成 · \(PersonaChatFormat.shortDuration(dur))" : "已完成").font(.caption.weight(.medium)).foregroundStyle(.secondary); Spacer()
            }
        }.padding(.vertical, 2)
    }
}

private struct PersonaLiveThinkingDots: View {
    let label: String
    var body: some View {
        TimelineView(.periodic(from: .now, by: 0.4)) { ctx in
            let tick = Int(ctx.date.timeIntervalSinceReferenceDate * 2.5) % 3
            HStack(spacing: 5) {
                Image(systemName: "sparkles").font(.caption2).foregroundStyle(.tertiary)
                Text(label).font(.caption).foregroundStyle(.secondary)
                HStack(spacing: 3) { ForEach(0..<3, id: \.self) { i in Circle().fill(Color.secondary.opacity(i == tick ? 0.9 : 0.3)).frame(width: 4, height: 4) } }
            }.padding(.leading, 4)
        }
    }
}

struct PersonaSlashPalette: View {
    let commands: [PersonaSlashCommand]; let onPick: (PersonaSlashCommand) -> Void; let onDismiss: () -> Void
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack { Text("快捷指令").font(.caption2.weight(.semibold)).foregroundStyle(.secondary); Spacer(); Button("关闭", action: onDismiss).font(.caption2.weight(.medium)).foregroundStyle(.secondary) }
                .padding(.horizontal, 8).padding(.top, 4)
            ForEach(commands) { item in
                Button { onPick(item) } label: {
                    HStack(spacing: 9) {
                        Image(systemName: item.icon).font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accent).frame(width: 20)
                        Text(item.cmd).font(.caption.monospaced().weight(.semibold)).foregroundStyle(POSTheme.accentText)
                        Text(item.label).font(.caption.weight(.medium)).foregroundStyle(.primary).lineLimit(1); Spacer(minLength: 4)
                    }.padding(.horizontal, 8).padding(.vertical, 7).background(POSTheme.nestedSurface.opacity(0.6), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                }.buttonStyle(.plain)
            }
        }.padding(8).background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }
}
