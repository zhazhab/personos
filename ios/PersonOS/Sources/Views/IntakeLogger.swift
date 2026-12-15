import SwiftUI

/// Single entry point for quick intake logs from buttons, `personos://log` deep links, and App Shortcuts.
@MainActor
enum IntakeLogActions {
    @discardableResult
    static func log(kind: String, amount: Double, engine: SyncEngine? = nil, health: HealthKitManager? = nil) async -> String {
        let engine = engine ?? .shared
        let health = health ?? .shared
        let result = await engine.logIntake(kind: kind, amount: amount, health: health)
        switch result.outcome {
        case .synced:
            POSHaptic.success()
            POSToastCenter.shared.show(result.message, style: .success, actionTitle: "撤销") { await undo(result.undo, engine: engine, health: health) }
        case .queued:
            POSHaptic.warning()
            POSToastCenter.shared.show(result.message, style: .queued, actionTitle: "撤销") { await undo(result.undo, engine: engine, health: health) }
        case .failed:
            POSHaptic.error()
            POSToastCenter.shared.show(result.message, style: .failure)
        }
        return result.message
    }

    static func undo(_ token: IntakeUndoToken, engine: SyncEngine? = nil, health: HealthKitManager? = nil) async {
        let result = await (engine ?? .shared).undoIntake(token, health: health ?? .shared)
        switch result {
        case .undone(let msg): POSHaptic.success(); POSToastCenter.shared.show(msg, style: .info)
        case .queued(let msg): POSHaptic.warning(); POSToastCenter.shared.show(msg, style: .queued)
        case .failed(let msg): POSHaptic.error(); POSToastCenter.shared.show(msg, style: .failure)
        }
    }
}

/// Unified Daily Energy Balance + Carbs & Protein recommendation & quick-log card used by「今天」and「身体」.
struct IntakeQuickLogCard: View {
    @Environment(SyncEngine.self) var engine
    let intake: IntakeSummary
    var fueling: FuelingTarget? = nil
    var energy: BodyEnergyToday? = nil

    @State private var customKind: IntakeKind?
    @State private var customText = ""

    private var proteinGoal: Double {
        if let rec = energy?.recommended_protein_g ?? fueling?.recommended_protein_g, rec > 0 { return Double(rec) }
        if intake.protein_goal_g > 0 { return Double(intake.protein_goal_g) }
        if let r = fueling?.protein_g_range, r.count == 2 { return Double(r[0] + r[1]) / 2.0 }
        return 150
    }

    private var carbsGoal: Double {
        if let rec = energy?.recommended_carbs_g ?? fueling?.recommended_carbs_g, rec > 0 { return Double(rec) }
        if let g = intake.carbs_goal_g, g > 0 { return Double(g) }
        if let r = fueling?.carb_g_range, r.count == 2 { return Double(r[0] + r[1]) / 2.0 }
        return 0
    }

