import SwiftUI

struct RoutineDraftConfirmPrompt: Identifiable {
    let id = UUID()
    let routineId: String
    let runId: String?
    let action: String
    let title: String
    let message: String
    let buttonTitle: String
    let isDestructive: Bool

    static func forConfirm(routineId: String, runId: String?, confirmation: RoutineConfirmationMeta?) -> RoutineDraftConfirmPrompt {
        let changes = (confirmation?.xunji_changes ?? []).prefix(8)
        let preview = changes.isEmpty
            ? "确认后将按草稿同步更新训记模版。"
            : "将同步以下训记模版改动：\n• " + changes.joined(separator: "\n• ")
        return RoutineDraftConfirmPrompt(
            routineId: routineId,
            runId: runId,
            action: "confirm",
            title: "确认并同步到训记？",
            message: preview,
            buttonTitle: "确认并同步",
            isDestructive: false
        )
    }

    static func forDismiss(routineId: String, runId: String?) -> RoutineDraftConfirmPrompt {
        RoutineDraftConfirmPrompt(
            routineId: routineId,
            runId: runId,
            action: "dismiss",
            title: "忽略本次计划草稿？",
            message: "忽略后将清除待办提醒，不会写回训记或外部平台。",
            buttonTitle: "忽略草稿",
            isDestructive: true
        )
    }
}

private struct SelectedRoutineID: Identifiable {
    let id: String
}

private enum RoutineFormatting {
    private static let zhWeekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"]

    static func shortNextRun(_ iso: String?, now: Date = Date()) -> String {
        guard let date = POSDates.parseISO(iso) else { return "仅手动运行" }
        let cal = Calendar.current
        let dayDiff = cal.dateComponents([.day], from: cal.startOfDay(for: now), to: cal.startOfDay(for: date)).day ?? 0
        let hm = POSDates.hourMinute.string(from: date)
        if dayDiff == 0 { return "今天 \(hm)" }
        if dayDiff == 1 { return "明天 \(hm)" }
        let wdIdx = max(0, min(6, cal.component(.weekday, from: date) - 1))
        if dayDiff > 1 && dayDiff < 7 { return "\(zhWeekdays[wdIdx]) \(hm)" }
        let md = String(POSDates.monthDayTime.string(from: date).prefix(5))
        return "\(md) \(hm)"
    }

    static func shortCadence(_ routine: RoutineBrief) -> String {
        let kind = (routine.schedule?.kind ?? routine.schedule?.type ?? "").lowercased()
        switch kind {
        case "daily": return "每天"
        case "weekdays": return "工作日"
        case "weekly": return "每周"
        case "once": return "仅一次"
        case "manual": return "手动"
        case "interval_hours":
            if let h = routine.schedule?.every_hours {
                let txt = h.truncatingRemainder(dividingBy: 1) == 0 ? "\(Int(h))" : String(format: "%.1f", h)
                return "每 \(txt) 小时"
            }
            return routine.schedule_label ?? "按间隔"
        default:
            return routine.schedule_label ?? ""
        }
    }

    static func rowSubtitle(_ routine: RoutineBrief) -> String {
        let enabled = routine.enabled ?? true
        if !enabled {
            let sched = routine.schedule_label ?? "未设置"
            return "已暂停 · \(sched)"
        }
        if routine.skipped_next == true {
            if let nxt = routine.next_trigger {
                return "已跳过本次 · 顺延至 \(shortNextRun(nxt))"
            }
            return "已跳过本次"
        }
        if let nxt = routine.next_trigger {
            let cad = shortCadence(routine)
            return cad.isEmpty ? shortNextRun(nxt) : "\(shortNextRun(nxt)) · \(cad)"
        }
        return routine.schedule_label ?? "仅手动运行"
    }

    static func isAI(_ routine: RoutineBrief) -> Bool {
        routine.executor == "ai" || routine.kind == "agent_prompt"
    }

    static func hasPendingDraft(_ routine: RoutineBrief) -> Bool {
        routine.id != "memory_dream"
            && routine.latest_run?.awaiting_confirmation == true
            && routine.latest_run?.status == "ok"
    }

    static func rowIndicator(_ routine: RoutineBrief) -> (label: String, color: Color, textColor: Color)? {
        if routine.latest_run?.status == "error" {
            return ("异常", POSTheme.alert, POSTheme.alertText)
        }
        if hasPendingDraft(routine) {
            let blocked = routine.latest_run?.confirmation?.proposal_status == "blocked"
            return (blocked ? "阻塞" : "待确认", blocked ? POSTheme.alert : POSTheme.caution, blocked ? POSTheme.alertText : POSTheme.cautionText)
        }
        if (routine.enabled ?? true) && routine.skipped_next == true {
            return ("已跳过", POSTheme.caution, POSTheme.cautionText)
        }
        return nil
    }
}

struct RoutinesTab: View {
    @Environment(HealthKitManager.self) var health
    @Environment(SyncEngine.self) var engine
    @Binding var activeDoc: DocSheetRequest?
    @Binding var showSystemSheet: Bool
    var isSheet = false
    var onAskAI: ((String) -> Void)? = nil
    @Environment(\.dismiss) private var dismiss

    @State private var selectedRoutine: SelectedRoutineID?
    @State private var showNewTaskSheet = false
    @State private var showSystemSchedules = false
    @State private var pendingConfirm: RoutineDraftConfirmPrompt?
    @State private var localDoc: DocSheetRequest?

    private func openDocument(_ req: DocSheetRequest) {
        if isSheet {
            localDoc = req
        } else {
            activeDoc = req
        }
    }

