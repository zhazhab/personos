import SwiftUI
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif

// MARK: - Interactive Action Cards (Ask / Intake / Decision / Subagent)

struct AskQuestionCardView: View {
    let card: AgentActionCard
    let onSelect: (String) -> Void

    var body: some View {
        let opts = card.options ?? [], picked = card.selected_option ?? ""
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label(card.isConfirmed ? "已确认回复" : "需要你确认",
                      systemImage: card.isConfirmed ? "checkmark.circle.fill" : "questionmark.bubble.fill")
                    .font(.footnote.weight(.semibold)).foregroundStyle(card.isConfirmed ? POSTheme.goodText : POSTheme.accentText)
                Spacer()
                if !picked.isEmpty { Text(picked).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
            }
            if let q = card.question, !q.isEmpty {
                Text(q).font(.subheadline.weight(.semibold)).fixedSize(horizontal: false, vertical: true)
            }
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(opts.enumerated()), id: \.offset) { idx, opt in
                    let isPicked = picked == opt
                    Button { if !card.isConfirmed { onSelect(opt) } } label: {
                        HStack(spacing: 9) {
                            Text("\(idx + 1)").font(.caption2.monospaced().weight(.semibold)).foregroundStyle(.secondary)
                                .frame(width: 18, height: 18).background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 5, style: .continuous))
                            ZStack {
                                Circle().stroke(isPicked ? POSTheme.accent : Color.secondary.opacity(0.45), lineWidth: 1.5).frame(width: 16, height: 16)
                                if isPicked { Circle().fill(POSTheme.accent).frame(width: 16, height: 16); Circle().fill(.white).frame(width: 5, height: 5) }
                            }
                            Text(opt).font(.subheadline.weight(isPicked ? .semibold : .regular)).foregroundStyle(.primary)
                                .multilineTextAlignment(.leading).frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .padding(.horizontal, 11).padding(.vertical, 9)
                        .background(isPicked ? POSTheme.accent.opacity(0.12) : POSTheme.fill, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    }.buttonStyle(.plain).disabled(card.isConfirmed)
                }
            }
            if !card.isConfirmed {
                POSInlineReplyBar(placeholder: "或输入自定义回复…", buttonTitle: "发送", prominent: false) { ans in
                    onSelect(ans); return true
                }
            }
        }
        .padding(14).posGlass(in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }
}

struct IntakeConfirmCardView: View {
    let card: AgentActionCard
    let onConfirm: ([AgentIntakeItem]) async -> Void
    @State private var editableItems: [AgentIntakeItem]

    init(card: AgentActionCard, onConfirm: @escaping ([AgentIntakeItem]) async -> Void) {
        self.card = card; self.onConfirm = onConfirm
        _editableItems = State(initialValue: card.safeItems)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label(card.isConfirmed ? "已记入并同步食物库" : "确认记入",
                      systemImage: card.isConfirmed ? "checkmark.circle.fill" : "fork.knife.circle.fill")
                    .font(.footnote.weight(.semibold)).foregroundStyle(card.isConfirmed ? POSTheme.goodText : POSTheme.accentText)
                Spacer()
                if let note = card.note, !note.isEmpty { Text(note).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
            }
            if let foods = card.foods, !foods.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(Array(foods.enumerated()), id: \.offset) { _, f in
                            let kcal = f.calories.flatMap { ($0.isFinite && $0 > 0 && $0 <= 99_999) ? "\(Int($0.rounded())) kcal" : nil }
                            let parts = [f.name, (f.portion ?? "").isEmpty ? nil : f.portion, kcal].compactMap { $0 }
                            Text(parts.joined(separator: " · ")).font(.caption2.weight(.medium)).foregroundStyle(.secondary)
                                .padding(.horizontal, 8).padding(.vertical, 4).background(POSTheme.fill, in: Capsule())
                        }
                    }
                }
            }
            ForEach(editableItems.indices, id: \.self) { idx in
                let item = editableItems[idx], kind = IntakeKind(rawValue: item.kind) ?? .protein
                HStack(spacing: 8) {
                    Image(systemName: kind.cardIcon).font(.caption.weight(.semibold)).foregroundStyle(.white)
                        .frame(width: 24, height: 24).background(kind.tint, in: RoundedRectangle(cornerRadius: 6, style: .continuous))
                    HStack(spacing: 5) {
                        Text(item.label).font(.subheadline).lineLimit(1)
                        Text(kind.title).font(.caption2.weight(.medium)).foregroundStyle(.secondary)
                            .padding(.horizontal, 6).padding(.vertical, 2).background(kind.tint.opacity(0.14), in: Capsule()).fixedSize()
                    }
                    Spacer(minLength: 4)
                    if !card.isConfirmed {
                        Button { editableItems[idx].amount = max(0, editableItems[idx].amount - kind.step) } label: {
                            Image(systemName: "minus.circle").foregroundStyle(.secondary)
                        }.buttonStyle(.plain)
                    }
                    Text("\(item.amount) \(kind.unit)").font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.semibold))
                        .contentTransition(.numericText()).frame(minWidth: 66, alignment: .trailing)
                    if !card.isConfirmed {
                        Button { editableItems[idx].amount += kind.step } label: {
                            Image(systemName: "plus.circle").foregroundStyle(POSTheme.accent)
                        }.buttonStyle(.plain)
                    }
                }
            }
            if !card.isConfirmed {
                POSAsyncButton(title: "记入", disabled: editableItems.allSatisfy { $0.amount <= 0 }) {
                    await onConfirm(editableItems)
                }
            }
        }
        .padding(14).posGlass(in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
    }
}

