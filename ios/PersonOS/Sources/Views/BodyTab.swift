import SwiftUI

struct BodyTab: View {
    @Environment(HealthKitManager.self) var health
    @Environment(SyncEngine.self) var engine
    @Binding var scope: BodyScope
    @Binding var chartMode: BodyChartMode
    @Binding var activeDoc: DocSheetRequest?
    @Binding var showSystemSheet: Bool

    @State private var showCheckinSheet = false
    @State private var activeRide: RideSheetRequest?
    @State private var expandedDayId: String?

    var body: some View {
        let bodyData = engine.snapshot?.body
        NavigationStack {
            ScrollView {
                LazyVStack(spacing: POSSpace.xl) {
                    POSDomainGate(
                        isAvailable: bodyData?.available == true,
                        systemImage: "heart.text.square",
                        unconfiguredMessage: "配对后这里会显示训练、恢复和体重趋势。",
                        unavailableTitle: "身体数据暂不可用",
                        unavailableMessage: bodyData?.reason.map { "原因：\($0)。下拉可重新同步。" } ?? "下拉从 Mac 同步一次。",
                        onPair: { showSystemSheet = true }
                    ) {
                        if let bd = bodyData {
                            goalsSection(bd)
                            Picker("板块", selection: $scope) {
                                ForEach(BodyScope.allCases) { Text($0.rawValue).tag($0) }
                            }
                            .pickerStyle(.segmented).controlSize(.large)
                            .onChange(of: scope) { _, _ in POSHaptic.selection() }

                            switch scope {
                            case .vitals: vitalsContent(bd)
                            case .cycling: cyclingContent(bd)
                            case .strength: strengthContent(bd)
                            case .schedule: scheduleContent(bd)
                            }
                        }
                    }
                }
                .padding(.horizontal, POSSpace.l).padding(.top, POSSpace.s).padding(.bottom, POSSpace.xxxl)
            }
            .background(POSTheme.canvas)
            .navigationTitle("身体")
            .toolbar { ToolbarItem(placement: .posTopBarTrailing) { ConnectionToolbarButton(showSystemSheet: $showSystemSheet) } }
            .refreshable { await engine.syncAll(using: health, daysBack: 14, silent: false) }
            .sheet(isPresented: $showCheckinSheet) { MorningCheckinSheet() }
            .sheet(item: $activeRide) { RideTelemetrySheet(request: $0, ftp: engine.snapshot?.body?.cycling?.ftp) }
        }
    }

