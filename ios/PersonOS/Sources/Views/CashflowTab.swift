import Charts
import SwiftUI

/// 「收支」分段内容 — 嵌入统一「财务」Tab（保留全部月度消费、占比/金额双模式图、订阅与资金往来，新增精简「账户与负债快照」分组卡）。
struct CashflowSegmentContent: View {
    @Environment(SyncEngine.self) var engine
    @Binding var showExactNumbers: Bool
    let accountsOverview: CashflowAccountsOverview?
    let onOpenTransactions: (String?, String?) -> Void
    let onTapAccount: (CashflowAccountItem) -> Void
    let onAddAccount: () -> Void
    let onPair: () -> Void

    @State private var selectedMonth: String?
    @State private var monthlyChartMode = 0 // 0 = 占比 %, 1 = 金额 ¥

    private static func categoryColor(_ category: String) -> Color {
        switch category {
        case "餐饮": Color(red: 0.94, green: 0.45, blue: 0.25)
        case "购物日用": Color(red: 0.24, green: 0.52, blue: 0.96)
        case "交通出行": Color(red: 0.16, green: 0.68, blue: 0.62)
        case "云与开发": Color(red: 0.55, green: 0.36, blue: 0.92)
        case "骑行与运动": Color(red: 0.20, green: 0.72, blue: 0.42)
        case "文娱休闲": Color(red: 0.92, green: 0.65, blue: 0.16)
        case "订阅与数字服务": Color(red: 0.85, green: 0.32, blue: 0.56)
        case "医疗与生活服务": Color(red: 0.40, green: 0.62, blue: 0.78)
        default: Color.secondary.opacity(0.55)
        }
    }

    private func activeMonth(for cf: CashflowDomainPayload) -> String? {
        let months = cf.months_series ?? []
        let fallback = ((cf.summary?.current_month_spend_cny ?? 0) == 0 && !months.isEmpty) ? months.last?.month : cf.summary?.current_month
        return selectedMonth ?? cf.analytics?.focus_month ?? cf.summary?.focus_month ?? fallback
    }

    private func openTransactions(month: String? = nil, category: String? = nil) {
        onOpenTransactions(month, category)
    }

    private func fmtAmt(_ value: Double?) -> String {
        guard let value, value.isFinite else { return "—" }
        return POSFormat.portfolioAmount(value, exact: showExactNumbers)
    }