struct DecisionConfirmCardView: View {
    let card: AgentActionCard
    let onConfirm: () async -> Bool

    private var domainLabel: String {
        switch card.domain ?? "general" { case "body": "身体"; case "investing": "投资"; case "cashflow": "账单"; default: "通用" }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Label(card.isConfirmed ? "已记入决策账本" : "沉淀可证伪决策 · \(domainLabel)",
                      systemImage: card.isConfirmed ? "checkmark.circle.fill" : "bookmark.fill")
                    .font(.footnote.weight(.semibold)).foregroundStyle(card.isConfirmed ? POSTheme.goodText : POSTheme.accentText)
                Spacer()
                if let rd = card.review_date, !rd.isEmpty { Text("复盘 \(rd)").font(.caption).foregroundStyle(.secondary) }
            }
            if let t = card.title, !t.isEmpty { Text(t).font(.subheadline.weight(.semibold)) }
            if let d = card.decision, !d.isEmpty { Text(d).font(.footnote) }
            if let r = card.rationale, !r.isEmpty { Text("依据：\(r)").font(.caption).foregroundStyle(.secondary) }
            if let crits = card.falsification_criteria, !crits.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(Array(crits.prefix(3).enumerated()), id: \.offset) { _, c in
                        Text("• 证伪条件：\(c)").font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            if !card.isConfirmed { POSAsyncButton(title: "记入决策账本") { _ = await onConfirm() } }
        }
        .padding(14).posGlass(in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
    }
}

struct SubagentCardView: View {
    let card: AgentActionCard
    let onInspect: () -> Void
    let onCancel: () -> Void
    let onQuote: () -> Void
    let onAnswer: (String) async -> Bool

    var body: some View {
        let st = SubagentStatus(card.status ?? "queued")
        let detailLine: String = {
            if st.needsInput, let pq = card.pending_question, !pq.isEmpty { return pq }
            if st == .completed, let sum = card.summary, !sum.isEmpty { return sum }
            if (st == .failed || st == .cancelled), let err = card.error, !err.isEmpty { return err }
            if let txt = card.status_text, !txt.isEmpty { return txt }
            return card.goal ?? "正在后台独立执行…"
        }()

        VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 8) {
                if st.isLive { ProgressView().controlSize(.mini).tint(POSTheme.accent) }
                else { Image(systemName: st.icon).font(.footnote.weight(.semibold)).foregroundStyle(st.color) }
                Text(card.title ?? "后台子任务").font(.subheadline.weight(.semibold)).lineLimit(1)
                if card.backend == "herdr" {
                    Text("Herdr").font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
                        .padding(.horizontal, 6).padding(.vertical, 2).background(POSTheme.fill, in: Capsule())
                }
                Spacer()
                StatusPill(text: st == .unknown ? (card.status ?? st.label) : st.label, color: st.color)
            }
            Text(detailLine).font(.footnote).foregroundStyle(st.needsInput ? .primary : .secondary).lineLimit(3)
            if st.needsInput {
                POSInlineReplyBar(placeholder: "输入补充信息以继续…", onSubmit: onAnswer)
            }
            HStack(spacing: 10) {
                Button { POSHaptic.light(); onInspect() } label: {
                    Text("查看详情").font(.footnote.weight(.semibold)).padding(.horizontal, 12).padding(.vertical, 6)
                        .background(POSTheme.accent.opacity(0.14), in: Capsule()).foregroundStyle(POSTheme.accentText)
                }.buttonStyle(.plain)
                if st == .completed {
                    Button { POSHaptic.light(); onQuote() } label: {
                        Label("引用结论", systemImage: "quote.opening").font(.footnote.weight(.medium)).foregroundStyle(.secondary)
                            .padding(.horizontal, 8).padding(.vertical, 6)
                    }.buttonStyle(.plain)
                }
                if st.isLive || st.needsInput {
                    Button("停止") { POSHaptic.light(); onCancel() }
                        .font(.footnote.weight(.medium)).foregroundStyle(POSTheme.alertText).padding(.horizontal, 8).padding(.vertical, 6).buttonStyle(.plain)
                }
                Spacer()
                if let ms = card.duration_ms, ms >= 1000 {
                    Text(String(format: "%.1fs", Double(ms) / 1000.0)).font(.system(.caption2, design: .rounded).monospacedDigit()).foregroundStyle(.tertiary)
                }
            }
        }
        .padding(14).background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
        .accessibilityElement(children: .contain).accessibilityIdentifier("chat.subagentCard")
    }
}