    var body: some View {
        let rt = engine.snapshot?.routines
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: POSSpace.xl) {
                    POSDomainGate(
                        isAvailable: rt?.available == true,
                        systemImage: "calendar.badge.clock",
                        unconfiguredMessage: "连接 Mac Hub 后可查看和管理你的定时任务。",
                        unavailableTitle: "定时任务暂不可用",
                        unavailableMessage: "连接 Mac Hub 后可查看和管理你的定时任务。"
                    ) {
                        let list = rt?.routines ?? []
                        let sysSchedules = rt?.system_schedules ?? []
                        let failedRoutine = list.first { $0.latest_run?.status == "error" }
                        let draftRoutine = list.first { RoutineFormatting.hasPendingDraft($0) }

                        // Layer 1: Lightweight summary OR single restrained attention focus card
                        if failedRoutine != nil || draftRoutine != nil {
                            attentionFocusCard(failed: failedRoutine, draft: draftRoutine)
                        } else if let nu = rt?.next_upcoming, let name = nu.name {
                            let timeStr = nu.next_trigger != nil ? RoutineFormatting.shortNextRun(nu.next_trigger) : (nu.schedule_label ?? "")
                            Text(timeStr.isEmpty ? "下次执行：\(name)" : "下次执行：\(timeStr) · \(name)")
                                .font(.system(.footnote, design: .rounded).monospacedDigit())
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, POSSpace.xs)
                                .accessibilityIdentifier("routines.nextSummary")
                        }

                        // Layer 2: Single-layer grouped routine list
                        if list.isEmpty {
                            POSEmptyState(
                                title: "还没有定时任务",
                                systemImage: "calendar.badge.clock",
                                message: "点左上角「+」，或在对话里直接说让 AI 定时帮你检查、复盘或提醒。"
                            )
                        } else {
                            VStack(alignment: .leading, spacing: POSSpace.s) {
                                POSSectionHeader("定时任务")
                                POSDividedCardList(items: list, leadingInset: 60) { routine in
                                    routineRow(routine)
                                }
                            }
                        }

                        // Layer 3: Collapsed-by-default Mac background sync group
                        if !sysSchedules.isEmpty {
                            systemSchedulesCard(sysSchedules)
                        }
                    }
                }
                #if os(macOS)
                .frame(maxWidth: 740, alignment: .leading)
                .frame(maxWidth: .infinity)
                #endif
                .padding(.horizontal, POSSpace.l)
                .padding(.top, POSSpace.s)
                .padding(.bottom, POSSpace.xxxl)
            }
            .background(POSTheme.canvas)
            .navigationTitle("定时任务")
            .posNavTitleDisplayMode(isSheet ? .inline : .automatic)
            .toolbar {
                ToolbarItem(placement: isSheet ? .posSheetLeading : .posTopBarLeading) {
                    Button { POSHaptic.light(); showNewTaskSheet = true } label: { Label("新建", systemImage: "plus") }
                        .accessibilityLabel("新建定时任务")
                        .accessibilityIdentifier("routines.newButton")
                }
                ToolbarItem(placement: isSheet ? .posSheetTrailing : .posTopBarTrailing) {
                    if isSheet { Button("完成") { dismiss() }.fontWeight(.semibold) }
                    else { ConnectionToolbarButton(showSystemSheet: $showSystemSheet) }
                }
            }
            .refreshable { await engine.syncAll(using: health, daysBack: 14, silent: false) }
            .sheet(item: $selectedRoutine) { item in
                RoutineDetailSheet(routineId: item.id, onAskAI: onAskAI)
            }
            .sheet(isPresented: $showNewTaskSheet) { NewPromptRoutineSheet(existing: nil) }
            .sheet(item: $localDoc) { MarkdownDocSheet(request: $0) }
            .alert(
                pendingConfirm?.title ?? "",
                isPresented: Binding(get: { pendingConfirm != nil }, set: { if !$0 { pendingConfirm = nil } }),
                presenting: pendingConfirm
            ) { prompt in
                Button("取消", role: .cancel) { pendingConfirm = nil }
                Button(prompt.buttonTitle, role: prompt.isDestructive ? .destructive : nil) {
                    Task {
                        let (ok, msg) = await engine.confirmRoutineDraft(
                            routineId: prompt.routineId, runId: prompt.runId, action: prompt.action
                        )
                        POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
                    }
                }
            } message: { prompt in
                Text(prompt.message)
            }
        }
    }

    // MARK: - Layer 1: Attention Focus Card

    private func attentionFocusCard(failed: RoutineBrief?, draft: RoutineBrief?) -> some View {
        POSCard(padding: POSSpace.l) {
            VStack(alignment: .leading, spacing: POSSpace.m) {
                if let failed, let run = failed.latest_run {
                    failedAttentionBlock(routine: failed, run: run)
                }
                if failed != nil && draft != nil {
                    POSDivider()
                }
                if let draft, let run = draft.latest_run {
                    draftAttentionBlock(routine: draft, run: run)
                }
            }
        }
        .accessibilityIdentifier("routines.attentionCard")
    }

    private func failedAttentionBlock(routine: RoutineBrief, run: RoutineRunBrief) -> some View {
        let isRunning = engine.runningRoutineId == routine.id
        return VStack(alignment: .leading, spacing: POSSpace.s) {
            HStack(spacing: 6) {
                POSDot(color: POSTheme.alert, size: 7)
                Text("上次运行异常")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(POSTheme.alertText)
                Spacer()
                if let path = run.doc_path, !path.isEmpty {
                    Button("查看报告") {
                        POSHaptic.light()
                        openDocument(DocSheetRequest(domain: "routines", path: path, title: run.title ?? routine.name ?? "报告", subtitle: "定时任务产出"))
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(POSTheme.accentText)
                    .buttonStyle(.plain)
                }
            }
            Text(routine.name ?? routine.id)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.primary)
            if let summary = run.summary, !summary.isEmpty {
                Text(summary.replacingOccurrences(of: "**", with: ""))
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: POSSpace.s) {
                Button {
                    POSHaptic.light()
                    Task {
                        let res = await engine.runRoutine(id: routine.id, sync: false)
                        POSToastCenter.shared.show(res.message, style: res.ok ? .success : .failure)
                    }
                } label: {
                    HStack(spacing: 5) {
                        if isRunning { ProgressView().controlSize(.mini).tint(.white) }
                        Text(isRunning ? "重试中…" : "立即重试").font(.footnote.weight(.semibold))
                    }
                    .foregroundStyle(.white)
                    .padding(.horizontal, 14).padding(.vertical, 7)
                    .background(POSTheme.accent, in: Capsule())
                }
                .buttonStyle(POSScaleButtonStyle())
                .disabled(engine.runningRoutineId != nil)

                Button {
                    POSHaptic.light()
                    selectedRoutine = SelectedRoutineID(id: routine.id)
                } label: {
                    Text("查看详情")
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 12).padding(.vertical, 7)
                        .background(POSTheme.fill, in: Capsule())
                }
                .buttonStyle(.plain)
            }
            .padding(.top, 2)
        }
    }

    private func draftAttentionBlock(routine: RoutineBrief, run: RoutineRunBrief) -> some View {
        let conf = run.confirmation
        let isBlocked = conf?.proposal_status == "blocked"
        let isConfirming = engine.confirmingRoutineId == routine.id
        let subtitle = (conf?.status_note?.isEmpty == false ? conf?.status_note : run.summary)?
            .replacingOccurrences(of: "**", with: "") ?? "只读草稿，确认后再写回外部平台"

        return VStack(alignment: .leading, spacing: POSSpace.s) {
            HStack(spacing: 6) {
                POSDot(color: isBlocked ? POSTheme.alert : POSTheme.caution, size: 7)
                Text(isBlocked ? "存在阻塞项" : "待确认草稿")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(isBlocked ? POSTheme.alertText : POSTheme.cautionText)
                Spacer()
                if let path = run.doc_path, !path.isEmpty {
                    Button("查看报告") {
                        POSHaptic.light()
                        openDocument(DocSheetRequest(domain: "routines", path: path, title: run.title ?? routine.name ?? "计划草稿", subtitle: "定时任务产出"))
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(POSTheme.accentText)
                    .buttonStyle(.plain)
                }
            }
            Text(run.title ?? routine.name ?? "训练计划草稿")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.primary)
                .lineLimit(2)
            Text(subtitle)
                .font(.footnote)
                .foregroundStyle(isBlocked ? POSTheme.alertText : .secondary)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)

            if let blockers = conf?.blockers, !blockers.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(blockers.prefix(2).enumerated()), id: \.offset) { _, line in
                        Text("• \(line)").font(.caption).foregroundStyle(POSTheme.alertText)
                    }
                }
            }

            HStack(spacing: POSSpace.s) {
                Button {
                    POSHaptic.light()
                    if conf?.has_xunji_changes == true {
                        pendingConfirm = .forConfirm(routineId: routine.id, runId: run.run_id, confirmation: conf)
                    } else {
                        Task {
                            let (ok, msg) = await engine.confirmRoutineDraft(
                                routineId: routine.id, runId: run.run_id, action: "confirm"
                            )
                            POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
                        }
                    }
                } label: {
                    HStack(spacing: 5) {
                        if isConfirming { ProgressView().controlSize(.mini).tint(.white) }
                        else { Image(systemName: "checkmark").font(.caption.weight(.bold)) }
                        Text(isConfirming ? "确认中…" : (conf?.action_label ?? "确认计划"))
                            .font(.footnote.weight(.semibold))
                    }
                    .foregroundStyle(.white)
                    .padding(.horizontal, 14).padding(.vertical, 7)
                    .background(isBlocked ? Color.gray : POSTheme.accent, in: Capsule())
                }
                .buttonStyle(POSScaleButtonStyle())
                .disabled(isBlocked || engine.confirmingRoutineId != nil)

                Button {
                    POSHaptic.light()
                    pendingConfirm = .forDismiss(routineId: routine.id, runId: run.run_id)
                } label: {
                    Text("忽略")
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 12).padding(.vertical, 7)
                        .background(POSTheme.fill, in: Capsule())
                }
                .buttonStyle(.plain)
                .disabled(engine.confirmingRoutineId != nil)
            }
            .padding(.top, 2)
        }
    }

    // MARK: - Layer 2: Single-Layer Routine Row

    private func routineRow(_ routine: RoutineBrief) -> some View {
        let isCustom = routine.kind == "agent_prompt"
        let isAI = RoutineFormatting.isAI(routine)
        let enabled = routine.enabled ?? true
        let indicator = RoutineFormatting.rowIndicator(routine)

        return HStack(spacing: POSSpace.s) {
            Button {
                POSHaptic.light()
                selectedRoutine = SelectedRoutineID(id: routine.id)
            } label: {
                HStack(spacing: POSSpace.m) {
                    Image(systemName: isAI ? "sparkles" : "clock")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.white)
                        .frame(width: 32, height: 32)
                        .background(
                            enabled ? (isAI ? POSTheme.accent : POSTheme.routines) : Color.secondary.opacity(0.38),
                            in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                        )
                        .accessibilityHidden(true)

                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            Text(routine.name ?? routine.id)
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(enabled ? .primary : .secondary)
                                .lineLimit(1)
                                .minimumScaleFactor(0.92)
                                .layoutPriority(1)
                            if let indicator {
                                HStack(spacing: 3) {
                                    POSDot(color: indicator.color, size: 6)
                                    Text(indicator.label)
                                        .font(.caption2.weight(.medium))
                                        .foregroundStyle(indicator.textColor)
                                }
                                .fixedSize()
                            }
                        }
                        Text(RoutineFormatting.rowSubtitle(routine))
                            .font(.system(.caption, design: .rounded).monospacedDigit())
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 2)
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("routines.row.\(routine.id)")

            HStack(spacing: 4) {
                Toggle("", isOn: Binding(get: { enabled }, set: { next in
                    POSHaptic.selection()
                    Task {
                        let (ok, msg) = isCustom
                            ? await engine.savePromptRoutine(payload: ["action": "toggle", "id": routine.id, "enabled": next])
                            : await engine.updateRoutine(id: routine.id, enabled: next)
                        if !ok { POSToastCenter.shared.show(msg, style: .failure) }
                    }
                }))
                .labelsHidden()
                .fixedSize()
                .tint(POSTheme.accent)
                #if os(macOS)
                .toggleStyle(.switch)
                .controlSize(.small)
                #endif
                .accessibilityLabel("开关 \(routine.name ?? routine.id)")

                Button {
                    POSHaptic.light()
                    selectedRoutine = SelectedRoutineID(id: routine.id)
                } label: {
                    Image(systemName: "chevron.right")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.tertiary)
                        .frame(width: 10, height: 32)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityHidden(true)
            }
        }
        .padding(.leading, POSSpace.l)
        .padding(.trailing, POSSpace.m)
        .padding(.vertical, 10)
    }

    // MARK: - Layer 3: Collapsed Mac Background Sync Card

    private func systemSchedulesCard(_ items: [SystemScheduleItem]) -> some View {
        POSCard(padding: 0) {
            VStack(spacing: 0) {
                Button {
                    POSHaptic.selection()
                    withAnimation(.easeOut(duration: 0.2)) { showSystemSchedules.toggle() }
                } label: {
                    HStack(spacing: POSSpace.s) {
                        Text("Mac 后台同步")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.primary)
                        Spacer()
                        Text("\(items.count) 项")
                            .font(.system(.footnote, design: .rounded).monospacedDigit())
                            .foregroundStyle(.secondary)
                        Image(systemName: "chevron.right")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.tertiary)
                            .rotationEffect(.degrees(showSystemSchedules ? 90 : 0))
                    }
                    .padding(.horizontal, POSSpace.l)
                    .padding(.vertical, 14)
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityIdentifier("routines.systemSchedulesToggle")

                if showSystemSchedules {
                    POSDivider(leadingInset: POSSpace.l)
                    ForEach(Array(items.enumerated()), id: \.element.id) { idx, item in
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(alignment: .firstTextBaseline, spacing: POSSpace.s) {
                                Text(item.name)
                                    .font(.subheadline.weight(.medium))
                                    .foregroundStyle(.primary)
                                    .lineLimit(1)
                                Spacer(minLength: 8)
                                Text(item.keep_alive == true ? "常驻" : item.schedule_label)
                                    .font(.system(.footnote, design: .rounded).monospacedDigit())
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }
                            let subText: String = {
                                if item.keep_alive != true, let nxt = item.next_trigger {
                                    return "下次 \(RoutineFormatting.shortNextRun(nxt)) · \(item.what)"
                                }
                                return item.what
                            }()
                            Text(subText)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.horizontal, POSSpace.l)
                        .padding(.vertical, 11)
                        if idx < items.count - 1 {
                            POSDivider(leadingInset: POSSpace.l)
                        }
                    }
                }
            }
        }
    }
}

