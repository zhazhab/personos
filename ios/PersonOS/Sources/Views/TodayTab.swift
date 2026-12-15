import Charts
import SwiftUI

/// 「今天」— conclusion first, then what to do and what needs you.
struct TodayTab: View {
    @Environment(HealthKitManager.self) var health
    @Environment(SyncEngine.self) var engine
    private var inbox = InboxState.shared
    private var eventKit = EventKitManager.shared

    @Binding var selectedTab: PersonOSTab
    @Binding var bodyScope: BodyScope
    @Binding var bodyChartMode: BodyChartMode
    @Binding var financeScope: FinanceScope
    @Binding var activeDoc: DocSheetRequest?
    @Binding var showSystemSheet: Bool
    var onAskAI: ((String) -> Void)? = nil

    private enum ActiveSheet: Identifiable {
        case readiness, checkin, feed, company(String)
        var id: String {
            switch self { case .readiness: "r"; case .checkin: "c"; case .feed: "f"; case .company(let s): "co-\(s)" }
        }
    }
    @State private var activeSheet: ActiveSheet?
    @State private var pendingDraftConfirm: RoutineDraftConfirmPrompt?

    var body: some View {
        NavigationStack {
            Group {
                if let snap = engine.snapshot {
                    content(snap)
                } else if !engine.hasLoadedCache {
                    ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if !engine.isConfigured {
                    POSEmptyState(
                        title: "尚未连接 Mac", systemImage: "link.badge.plus",
                        message: "填写 Mac Hub 地址和 Token 后，这里会显示今天的训练准入、安排和待处理事项。",
                        actionTitle: "前往配对"
                    ) { showSystemSheet = true }
                } else {
                    POSEmptyState(
                        title: "还没有数据", systemImage: "arrow.triangle.2.circlepath",
                        message: "从 Mac 同步一次就能看到今天的安排。", actionTitle: "立即同步"
                    ) { Task { await engine.syncAll(using: health, daysBack: 14, silent: false) } }
                }
            }
            .background(POSTheme.canvas)
            .navigationTitle("今天")
            .toolbar {
                ToolbarItem(placement: .posTopBarTrailing) { ConnectionToolbarButton(showSystemSheet: $showSystemSheet) }
            }
            .sheet(item: $activeSheet) { sheet in
                switch sheet {
                case .readiness:
                    if let bodyData = engine.snapshot?.body {
                        ReadinessDetailSheet(bodyData: bodyData) { jumpToChart($0) }
                    }
                case .checkin:
                    MorningCheckinSheet()
                case .feed:
                    FeedSheetView(onAskAI: onAskAI, onOpenCompany: { activeSheet = .company($0) })
                case .company(let slug):
                    CompanyResearchCardSheet(
                        slug: slug,
                        fallbackCard: engine.snapshot?.investing?.companies?.first(where: { $0.slug == slug }),
                        onOpenDoc: { activeDoc = $0 },
                        onAskAI: onAskAI
                    )
                }
            }
            .task { await eventKit.refreshAndSyncIfAuthorized(engine: engine) }
            .alert(
                pendingDraftConfirm?.title ?? "",
                isPresented: Binding(get: { pendingDraftConfirm != nil }, set: { if !$0 { pendingDraftConfirm = nil } }),
                presenting: pendingDraftConfirm
            ) { prompt in
                Button("取消", role: .cancel) { pendingDraftConfirm = nil }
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

    // MARK: - Content

    private func content(_ snap: PersonOSSnapshot) -> some View {
        let bodyData = snap.body?.available == true ? snap.body : nil
        let inboxItems = (snap.triage_queue ?? []).filter { $0.kind != "readiness" }
        let visibleInbox = inboxItems.filter { !inbox.isHidden($0.id) }
        let totalArchived = max(snap.triage_archived_count ?? 0, inboxItems.filter { inbox.isHidden($0.id) }.count)

        return List {
            Section {
                if let bodyData, let rd = bodyData.readiness {
                    ReadinessHeaderButton(readiness: rd) { POSHaptic.light(); activeSheet = .readiness }
                    TodayMetricsRow(bodyData: bodyData) { jumpToChart($0) }
                } else {
                    Text(snap.body?.reason.map { "身体数据暂不可用（\($0)）" } ?? "身体数据暂不可用")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
            } header: {
                TodayDateHeader(snapshot: snap, pendingCount: engine.pendingOutboxCount, connection: engine.connectionState)
            }

            if let bodyData {
                Section {
                    if let slot = todaySlot(bodyData) {
                        planRow(icon: "figure.outdoor.cycle", title: "骑行", text: cyclingText(slot), done: slot.actual_cycling?.isEmpty == false)
                        planRow(icon: "dumbbell.fill", title: "力量", text: slot.actual_strength?.first?.title ?? slot.blueprint_strength, done: slot.actual_strength?.isEmpty == false)
                    }
                    if let intake = bodyData.intake {
                        IntakeQuickLogCard(intake: intake, fueling: bodyData.fueling, energy: bodyData.energy_today)
                            .padding(.vertical, POSSpace.xs)
                    }
                } header: {
                    HStack {
                        Text("今日安排与营养")
                        Spacer()
                        Button { POSHaptic.light(); activeSheet = .checkin } label: {
                            Label("晨起打卡", systemImage: "scalemass")
                                .font(.subheadline.weight(.medium)).foregroundStyle(POSTheme.accentText).frame(minHeight: 44)
                        }.buttonStyle(.plain)
                    }.textCase(nil)
                }
            }

            calendarAndRemindersSection(snap)

            if !visibleInbox.isEmpty || totalArchived > 0 {
                Section {
                    if visibleInbox.isEmpty {
                        Button("恢复已处理的 \(totalArchived) 项") { restoreAllInbox() }
                            .font(.subheadline).foregroundStyle(POSTheme.accentText)
                    } else {
                        ForEach(visibleInbox) { inboxRow($0, snapshot: snap) }
                    }
                } header: {
                    HStack {
                        Text("待处理")
                        Spacer()
                        if !visibleInbox.isEmpty && totalArchived > 0 {
                            Button("恢复 \(totalArchived) 项") { restoreAllInbox() }
                                .font(.footnote.weight(.medium)).foregroundStyle(POSTheme.accentText)
                        }
                    }.textCase(nil)
                }
            }

            curatedFeedSection(snap)

            let showFinance = snap.financeData != nil || snap.portfolio?.available == true || snap.cashflow?.available == true
            let showRoutines = snap.routines?.available == true
            if showFinance || showRoutines {
                Section("域概览") {
                    if showFinance { financeOverviewRow(snap) }
                    if showRoutines { routinesOverviewRow(snap) }
                }
            }
        }
        .posGroupedListStyle()
        .posCompactListSectionSpacing()
        .refreshable { await engine.syncAll(using: health, daysBack: 14, silent: false) }
    }

    // MARK: - Curated Feed & EventKit Sections

    @ViewBuilder
    private func curatedFeedSection(_ snap: PersonOSSnapshot) -> some View {
        let fd = snap.feed
        let highlights = fd?.highlights ?? []
        let totalVisible = fd?.summary?.visible_count ?? (fd?.items?.count ?? 0)
        Section {
            if fd?.available != true || highlights.isEmpty {
                Button {
                    POSHaptic.light()
                    Task { let (ok, msg) = await engine.refreshFeed(); POSToastCenter.shared.show(msg, style: ok ? .success : .failure) }
                } label: {
                    HStack(spacing: POSSpace.m) {
                        IconSquare(systemImage: "sparkles.rectangle.stack", tint: POSTheme.accent)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(engine.isRefreshingFeed ? "正在拉取关注领域精选…" : "拉取关注领域精选内容")
                                .font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
                            Text("各大公司技术博客 · 土豆姐分享 · 健身课程，每条带原链接").font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        if engine.isRefreshingFeed { ProgressView().controlSize(.small) }
                        else { Image(systemName: "arrow.clockwise").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText) }
                    }.padding(.vertical, 2)
                }.buttonStyle(.plain)
            } else {
                ForEach(highlights.prefix(4)) { item in
                    FeedItemRow(item: item, compact: true, onAskAI: onAskAI)
                }
            }
        } header: {
            HStack {
                Text("为你精选")
                Spacer()
                Button(totalVisible > 0 ? "全部 \(totalVisible) 条" : "管理源") {
                    POSHaptic.light(); activeSheet = .feed
                }
                .font(.footnote.weight(.medium)).foregroundStyle(POSTheme.accentText)
                .accessibilityIdentifier("today.feedAllButton")
            }.textCase(nil)
        }
    }

    @ViewBuilder
    private func calendarAndRemindersSection(_ snap: PersonOSSnapshot) -> some View {
        let events = eventKit.calendarAuthorized
            ? (eventKit.todayEvents.isEmpty ? (snap.calendar?.events ?? []).filter { $0.is_today == true } : eventKit.todayEvents)
            : []
        let reminders = eventKit.remindersAuthorized
            ? (eventKit.openReminders.isEmpty ? (snap.calendar?.reminders ?? []) : eventKit.openReminders)
            : []
        let hasPermission = eventKit.calendarAuthorized || eventKit.remindersAuthorized

        Section {
            if !hasPermission && events.isEmpty && reminders.isEmpty {
                Button {
                    POSHaptic.light()
                    Task { let (_, msg) = await eventKit.requestAllAndSync(engine: engine); POSToastCenter.shared.show(msg, style: .info) }
                } label: {
                    HStack(spacing: POSSpace.m) {
                        IconSquare(systemImage: "calendar.badge.checkmark", tint: POSTheme.accent)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("连接 Apple 日历与提醒事项").font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
                            Text("同步今日日程给 AI 协同排练，支持待办一键写回提醒事项").font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(.tertiary)
                    }.padding(.vertical, 2)
                }.buttonStyle(.plain)
            } else if events.isEmpty && reminders.isEmpty {
                Text("今天暂无 Apple 日历日程或未完成提醒").font(.footnote).foregroundStyle(.secondary)
            } else {
                ForEach(events.prefix(4)) { ev in
                    HStack(spacing: POSSpace.m) {
                        Image(systemName: "calendar").font(.subheadline).foregroundStyle(POSTheme.accent).frame(width: 22)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(ev.title).font(.subheadline.weight(.medium)).lineLimit(1)
                            Text(formatEventTime(ev)).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                        }
                        Spacer()
                        if let cal = ev.calendar, !cal.isEmpty { Text(cal).font(.caption2).foregroundStyle(.tertiary) }
                    }
                }
                ForEach(reminders.prefix(4)) { rem in
                    HStack(spacing: POSSpace.m) {
                        Image(systemName: rem.overdue == true ? "exclamationmark.circle.fill" : "circle")
                            .font(.subheadline).foregroundStyle(rem.overdue == true ? POSTheme.alert : .secondary).frame(width: 22)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(rem.title).font(.subheadline).lineLimit(1)
                            if let due = rem.local_due_date ?? Self.formatDay(rem.due), !due.isEmpty {
                                Text(rem.overdue == true ? "已逾期 · \(due)" : due)
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(rem.overdue == true ? POSTheme.alertText : .secondary)
                            }
                        }
                        Spacer()
                        if let list = rem.list, !list.isEmpty { Text(list).font(.caption2).foregroundStyle(.tertiary) }
                    }
                }
            }
        } header: {
            HStack {
                Text("日程与提醒")
                Spacer()
                if hasPermission {
                    Button { POSHaptic.light(); Task { await eventKit.refreshAndSyncIfAuthorized(engine: engine) } } label: {
                        Image(systemName: "arrow.clockwise").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                    }.buttonStyle(.plain)
                }
            }.textCase(nil)
        }
    }

    // MARK: - Plan, Inbox & Routine Rows

    private func planRow(icon: String, title: String, text: String, done: Bool) -> some View {
        let isRest = text.contains("休息") || text.isEmpty
        return HStack(spacing: POSSpace.m) {
            Button { POSHaptic.light(); bodyScope = .schedule; selectedTab = .body } label: {
                HStack(spacing: POSSpace.m) {
                    IconSquare(systemImage: icon, tint: POSTheme.body)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(title).font(.footnote).foregroundStyle(.secondary)
                        Text(text).font(.body).foregroundStyle(.primary).lineLimit(2)
                    }
                    Spacer(minLength: POSSpace.xs)
                }.frame(minHeight: 44).contentShape(Rectangle())
            }.buttonStyle(.plain)

            if done {
                POSToneLabel(tone: .good, text: "已完成")
            } else if !isRest {
                Button {
                    POSHaptic.light()
                    Task {
                        let (_, msg) = await eventKit.addCalendarEvent(
                            title: "\(title)：\(text)", start: defaultWorkoutStart(for: text),
                            durationMinutes: 60, notes: "由 PersonOS 今日安排写入"
                        )
                        POSToastCenter.shared.show(msg, style: .info)
                    }
                } label: {
                    Image(systemName: "calendar.badge.plus").font(.subheadline).foregroundStyle(POSTheme.accentText)
                        .frame(width: 36, height: 36).contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityLabel("加入 Apple 日历")
            }
        }
    }

    private func inboxRow(_ item: TriageItem, snapshot: PersonOSSnapshot) -> some View {
        let tone = POSTone(severity: item.severity)
        return VStack(alignment: .leading, spacing: 8) {
            Button { POSHaptic.light(); handleInboxTap(item) } label: {
                HStack(alignment: .top, spacing: POSSpace.m) {
                    Image(systemName: tone.symbol).font(.subheadline).foregroundStyle(tone.color).frame(width: 22).padding(.top, 2)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(item.title).font(.subheadline.weight(.semibold)).foregroundStyle(.primary).lineLimit(2)
                        if let detail = item.detail, !detail.isEmpty {
                            Text(detail).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                        }
                    }
                    Spacer(minLength: 4)
                    if let dom = item.domain_label, !dom.isEmpty {
                        Text(dom).font(.caption2).foregroundStyle(.tertiary).padding(.top, 2)
                    }
                }.contentShape(Rectangle())
            }.buttonStyle(.plain)

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    let canConfirmDraft = item.kind == "routine_draft" && item.routine_id != nil && item.routine_id != "memory_dream"
                    if canConfirmDraft, let rid = item.routine_id {
                        let conf = item.confirmation
                        let blocked = conf?.proposal_status == "blocked"
                        let busy = engine.confirmingRoutineId == rid
                        inboxPill(
                            busy ? "确认中…" : (conf?.action_label ?? "确认计划"),
                            icon: "checkmark.circle.fill",
                            fg: .white,
                            bg: blocked ? Color.gray : POSTheme.accent
                        ) {
                            guard !blocked, engine.confirmingRoutineId == nil else { return }
                            if conf?.has_xunji_changes == true {
                                pendingDraftConfirm = .forConfirm(routineId: rid, runId: item.run_id, confirmation: conf)
                            } else {
                                Task {
                                    let (ok, msg) = await engine.confirmRoutineDraft(routineId: rid, runId: item.run_id, action: "confirm")
                                    POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
                                }
                            }
                        }
                    }
                    if let prompt = item.action_prompt, !prompt.isEmpty, let onAskAI {
                        inboxPill(
                            item.action_label ?? "让 AI 处理",
                            icon: "sparkles",
                            fg: canConfirmDraft ? POSTheme.accentText : .white,
                            bg: canConfirmDraft ? POSTheme.accent.opacity(0.12) : POSTheme.accent
                        ) { onAskAI(prompt) }
                    }
                    if item.can_remind != false {
                        inboxPill("加提醒", icon: "bell.badge.plus", fg: POSTheme.accentText, bg: POSTheme.accent.opacity(0.12)) {
                            Task {
                                let (_, msg) = await eventKit.addReminder(title: item.reminder_title ?? item.title, dueDateISO: item.reminder_due_date, notes: item.detail)
                                POSToastCenter.shared.show(msg, style: .info)
                            }
                        }
                    }
                    inboxPill("已办", icon: "checkmark", fg: POSTheme.goodText, bg: POSTheme.good.opacity(0.12)) { triage(item, done: true) }
                    inboxPill("延后3天", icon: nil, fg: .secondary, bg: POSTheme.nestedSurface) { triage(item, done: false) }
                }.padding(.leading, 34)
            }
        }
        .padding(.vertical, 4)
        .swipeActions(edge: .leading, allowsFullSwipe: true) {
            Button { triage(item, done: true) } label: { Label("完成", systemImage: "checkmark") }.tint(.green)
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: true) {
            Button { triage(item, done: false) } label: { Label("延后", systemImage: "clock") }.tint(.orange)
        }
    }

    private func inboxPill(_ title: String, icon: String?, fg: Color, bg: Color, action: @escaping () -> Void) -> some View {
        Button { POSHaptic.light(); action() } label: {
            Group {
                if let icon { Label(title, systemImage: icon) } else { Text(title) }
            }
            .font(.caption.weight(fg == .white ? .semibold : .medium)).foregroundStyle(fg)
            .padding(.horizontal, fg == .white ? 10 : 9).padding(.vertical, 5).background(bg, in: Capsule())
        }.buttonStyle(.plain)
    }

    private func financeOverviewRow(_ snap: PersonOSSnapshot) -> some View {
        let fin = snap.financeData
        let alerts = fin?.attention_items ?? []
        let (text, tone): (String, POSTone?) = {
            if let first = alerts.first {
                let extra = alerts.count > 1 ? " 等 \(alerts.count) 项待关注" : ""
                return ("\(first.title)\(extra)", POSTone(severity: first.severity))
            }
            var parts: [String] = []
            if let nw = fin?.net_worth_cny {
                let lbl = fin?.has_cash_anchor == true ? "净资产" : "金融投资"
                parts.append("\(lbl) \(POSFormat.portfolioAmount(nw, exact: false))")
            } else if let since = snap.portfolio?.performance?.sinceInception {
                parts.append("投资 TWR \(POSFormat.signedPct(since))")
            }
            if fin?.has_cash_anchor == true, let cash = fin?.liquid_cash_cny {
                if let rw = fin?.runway_months {
                    parts.append("现金 \(POSFormat.portfolioAmount(cash, exact: false)) · 安全垫 \(String(format: "%.1f", rw))月")
                } else {
                    parts.append("现金 \(POSFormat.portfolioAmount(cash, exact: false))")
                }
            }
            if let mSpend = fin?.monthly_spend?.focus_month_spend_cny ?? snap.cashflow?.analytics?.focus_month_total_cny ?? snap.cashflow?.summary?.focus_month_spend_cny, mSpend > 0 {
                let mLbl = (fin?.monthly_spend?.focus_month ?? snap.cashflow?.analytics?.focus_month).map(POSDates.shortMonth) ?? "本月"
                parts.append("\(mLbl)消费 \(POSFormat.portfolioAmount(mSpend, exact: false))")
            }
            return (parts.isEmpty ? "查看净资产、投资持仓与收支账户" : parts.joined(separator: " · "), nil)
        }()
        return Button {
            POSHaptic.light()
            financeScope = .overview
            selectedTab = .finance
        } label: {
            HStack(spacing: POSSpace.m) {
                IconSquare(systemImage: "yensign.circle.fill", tint: POSTheme.investing)
                VStack(alignment: .leading, spacing: 2) {
                    Text("财务").font(.footnote).foregroundStyle(.secondary)
                    Text(text).font(.subheadline.weight(tone == nil ? .regular : .medium))
                        .foregroundStyle(tone?.textColor ?? .primary)
                        .lineLimit(2)
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(.tertiary)
            }.frame(minHeight: 44).contentShape(Rectangle())
        }
        .buttonStyle(.plain).accessibilityElement(children: .combine).accessibilityIdentifier("today.financeRow")
    }

    private func routinesOverviewRow(_ snap: PersonOSSnapshot) -> some View {
        let rt = snap.routines, list = rt?.routines ?? []
        let (text, tone): (String, POSTone?) = {
            guard let rt, rt.available == true else { return ("定时任务暂不可用", .caution) }
            if let f = list.first(where: { $0.latest_run?.status == "error" }) { return ("\(f.name ?? "任务")上次运行失败", .alert) }
            if let d = list.first(where: { $0.due == true }) { return ("\(d.name ?? "任务")待补跑", .caution) }
            if let draft = list.filter({ $0.id != "memory_dream" }).compactMap(\.latest_run).first(where: { $0.awaiting_confirmation == true && $0.status == "ok" }) {
                return ("\(draft.title ?? "训练计划草稿") 待确认", .caution)
            }
            if let nu = rt.next_upcoming, let name = nu.name {
                let nextStr = nu.next_trigger != nil ? POSDates.nextRunLabel(nu.next_trigger) : (nu.schedule_label ?? "")
                return ("下次：\(name) · \(nextStr)", nil)
            }
            return ("已启用 \(rt.enabled_count ?? 0) 项定时任务", nil)
        }()
        return Button { POSHaptic.light(); selectedTab = .routines } label: {
            HStack(spacing: POSSpace.m) {
                IconSquare(systemImage: "repeat", tint: POSTheme.routines)
                VStack(alignment: .leading, spacing: 2) {
                    Text("定时任务").font(.footnote).foregroundStyle(.secondary)
                    Text(text).font(.subheadline.weight(tone == nil ? .regular : .medium))
                        .foregroundStyle(tone?.textColor ?? .primary)
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(.tertiary)
            }.frame(minHeight: 44).contentShape(Rectangle())
        }
        .buttonStyle(.plain).accessibilityElement(children: .combine).accessibilityIdentifier("today.routinesRow")
    }

    // MARK: - Actions & Helpers

    private func restoreAllInbox() {
        POSHaptic.light(); inbox.restoreAll()
        Task {
            if !(await engine.performTriageAction(id: "", action: "restore_all")) {
                POSToastCenter.shared.show("恢复失败，请检查与 Mac Hub 的连接", style: .failure)
            }
        }
    }

    private func triage(_ item: TriageItem, done: Bool) {
        if done { POSHaptic.success(); inbox.markDone(item.id) } else { POSHaptic.light(); inbox.snooze(item.id, days: 3) }
        Task {
            let ok = await engine.performTriageAction(id: item.id, action: done ? "done" : "snooze", days: 3)
            if ok {
                POSToastCenter.shared.show(done ? "已标记完成" : "已延后 3 天", style: done ? .success : .info, actionTitle: "撤销") {
                    InboxState.shared.restore([item.id])
                    if !(await engine.performTriageAction(id: item.id, action: "restore")) {
                        POSToastCenter.shared.show("撤销同步失败，请稍后重试", style: .failure)
                    }
                }
            } else {
                inbox.restore([item.id])
                POSToastCenter.shared.show("同步失败，已回滚待办状态", style: .failure)
            }
        }
    }

    private func handleInboxTap(_ item: TriageItem) {
        if let slug = item.company_slug, !slug.isEmpty { activeSheet = .company(slug); return }
        if let doc = item.docRequest { activeDoc = doc; return }
        if let prompt = item.action_prompt, !prompt.isEmpty, let onAskAI { onAskAI(prompt); return }
        switch item.action_lens ?? item.domain {
        case "body": selectedTab = .body
        case "investing", "portfolio": financeScope = .investing; selectedTab = .finance
        case "cashflow": financeScope = .cashflow; selectedTab = .finance
        case "finance": financeScope = .overview; selectedTab = .finance
        case "routines": selectedTab = .routines
        default: showSystemSheet = true
        }
    }

    private func jumpToChart(_ mode: BodyChartMode) { bodyChartMode = mode; bodyScope = .vitals; selectedTab = .body }

    private func todaySlot(_ bodyData: BodyDomainPayload) -> WeekDaySummary? {
        let week = bodyData.this_week ?? [], today = POSDates.dayString(Date())
        return week.first(where: { $0.date == today }) ?? week.first(where: \.is_today)
    }

    private func cyclingText(_ slot: WeekDaySummary) -> String {
        if let act = slot.actual_cycling?.first {
            let name = act.name ?? "骑行"
            return act.tss.map { "\(name) · \(Int($0.rounded())) TSS" } ?? name
        }
        return slot.blueprint_cycling
    }

    private func defaultWorkoutStart(for text: String) -> Date {
        let cal = Calendar.current
        var c = cal.dateComponents([.year, .month, .day], from: Date())
        if text.contains("午") { c.hour = 12; c.minute = 15 }
        else if text.contains("早") || text.contains("晨") { c.hour = 7; c.minute = 30 }
        else { c.hour = 19; c.minute = 30 }
        return cal.date(from: c) ?? Date().addingTimeInterval(3600)
    }

    private func formatEventTime(_ ev: CalendarEventItem) -> String {
        if ev.all_day == true { return "全天" }
        let start = ev.local_time ?? POSDates.parseISO(ev.start).map { POSDates.hourMinute.string(from: $0) }
        let end = POSDates.parseISO(ev.end).map { POSDates.hourMinute.string(from: $0) }
        if let start, let end { return "\(start) – \(end)" }
        return start ?? "今日"
    }

    private static func formatDay(_ raw: String?) -> String? {
        guard let raw, !raw.isEmpty else { return nil }
        if let d = POSDates.parseISO(raw) { return POSDates.isoDay.string(from: d) }
        return String(raw.prefix(10))
    }
}

// MARK: - Subcomponents & Shared Primitives (Goals, Sparkline, IconSquare)

private struct TodayDateHeader: View {
    let snapshot: PersonOSSnapshot
    let pendingCount: Int
    let connection: ConnectionBadgeState

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(POSDates.zhMonthDayWeekday.string(from: Date())).font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
            Text(freshness).font(.footnote).foregroundStyle(.secondary)
        }
        .textCase(nil).padding(.bottom, POSSpace.xs).accessibilityElement(children: .combine)
    }

    private var freshness: String {
        var parts: [String] = []
        if let gen = POSDates.parseISO(snapshot.generated_at) {
            let rel = POSDates.relative(gen)
            parts.append(rel == "刚刚" ? "数据刚刚更新" : "数据 \(rel)更新")
        }
        if let lag = snapshot.body?.readiness?.data_lag_days, lag > 0 { parts.append("健康数据滞后 \(lag) 天") }
        if pendingCount > 0 { parts.append("待上传 \(pendingCount) 条") }
        if case .offlineCached = connection { parts.append("当前离线") }
        return parts.isEmpty ? "数据时间未知" : parts.joined(separator: " · ")
    }
}