// MARK: - Searchable Model Sheet & Chat History Sheet

struct AssistantModelSheet: View {
    private var store = AgentChatStore.shared
    @Environment(\.dismiss) private var dismiss

    @State private var pickedHarness = "agy"
    @State private var query = ""
    @State private var customModelText = ""
    @State private var showCustomAlert = false

    private var harnessInfo: HarnessItemInfo? { store.availableHarnesses.first(where: { $0.id == pickedHarness }) }
    private var activeModel: String { pickedHarness == store.selectedHarness ? store.effectiveModelID : (harnessInfo?.model ?? "") }
    private var activeEffort: String { pickedHarness == store.selectedHarness ? store.effectiveEffort : (harnessInfo?.effort ?? "") }

    private var filteredModels: [AgentModelOption] {
        let all = harnessInfo?.models ?? [], q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        return q.isEmpty ? all : all.filter { $0.displayName.localizedCaseInsensitiveContains(q) || $0.id.localizedCaseInsensitiveContains(q) }
    }

    var body: some View {
        POSSheet(title: "选择模型") {
            Button { Task { await store.loadConfig(force: true) } } label: { Image(systemName: "arrow.clockwise") }
                .disabled(store.isLoadingConfig).accessibilityLabel("刷新模型目录")
        } content: {
            List {
                Section {
                    Picker("引擎", selection: $pickedHarness) { ForEach(store.availableHarnesses) { Text($0.name).tag($0.id) } }
                        .pickerStyle(.segmented).listRowBackground(Color.clear).listRowInsets(EdgeInsets(top: 4, leading: 0, bottom: 4, trailing: 0))
                }
                if !store.modelBakesEffort(activeModel, harness: pickedHarness), let efforts = harnessInfo?.effort_options, efforts.count > 1 {
                    Section {
                        Picker("思考档位", selection: Binding(
                            get: { activeEffort },
                            set: { POSHaptic.selection(); store.selectRuntime(harness: pickedHarness, model: activeModel, effort: $0, saveAsDefault: true) }
                        )) { ForEach(efforts, id: \.self) { Text($0.isEmpty ? "默认" : $0.uppercased()).tag($0) } }
                    }
                }
                Section {
                    if query.isEmpty { POSCheckRow(title: "默认模型", selected: activeModel.isEmpty) { chooseModel("") } }
                    ForEach(filteredModels) { m in
                        POSCheckRow(title: m.displayName, subtitle: m.displayName == m.id ? nil : m.id, selected: activeModel == m.id) { chooseModel(m.id) }
                    }
                    Button { customModelText = activeModel; showCustomAlert = true } label: {
                        Label("输入自定义模型 ID…", systemImage: "keyboard").font(.subheadline).foregroundStyle(POSTheme.accentText)
                    }
                } header: {
                    HStack { Text("可用模型"); Spacer(); if store.isLoadingConfig { ProgressView().controlSize(.mini) } }.textCase(nil)
                }
            }
            .posInsetGroupedList()
            .posSearchable(text: $query, prompt: "搜索模型")
            .onAppear { pickedHarness = store.selectedHarness }
            .alert("自定义模型 ID", isPresented: $showCustomAlert) {
                TextField("例如 gemini-4-neon-high", text: $customModelText).posNoAutocapitalization().autocorrectionDisabled()
                Button("取消", role: .cancel) {}
                Button("使用") { chooseModel(customModelText.trimmingCharacters(in: .whitespacesAndNewlines)) }
            }
        }
    }

    private func chooseModel(_ id: String) {
        POSHaptic.selection(); store.selectRuntime(harness: pickedHarness, model: id, saveAsDefault: true); dismiss()
    }
}

