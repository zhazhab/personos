import SwiftUI

/// Persona One-Memory Manager: review/confirm `memory_dream` drafts, edit local `preferences.md`,
/// and inspect recent task outcome learnings & active decisions.
struct MemoryManageSheet: View {
    private var store = AgentChatStore.shared

    @State private var draftPrefs = ""
    @State private var didSeedEditor = false
    @State private var inlineError: String?

    private var serverPrefs: String { store.memorySummary?.preferences_text ?? "" }
    private var hasUnsavedChanges: Bool {
        didSeedEditor && draftPrefs.trimmingCharacters(in: .whitespacesAndNewlines) != serverPrefs.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        POSSheet(title: "长期记忆与偏好") {
            if store.isLoadingMemory { ProgressView().controlSize(.small) }
        } content: {
            List {
                if let err = inlineError, !err.isEmpty {
                    Section {
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(POSTheme.alert).padding(.top, 2)
                            Text(err).font(.footnote).foregroundStyle(POSTheme.alertText).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }

                Section {
                    if let draft = store.memorySummary?.pending_draft, draft.status == "pending" {
                        pendingDreamCard(draft)
                    } else {
                        dreamEmptyCard
                    }
                } header: { Text("自动记忆沉淀（Memory Dream）").textCase(nil) }

                preferencesSection
                outcomesSection
                decisionsSection

                if let profile = store.memorySummary?.user_profile_preview, !profile.isEmpty {
                    Section {
                        POSDisclosureBlock("查看静态个人档案（profile/USER.md · 只读）") {
                            Text(profile).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }
            .posInsetGroupedList()
            .task {
                await store.loadMemory()
                syncEditorFromServer(force: !didSeedEditor)
            }
            .onChange(of: store.memorySummary?.preferences_text) { _, _ in
                if !hasUnsavedChanges { syncEditorFromServer(force: true) }
            }
        }
    }

    private var dreamEmptyCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("系统会在主会话空闲时自动从近期对话提炼长期偏好候选，不会静默改动你的偏好文件。")
                .font(.footnote).foregroundStyle(.secondary)
            Button {
                inlineError = nil
                Task {
                    inlineError = await store.triggerMemoryDream(offline: true, force: false)
                    syncEditorFromServer(force: false)
                }
            } label: {
                HStack(spacing: 6) {
                    if store.isRunningDream { ProgressView().controlSize(.mini) } else { Image(systemName: "sparkles") }
                    Text(store.isRunningDream ? "正在整理…" : "立即整理记忆").fontWeight(.semibold)
                }
                .font(.subheadline).padding(.horizontal, 14).padding(.vertical, 8)
                .background(POSTheme.accent.opacity(0.12), in: Capsule()).foregroundStyle(POSTheme.accentText)
            }
            .buttonStyle(.plain)
            .disabled(store.isRunningDream || store.isSavingMemory)
            .accessibilityIdentifier("memory.runDreamButton")
        }
        .padding(.vertical, 4)
    }

    private var preferencesSection: some View {
        let bytes = draftPrefs.utf8.count
        return Section {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("每次主会话自动挂载的长期偏好").font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Text("\(bytes) / 4000 B").font(.system(.caption2, design: .rounded).monospacedDigit())
                        .foregroundStyle(bytes > 3800 ? POSTheme.cautionText : .secondary)
                }
                TextEditor(text: $draftPrefs)
                    .font(.subheadline).frame(minHeight: 140, maxHeight: 240).scrollContentBackground(.hidden)
                    .padding(8).background(POSTheme.nestedSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(POSTheme.hairline, lineWidth: 1))
                    .accessibilityIdentifier("memory.preferencesEditor")
                HStack {
                    Text("严禁写入精确金额、持仓股数、成交价或密钥").font(.caption2).foregroundStyle(.tertiary)
                    Spacer()
                    Button {
                        inlineError = nil
                        Task {
                            let err = await store.savePreferences(draftPrefs)
                            inlineError = err
                            if err == nil { syncEditorFromServer(force: true) }
                        }
                    } label: {
                        Group {
                            if store.isSavingMemory { ProgressView().controlSize(.mini).tint(.white) }
                            else { Text("保存偏好").font(.subheadline.weight(.semibold)) }
                        }
                        .padding(.horizontal, 14).padding(.vertical, 7)
                        .background(hasUnsavedChanges ? POSTheme.accent : POSTheme.fill, in: Capsule())
                        .foregroundStyle(hasUnsavedChanges ? .white : .secondary)
                    }
                    .buttonStyle(.plain)
                    .disabled(!hasUnsavedChanges || store.isSavingMemory)
                    .accessibilityIdentifier("memory.savePreferencesButton")
                }
            }
            .padding(.vertical, 4)
        } header: { Text("长期偏好（preferences.md）").textCase(nil) }
    }