    var body: some View {
        VStack(alignment: .leading, spacing: POSSpace.m) {
            if let energy, let burn = energy.total_burn_kcal, burn > 0 {
                energyBalanceHeader(energy: energy, burn: burn)
            } else {
                HStack {
                    Label("今日热量", systemImage: "flame.fill").font(.subheadline.weight(.semibold))
                    Spacer()
                    Text((intake.calories_kcal ?? 0) > 0 ? "已摄入 \(Int((intake.calories_kcal ?? 0).rounded())) kcal" : "待同步消耗")
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    addCaloriesPill
                }
            }
            POSDivider()

            if let fueling, let line = Self.fuelingLine(fueling) {
                Text(line).font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }

            HStack(alignment: .top, spacing: POSSpace.l) {
                IntakeColumn(kind: .protein, current: intake.protein_g, goal: proteinGoal,
                             amounts: [25, 40], moreAmounts: [10, 15, 60],
                             onLog: { log(.protein, $0) }, onCustom: { askCustom(.protein) })
                IntakeColumn(kind: .carbs, current: intake.carbs_g ?? 0, goal: carbsGoal, hasValue: intake.carbs_g != nil,
                             amounts: [30, 60], moreAmounts: [15, 25, 80, 100],
                             onLog: { log(.carbs, $0) }, onCustom: { askCustom(.carbs) })
            }

            if let foods = intake.foods_today, !foods.isEmpty {
                let summary = foods.suffix(4).map { f in
                    (f.calories.flatMap { $0.isFinite && $0 > 0 && $0 <= 99_999 ? "\(f.name) \(Int($0.rounded()))kcal" : nil }) ?? f.name
                }.joined(separator: " · ")
                HStack(spacing: 6) {
                    Image(systemName: "fork.knife").font(.caption).foregroundStyle(.secondary)
                    Text(summary).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                }
            }

            if let last = engine.lastIntakeUndo, last.isUndoable {
                Button {
                    POSHaptic.light()
                    Task { await IntakeLogActions.undo(last) }
                } label: {
                    Label("撤销上一条（\(IntakeKind.formatAmount(kind: last.kind, amount: last.amount))）", systemImage: "arrow.uturn.backward")
                        .font(.footnote.weight(.medium)).foregroundStyle(POSTheme.accentText).frame(minHeight: 44)
                }
                .buttonStyle(.plain)
            }
        }
        .alert("记录\(customKind == .calories ? "膳食热量" : (customKind?.title ?? ""))",
               isPresented: Binding(get: { customKind != nil }, set: { if !$0 { customKind = nil } })) {
            TextField(customKind?.unitCN ?? "克", text: $customText).posKeyboardType(.numberPad)
            Button("取消", role: .cancel) { customKind = nil }
            Button("记录") {
                if let kind = customKind {
                    if let amt = Double(customText.trimmingCharacters(in: .whitespaces)), kind.validRange.contains(amt) {
                        log(kind, amt)
                    } else {
                        POSHaptic.warning()
                        POSToastCenter.shared.show(kind.validationHint, style: .failure)
                    }
                }
                customKind = nil
            }
        } message: {
            if let k = customKind { Text("输入本次\(k.title)（\(Int(k.validRange.lowerBound))–\(Int(k.validRange.upperBound)) \(k.unitCN)）") }
        }
    }

    private var addCaloriesPill: some View {
        Button { askCustom(.calories) } label: {
            Text("+记热量").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                .padding(.horizontal, 8).padding(.vertical, 3)
                .background(POSTheme.accent.opacity(0.12), in: Capsule())
        }.buttonStyle(.plain)
    }

    private func energyBalanceHeader(energy: BodyEnergyToday, burn: Double) -> some View {
        let sameDay = energy.same_day_ready ?? (energy.is_today == true)
        let logged = intake.calories_kcal ?? energy.intake_kcal
        let hasIntake = (logged ?? 0) > 0
        let intakeKcal = max(0, logged ?? 0)
        let targetKcal = max(1200, energy.target_intake_kcal ?? burn)
        let remaining = energy.remaining_kcal ?? (targetKcal - intakeKcal)
        let isOver = sameDay && remaining < -100
        let tint: Color = isOver ? POSTheme.alert : (sameDay && remaining < 150 ? POSTheme.caution : POSTheme.good)

        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Label(sameDay ? "今日热量收支" : "热量参考（\(POSDates.shortDate(energy.date ?? ""))）", systemImage: "flame.fill")
                    .font(.subheadline.weight(.semibold))
                Spacer()
                addCaloriesPill
            }
            HStack(spacing: POSSpace.m) {
                energyCol(sameDay ? "总消耗" : "参考消耗", "\(Int(burn.rounded()))",
                          sub: (energy.basal_kcal != nil && energy.active_kcal != nil) ? "基\(Int(energy.basal_kcal!.rounded()))+动\(Int(energy.active_kcal!.rounded()))" : nil)
                energyCol("今日已摄入", hasIntake ? "\(Int(intakeKcal.rounded()))" : "未记录",
                          valColor: hasIntake ? .primary : .secondary, sub: "建议 \(Int(targetKcal.rounded()))")
                energyCol(sameDay ? (remaining >= 0 ? "还可摄入" : "已超目标") : "建议摄入",
                          "\(Int((sameDay ? abs(remaining) : targetKcal).rounded())) kcal",
                          valColor: sameDay ? (isOver ? POSTheme.alertText : POSTheme.goodText) : POSTheme.accentText,
                          sub: (energy.target_deficit_kcal ?? 0) > 0 ? "含减脂缺口\(Int(energy.target_deficit_kcal!.rounded()))" : nil,
                          align: .trailing)
            }
            POSProgressBar(progress: hasIntake ? min(1.0, intakeKcal / targetKcal) : 0, tint: tint, height: 6,
                           accessibilityTitle: "今日热量进度",
                           accessibilityValueText: "已摄入 \(Int(intakeKcal.rounded())) 千卡，目标 \(Int(targetKcal.rounded())) 千卡")
        }
    }

    private func energyCol(_ title: String, _ val: String, valColor: Color = .primary, sub: String? = nil, align: HorizontalAlignment = .leading) -> some View {
        VStack(alignment: align, spacing: 2) {
            Text(title).font(.caption2).foregroundStyle(.secondary)
            Text(val).font(.system(.headline, design: .rounded).monospacedDigit().weight(.bold)).foregroundStyle(valColor)
            if let sub { Text(sub).font(.caption2.monospacedDigit()).foregroundStyle(.tertiary) }
        }
        .frame(maxWidth: .infinity, alignment: align == .trailing ? .trailing : .leading)
    }

    private func log(_ kind: IntakeKind, _ amount: Double) {
        POSHaptic.light()
        Task { await IntakeLogActions.log(kind: kind.rawValue, amount: amount) }
    }

    private func askCustom(_ kind: IntakeKind) { customText = ""; customKind = kind }

    static func fuelingLine(_ fuel: FuelingTarget) -> String? {
        var parts: [String] = []
        if let tier = fuel.tier_label, !tier.isEmpty { parts.append(tier) }
        if let c = fuel.carb_g_range, c.count == 2 { parts.append("建议碳水 \(c[0])–\(c[1]) g") }
        if let p = fuel.protein_g_range, p.count == 2 { parts.append("蛋白 \(p[0])–\(p[1]) g") }
        if fuel.tier != "rest", let ob = fuel.on_bike_g_per_h, ob.count == 2 { parts.append("骑行中 \(ob[0])–\(ob[1]) g/h") }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}