struct ChatHistorySheet: View {
    private var store = AgentChatStore.shared
    @Environment(\.dismiss) private var dismiss
    let onOpenSystem: () -> Void
    let onOpenSubagents: () -> Void
    @State private var query = ""

    private var filteredLegacy: [AgentThreadSummary] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines), list = store.legacyThreads
        return q.isEmpty ? list : list.filter { $0.title.localizedCaseInsensitiveContains(q) || ($0.preview ?? "").localizedCaseInsensitiveContains(q) }
    }

    var body: some View {
        let meta = store.contextMeta
        POSSheet(title: "对话记录") {
            Button { POSHaptic.light(); onOpenSystem() } label: { Image(systemName: "gearshape") }.accessibilityLabel("系统与连接设置")
            Button { POSHaptic.light(); onOpenSubagents() } label: { Image(systemName: "square.stack.3d.up") }
                .accessibilityLabel("后台子任务").accessibilityIdentifier("chat.historySubagentsButton")
        } content: {
            List {
                Section("唯一主会话") {
                    Button {
                        POSHaptic.light()
                        Task { if !store.isViewingMainThread { await store.loadMainThread() }; dismiss() }
                    } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 10) {
                                VStack(alignment: .leading, spacing: 3) {
                                    HStack(spacing: 6) {
                                        if store.isStreaming && store.isViewingMainThread { POSDot(color: POSTheme.accent, size: 7) }
                                        Text(AgentChatStore.mainThreadTitle).font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
                                    }
                                    Text("第 \(meta?.epochNumber ?? 1) 窗口 · 估算水位 \(String(format: "%.1f", meta?.usagePercent ?? 0))% · 归档 \(meta?.archivedTotal ?? 0) 条")
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                                Spacer()
                                if store.isViewingMainThread { Image(systemName: "checkmark").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accent) }
                            }
                            if let summary = meta?.rollingSummaryText, !summary.isEmpty {
                                Text(summary).font(.caption).foregroundStyle(.secondary).lineLimit(3)
                            }
                        }.padding(.vertical, 2)
                    }.accessibilityIdentifier("history.mainRow")
                }

                Section("历史归档（只读回看）") {
                    if filteredLegacy.isEmpty {
                        Text(query.isEmpty ? "暂无旧多会话归档。后续对话将在唯一主会话中按日无损归档。" : "无匹配的历史归档")
                            .font(.footnote).foregroundStyle(.secondary)
                    } else {
                        ForEach(filteredLegacy) { item in
                            Button { POSHaptic.light(); Task { await store.openThread(item.id); dismiss() } } label: {
                                HStack(spacing: 10) {
                                    VStack(alignment: .leading, spacing: 3) {
                                        HStack(spacing: 6) {
                                            Text(item.title).font(.subheadline.weight(item.id == store.activeThreadID ? .semibold : .regular))
                                                .foregroundStyle(.primary).lineLimit(1)
                                            StatusPill(text: "只读", color: .secondary)
                                        }
                                        if let p = item.preview, !p.isEmpty { Text(p).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
                                    }
                                    Spacer()
                                    if item.id == store.activeThreadID { Image(systemName: "checkmark").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accent) }
                                }
                            }
                            .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                                Button(role: .destructive) { Task { await store.deleteThread(item.id) } } label: { Label("删除", systemImage: "trash") }
                            }
                        }
                    }
                }
            }
            .posInsetGroupedList()
            .posSearchable(text: $query, prompt: "搜索历史归档")
            .task { await store.loadThreads() }
        }
    }
}

// MARK: - Subagents Sheet (O(delta) Live Stream Inspector)

struct SubagentsSheet: View {
    private var store = AgentChatStore.shared
    @Environment(\.dismiss) private var dismiss
    let onQuoteSubagent: (String, String) -> Void

    @State private var newTitle = ""
    @State private var newGoal = ""
    @State private var newPermission = "read_only"

    var body: some View {
        POSSheet(title: store.inspectedSubagent?.title ?? "后台子 Agent 与 A2A", onDone: { store.closeSubagentDetail() }) {
            if store.inspectedSubagent != nil {
                Button { store.closeSubagentDetail() } label: { Label("列表", systemImage: "chevron.left") }
            }
        } content: {
            Group {
                if let detail = store.inspectedSubagent { subagentDetailContent(detail) }
                else { subagentsListContent }
            }
            .background(POSTheme.canvas)
            .task {
                async let _ = store.loadSubagents(notifyCompletion: false)
                async let _ = store.loadA2ASessions()
            }
        }
    }