// MARK: - Routine Detail Sheet

private struct RoutineDetailSheet: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.dismiss) private var dismiss
    let routineId: String
    var onAskAI: ((String) -> Void)? = nil

    @State private var editingBuiltin: RoutineBrief?
    @State private var editingCustom: RoutineBrief?
    @State private var detailDoc: DocSheetRequest?
    @State private var pendingConfirm: RoutineDraftConfirmPrompt?
    @State private var showDeleteConfirm = false

    private var routine: RoutineBrief? {
        engine.snapshot?.routines?.routines?.first { $0.id == routineId }
    }

    var body: some View {
        NavigationStack {
            Group {
                if let routine {
                    detailContent(routine)
                } else {
                    POSEmptyState(title: "未找到该任务", systemImage: "calendar.badge.clock", message: "任务可能已被删除。")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .background(POSTheme.canvas)
                }
            }
            .navigationTitle("任务详情")
            .posNavTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .posSheetTrailing) {
                    Button("完成") { dismiss() }
                        .fontWeight(.semibold)
                        .accessibilityIdentifier("routineDetail.doneButton")
                }
            }
        }
        .posSheetPresentation([.large])
        .sheet(item: $editingBuiltin) { RoutineScheduleSheet(routine: $0) }
        .sheet(item: $editingCustom) { NewPromptRoutineSheet(existing: $0) }
        .sheet(item: $detailDoc) { MarkdownDocSheet(request: $0) }
        .alert(
            pendingConfirm?.title ?? "",
            isPresented: Binding(get: { pendingConfirm != nil }, set: { if !$0 { pendingConfirm = nil } }),
            presenting: pendingConfirm
        ) { prompt in
            Button("取消", role: .cancel) { pendingConfirm = nil }
            Button(prompt.buttonTitle, role: prompt.isDestructive ? .destructive : nil) {
                Task {
                    let (ok, msg) = await engine.confirmRoutineDraft(
                        routineId: prompt.routineId, runId: prompt.runId, action: prompt.action
                    )
                    POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
                }
            }
        } message: { prompt in
            Text(prompt.message)
        }
        .alert("删除定时任务？", isPresented: $showDeleteConfirm) {
            Button("取消", role: .cancel) {}
            Button("删除", role: .destructive) {
                Task {
                    let (ok, msg) = await engine.savePromptRoutine(payload: ["action": "delete", "id": routineId])
                    POSToastCenter.shared.show(ok ? "已删除定时任务" : msg, style: ok ? .info : .failure)
                    if ok { dismiss() }
                }
            }
        } message: {
            Text("删除后将不再按排期自动执行，历史运行报告仍保留在本地。")
        }
    }

    private func detailContent(_ routine: RoutineBrief) -> some View {
        let isCustom = routine.kind == "agent_prompt"
        let isAI = RoutineFormatting.isAI(routine)
        let enabled = routine.enabled ?? true
        let skipped = routine.skipped_next == true
        let schedKind = routine.schedule?.kind ?? routine.schedule?.type ?? "weekly"
        let canSkip = enabled && schedKind != "manual" && (routine.next_trigger != nil || routine.due == true || skipped)
        let run = routine.latest_run
        let isRunning = engine.runningRoutineId == routine.id
        let goalText = (routine.goal?.isEmpty == false ? routine.goal : routine.description) ?? ""
        let aiPrompt = (routine.ask_ai_prompt?.isEmpty == false ? routine.ask_ai_prompt : run?.coach_prompt)
            ?? "请帮我执行并汇报「\(routine.name ?? routine.id)」：\(goalText)"

        let nextTimeValue: String = {
            if !enabled { return "已暂停" }
            if skipped {
                if let nxt = routine.next_trigger { return "顺延至 \(POSDates.nextRunLabel(nxt, compact: true))" }
                return "已跳过本次"
            }
            if let nxt = routine.next_trigger { return POSDates.nextRunLabel(nxt) }
            return "仅手动运行"
        }()

        let lastRunValue: String = {
            let iso = run?.finished_at ?? routine.last_success_at
            guard let dt = POSDates.parseISO(iso) else { return "尚未运行" }
            let stateSuffix = run?.status == "error" ? " · 异常" : ""
            return "\(POSDates.monthDayTime.string(from: dt))（\(POSDates.relative(dt))）\(stateSuffix)"
        }()

        return ScrollView {
            VStack(alignment: .leading, spacing: POSSpace.xl) {
                // Header & task goal
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    HStack(spacing: POSSpace.m) {
                        Image(systemName: isAI ? "sparkles" : "clock")
                            .font(.headline.weight(.semibold))
                            .foregroundStyle(.white)
                            .frame(width: 40, height: 40)
                            .background(
                                enabled ? (isAI ? POSTheme.accent : POSTheme.routines) : Color.secondary.opacity(0.38),
                                in: RoundedRectangle(cornerRadius: 10, style: .continuous)
                            )
                            .accessibilityHidden(true)

                        VStack(alignment: .leading, spacing: 2) {
                            Text(routine.name ?? routine.id)
                                .font(.title3.weight(.semibold))
                                .foregroundStyle(.primary)
                            Text(enabled ? (skipped ? "已跳过下次" : "运行中") : "已暂停")
                                .font(.footnote)
                                .foregroundStyle(enabled ? (skipped ? POSTheme.cautionText : .secondary) : .secondary)
                        }
                        Spacer(minLength: 0)
                    }

                    if !goalText.isEmpty {
                        Text(goalText)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(.horizontal, POSSpace.xs)

                // Key-value metadata group (clean rows, zero pill clutter)
                VStack(alignment: .leading, spacing: POSSpace.s) {
                    POSSectionHeader("排期与方式")
                    POSCard(padding: 0) {
                        VStack(spacing: 0) {
                            kvRow("排期", routine.schedule_label ?? "仅手动运行")
                            POSDivider(leadingInset: POSSpace.l)
                            kvRow("下次执行", nextTimeValue, monospaced: true)
                            POSDivider(leadingInset: POSSpace.l)
                            kvRow("上次运行", lastRunValue, monospaced: true, valueColor: run?.status == "error" ? POSTheme.alertText : .primary)
                            POSDivider(leadingInset: POSSpace.l)
                            kvRow("执行方式", isAI ? "本机 AI" : "本机脚本")
                            POSDivider(leadingInset: POSSpace.l)
                            kvRow("提醒策略", POSDates.pushModeLabel(routine.push_mode))
                        }
                    }
                }

                // Latest result preview & full report / draft confirmation
                if let run, (run.summary?.isEmpty == false || run.doc_path?.isEmpty == false || RoutineFormatting.hasPendingDraft(routine)) {
                    let showDraftActions = RoutineFormatting.hasPendingDraft(routine)
                    let showConfirmed = routine.id != "memory_dream" && run.awaiting_confirmation != true && run.confirmed_at != nil
                    let conf = run.confirmation
                    let isBlocked = conf?.proposal_status == "blocked"
                    let isConfirming = engine.confirmingRoutineId == routine.id

                    VStack(alignment: .leading, spacing: POSSpace.s) {
                        POSSectionHeader(run.status == "error" ? "上次运行异常" : "最近结论")
                        POSCard(padding: 0) {
                            VStack(alignment: .leading, spacing: 0) {
                                VStack(alignment: .leading, spacing: POSSpace.s) {
                                    if let summary = run.summary, !summary.isEmpty {
                                        Text(summary.replacingOccurrences(of: "**", with: ""))
                                            .font(.subheadline)
                                            .foregroundStyle(.primary)
                                            .fixedSize(horizontal: false, vertical: true)
                                    }

                                    if showDraftActions {
                                        if let note = conf?.status_note, !note.isEmpty {
                                            Text(note)
                                                .font(.footnote)
                                                .foregroundStyle(isBlocked ? POSTheme.alertText : .secondary)
                                                .fixedSize(horizontal: false, vertical: true)
                                        }
                                        if let changes = conf?.xunji_changes, !changes.isEmpty {
                                            VStack(alignment: .leading, spacing: 2) {
                                                ForEach(Array(changes.prefix(4).enumerated()), id: \.offset) { _, line in
                                                    Text("• \(line)").font(.caption).foregroundStyle(.secondary)
                                                }
                                            }
                                        }
                                        if let blockers = conf?.blockers, !blockers.isEmpty {
                                            VStack(alignment: .leading, spacing: 2) {
                                                ForEach(Array(blockers.prefix(3).enumerated()), id: \.offset) { _, line in
                                                    Text("• \(line)").font(.caption).foregroundStyle(POSTheme.alertText)
                                                }
                                            }
                                        }
                                        HStack(spacing: POSSpace.s) {
                                            Button {
                                                POSHaptic.light()
                                                if conf?.has_xunji_changes == true {
                                                    pendingConfirm = .forConfirm(routineId: routine.id, runId: run.run_id, confirmation: conf)
                                                } else {
                                                    Task {
                                                        let (ok, msg) = await engine.confirmRoutineDraft(
                                                            routineId: routine.id, runId: run.run_id, action: "confirm"
                                                        )
                                                        POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
                                                    }
                                                }
                                            } label: {
                                                HStack(spacing: 5) {
                                                    if isConfirming { ProgressView().controlSize(.mini).tint(.white) }
                                                    else { Image(systemName: "checkmark").font(.caption.weight(.bold)) }
                                                    Text(isConfirming ? "确认中…" : (conf?.action_label ?? "确认计划"))
                                                        .font(.footnote.weight(.semibold))
                                                }
                                                .foregroundStyle(.white)
                                                .padding(.horizontal, 14).padding(.vertical, 8)
                                                .background(isBlocked ? Color.gray : POSTheme.accent, in: Capsule())
                                            }
                                            .buttonStyle(POSScaleButtonStyle())
                                            .disabled(isBlocked || engine.confirmingRoutineId != nil)

                                            Button {
                                                POSHaptic.light()
                                                pendingConfirm = .forDismiss(routineId: routine.id, runId: run.run_id)
                                            } label: {
                                                Text("忽略")
                                                    .font(.footnote.weight(.medium))
                                                    .foregroundStyle(.secondary)
                                                    .padding(.horizontal, 12).padding(.vertical, 8)
                                                    .background(POSTheme.fill, in: Capsule())
                                            }
                                            .buttonStyle(.plain)
                                            .disabled(engine.confirmingRoutineId != nil)
                                        }
                                        .padding(.top, 4)
                                    } else if showConfirmed {
                                        let dismissed = run.confirmation_status == "dismissed"
                                        HStack(spacing: 6) {
                                            Image(systemName: dismissed ? "minus.circle" : "checkmark.circle.fill")
                                                .font(.footnote)
                                                .foregroundStyle(dismissed ? Color.secondary : POSTheme.good)
                                            Text(run.confirmation_note ?? (dismissed ? "已忽略本次草稿" : "已确认"))
                                                .font(.footnote)
                                                .foregroundStyle(.secondary)
                                        }
                                        .padding(.top, 2)
                                    }
                                }
                                .padding(POSSpace.l)

                                if let path = run.doc_path, !path.isEmpty {
                                    POSDivider(leadingInset: POSSpace.l)
                                    Button {
                                        POSHaptic.light()
                                        detailDoc = DocSheetRequest(
                                            domain: "routines",
                                            path: path,
                                            title: run.title ?? routine.name ?? "完整报告",
                                            subtitle: "定时任务产出"
                                        )
                                    } label: {
                                        HStack {
                                            Text("查看完整报告")
                                                .font(.subheadline.weight(.medium))
                                                .foregroundStyle(POSTheme.accentText)
                                            Spacer()
                                            Image(systemName: "chevron.right")
                                                .font(.caption.weight(.semibold))
                                                .foregroundStyle(.tertiary)
                                        }
                                        .padding(.horizontal, POSSpace.l)
                                        .padding(.vertical, 13)
                                        .frame(minHeight: 44)
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                    .accessibilityIdentifier("routineDetail.reportButton")
                                }
                            }
                        }
                    }
                }

                // Grouped Actions Section
                VStack(alignment: .leading, spacing: POSSpace.s) {
                    POSSectionHeader("操作")
                    POSCard(padding: 0) {
                        VStack(spacing: 0) {
                            detailActionRow(
                                title: isRunning ? "正在运行…" : "立即运行",
                                systemImage: "play.fill",
                                tint: POSTheme.accent,
                                isBusy: isRunning,
                                disabled: engine.runningRoutineId != nil,
                                identifier: "routineDetail.runButton"
                            ) {
                                Task {
                                    let res = await engine.runRoutine(id: routine.id, sync: false)
                                    POSToastCenter.shared.show(res.message, style: res.ok ? .success : .failure)
                                }
                            }

                            if canSkip {
                                POSDivider(leadingInset: 50)
                                detailActionRow(
                                    title: skipped ? "取消跳过" : "跳过下次",
                                    systemImage: skipped ? "arrow.uturn.backward" : "forward.fill",
                                    tint: POSTheme.caution,
                                    identifier: "routineDetail.skipButton"
                                ) {
                                    Task {
                                        let (ok, msg) = await engine.skipRoutine(id: routine.id, clear: skipped)
                                        POSToastCenter.shared.show(msg, style: ok ? .info : .failure)
                                    }
                                }
                            }

                            POSDivider(leadingInset: 50)
                            detailActionRow(
                                title: isCustom ? "编辑任务" : "修改排期",
                                systemImage: isCustom ? "slider.horizontal.3" : "calendar.badge.clock",
                                tint: POSTheme.routines,
                                identifier: "routineDetail.editButton"
                            ) {
                                if isCustom { editingCustom = routine }
                                else { editingBuiltin = routine }
                            }

                            if let onAskAI {
                                POSDivider(leadingInset: 50)
                                detailActionRow(
                                    title: "跟 AI 聊",
                                    systemImage: "sparkles",
                                    tint: POSTheme.accent,
                                    identifier: "routineDetail.askAIButton"
                                ) {
                                    dismiss()
                                    onAskAI(aiPrompt)
                                }
                            }
                        }
                    }

                    if isCustom {
                        POSCard(padding: 0) {
                            Button(role: .destructive) {
                                POSHaptic.light()
                                showDeleteConfirm = true
                            } label: {
                                HStack {
                                    Image(systemName: "trash")
                                        .font(.subheadline)
                                        .frame(width: 22)
                                    Text("删除定时任务")
                                        .font(.subheadline.weight(.medium))
                                    Spacer()
                                }
                                .foregroundStyle(POSTheme.alertText)
                                .padding(.horizontal, POSSpace.l)
                                .padding(.vertical, 13)
                                .frame(minHeight: 44)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityIdentifier("routineDetail.deleteButton")
                        }
                        .padding(.top, POSSpace.xs)
                    }
                }
            }
            .padding(.horizontal, POSSpace.l)
            .padding(.top, POSSpace.m)
            .padding(.bottom, POSSpace.xxxl)
        }
        .background(POSTheme.canvas)
    }

    private func kvRow(_ label: String, _ value: String, monospaced: Bool = false, valueColor: Color = .primary) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: POSSpace.m) {
            Text(label)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            Spacer(minLength: POSSpace.m)
            Text(value)
                .font(monospaced ? .system(.subheadline, design: .rounded).monospacedDigit() : .subheadline)
                .foregroundStyle(valueColor)
                .multilineTextAlignment(.trailing)
        }
        .padding(.horizontal, POSSpace.l)
        .padding(.vertical, 12)
    }

    private func detailActionRow(
        title: String,
        systemImage: String,
        tint: Color,
        isBusy: Bool = false,
        disabled: Bool = false,
        identifier: String,
        action: @escaping () -> Void
    ) -> some View {
        Button {
            POSHaptic.light()
            action()
        } label: {
            HStack(spacing: POSSpace.m) {
                Group {
                    if isBusy {
                        ProgressView().controlSize(.mini).tint(tint)
                    } else {
                        Image(systemName: systemImage)
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(disabled ? Color.secondary : tint)
                    }
                }
                .frame(width: 22)

                Text(title)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(disabled ? .secondary : .primary)

                Spacer()

                Image(systemName: "chevron.right")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.tertiary)
            }
            .padding(.horizontal, POSSpace.l)
            .padding(.vertical, 13)
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .accessibilityIdentifier(identifier)
    }
}