private struct ReadinessHeaderButton: View {
    let readiness: ReadinessSummary
    let onTap: () -> Void

    var body: some View {
        let tone = readiness.toneValue
        Button(action: onTap) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: POSSpace.s) {
                    Image(systemName: tone.symbol).font(.title3).foregroundStyle(tone.color)
                    Text(readiness.displayLabel).font(.title3.weight(.bold)).foregroundStyle(tone.textColor)
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(.tertiary)
                }
                if tone != .good {
                    Text(readiness.displayHeadline).font(.subheadline).foregroundStyle(.primary).fixedSize(horizontal: false, vertical: true)
                }
                ForEach(Array((readiness.reasons ?? []).prefix(2)), id: \.self) {
                    Text($0).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                }
            }.padding(.vertical, 2).contentShape(Rectangle())
        }
        .buttonStyle(.plain).accessibilityElement(children: .combine)
        .accessibilityLabel("训练准入：\(readiness.displayLabel)。\(readiness.displayHeadline)")
        .accessibilityHint("打开恢复详情")
    }
}

private struct TodayMetricsRow: View {
    let bodyData: BodyDomainPayload
    let onSelect: (BodyChartMode) -> Void

    var body: some View {
        let sig = bodyData.readiness?.signals
        let recent = Array((bodyData.series_30d ?? []).suffix(14))
        let sleepTarget = bodyData.goalsData?.sleep?.target_hours
        let sleepHours = sig?.sleep?.hours
        let sleepShort = sleepTarget.flatMap { t in sleepHours.map { $0 < t } } ?? false

        POSMetricGrid(columns: 4) {
            TodayMetricTile(label: "夜间 HRV", value: POSFormat.hrv(sig?.hrv?.overnight_value ?? sig?.hrv?.value),
                            note: sig?.hrv?.delta_pct_vs_28d.map { "较 28 天 \(POSFormat.signed($0, digits: 0))%" },
                            tone: nil, points: recent.compactMap { $0.hrv_overnight ?? $0.hrv }, tint: POSTheme.recovery) { onSelect(.hrv) }
            TodayMetricTile(label: "静息心率", value: POSFormat.num(sig?.rhr?.value, "bpm", digits: 0),
                            note: sig?.rhr?.delta_bpm_vs_28d.map { "较基线 \(POSFormat.signed($0, digits: 1))" },
                            tone: nil, points: recent.compactMap(\.rhr), tint: .pink) { onSelect(.rhr) }
            TodayMetricTile(label: "睡眠", value: POSFormat.num(sleepHours, "h"),
                            note: sleepTarget.map { sleepShort ? "不足 \(POSFormat.num($0, "h"))" : "目标 \(POSFormat.num($0, "h"))" },
                            tone: sleepShort ? .caution : nil, points: recent.compactMap(\.sleep_hours), tint: POSTheme.recovery) { onSelect(.sleep) }
            TodayMetricTile(label: "TSB", value: POSFormat.signed(bodyData.cycling?.tsb, digits: 0),
                            note: bodyData.cycling?.acwr.map { "ACWR \(POSFormat.num($0, digits: 2))" },
                            tone: nil, points: recent.compactMap(\.tsb), tint: POSTheme.accent) { onSelect(.pmc) }
        }
        .padding(.vertical, POSSpace.xs)
    }
}