    private var subagentsListContent: some View {
        let trimmedGoal = newGoal.trimmingCharacters(in: .whitespacesAndNewlines)
        return List {
            Section {
                TextField("任务标题（可选）", text: $newTitle).font(.subheadline).accessibilityIdentifier("subagent.titleInput")
                TextField("输入长程任务目标（不阻塞主会话）…", text: $newGoal, axis: .vertical).lineLimit(2...5)
                    .font(.subheadline).accessibilityIdentifier("subagent.goalInput")
                Picker("执行权限", selection: $newPermission) {
                    Text("严格只读").tag("read_only"); Text("允许修改工作区").tag("workspace_write")
                }.font(.subheadline)
                POSAsyncButton(title: "立即派发后台子 Agent", systemImage: "paperplane.fill", disabled: trimmedGoal.isEmpty) {
                    let g = trimmedGoal, t = newTitle, p = newPermission
                    newTitle = ""; newGoal = ""
                    if let created = await store.spawnSubagent(goal: g, title: t, permissionMode: p) {
                        await store.openSubagentDetail(created.id)
                    }
                }.accessibilityIdentifier("subagent.spawnButton")
            } header: {
                HStack {
                    Text("派发新后台任务"); Spacer()
                    if store.herdrStatus?.available == true { Text("Herdr 在线").font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.goodText) }
                }.textCase(nil)
            }

            if !store.a2aSessions.isEmpty {
                Section {
                    ForEach(store.a2aSessions.prefix(8)) { sess in
                        Button { store.quoteSession(sess); dismiss() } label: {
                            HStack(spacing: 10) {
                                Text(sess.kindLabel).font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                                    .padding(.horizontal, 6).padding(.vertical, 2).background(POSTheme.accent.opacity(0.14), in: Capsule())
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(sess.displayTitle).font(.subheadline.weight(.medium)).foregroundStyle(.primary).lineLimit(1)
                                    Text(sess.metaSubtitle).font(.caption2).foregroundStyle(.secondary)
                                }
                                Spacer()
                                Text("@ 引用").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                            }
                        }
                    }
                } header: { Text("可协作会话（Herdr / 对话）").textCase(nil) }
            }