// MARK: - Create / Edit Custom AI Routine Sheet

private struct NewPromptRoutineSheet: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.dismiss) private var dismiss
    let existing: RoutineBrief?

    @State private var name: String
    @State private var prompt: String
    @State private var cadence: String
    @State private var weekday: Int
    @State private var timeDate: Date
    @State private var onceDate: Date
    @State private var everyHours: Double
    @State private var pushMode: String
    @State private var isSaving = false

    private static let cadences = [
        ("daily", "每天"), ("weekdays", "工作日（周一至周五）"), ("weekly", "每周"),
        ("once", "仅一次"), ("interval_hours", "每隔 N 小时"), ("manual", "仅手动运行"),
    ]
    private static let weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    private static let pushModes = [
        ("asked", "有变动才提醒（推荐）"), ("always", "每次完成后提醒"), ("silent", "静默记录"),
    ]

    init(existing: RoutineBrief?) {
        self.existing = existing
        _name = State(initialValue: existing?.name ?? "")
        _prompt = State(initialValue: existing?.ask_ai_prompt ?? existing?.goal ?? existing?.description ?? "")
        let kind = existing?.schedule?.kind ?? existing?.schedule?.type ?? "daily"
        _cadence = State(initialValue: kind)
        _weekday = State(initialValue: existing?.schedule?.weekday ?? 6)
        var comps = Calendar.current.dateComponents([.year, .month, .day], from: Date())
        comps.hour = existing?.schedule?.hour ?? 9
        comps.minute = existing?.schedule?.minute ?? 0
        _timeDate = State(initialValue: Calendar.current.date(from: comps) ?? Date())
        _onceDate = State(initialValue: POSDates.parseISO(existing?.schedule?.run_at) ?? Date().addingTimeInterval(3600 * 24))
        _everyHours = State(initialValue: existing?.schedule?.every_hours ?? 6)
        _pushMode = State(initialValue: existing?.push_mode ?? "asked")
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("这个定时任务做什么") {
                    TextField("任务名称（如：工作日晨间训练与账单速览）", text: $name)
                    TextField("每次触发时让 AI 做什么（写明输入、判断标准和产出）", text: $prompt, axis: .vertical).lineLimit(3...6)
                }
                Section("什么时候执行") {
                    Picker("执行频率", selection: $cadence) {
                        ForEach(Self.cadences, id: \.0) { Text($0.1).tag($0.0) }
                    }
                    if cadence == "weekly" {
                        Picker("每周几", selection: $weekday) {
                            ForEach(0..<7, id: \.self) { Text("每\(Self.weekdays[$0])").tag($0) }
                        }
                    }
                    if cadence == "daily" || cadence == "weekdays" || cadence == "weekly" {
                        DatePicker("执行时间", selection: $timeDate, displayedComponents: .hourAndMinute)
                    }
                    if cadence == "once" {
                        DatePicker("执行日期与时间", selection: $onceDate, displayedComponents: [.date, .hourAndMinute])
                    }
                    if cadence == "interval_hours" {
                        Stepper("每 \(everyHours.truncatingRemainder(dividingBy: 1) == 0 ? "\(Int(everyHours))" : String(format: "%.1f", everyHours)) 小时", value: $everyHours, in: 1...72, step: 1)
                    }
                }
                Section("提醒方式") {
                    Picker("推送策略", selection: $pushMode) {
                        ForEach(Self.pushModes, id: \.0) { Text($0.1).tag($0.0) }
                    }
                }
            }
            #if os(macOS)
            .formStyle(.grouped)
            #endif
            .scrollContentBackground(.hidden)
            .background(POSTheme.canvas)
            .navigationTitle(existing == nil ? "新建 AI 定时任务" : "编辑定时任务").posNavTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSaving ? "保存中…" : "保存") { Task { await save() } }
                        .disabled(isSaving || name.trimmingCharacters(in: .whitespaces).isEmpty || prompt.trimmingCharacters(in: .whitespaces).isEmpty)
                        .fontWeight(.semibold)
                }
            }
        }
        .posSheetPresentation([.large])
    }

    private func save() async {
        isSaving = true; defer { isSaving = false }
        var payload: [String: Any] = [
            "action": "save",
            "name": name.trimmingCharacters(in: .whitespacesAndNewlines),
            "prompt": prompt.trimmingCharacters(in: .whitespacesAndNewlines),
            "kind": cadence, "cadence": cadence,
            "push_mode": pushMode,
            "enabled": existing?.enabled ?? true,
        ]
        if let id = existing?.id { payload["id"] = id }
        let comps = Calendar.current.dateComponents([.hour, .minute], from: timeDate)
        if cadence == "daily" || cadence == "weekdays" || cadence == "weekly" {
            payload["hour"] = comps.hour ?? 9
            payload["minute"] = comps.minute ?? 0
            payload["time"] = String(format: "%02d:%02d", comps.hour ?? 9, comps.minute ?? 0)
        }
        if cadence == "weekly" { payload["weekday"] = weekday }
        if cadence == "interval_hours" { payload["every_hours"] = everyHours }
        if cadence == "once" { payload["run_at"] = POSDates.localISO8601.string(from: onceDate) }
        let (ok, msg) = await engine.savePromptRoutine(payload: payload)
        POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
        if ok { dismiss() }
    }
}