private struct IntakeColumn: View {
    let kind: IntakeKind
    let current, goal: Double
    var hasValue = true
    let amounts, moreAmounts: [Int]
    let onLog: (Double) -> Void
    let onCustom: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: POSSpace.s) {
            HStack(alignment: .firstTextBaseline, spacing: POSSpace.xs) {
                Text(kind.title).font(.subheadline.weight(.semibold))
                Spacer(minLength: POSSpace.xs)
                Text(valueText)
                    .font(.system(.subheadline, design: .rounded).monospacedDigit()).foregroundStyle(.secondary)
                    .lineLimit(1).minimumScaleFactor(0.8).contentTransition(.numericText())
                    .animation(.easeOut(duration: 0.2), value: current)
            }
            if hasValue {
                POSProgressBar(progress: goal > 0 ? current / goal : 0, tint: kind.tint, height: 8,
                               accessibilityTitle: "今日\(kind.title)",
                               accessibilityValueText: goal > 0 ? "\(Int(current.rounded())) \(kind.unitCN)，目标 \(Int(goal)) \(kind.unitCN)" : "\(Int(current.rounded())) \(kind.unitCN)")
            }
            HStack(spacing: POSSpace.s) {
                ForEach(amounts, id: \.self) { amount in
                    Button { onLog(Double(amount)) } label: {
                        Text("+\(amount) \(kind.unit)")
                            .font(.subheadline.weight(.semibold).monospacedDigit()).lineLimit(1).minimumScaleFactor(0.8)
                            .frame(maxWidth: .infinity, minHeight: 40)
                            .background(kind.tint.opacity(0.15), in: RoundedRectangle(cornerRadius: POSRadius.control, style: .continuous))
                            .foregroundStyle(.primary)
                    }
                    .buttonStyle(POSScaleButtonStyle())
                    .contextMenu {
                        ForEach(moreAmounts, id: \.self) { more in Button("+\(more) \(kind.unit)") { onLog(Double(more)) } }
                        Button("自定义数量…", systemImage: "keyboard", action: onCustom)
                    }
                    .accessibilityLabel("记录 \(amount) \(kind.unitCN)\(kind.title)")
                    .accessibilityHint("长按可选择其他数量")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var valueText: String {
        guard hasValue else { return goal > 0 ? "未记录 · 建议 \(Int(goal)) \(kind.unit)" : "未记录" }
        let cur = Int(current.rounded())
        return goal > 0 ? "\(cur) / \(Int(goal)) \(kind.unit)" : "\(cur) \(kind.unit)"
    }
}