            Section {
                if store.subagents.isEmpty {
                    Text("还没有后台子任务。遇到耗时调研或全面复盘，直接派发给子 Agent 在后台跑即可。").font(.footnote).foregroundStyle(.secondary)
                } else {
                    ForEach(store.subagents) { item in
                        Button { POSHaptic.light(); Task { await store.openSubagentDetail(item.id) } } label: {
                            VStack(alignment: .leading, spacing: 5) {
                                HStack {
                                    if item.isLive { ProgressView().controlSize(.mini).tint(POSTheme.accent) }
                                    Text(item.title).font(.subheadline.weight(.semibold)).foregroundStyle(.primary).lineLimit(1)
                                    Spacer()
                                    StatusPill(text: item.statusDisplayLabel, color: item.statusValue.color)
                                }
                                let sub = item.status == "completed" ? (item.summary ?? item.goal ?? "") : (item.status_text ?? item.goal ?? "")
                                if !sub.isEmpty { Text(sub).font(.caption).foregroundStyle(.secondary).lineLimit(2) }
                            }.padding(.vertical, 2)
                        }
                        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                            if item.isLive {
                                Button(role: .destructive) { Task { await store.cancelSubagent(item.id) } } label: { Label("停止", systemImage: "stop.fill") }
                            } else {
                                Button(role: .destructive) { Task { await store.deleteSubagent(item.id) } } label: { Label("删除", systemImage: "trash") }
                            }
                        }
                    }
                }
            } header: { Text("全部子任务（\(store.subagents.count)）").textCase(nil) }
        }
        .posInsetGroupedList()
    }

    private func subagentDetailContent(_ detail: AgentSubagent) -> some View {
        let isStreamingThis = detail.isLive && store.subagentLive.messageID == detail.id
        let liveSteps = isStreamingThis ? store.subagentLive.steps : (detail.steps ?? [])
        let liveText = isStreamingThis ? store.subagentLive.content : (detail.output ?? "")

        return ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 8) {
                    StatusPill(text: detail.statusDisplayLabel, color: detail.statusValue.color)
                    if detail.backend == "herdr" {
                        Text("Herdr\(detail.herdr_pane_id.map { " · \($0)" } ?? "")")
                            .font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
                            .padding(.horizontal, 6).padding(.vertical, 2).background(POSTheme.fill, in: Capsule())
                    }
                    if let h = detail.harness { Text(h).font(.caption).foregroundStyle(.secondary) }
                    if let ms = detail.duration_ms, ms >= 1000 {
                        Text(String(format: "%.1fs", Double(ms) / 1000.0)).font(.system(.caption, design: .rounded).monospacedDigit()).foregroundStyle(.secondary)
                    }
                    Spacer()
                }

                if detail.needsInput {
                    POSCard(padding: 12) {
                        VStack(alignment: .leading, spacing: 8) {
                            Label("任务等待你的补充输入", systemImage: "questionmark.circle.fill").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.cautionText)
                            Text(detail.pending_question ?? detail.summary ?? "请补充更多信息后继续").font(.subheadline)
                            POSInlineReplyBar(placeholder: "输入回答以恢复执行…", buttonTitle: "提交") { ans in
                                await store.answerSubagent(id: detail.id, taskID: detail.a2a_task_id, answer: ans)
                            }
                        }
                    }
                }

                if let goal = detail.goal, !goal.isEmpty {
                    POSCard(padding: 12) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("任务目标").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                            Text(goal).font(.subheadline)
                        }
                    }
                }

                HStack(spacing: 10) {
                    if detail.isLive {
                        POSTintedPillButton(title: "停止任务", systemImage: "stop.fill", tint: POSTheme.alert) {
                            Task { await store.cancelSubagent(detail.id) }
                        }
                    }
                    if !liveText.isEmpty {
                        POSTintedPillButton(title: "引用结论回主对话", systemImage: "quote.opening", tint: POSTheme.accent, prominent: true) {
                            let snippet = (detail.summary?.isEmpty == false) ? detail.summary! : String(liveText.prefix(500))
                            onQuoteSubagent(detail.title, snippet)
                        }.accessibilityIdentifier("subagent.quoteResultButton")
                    }
                }

                if detail.isLive || !liveSteps.isEmpty {
                    WorkStepsView(steps: liveSteps, isPending: detail.isLive, hasContent: !liveText.isEmpty,
                                  statusText: isStreamingThis ? store.subagentLive.statusText : (detail.status_text ?? "正在后台执行…"),
                                  startedAt: nil, durationMs: detail.duration_ms)
                }

                if !liveText.isEmpty {
                    POSCard(padding: 14) {
                        if isStreamingThis {
                            LiveMarkdownBlocksView(live: store.subagentLive) { onQuoteSubagent(detail.title, $0) }
                        } else {
                            MarkdownBlocksView(markdown: liveText, chatReadingScale: true) { onQuoteSubagent(detail.title, $0) }
                        }
                    }
                }

                if let err = detail.error, !err.isEmpty {
                    Text(err).font(.footnote).foregroundStyle(POSTheme.alertText).padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(POSTheme.alert.opacity(0.1), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
            }.padding(POSSpace.l)
        }
    }
}

// MARK: - Quote Selection, Session Insights, Usage Detail & Camera Sheets

struct QuoteSelectionSheet: View {
    let message: AgentChatMessage
    let onSelectQuote: (String) -> Void
    @State private var mode = 0
    @State private var draggedSelection = ""

    private var segments: [String] {
        let segs = MarkdownBlocksView.extractQuoteSegments(from: message.content)
        return segs.isEmpty ? [message.content] : segs
    }

    private var fullAttributed: NSAttributedString {
        let p = NSMutableParagraphStyle(); p.lineSpacing = 5
        return NSAttributedString(string: message.content, attributes: [
            .font: POSFont.posPreferredBody, .foregroundColor: POSColor.posLabel, .paragraphStyle: p,
        ])
    }