// MARK: - Edit Built-In Schedule Sheet

private struct RoutineScheduleSheet: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.dismiss) private var dismiss
    let routine: RoutineBrief
    @State private var enabled: Bool
    @State private var weekday: Int
    @State private var timeDate: Date
    @State private var isSaving = false

    private static let weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

    init(routine: RoutineBrief) {
        self.routine = routine
        _enabled = State(initialValue: routine.enabled ?? true)
        _weekday = State(initialValue: routine.schedule?.weekday ?? 6)
        var comps = Calendar.current.dateComponents([.year, .month, .day], from: Date())
        comps.hour = routine.schedule?.hour ?? 20; comps.minute = routine.schedule?.minute ?? 0
        _timeDate = State(initialValue: Calendar.current.date(from: comps) ?? Date())
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Toggle("定时自动运行", isOn: $enabled)
                    if routine.schedule?.kind == "weekly" {
                        Picker("每周运行日", selection: $weekday) { ForEach(0..<7, id: \.self) { Text("每\(Self.weekdays[$0])").tag($0) } }
                    }
                    DatePicker("时间", selection: $timeDate, displayedComponents: .hourAndMinute)
                }
            }
            #if os(macOS)
            .formStyle(.grouped)
            #endif
            .scrollContentBackground(.hidden)
            .background(POSTheme.canvas)
            .navigationTitle(routine.name ?? "修改排期").posNavTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSaving ? "保存中…" : "保存") { Task { await save() } }.disabled(isSaving).fontWeight(.semibold)
                }
            }
        }
        .posSheetPresentation([.medium, .large])
    }

    private func save() async {
        isSaving = true; defer { isSaving = false }
        let comps = Calendar.current.dateComponents([.hour, .minute], from: timeDate)
        let sched = RoutineSchedule(
            kind: routine.schedule?.kind ?? "weekly",
            weekday: routine.schedule?.kind == "weekly" ? weekday : nil,
            hour: comps.hour ?? 20,
            minute: comps.minute ?? 0,
            catch_up_hours: routine.schedule?.catch_up_hours
        )
        let (ok, msg) = await engine.updateRoutine(id: routine.id, enabled: enabled, schedule: sched)
        POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
        if ok { dismiss() }
    }
}