    @ViewBuilder
    private var outcomesSection: some View {
        if let outcomes = store.memorySummary?.recent_outcomes, !outcomes.isEmpty {
            Section {
                ForEach(outcomes.prefix(8)) { item in
                    VStack(alignment: .leading, spacing: 5) {
                        HStack(spacing: 6) {
                            outcomeBadge(item.status)
                            Text(item.title).font(.subheadline.weight(.semibold)).lineLimit(1)
                            Spacer(minLength: 4)
                            if let ms = item.duration_ms, ms >= 1000 {
                                Text(PersonaChatFormat.shortDuration(ms))
                                    .font(.system(.caption2, design: .rounded).monospacedDigit()).foregroundStyle(.tertiary)
                            }
                        }
                        if let did = item.did, !did.isEmpty { Text(did).font(.caption).foregroundStyle(.secondary).lineLimit(3) }
                        if let ver = item.verified, !ver.isEmpty { Text("验证：\(ver)").font(.caption2).foregroundStyle(POSTheme.goodText).lineLimit(2) }
                        if let arts = item.artifacts, !arts.isEmpty {
                            Text("产物：\(arts.joined(separator: " · "))").font(.caption2.monospaced()).foregroundStyle(.tertiary).lineLimit(1)
                        }
                    }.padding(.vertical, 3)
                }
            } header: { Text("近期后台任务经验（自动复用）").textCase(nil) }
        }
    }

    @ViewBuilder
    private var decisionsSection: some View {
        if let decs = store.memorySummary?.decisions?.filter({ $0.status == "active" }), !decs.isEmpty {
            Section {
                ForEach(decs.prefix(6)) { dec in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            if dec.is_due == true { StatusPill(text: "待复盘", color: POSTheme.caution) }
                            Text(dec.title).font(.subheadline.weight(.semibold)).lineLimit(1)
                            Spacer()
                            if let rd = dec.review_date, !rd.isEmpty {
                                Text(rd).font(.caption2.monospacedDigit()).foregroundStyle(.tertiary)
                            }
                        }
                        Text(dec.decision).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                    }.padding(.vertical, 2)
                }
            } header: { Text("进行中可证伪决策（\(decs.count)）").textCase(nil) }
        }
    }

    private func pendingDreamCard(_ draft: AgentMemoryDraft) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Image(systemName: "sparkles").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accent)
                Text("发现新的偏好候选").font(.subheadline.weight(.semibold))
                Spacer()
                if let cnt = draft.evidence_count, cnt > 0 { Text("基于 \(cnt) 条对话").font(.caption2).foregroundStyle(.secondary) }
            }
            if let highlights = draft.highlights, !highlights.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(highlights, id: \.self) { h in
                        HStack(alignment: .top, spacing: 6) {
                            Text("•").foregroundStyle(POSTheme.accent)
                            Text(h).font(.footnote).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            } else {
                Text(draft.proposed_body).font(.footnote).foregroundStyle(.secondary).lineLimit(5)
            }
            if let diff = draft.diff_preview, !diff.isEmpty {
                POSDisclosureBlock("查看变更对比") {
                    Text(diff).font(.system(.caption2, design: .monospaced)).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(8)
                        .background(POSTheme.nestedSurface, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
            }
            HStack(spacing: 10) {
                Button {
                    inlineError = nil
                    Task {
                        let err = await store.confirmMemoryDream(draftID: draft.draft_id)
                        inlineError = err
                        if err == nil { syncEditorFromServer(force: true) }
                    }
                } label: {
                    Text("采纳写入").font(.subheadline.weight(.semibold)).padding(.horizontal, 14).padding(.vertical, 8)
                        .background(POSTheme.accent, in: Capsule()).foregroundStyle(.white)
                }
                .buttonStyle(.plain).disabled(store.isSavingMemory).accessibilityIdentifier("memory.confirmDreamButton")

                Button {
                    inlineError = nil
                    Task { await store.discardMemoryDream(draftID: draft.draft_id) }
                } label: {
                    Text("忽略").font(.subheadline.weight(.medium)).padding(.horizontal, 14).padding(.vertical, 8)
                        .background(POSTheme.fill, in: Capsule()).foregroundStyle(.secondary)
                }
                .buttonStyle(.plain).disabled(store.isSavingMemory).accessibilityIdentifier("memory.discardDreamButton")
            }
        }.padding(.vertical, 4)
    }

    private func syncEditorFromServer(force: Bool) {
        guard store.memorySummary != nil, force || !didSeedEditor else { return }
        draftPrefs = serverPrefs; didSeedEditor = true
    }

    private func outcomeBadge(_ status: String) -> some View {
        let (label, color): (String, Color) = switch status {
        case "done": ("已完成", POSTheme.good)
        case "stopped": ("已停止", .secondary)
        case "interrupted": ("已中断", POSTheme.caution)
        default: ("失败", POSTheme.alert)
        }
        return StatusPill(text: label, color: color)
    }
}