    var body: some View {
        POSSheet(title: "选择引用片段", doneLabel: "取消") {
            Button("引用全文") { onSelectQuote(message.content) }
        } content: {
            VStack(spacing: 12) {
                Picker("引用方式", selection: $mode) { Text("按段点选").tag(0); Text("自由划选").tag(1) }
                    .pickerStyle(.segmented).padding(.horizontal, POSSpace.l).padding(.top, POSSpace.s)

                if mode == 0 {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("点按任意段落立即引用回复；如需精确到词句，切到「自由划选」或在对话中直接长按拖选。")
                                .font(.caption).foregroundStyle(.secondary).padding(.horizontal, 2)
                            ForEach(Array(segments.enumerated()), id: \.offset) { idx, seg in
                                Button { POSHaptic.selection(); onSelectQuote(seg) } label: {
                                    HStack(alignment: .top, spacing: 10) {
                                        RoundedRectangle(cornerRadius: 2).fill(POSTheme.accent.opacity(0.75)).frame(width: 3)
                                        Text(MarkdownRenderCache.shared.inline(seg)).font(.subheadline).foregroundStyle(.primary)
                                            .multilineTextAlignment(.leading).frame(maxWidth: .infinity, alignment: .leading)
                                        Image(systemName: "quote.opening").font(.caption).foregroundStyle(POSTheme.accent).padding(.top, 2)
                                    }
                                    .padding(12).background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                                }.buttonStyle(.plain).accessibilityIdentifier("quote.segment.\(idx)")
                            }
                        }.padding(.horizontal, POSSpace.l).padding(.bottom, POSSpace.l)
                    }
                } else {
                    VStack(spacing: 12) {
                        Text("长按下方文字拖动蓝色选择柄选中任意词句，点菜单「引用回复」或底部按钮确认。")
                            .font(.caption).foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, POSSpace.l)
                        SelectableQuoteTextView(attributedText: fullAttributed, onQuote: onSelectQuote, onSelectionChange: { draggedSelection = $0 })
                            .background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                            .padding(.horizontal, POSSpace.l)
                        Button { onSelectQuote(draggedSelection.isEmpty ? message.content : draggedSelection) } label: {
                            HStack {
                                Spacer()
                                Label(draggedSelection.isEmpty ? "引用全文" : "引用选中内容（\(draggedSelection.count) 字）", systemImage: "quote.opening")
                                    .font(.subheadline.weight(.semibold))
                                Spacer()
                            }.padding(.vertical, 12).background(POSTheme.accent, in: RoundedRectangle(cornerRadius: 12, style: .continuous)).foregroundStyle(.white)
                        }
                        .buttonStyle(POSScaleButtonStyle()).padding(.horizontal, POSSpace.l).padding(.bottom, POSSpace.m)
                        .accessibilityIdentifier("quote.confirmDragButton")
                    }
                }
            }.background(POSTheme.canvas)
        }
    }
}

struct SessionInsightsSheet: View {
    var onOpenMemory: (() -> Void)? = nil
    private var store = AgentChatStore.shared
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let stats = store.sessionTokenStats, meta = store.contextMeta
        let usagePct = meta?.usagePercent ?? Double(stats.usedPercent), watermark = meta?.watermarkPercent ?? 75
        let warns = meta?.warns ?? stats.warns, summaryText = meta?.rollingSummaryText ?? ""

        POSSheet(title: "主会话上下文") {
            List {
                Section("主会话上下文") {
                    LabeledContent("当前窗口", value: "第 \(meta?.epochNumber ?? 1) 窗口 · \(meta?.epochTurnsCount ?? stats.turns) 轮")
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text("估算水位").font(.subheadline); Spacer()
                            Text("\(String(format: "%.1f", usagePct))% / 自动线 \(watermark)%")
                                .font(.subheadline.monospacedDigit().weight(.semibold)).foregroundStyle(warns ? POSTheme.cautionText : .secondary)
                        }
                        ProgressView(value: min(1.0, max(0.0, usagePct / Double(max(1, watermark))))).tint(warns ? POSTheme.caution : POSTheme.accent)
                    }.padding(.vertical, 2)
                    let arch = meta?.archivedTotal ?? 0, comps = meta?.compactionsTotal ?? 0
                    LabeledContent("历史归档", value: comps > 0 ? "\(arch) 条 · 整理 \(comps) 次" : "\(arch) 条")
                    if store.isViewingMainThread {
                        Button { POSHaptic.light(); Task { await store.compactContext(); dismiss() } } label: {
                            HStack {
                                Spacer()
                                if store.isCompacting { ProgressView().controlSize(.small); Text("正在整理上下文…") }
                                else { Label("立即整理上下文", systemImage: "rectangle.compress.vertical").fontWeight(.semibold) }
                                Spacer()
                            }
                        }.disabled(store.isStreaming || store.isCompacting).accessibilityIdentifier("insights.compactButton")

                        Button { POSHaptic.light(); Task { await store.startNewMainChat(carrySummary: true); dismiss() } } label: {
                            HStack {
                                Spacer()
                                if store.isStartingNewMainChat { ProgressView().controlSize(.small); Text("正在开启新主对话…") }
                                else { Label("新开主对话（携带摘要）", systemImage: "sparkles.rectangle.stack").fontWeight(.medium) }
                                Spacer()
                            }
                        }.disabled(store.isStreaming || store.isStartingNewMainChat || store.isCompacting).accessibilityIdentifier("insights.newMainChatButton")

                        if let openMem = onOpenMemory {
                            Button { POSHaptic.selection(); openMem() } label: {
                                HStack {
                                    Label("管理长期记忆与偏好", systemImage: "brain.head.profile").foregroundStyle(.primary)
                                    Spacer()
                                    if store.memorySummary?.pending_draft?.status == "pending" { StatusPill(text: "有新候选", color: POSTheme.accent) }
                                    Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(.tertiary)
                                }
                            }.accessibilityIdentifier("insights.memoryButton")
                        }
                    }
                }
                Section("最近按需挂载意图") {
                    let labels = meta?.intentLabels ?? []
                    if labels.isEmpty { Text("日常对话（零额外协议）").font(.subheadline).foregroundStyle(.secondary) }
                    else {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 6) { ForEach(labels, id: \.self) { StatusPill(text: $0, color: POSTheme.accent) } }.padding(.vertical, 2)
                        }
                    }
                }
                Section("滚动记忆摘要") {
                    POSDisclosureBlock(summaryText.isEmpty ? "暂无滚动摘要" : "查看脱敏滚动记忆", initiallyExpanded: true) {
                        Text(summaryText.isEmpty ? "达到自动水位、长时静默或点击整理上下文后，这里会沉淀脱敏的滚动记忆摘要。" : summaryText)
                            .font(.footnote).foregroundStyle(summaryText.isEmpty ? .secondary : .primary).fixedSize(horizontal: false, vertical: true)
                    }
                }
                Section("引擎与用量") {
                    LabeledContent("当前引擎", value: store.currentHarnessInfo?.name ?? store.selectedHarness)
                    LabeledContent("当前模型", value: store.activeModelPillTitle)
                    if stats.totalTokens > 0 { LabeledContent("累计 Token", value: PersonaChatFormat.compactTokens(stats.totalTokens)) }
                    if stats.inputTokens > 0 { LabeledContent("输入", value: PersonaChatFormat.compactTokens(stats.inputTokens)) }
                    if stats.outputTokens > 0 { LabeledContent("输出", value: PersonaChatFormat.compactTokens(stats.outputTokens)) }
                    if stats.thinkingTokens > 0 { LabeledContent("思考", value: PersonaChatFormat.compactTokens(stats.thinkingTokens)) }
                    if stats.avgDurationMs > 0 { LabeledContent("平均响应", value: PersonaChatFormat.shortDuration(stats.avgDurationMs)) }
                }
            }.posInsetGroupedList()
        }
    }
}