    var body: some View {
        let cf = engine.snapshot?.cashflow
        let effAccounts = accountsOverview ?? cf?.accounts_overview
        let hasAnything = cf?.available == true || effAccounts?.has_any_account == true

        POSDomainGate(
            isAvailable: hasAnything || engine.isConfigured,
            systemImage: "creditcard",
            unconfiguredMessage: "配对后这里会显示账户余额快照、历史消费占比、月度趋势、固定订阅和资金往来。",
            unavailableTitle: "收支数据暂不可用",
            unavailableMessage: cf?.reason.map { "原因：\($0)。下拉可重新同步。" } ?? "Mac 上还没有生成账单快照。",
            onPair: onPair
        ) {
            if let cf, cf.available == true {
                let activeM = activeMonth(for: cf)
                heroSection(cf: cf, activeMonth: activeM)
            }
            accountsSnapshotSection(effAccounts)
            if let cf, cf.available == true {
                let activeM = activeMonth(for: cf)
                historicalShareSection(cf: cf)
                monthlyShareSection(cf: cf, activeMonth: activeM)
                subscriptionsSection(cf: cf)
                transfersSection(cf: cf)
            } else {
                POSCard {
                    Text(cf?.reason.map { "消费账单暂不可用（\($0)）" } ?? "尚未同步消费账单明细，你仍可以先维护上方账户余额。")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
            }
        }
    }

    // MARK: - 0. Accounts & Liabilities Snapshot

    private struct AccountGroupBucket: Identifiable {
        let id: String, title: String, subtitle: String, tint: Color, isLiability: Bool, accounts: [CashflowAccountItem]
        var totalCny: Double { accounts.compactMap(\.balance_cny).reduce(0, +) }
    }

    private func groupedAccounts(from ov: CashflowAccountsOverview?) -> [AccountGroupBucket] {
        let all = ov?.accounts ?? []
        let cash = all.filter { $0.category_group == "liquid_cash" || $0.type == "debit" || $0.type == "mmf" || $0.type == "brokerage_cash" }
        let credit = all.filter { $0.category_group == "credit_due" || $0.type == "credit" }
        let illiquidAndLoans = all.filter { $0.category_group == "illiquid_assets" || $0.category_group == "loans" || $0.type == "housing_fund" || $0.type == "loan" }
        return [
            AccountGroupBucket(id: "cash", title: "流动现金与货基", subtitle: "储蓄卡 / 余额宝 / 零钱通 / 券商闲置", tint: POSTheme.good, isLiability: false, accounts: cash),
            AccountGroupBucket(id: "credit", title: "信用卡待还", subtitle: "当期未还账单与待还余额", tint: POSTheme.alert, isLiability: true, accounts: credit),
            AccountGroupBucket(id: "illiquid_loan", title: "公积金与房贷", subtitle: "公积金余额、房贷/消费贷余额", tint: POSTheme.accent, isLiability: false, accounts: illiquidAndLoans),
        ].filter { !$0.accounts.isEmpty }
    }

    @ViewBuilder
    private func accountsSnapshotSection(_ ov: CashflowAccountsOverview?) -> some View {
        let buckets = groupedAccounts(from: ov)
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("账户与负债快照") {
                Text("随银行短信与招行邮件自动同步")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }

            if buckets.isEmpty {
                POSCard {
                    HStack(alignment: .top, spacing: POSSpace.m) {
                        Image(systemName: "arrow.triangle.2.circlepath.circle.fill")
                            .font(.title3)
                            .foregroundStyle(POSTheme.good)
                        VStack(alignment: .leading, spacing: 4) {
                            Text("全自动余额同步已就绪")
                                .font(.subheadline.weight(.semibold))
                            Text("收到银行动账短信、公积金短信或招行账单邮件后自动归集余额，无需手动录入。")
                                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            } else {
                ForEach(buckets) { bucket in
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            POSDot(color: bucket.tint, size: 7)
                            Text(bucket.title).font(.caption.weight(.bold)).foregroundStyle(.secondary)
                            Spacer()
                            Text(fmtAmt(bucket.totalCny))
                                .font(.caption.monospacedDigit().weight(.semibold))
                                .foregroundStyle(bucket.isLiability ? POSTheme.alertText : .secondary)
                        }
                        .padding(.horizontal, 4)

                        POSDividedCardList(items: bucket.accounts) { acct in
                            accountRow(acct)
                        }
                    }
                }
            }
        }
    }

    private func accountRow(_ acct: CashflowAccountItem) -> some View {
        let isLiab = acct.is_liability == true || acct.type == "credit" || acct.type == "loan"
        let isAuto = acct.is_auto == true
        let staleText: String = {
            if isAuto {
                let lbl = (acct.source_label?.isEmpty == false ? acct.source_label! : "自动同步")
                if let d = acct.as_of, !d.isEmpty { return "\(lbl) · \(POSDates.shortDate(d))" }
                return lbl
            }
            if acct.balance_cny == nil { return "等待自动同步" }
            if let days = acct.stale_days {
                if days == 0 { return "今日更新" }
                return "\(days) 天前更新"
            }
            if let d = acct.as_of, !d.isEmpty { return "\(POSDates.shortDate(d)) 更新" }
            return "已更新"
        }()

        return Button {
            POSHaptic.light()
            onTapAccount(acct)
        } label: {
            HStack(spacing: POSSpace.m) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(acct.name).font(.subheadline.weight(.semibold)).foregroundStyle(.primary).lineLimit(1)
                        if let tl = acct.type_label, !tl.isEmpty {
                            Text(tl).font(.caption2).foregroundStyle(.secondary)
                                .padding(.horizontal, 6).padding(.vertical, 2)
                                .background(POSTheme.nestedSurface, in: Capsule())
                        }
                        if isAuto {
                            StatusPill(text: "自动", color: POSTheme.good)
                        }
                    }
                    HStack(spacing: 6) {
                        if let inst = acct.institution, !inst.isEmpty {
                            Text(inst).font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                            Text("·").font(.caption2).foregroundStyle(.tertiary)
                        }
                        Text(staleText)
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 8)
                HStack(spacing: 6) {
                    if let bal = acct.balance_cny {
                        Text((isLiab && bal > 0 ? "-" : "") + fmtAmt(bal))
                            .font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.bold))
                            .foregroundStyle(isLiab && bal > 0 ? POSTheme.alertText : .primary)
                            .contentTransition(.numericText())
                    } else {
                        Text("—").font(.caption).foregroundStyle(.tertiary)
                    }
                    Image(systemName: "chevron.right").font(.caption2.weight(.semibold)).foregroundStyle(.tertiary)
                }
            }
            .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("finance.accountRow.\(acct.account_id)")
    }

    // MARK: - 1. Hero & Historical Share

    @ViewBuilder
    private func heroSection(cf: CashflowDomainPayload, activeMonth: String?) -> some View {
        if let s = cf.summary {
            let a = cf.analytics, months = cf.months_series ?? []
            let activePoint = months.first(where: { $0.month == activeMonth })
            let displaySpend = activePoint?.total_cny ?? a?.focus_month_total_cny ?? s.focus_month_spend_cny ?? s.current_month_spend_cny ?? 0
            let momVal = activePoint?.mom_pct ?? a?.focus_month_mom_pct
            let subMonthly = s.estimated_monthly_subs_cny ?? 0
            let subAnnual = s.estimated_annual_subs_cny ?? a?.annual_subs_cny ?? (subMonthly * 12)
            let monthsCovered = a?.months_covered ?? s.months_covered ?? months.count

            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSCard {
                    VStack(alignment: .leading, spacing: POSSpace.m) {
                        HStack(alignment: .top) {
                            VStack(alignment: .leading, spacing: 4) {
                                POSHeroStat(label: "\(activeMonth ?? "最近账单月") 净消费", value: fmtAmt(displaySpend))
                                if let momVal {
                                    Text("较上月 \(momVal >= 0 ? "+" : "")\(String(format: "%.1f%%", momVal))")
                                        .font(.caption.monospacedDigit().weight(.medium))
                                        .foregroundStyle(momVal > 10 ? POSTheme.alertText : (momVal < 0 ? POSTheme.goodText : .secondary))
                                }
                            }
                            Spacer()
                            VStack(alignment: .trailing, spacing: 3) {
                                Text("历史月均（\(monthsCovered)月）").font(.caption).foregroundStyle(.secondary)
                                Text(fmtAmt(a?.monthly_avg_cny ?? s.monthly_avg_cny))
                                    .font(.system(.title3, design: .rounded).monospacedDigit().weight(.bold))
                                if let pTot = a?.period_total_cny ?? s.period_total_cny {
                                    Text("累计 \(fmtAmt(pTot))").font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                                }
                            }
                        }
                        POSDivider()
                        HStack(spacing: POSSpace.m) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("固定订阅").font(.caption).foregroundStyle(.secondary)
                                Text("\(POSFormat.cny(subMonthly))/月 · 年化 \(POSFormat.cny(subAnnual))")
                                    .font(.footnote.monospacedDigit().weight(.semibold))
                            }
                            Spacer()
                            if let atRisk = s.at_risk_subscriptions_count, atRisk > 0 {
                                POSToneLabel(tone: .alert, text: "\(atRisk) 项异常")
                            } else if let fixedShare = a?.fixed_subs_share_pct, fixedShare > 0 {
                                Text("占月均 \(String(format: "%.1f%%", fixedShare))").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
                POSFreshnessFooter(generatedAt: cf.generated_at)
            }
        }
    }

    @ViewBuilder
    private func historicalShareSection(cf: CashflowDomainPayload) -> some View {
        let catTotals = cf.analytics?.category_totals ?? []
        if !catTotals.isEmpty {
            let periodTotal = cf.analytics?.period_total_cny ?? catTotals.reduce(0) { $0 + $1.total_cny }
            let monthsCovered = cf.analytics?.months_covered ?? cf.summary?.months_covered ?? 0
            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSSectionHeader("历史消费占比") {
                    if let s = cf.analytics?.period_start, let e = cf.analytics?.period_end {
                        Text("\(s) – \(e)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    }
                }
                POSCard {
                    VStack(alignment: .leading, spacing: POSSpace.l) {
                        HStack(spacing: POSSpace.l) {
                            ZStack {
                                Chart(catTotals) { c in
                                    SectorMark(angle: .value("金额", c.total_cny), innerRadius: .ratio(0.62), outerRadius: .ratio(0.96), angularInset: 1.5)
                                        .cornerRadius(3).foregroundStyle(Self.categoryColor(c.category))
                                }.frame(width: 124, height: 124)
                                VStack(spacing: 2) {
                                    Text(POSFormat.compactCNY(periodTotal)).font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.bold))
                                    Text(monthsCovered > 0 ? "\(monthsCovered)个月" : "全周期").font(.caption2).foregroundStyle(.secondary)
                                }
                            }
                            VStack(alignment: .leading, spacing: 7) {
                                ForEach(Array(catTotals.prefix(5))) { c in
                                    Button { POSHaptic.selection(); openTransactions(category: c.category) } label: {
                                        HStack(spacing: 6) {
                                            POSDot(color: Self.categoryColor(c.category), size: 8)
                                            Text(c.category).font(.caption.weight(.medium)).foregroundStyle(.primary).lineLimit(1)
                                            Spacer(minLength: 4)
                                            Text(String(format: "%.1f%%", c.share_pct ?? 0)).font(.caption.monospacedDigit().weight(.semibold)).foregroundStyle(.primary)
                                        }.contentShape(Rectangle())
                                    }.buttonStyle(.plain)
                                }
                            }.frame(maxWidth: .infinity)
                        }
                        POSDivider()
                        VStack(spacing: 10) {
                            ForEach(catTotals) { c in
                                let pct = c.share_pct ?? 0
                                Button { POSHaptic.selection(); openTransactions(category: c.category) } label: {
                                    VStack(alignment: .leading, spacing: 4) {
                                        HStack {
                                            HStack(spacing: 6) {
                                                POSDot(color: Self.categoryColor(c.category), size: 7)
                                                Text(c.category).font(.subheadline.weight(.medium)).foregroundStyle(.primary)
                                            }
                                            Spacer()
                                            Text(String(format: "%.1f%%", pct)).font(.subheadline.monospacedDigit().weight(.semibold)).foregroundStyle(.primary)
                                            Text("· 月均 \(POSFormat.cny(c.monthly_avg_cny))").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                        }
                                        POSProgressBar(progress: min(1.0, max(0.0, pct / 100.0)), tint: Self.categoryColor(c.category), height: 5,
                                                       accessibilityTitle: "\(c.category)历史占比", accessibilityValueText: String(format: "%.1f%%", pct))
                                    }.contentShape(Rectangle())
                                }.buttonStyle(.plain)
                            }
                        }
                    }
                }
            }
        }
    }

    // MARK: - 2. Monthly Category Share Trend

    private struct StackedBarSlice: Identifiable { let id: String, monthLabel: String, month: String, category: String, pct: Double }

    @ViewBuilder
    private func monthlyShareSection(cf: CashflowDomainPayload, activeMonth: String?) -> some View {
        let months = cf.months_series ?? []
        if !months.isEmpty {
            let recent = Array(months.suffix(8))
            let topCats = Array((cf.analytics?.category_totals ?? []).map(\.category).filter { $0 != "其他" }.prefix(5))
            let stackedData: [StackedBarSlice] = recent.flatMap { m -> [StackedBarSlice] in
                let label = POSDates.shortMonth(m.month)
                let shares = m.category_shares ?? computeShares(from: m.categories)
                guard m.total_cny > 0, !shares.isEmpty else { return [] }
                var out: [StackedBarSlice] = [], used = 0.0
                for cat in topCats {
                    if let v = shares[cat], v > 0 {
                        used += v
                        out.append(StackedBarSlice(id: "\(m.month)-\(cat)", monthLabel: label, month: m.month, category: cat, pct: v))
                    }
                }
                if 100.0 - used > 0.2 {
                    out.append(StackedBarSlice(id: "\(m.month)-其他", monthLabel: label, month: m.month, category: "其他", pct: max(0, 100.0 - used)))
                }
                return out
            }
            let inspected = recent.first(where: { $0.month == activeMonth }) ?? recent.last

            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSSectionHeader("每月消费占比") {
                    Picker("图表模式", selection: $monthlyChartMode) { Text("占比 %").tag(0); Text("金额 ¥").tag(1) }
                        .pickerStyle(.segmented).frame(maxWidth: 152)
                }
                POSCard {
                    VStack(alignment: .leading, spacing: POSSpace.m) {
                        if monthlyChartMode == 0 {
                            Chart(stackedData) { s in
                                BarMark(x: .value("月份", s.monthLabel), y: .value("占比", s.pct))
                                    .foregroundStyle(Self.categoryColor(s.category))
                                    .opacity(selectedMonth == nil || selectedMonth == s.month ? 1.0 : 0.4)
                            }
                            .chartYScale(domain: 0...100)
                            .chartYAxis {
                                AxisMarks(values: [0, 50, 100]) { val in
                                    AxisGridLine().foregroundStyle(.secondary.opacity(0.15))
                                    AxisValueLabel { if let n = val.as(Int.self) { Text("\(n)%").font(.caption2.monospacedDigit()) } }
                                }
                            }
                            .frame(height: 175)

                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 12) {
                                    ForEach(topCats + ["其他"], id: \.self) { cat in
                                        HStack(spacing: 4) { POSDot(color: Self.categoryColor(cat), size: 7); Text(cat).font(.caption2).foregroundStyle(.secondary) }
                                    }
                                }
                            }

                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(recent) { m in
                                        POSChip(title: POSDates.shortMonth(m.month), isSelected: inspected?.month == m.month, compact: true) {
                                            selectedMonth = m.month
                                        }
                                    }
                                }
                            }

                            if let m = inspected {
                                let shares = (m.category_shares ?? computeShares(from: m.categories)).sorted { $0.value > $1.value }
                                POSDivider()
                                VStack(alignment: .leading, spacing: 6) {
                                    HStack {
                                        Text("\(m.month) 占比构成 · 总支出 \(POSFormat.cny(m.total_cny))").font(.caption.monospacedDigit().weight(.semibold))
                                        Spacer()
                                        Button("查该月明细") { POSHaptic.light(); openTransactions(month: m.month) }
                                            .font(.caption.weight(.medium)).foregroundStyle(POSTheme.accentText).buttonStyle(.plain)
                                    }
                                    ScrollView(.horizontal, showsIndicators: false) {
                                        HStack(spacing: 6) {
                                            ForEach(Array(shares.prefix(6)), id: \.key) { k, v in
                                                let col = Self.categoryColor(k), amt = m.categories?[k] ?? 0
                                                HStack(spacing: 4) {
                                                    POSDot(color: col, size: 6)
                                                    Text("\(k) \(String(format: "%.0f%%", v)) (¥\(Int(amt.rounded())))").font(.caption2.monospacedDigit().weight(.medium))
                                                }
                                                .padding(.horizontal, 8).padding(.vertical, 4).background(col.opacity(0.12), in: Capsule())
                                            }
                                        }
                                    }
                                }
                            }
                        } else {
                            MonthlyCashflowChartCard(months: months, selectedMonth: $selectedMonth)
                        }
                    }
                }
            }
        }
    }

    // MARK: - 3. Subscriptions & Transfers

    @ViewBuilder
    private func subscriptionsSection(cf: CashflowDomainPayload) -> some View {
        let subs = cf.subscriptions ?? []
        if !subs.isEmpty {
            let monthly = cf.summary?.estimated_monthly_subs_cny ?? 0
            let annual = cf.summary?.estimated_annual_subs_cny ?? cf.analytics?.annual_subs_cny ?? (monthly * 12)
            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSSectionHeader("固定订阅开销") {
                    Text("月均 \(POSFormat.cny(monthly)) · 年化 \(POSFormat.cny(annual))").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                }
                POSDividedCardList(items: subs) { sub in
                    HStack(spacing: POSSpace.m) {
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 6) {
                                Text(sub.service).font(.subheadline.weight(.semibold)).lineLimit(1)
                                POSToneLabel(tone: subTone(sub.status), text: subLabel(sub.status))
                            }
                            Text("\(POSFormat.num(sub.amount, sub.currency ?? "", digits: 2)) / \(cycleLabel(sub.cycle)) · 折合 \(POSFormat.cny(sub.amount_cny_est))")
                                .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            if let note = sub.note, !note.isEmpty {
                                Text(note).font(.caption2).foregroundStyle(sub.status == "billing_problem" ? POSTheme.alertText : .secondary).lineLimit(2)
                            }
                        }
                        Spacer(minLength: 4)
                        VStack(alignment: .trailing, spacing: 4) {
                            if let d = sub.days_until {
                                Text(d >= 0 ? "\(d)天后" : "过\(abs(d))天").font(.caption.monospacedDigit().weight(.medium))
                                    .foregroundStyle(d >= 0 && d <= 5 ? POSTheme.cautionText : .secondary)
                            }
                            if sub.status == "billing_problem" {
                                Button {
                                    POSHaptic.light()
                                    Task {
                                        let res = await engine.dismissFinanceAttention(
                                            id: "fin-billing-\(sub.service.lowercased())",
                                            rawAlertId: sub.id,
                                            action: "dismiss"
                                        )
                                        POSToastCenter.shared.show(res.message, style: res.ok ? .success : .failure)
                                    }
                                } label: {
                                    Label("已处理", systemImage: "checkmark").font(.caption2.weight(.semibold)).foregroundStyle(POSTheme.goodText)
                                }.buttonStyle(.plain)
                            }
                            if sub.status == "billing_problem" || (sub.days_until ?? 99) <= 14 {
                                Button {
                                    POSHaptic.light()
                                    Task {
                                        let (_, msg) = await EventKitManager.shared.addReminder(
                                            title: sub.status == "billing_problem" ? "处理订阅扣款异常：\(sub.service)" : "确认是否继续订阅：\(sub.service)",
                                            dueDateISO: sub.next_date, notes: sub.note
                                        )
                                        POSToastCenter.shared.show(msg, style: .info)
                                    }
                                } label: {
                                    Label("提醒", systemImage: "bell.badge.plus").font(.caption2.weight(.medium)).foregroundStyle(POSTheme.accentText)
                                }.buttonStyle(.plain)
                            }
                        }
                    }
                    .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
                }
            }
        }
    }

    private func transfersSection(cf: CashflowDomainPayload) -> some View {
        let tr = cf.transfers, recent = Array((tr?.recent ?? []).prefix(6))
        return VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("转账与资金往来") { Text("与消费分开统计").font(.caption).foregroundStyle(.secondary) }
            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    POSMetricGrid(columns: 3) {
                        POSStatTile(label: "转入/工资", value: fmtAmt(tr?.total_inflow_cny ?? 0), tint: POSTheme.good)
                        POSStatTile(label: "对外转出", value: fmtAmt(tr?.total_outflow_cny ?? 0), tint: POSTheme.alert)
                        POSStatTile(label: "账户互转/还款", value: fmtAmt(tr?.total_internal_cny ?? 0), tint: POSTheme.accent)
                    }
                    if !recent.isEmpty {
                        POSDivider()
                        VStack(spacing: 0) {
                            ForEach(Array(recent.enumerated()), id: \.element.id) { idx, item in
                                HStack(spacing: POSSpace.m) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        HStack(spacing: 6) {
                                            Text(item.label).font(.subheadline.weight(.medium)).lineLimit(1)
                                            StatusPill(text: transferLabel(item.transfer_kind), color: transferColor(item.transfer_kind))
                                        }
                                        Text(item.date.map(POSDates.shortDate) ?? "").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    Text(POSFormat.cny(item.amount_cny))
                                        .font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.semibold))
                                        .foregroundStyle(transferColor(item.transfer_kind))
                                }.padding(.vertical, 8)
                                if idx < recent.count - 1 { POSDivider() }
                            }
                        }
                    }
                    POSDivider()
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: "bolt.horizontal.circle.fill").foregroundStyle(POSTheme.accent).font(.subheadline).padding(.top, 1)
                        Text("自动抓取：Mac 后台自动解析 955xx 银行储蓄卡动账与还款短信，也支持 iOS 快捷指令自动推送动账通知至 Hub。")
                            .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    // MARK: - Mapping Helpers

    private func computeShares(from cats: [String: Double]?) -> [String: Double] {
        guard let cats, !cats.isEmpty else { return [:] }
        let total = cats.values.filter { $0 > 0 }.reduce(0, +)
        guard total > 0 else { return [:] }
        return cats.compactMapValues { $0 > 0 ? ($0 / total) * 100.0 : nil }
    }

    private func subTone(_ st: String?) -> POSTone {
        switch st { case "billing_problem": .alert; case "cancelling": .caution; case "active": .good; default: .unknown }
    }
    private func subLabel(_ st: String?) -> String {
        switch st { case "billing_problem": "扣款异常"; case "cancelling": "到期取消"; case "active": "自动续费"; default: "待核对" }
    }
    private func cycleLabel(_ c: String?) -> String {
        switch c { case "monthly": "月"; case "quarterly": "季"; case "annual": "年"; default: c ?? "" }
    }
    private func transferLabel(_ kind: String?) -> String {
        switch kind { case "inflow": "转入"; case "outflow": "转出"; default: "互转" }
    }
    private func transferColor(_ kind: String?) -> Color {
        switch kind { case "inflow": POSTheme.good; case "outflow": POSTheme.alert; default: POSTheme.accent }
    }
}