    @ViewBuilder
    private func goalsSection(_ bodyData: BodyDomainPayload) -> some View {
        let goals = bodyData.goalsData
            ?? GoalRow.localWkgFallback(bodyData.cycling, weightKg: bodyData.body_composition?.weight_kg)
                .map { GoalsPayload(available: true, as_of: nil, headline: nil, items: [$0], wkg: nil, weight: nil, sleep: nil) }
        if let goals, !(goals.items ?? []).isEmpty {
            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSSectionHeader("目标") {
                    if let asOf = goals.as_of { Text("截至 \(POSDates.shortDate(asOf))").foregroundStyle(.secondary) }
                }
                POSCard { GoalsCard(goals: goals) }
            }
        }
    }

    @ViewBuilder
    private func vitalsContent(_ bd: BodyDomainPayload) -> some View {
        if let series = bd.series_30d, !series.isEmpty {
            POSCard { BodyTelemetryChartCard(series: series, readiness: bd.readiness, targets: BodyChartTargets.from(bd), mode: $chartMode) }
        }
        if let rd = bd.readiness {
            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSSectionHeader("训练准入") { POSToneLabel(tone: rd.toneValue, text: rd.displayLabel) }
                POSCard {
                    VStack(alignment: .leading, spacing: POSSpace.m) {
                        Text(rd.displayHeadline).font(.headline).fixedSize(horizontal: false, vertical: true)
                        if let sig = rd.signals {
                            POSMetricGrid(columns: 4) {
                                POSStatTile(label: "夜间 HRV", value: POSFormat.hrv(sig.hrv?.overnight_value ?? sig.hrv?.value), tint: POSTheme.recovery)
                                POSStatTile(label: "静息心率", value: POSFormat.num(sig.rhr?.value, "bpm", digits: 0), tint: .pink)
                                POSStatTile(label: "睡眠", value: POSFormat.num(sig.sleep?.hours, "h"), tint: POSTheme.recovery)
                                POSStatTile(label: "腕温", value: POSFormat.signed(sig.wrist_temp?.delta_c_vs_28d, "°C", digits: 1))
                            }
                        }
                        if let reasons = rd.reasons, !reasons.isEmpty {
                            VStack(alignment: .leading, spacing: POSSpace.xs) {
                                ForEach(reasons, id: \.self) { r in
                                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                                        Text("•").foregroundStyle(.tertiary)
                                        Text(r).font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("热量与营养建议") {
                Button { POSHaptic.light(); showCheckinSheet = true } label: {
                    Label("晨起打卡", systemImage: "scalemass").font(.subheadline.weight(.medium))
                        .foregroundStyle(POSTheme.accentText).frame(minHeight: 44)
                }.buttonStyle(.plain)
            }
            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    if let it = bd.intake { IntakeQuickLogCard(intake: it, fueling: bd.fueling, energy: bd.energy_today) }
                    else { Text("今天还没有热量 / 蛋白 / 碳水数据").font(.subheadline).foregroundStyle(.secondary) }
                    if let bc = bd.body_composition {
                        POSDivider()
                        Text("体重 \(POSFormat.num(bc.weight_kg, "kg")) · 体脂 \(POSFormat.num(bc.body_fat_pct, "%"))\(bc.weight_date.map { " · \(POSDates.shortDate($0)) 称重" } ?? "")")
                            .font(.footnote.monospacedDigit()).foregroundStyle(.secondary)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func cyclingContent(_ bd: BodyDomainPayload) -> some View {
        if let cyc = bd.cycling {
            POSCard {
                POSMetricGrid(columns: 4) {
                    POSStatTile(label: "FTP", value: POSFormat.num(cyc.ftp, "W", digits: 0), tint: .purple)
                    POSStatTile(label: "W/kg", value: (bd.goalsData?.wkg?.target).map { "\(POSFormat.num(cyc.wkg, digits: 2)) / \(POSFormat.num($0, digits: 1))" } ?? POSFormat.num(cyc.wkg, digits: 2), tint: .blue)
                    POSStatTile(label: "CTL", value: POSFormat.num(cyc.ctl, digits: 0), tint: .blue)
                    POSStatTile(label: "TSB", value: POSFormat.signed(cyc.tsb, digits: 0), tint: .gray)
                }
            }
            if let pc = cyc.power_curves, !(pc.anchors ?? []).isEmpty {
                VStack(alignment: .leading, spacing: POSSpace.s) {
                    POSSectionHeader("生涯功率曲线") { Text("1–60 分钟").foregroundStyle(.secondary) }
                    POSCard {
                        CareerPowerCurveCard(powerCurves: pc, wkgTarget: bd.goalsData?.wkg?.target ?? cyc.target_wkg) { activeRide = $0 }
                    }
                }
            }
            if let seiler = cyc.seiler_tid_28d { POSCard { SeilerPolarizationCard(seiler: seiler) } }
            let rides = Array((cyc.recent_activities ?? []).prefix(8))
            if !rides.isEmpty {
                VStack(alignment: .leading, spacing: POSSpace.s) {
                    POSSectionHeader("最近骑行") { Text("近 7 天 \(POSFormat.num(cyc.tss_7d, "TSS", digits: 0))").monospacedDigit().foregroundStyle(.secondary) }
                    POSDividedCardList(items: rides) { ride in
                        Button {
                            if let aid = ride.activity_id, !aid.isEmpty {
                                POSHaptic.light(); activeRide = RideSheetRequest(activityId: aid, title: ride.name ?? ride.date ?? "骑行")
                            }
                        } label: {
                            HStack(spacing: POSSpace.m) {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(ride.name ?? ride.type ?? "骑行").font(.subheadline.weight(.semibold)).foregroundStyle(.primary).lineLimit(1)
                                    Text("\(ride.date.map(POSDates.shortDate) ?? "") · \(POSFormat.num(ride.distance_km, "km")) · 爬升 \(POSFormat.num(ride.elevation_m, "m", digits: 0)) · NP \(POSFormat.num(ride.normalized_power ?? ride.avg_power, "W", digits: 0))")
                                        .font(.footnote.monospacedDigit()).foregroundStyle(.secondary).lineLimit(1).minimumScaleFactor(0.85)
                                }
                                Spacer(minLength: POSSpace.s)
                                VStack(alignment: .trailing, spacing: 2) {
                                    Text("\(Int((ride.tss ?? 0).rounded())) TSS").font(.subheadline.monospacedDigit().weight(.semibold)).foregroundStyle(.primary)
                                    if let hr = ride.avg_hr { Text("\(Int(hr.rounded())) bpm").font(.footnote.monospacedDigit()).foregroundStyle(.secondary) }
                                }
                                Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(.tertiary)
                            }
                            .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m).contentShape(Rectangle())
                        }.buttonStyle(.plain)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func strengthContent(_ bd: BodyDomainPayload) -> some View {
        if let st = bd.strength {
            let done = st.recorded_sessions_total ?? st.completed_sessions_total ?? 0
            let total = max(st.planned_sessions_total ?? 1, 1)
            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    HStack(alignment: .firstTextBaseline) {
                        POSHeroStat(label: st.phase_label ?? "力量周期", value: "第 \(st.current_week ?? 0) 周", unit: "/ 12")
                        Spacer()
                        VStack(alignment: .trailing, spacing: 2) {
                            Text("累计课次").font(.footnote).foregroundStyle(.secondary)
                            Text("\(done) / \(st.planned_sessions_total ?? 0)").font(.system(.title3, design: .rounded).monospacedDigit().weight(.bold))
                        }.accessibilityElement(children: .combine)
                    }
                    POSProgressBar(progress: Double(done) / Double(total), tint: POSTheme.body,
                                   accessibilityTitle: "12 周力量课程进度", accessibilityValueText: "已完成 \(done) 课，共 \(st.planned_sessions_total ?? 0) 课")
                }
            }
            if let e1rms = st.latest_e1rm, !e1rms.isEmpty {
                VStack(alignment: .leading, spacing: POSSpace.s) {
                    POSSectionHeader("主项 e1RM")
                    POSCard { StrengthE1RMChartCard(entries: Array(e1rms.values)) }
                }
            }
            if let rep = bd.latest_strength_report, let exs = rep.exercises, !exs.isEmpty {
                VStack(alignment: .leading, spacing: POSSpace.s) {
                    POSSectionHeader("最近训练") { Text(rep.date.map(POSDates.shortDate) ?? "").monospacedDigit().foregroundStyle(.secondary) }
                    POSDividedCardList(items: exs) { ex in
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text(ex.exercise).font(.subheadline.weight(.medium))
                                    if ex.is_new_pr == true { POSToneLabel(tone: .good, text: "新 PR") }
                                }
                                if let delta = ex.delta_e1rm { Text("较上次 \(POSFormat.signed(delta, "kg"))").font(.footnote).foregroundStyle(.secondary) }
                            }
                            Spacer()
                            Text(POSFormat.num(ex.best_e1rm, "kg")).font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.bold))
                        }
                        .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m).accessibilityElement(children: .combine)
                    }
                }
            }
        }
        if let briefs = bd.research_briefs, !briefs.isEmpty {
            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSSectionHeader("科研周报")
                POSDividedCardList(items: Array(briefs.prefix(6))) { b in
                    Button {
                        POSHaptic.light()
                        activeDoc = DocSheetRequest(domain: "body", path: b.doc_path, title: b.title, subtitle: "科研周报 · \(b.date)")
                    } label: {
                        HStack(spacing: POSSpace.m) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(b.title).font(.subheadline.weight(.medium)).foregroundStyle(.primary).lineLimit(2)
                                Text(b.date).font(.footnote.monospacedDigit()).foregroundStyle(.secondary)
                            }
                            Spacer()
                            Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(.tertiary)
                        }
                        .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m).contentShape(Rectangle())
                    }.buttonStyle(.plain)
                }
            }
        }
    }

    private func scheduleContent(_ bd: BodyDomainPayload) -> some View {
        let week = bd.this_week ?? []
        let activeOpenId = expandedDayId ?? week.first(where: \.is_today)?.id
        return VStack(spacing: POSSpace.m) {
            ForEach(week) { day in
                let isOpen = activeOpenId == day.id
                Button {
                    POSHaptic.selection()
                    withAnimation(.spring(response: 0.28, dampingFraction: 0.85)) {
                        expandedDayId = (isOpen && expandedDayId != nil) ? "" : day.id
                    }
                } label: {
                    VStack(alignment: .leading, spacing: POSSpace.s) {
                        HStack(spacing: POSSpace.s) {
                            Text(day.day_cn).font(.headline).foregroundStyle(.primary)
                            Text(POSDates.shortDate(day.date)).font(.subheadline.monospacedDigit()).foregroundStyle(.secondary)
                            if day.is_today { StatusPill(text: "今天", color: POSTheme.accent) }
                            Spacer()
                            if let sl = day.health?.sleep_hours { Text("睡眠 \(POSFormat.num(sl, "h"))").font(.footnote.monospacedDigit()).foregroundStyle(.secondary) }
                            Image(systemName: isOpen ? "chevron.up" : "chevron.down").font(.footnote.weight(.semibold)).foregroundStyle(.tertiary)
                        }
                        VStack(alignment: .leading, spacing: 6) {
                            scheduleLine(icon: "figure.outdoor.cycle", text: day.actual_cycling?.first?.name ?? day.blueprint_cycling, done: day.actual_cycling?.isEmpty == false)
                            scheduleLine(icon: "dumbbell.fill", text: day.actual_strength?.first?.title ?? day.blueprint_strength, done: day.actual_strength?.isEmpty == false)
                        }
                        if isOpen, let h = day.health {
                            POSMetricGrid(columns: 4) {
                                POSStatTile(label: "夜间 HRV", value: POSFormat.hrv(h.hrv_sdnn_overnight ?? h.hrv_sdnn), tint: POSTheme.recovery)
                                POSStatTile(label: "静息心率", value: POSFormat.num(h.resting_hr, "bpm", digits: 0), tint: .pink)
                                POSStatTile(label: "步数", value: h.steps.map { "\($0)" } ?? "—")
                                POSStatTile(label: "体重", value: POSFormat.num(h.weight_kg, "kg"))
                            }.transition(.opacity)
                        }
                    }
                    .padding(POSSpace.l).frame(maxWidth: .infinity, alignment: .leading)
                    .background(day.is_today ? POSTheme.accent.opacity(0.08) : POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
                    .background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityHint(isOpen ? "收起当日健康数据" : "展开当日健康数据")
            }
        }
    }

    private func scheduleLine(icon: String, text: String, done: Bool) -> some View {
        HStack(spacing: POSSpace.s) {
            Image(systemName: icon).font(.footnote).foregroundStyle(done ? POSTheme.good : .secondary).frame(width: 20)
            Text(text).font(.subheadline).foregroundStyle(.primary).lineLimit(2)
            if done { Spacer(minLength: POSSpace.xs); POSToneLabel(tone: .good, text: "已完成") }
        }
    }
}

struct MorningCheckinSheet: View {
    @Environment(SyncEngine.self) var engine
    @Environment(HealthKitManager.self) var health
    @Environment(\.dismiss) private var dismiss

    @State private var prefillNote: String?
    @State private var date = Date()
    @State private var weightText = ""
    @State private var bfText = ""
    @State private var waistText = ""
    @State private var fatigue = 0
    @State private var soreness = 0
    @State private var note = ""
    @State private var feedback = ""

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    DatePicker("日期", selection: $date, displayedComponents: .date)
                    TextField("体重（kg）", text: $weightText).posKeyboardType(.decimalPad)
                    TextField("体脂率（%）", text: $bfText).posKeyboardType(.decimalPad)
                    TextField("腰围（cm）", text: $waistText).posKeyboardType(.decimalPad)
                } header: { Text("体成分") } footer: { if let prefillNote { Text(prefillNote) } }

                Section("主观感受") {
                    Picker("疲劳度", selection: $fatigue) {
                        ForEach(["未填", "1 · 轻松", "2 · 轻微", "3 · 较高", "4 · 极度"].indices, id: \.self) { i in
                            Text(["未填", "1 · 轻松", "2 · 轻微", "3 · 较高", "4 · 极度"][i]).tag(i)
                        }
                    }
                    Picker("肌肉酸痛", selection: $soreness) {
                        ForEach(["未填", "1 · 无感", "2 · 轻微", "3 · 较重", "4 · 极重"].indices, id: \.self) { i in
                            Text(["未填", "1 · 无感", "2 · 轻微", "3 · 较重", "4 · 极重"][i]).tag(i)
                        }
                    }
                    TextField("备注", text: $note)
                }
                if !feedback.isEmpty { Section { Text(feedback).font(.footnote).foregroundStyle(.secondary) } }
            }
            .navigationTitle("晨起打卡").posNavTitleDisplayMode(.inline)
            .task { await prefillFromHealth() }
            .toolbar {
                ToolbarItem(placement: .posSheetLeading) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .posSheetTrailing) {
                    Button(engine.isBusy ? "保存中…" : "保存") { Task { await submit() } }.fontWeight(.semibold).disabled(engine.isBusy)
                }
            }
        }.presentationBackground(POSTheme.canvas)
        #if os(macOS)
        .frame(minWidth: 460, minHeight: 460)
        #endif
    }

    private func prefillFromHealth() async {
        guard weightText.isEmpty, bfText.isEmpty else { return }
        let latest = await health.latestBodyComposition()
        if let w = latest.weightKg { weightText = String(format: "%.1f", w) }
        if let bf = latest.bodyFatPct { bfText = String(format: "%.1f", bf) }
        if latest.weightKg != nil || latest.bodyFatPct != nil {
            let when = latest.date.map { Calendar.current.isDateInToday($0) ? "今天" : POSDates.shortDate(POSDates.dayString($0)) } ?? ""
            prefillNote = "已用 Apple 健康\(when.isEmpty ? "" : " \(when) ")的记录预填，可直接修改。"
        }
    }

    private func submit() async {
        let payload = CheckinPayload(
            date: POSDates.dayString(date), weight_kg: Double(weightText), body_fat_pct: Double(bfText),
            abdomen_cm: Double(waistText), fatigue: fatigue == 0 ? nil : fatigue, soreness: soreness == 0 ? nil : soreness,
            sleep_quality: nil, note: note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : note
        )
        feedback = await engine.submitCheckin(payload)
        if feedback.contains("已保存") || feedback.contains("已加入") { POSHaptic.success(); note = ""; dismiss() }
    }
}