struct ReplyUsageDetailSheet: View {
    let message: AgentChatMessage
    let store: AgentChatStore

    var body: some View {
        POSSheet(title: "回复详情") {
            List {
                Section("本轮回复用量") {
                    LabeledContent("模型", value: store.friendlyModelDisplayName(harnessID: message.harness, rawModelID: message.model))
                    if let ms = message.duration_ms, ms > 0 { LabeledContent("耗时", value: PersonaChatFormat.shortDuration(ms)) }
                    if let u = message.usage {
                        let total = (u.input_tokens ?? 0) + (u.output_tokens ?? 0) + (u.thinking_tokens ?? 0)
                        if total > 0 { LabeledContent("总计 Token", value: PersonaChatFormat.compactTokens(total)) }
                        if let i = u.input_tokens, i > 0 { LabeledContent("输入 Token", value: PersonaChatFormat.compactTokens(i)) }
                        if let o = u.output_tokens, o > 0 { LabeledContent("输出 Token", value: PersonaChatFormat.compactTokens(o)) }
                        if let t = u.thinking_tokens, t > 0 { LabeledContent("思考 Token", value: PersonaChatFormat.compactTokens(t)) }
                    }
                    if let steps = message.steps, !steps.isEmpty { LabeledContent("调用步骤", value: "\(steps.count) 步") }
                }
            }.posInsetGroupedList()
        }
    }
}

struct PreviewImageBox: Identifiable { let id = UUID(); let image: POSImage }

#if os(iOS)
struct CameraPickerView: UIViewControllerRepresentable {
    let onFinish: (POSImage?) -> Void
    @Environment(\.dismiss) private var dismiss

    func makeCoordinator() -> Coordinator { Coordinator(self) }
    func makeUIViewController(context: Context) -> UIImagePickerController {
        let p = UIImagePickerController(); p.sourceType = .camera; p.delegate = context.coordinator; return p
    }
    func updateUIViewController(_ uiViewController: UIImagePickerController, context: Context) {}

    final class Coordinator: NSObject, UINavigationControllerDelegate, UIImagePickerControllerDelegate {
        let parent: CameraPickerView
        init(_ parent: CameraPickerView) { self.parent = parent }
        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            parent.onFinish(info[.originalImage] as? POSImage); parent.dismiss()
        }
        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { parent.onFinish(nil); parent.dismiss() }
    }
}
#endif