private struct TodayMetricTile: View {
    let label: String, value: String, note: String?, tone: POSTone?, points: [Double], tint: Color
    let action: () -> Void

    var body: some View {
        Button { POSHaptic.light(); action() } label: {
            VStack(alignment: .leading, spacing: 3) {
                Text(label).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                Text(value).font(.system(.headline, design: .rounded).monospacedDigit()).foregroundStyle(.primary).lineLimit(1).minimumScaleFactor(0.8)
                if let note {
                    HStack(spacing: 3) {
                        if let tone { Image(systemName: tone.symbol).font(.caption2).foregroundStyle(tone.color) }
                        Text(note).font(.caption2).foregroundStyle(tone?.textColor ?? .secondary).lineLimit(1).minimumScaleFactor(0.85)
                    }
                }
                if points.count >= 2 { Sparkline(points: points, tint: tint).frame(height: 20).accessibilityHidden(true) }
            }
            .padding(POSSpace.s).frame(maxWidth: .infinity, alignment: .leading)
            .background(POSTheme.nestedSurface, in: RoundedRectangle(cornerRadius: POSRadius.control, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(POSScaleButtonStyle()).accessibilityElement(children: .combine).accessibilityHint("打开趋势图")
    }
}

struct Sparkline: View {
    let points: [Double]
    let tint: Color

    var body: some View {
        let lo = points.min() ?? 0, hi = max(points.max() ?? 1, lo + 0.001)
        Chart(Array(points.enumerated()), id: \.offset) { idx, v in
            LineMark(x: .value("i", idx), y: .value("v", v))
                .foregroundStyle(tint).lineStyle(StrokeStyle(lineWidth: 1.5, lineCap: .round)).interpolationMethod(.catmullRom)
        }
        .chartXAxis(.hidden).chartYAxis(.hidden).chartYScale(domain: lo...hi)
    }
}

struct GoalRow: View {
    let item: GoalItem
    var compact: Bool = true

    var body: some View {
        let tone = item.tone
        VStack(alignment: .leading, spacing: POSSpace.xs) {
            HStack(alignment: .firstTextBaseline, spacing: POSSpace.s) {
                Image(systemName: tone.symbol).foregroundStyle(tone.color)
                Text(item.title ?? item.key).font(.subheadline.weight(.semibold))
                Spacer(minLength: POSSpace.s)
                Text("\(item.value_text ?? "—") / \(item.target_text ?? "—")")
                    .font(.system(.subheadline, design: .rounded).monospacedDigit()).foregroundStyle(.secondary)
                    .lineLimit(1).minimumScaleFactor(0.8)
            }
            if let pct = item.progress_pct {
                POSProgressBar(progress: pct / 100.0, tint: tone == .unknown ? .gray : tone.color, height: 6,
                               accessibilityTitle: "\(item.title ?? "")进度", accessibilityValueText: "\(Int(pct.rounded()))%")
            }
            if let summary = item.summary, !summary.isEmpty {
                Text(summary).font(.caption).foregroundStyle(.secondary).lineLimit(compact ? 1 : 2)
            }
            if !compact {
                if let detail = item.detail, !detail.isEmpty {
                    Text(detail).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
                if let nudge = item.nudge, !nudge.isEmpty {
                    Label(nudge, systemImage: "lightbulb").font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .padding(.vertical, POSSpace.xs).contentShape(Rectangle()).accessibilityElement(children: .combine)
    }

    static func localWkgFallback(_ cycling: CyclingPayload?, weightKg: Double?) -> GoalItem? {
        guard let wkg = cycling?.wkg else { return nil }
        let target = cycling?.target_wkg ?? 4.0
        let summary: String? = (cycling?.ftp != nil && (weightKg ?? 0) > 0)
            ? { let gap = target * weightKg! - cycling!.ftp!; return gap <= 0 ? "已达成" : "按当前体重还差约 \(Int(gap.rounded())) W" }()
            : nil
        return GoalItem(key: "wkg", title: "功体比", status: "info", value_text: String(format: "%.2f", wkg),
                        target_text: String(format: "%.1f W/kg", target), summary: summary, detail: nil, nudge: nil,
                        progress_pct: min(100, max(0, wkg / target * 100)))
    }
}

struct GoalsCard: View {
    let goals: GoalsPayload
    var body: some View {
        let items = goals.items ?? []
        VStack(alignment: .leading, spacing: POSSpace.m) {
            ForEach(Array(items.enumerated()), id: \.element.id) { idx, item in
                GoalRow(item: item, compact: false)
                if idx < items.count - 1 { POSDivider() }
            }
        }
    }
}

struct IconSquare: View {
    let systemImage: String
    let tint: Color
    var body: some View {
        Image(systemName: systemImage).font(.footnote.weight(.semibold)).foregroundStyle(.white)
            .frame(width: 28, height: 28).background(tint, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
            .accessibilityHidden(true)
    }
}