// MARK: - Searchable Transactions Sheet

struct CashflowTransactionsSheet: View {
    @Environment(SyncEngine.self) var engine
    let cf: CashflowDomainPayload
    let initialMonth: String?
    let initialCategory: String?

    @State private var selectedMonth: String?
    @State private var selectedCategory: String?
    @State private var query = ""
    @State private var remoteTxns: [CashflowTransaction]?
    @State private var totalMatched: Int?
    @State private var netSpend: Double?
    @State private var isLoading = false
    @State private var searchSeq = 0
    @State private var searchError: String?

    private var displayedTxns: [CashflowTransaction] {
        if let remoteTxns { return remoteTxns }
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return (cf.recent_transactions ?? []).filter { t in
            (selectedMonth == nil || t.date?.hasPrefix(selectedMonth!) == true)
                && (selectedCategory == nil || t.category == selectedCategory)
                && (q.isEmpty || t.merchant.lowercased().contains(q) || t.category?.lowercased().contains(q) == true)
        }
    }

    var body: some View {
        POSSheet(title: "消费明细检索") {
            List {
                if selectedMonth != nil || selectedCategory != nil {
                    Section {
                        HStack {
                            Text([selectedMonth, selectedCategory].compactMap { $0 }.joined(separator: " · ")).font(.footnote.weight(.medium))
                            Spacer()
                            if let n = totalMatched, let net = netSpend {
                                Text("\(n) 笔 · \(POSFormat.cny(net))").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            }
                            Button("清除") { selectedMonth = nil; selectedCategory = nil; Task { await reload() } }
                                .font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                        }
                    }
                }
                Section {
                    if let searchError { Text(searchError).font(.caption).foregroundStyle(POSTheme.cautionText) }
                    if isLoading {
                        HStack { Spacer(); ProgressView(); Spacer() }
                    } else if displayedTxns.isEmpty {
                        Text("当前条件下没有消费明细").font(.subheadline).foregroundStyle(.secondary)
                    } else {
                        ForEach(displayedTxns.prefix(80)) { t in
                            let isRefund = (t.amount_cny ?? 0) < 0 || t.direction == "refund"
                            HStack(spacing: POSSpace.m) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(t.merchant).font(.subheadline.weight(.medium)).lineLimit(1)
                                    Text("\(t.date.map(POSDates.shortDate) ?? "") · \(t.category ?? "其他")").font(.caption).foregroundStyle(.secondary)
                                }
                                Spacer()
                                Text(POSFormat.cny(t.amount_cny))
                                    .font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.semibold))
                                    .foregroundStyle(isRefund ? POSTheme.goodText : .primary)
                            }
                        }
                    }
                }
            }
            .posInsetGroupedList()
            .searchable(text: $query, prompt: "按商户、分类或日期检索全部明细")
            .onSubmit(of: .search) { Task { await reload() } }
            .task {
                selectedMonth = initialMonth; selectedCategory = initialCategory
                if selectedMonth != nil || selectedCategory != nil { await reload() }
            }
        }
    }

    private func reload() async {
        searchSeq += 1
        let mySeq = searchSeq
        searchError = nil
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard selectedMonth != nil || selectedCategory != nil || !q.isEmpty else {
            remoteTxns = nil; totalMatched = nil; netSpend = nil; isLoading = false; return
        }
        isLoading = true
        let resp = await engine.fetchCashflowTransactions(month: selectedMonth, category: selectedCategory, q: q.isEmpty ? nil : q, limit: 120)
        guard mySeq == searchSeq else { return }
        isLoading = false
        if let resp {
            remoteTxns = resp.transactions ?? []; totalMatched = resp.total_matched; netSpend = resp.net_spend_cny
        } else {
            remoteTxns = nil; totalMatched = nil; netSpend = nil; searchError = "未连接 Hub，以下仅筛选本地近期缓存明细"
        }
    }
}
