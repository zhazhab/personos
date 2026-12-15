import Charts
import SwiftUI

/// 「投资」分段内容 — 嵌入统一「财务」Tab（保留净值、5 大指数对比、持仓明细、公司研究库全部能力）。
struct InvestingSegmentContent: View {
    @Environment(SyncEngine.self) var engine
    @Binding var showExactNumbers: Bool
    @Binding var liveDashboard: PortfolioDashboardData?
    @Binding var comparison: [PortfolioComparisonSeries]
    @Binding var selectedBenchmark: String
    @Binding var showResearchLibrary: Bool
    @Binding var activeCompany: CompanyCard?
    let onReloadComparison: (String) -> Void
    let onPair: () -> Void

    @State private var sortKey: HoldingSortKey = .weight
    @State private var sortDescending = true
    @State private var researchHeldOnly = false
    @State private var selectedSector = "全部"

    enum HoldingSortKey: String, CaseIterable, Identifiable {
        case weight = "占比", pnl = "盈亏", returnRate = "盈亏率", name = "名称"
        var id: String { rawValue }
    }

    var body: some View {
        let fallbackPort = engine.snapshot?.portfolio
        let inv = engine.snapshot?.investing
        let hasData = liveDashboard?.portfolio != nil || fallbackPort?.available == true || inv?.available == true

        POSDomainGate(
            isAvailable: hasData,
            systemImage: "chart.line.uptrend.xyaxis",
            unconfiguredMessage: "配对后这里会显示资产净值曲线、收益表现和持仓明细。",
            unavailableTitle: "投资数据暂不可用",
            unavailableMessage: "Mac 上还没有可读的 Portfolio 数据。下拉可重新同步。",
            onPair: onPair
        ) {
            overviewSection(live: liveDashboard, fallback: fallbackPort)
            if let history = liveDashboard?.history, !history.isEmpty {
                assetCurveSection(history: history, benchmarks: liveDashboard?.benchmarks ?? [])
            }
            holdingsSection(live: liveDashboard, fallback: fallbackPort)
            if let inv, inv.available == true { researchFooterSection(inv: inv) }
        }
    }

    // MARK: - Overview Hero

    @ViewBuilder
    private func overviewSection(live: PortfolioDashboardData?, fallback: PortfolioDomainPayload?) -> some View {
        let perf = live?.performance ?? fallback?.performance
        let port = live?.portfolio
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    if let total = port?.totalValueCny {
                        HStack(alignment: .top) {
                            Button { POSHaptic.light(); showExactNumbers.toggle() } label: {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text("资产总值（点按切换）").font(.caption).foregroundStyle(.secondary)
                                    Text(fmtAmt(total))
                                        .font(.system(.largeTitle, design: .rounded).monospacedDigit().weight(.bold))
                                        .foregroundStyle(.primary).contentTransition(.numericText())
                                    if let cov = port?.coverage, let p = cov.pricedHoldings, let t = cov.totalHoldings {
                                        Text("已计值 \(p)/\(t) 项 · CNY 折算").font(.caption2).foregroundStyle(.secondary)
                                    }
                                }
                            }.buttonStyle(.plain)

                            Spacer()

                            if let pnl = port?.holdingPnl?.amountCny {
                                Button { POSHaptic.light(); showExactNumbers.toggle() } label: {
                                    VStack(alignment: .trailing, spacing: 3) {
                                        Text("持仓盈亏").font(.caption).foregroundStyle(.secondary)
                                        Text(fmtAmt(pnl, signed: true))
                                            .font(.system(.headline, design: .rounded).monospacedDigit().weight(.bold))
                                            .foregroundStyle(pnl >= 0 ? POSTheme.goodText : POSTheme.alertText)
                                        if let c = port?.holdingPnl?.coveredHoldings, let t = port?.holdingPnl?.totalHoldings {
                                            Text("覆盖 \(c)/\(t) 项").font(.caption2).foregroundStyle(.secondary)
                                        }
                                    }
                                }.buttonStyle(.plain)
                            }
                        }
                    } else if let since = perf?.sinceInception {
                        POSHeroStat(label: "成立以来（TWR）", value: POSFormat.signedPct(since),
                                    valueColor: since >= 0 ? POSTheme.goodText : POSTheme.alertText)
                    }

                    if let perf {
                        let annTitle = perf.annualizedStatus == "estimated" ? "推算年化" : "年化 TWR"
                        let annText = perf.annualized.map { POSFormat.signedPct($0) } ?? (perf.annualizedStatus == "shortHistory" ? "观察中" : "—")
                        POSMetricGrid(columns: 4) {
                            POSStatTile(label: annTitle, value: annText)
                            POSStatTile(label: "近一年", value: POSFormat.signedPct(perf.year))
                            POSStatTile(label: "本月", value: POSFormat.signedPct(perf.month))
                            POSStatTile(label: "成立以来", value: POSFormat.signedPct(perf.sinceInception))
                        }
                    }
                }
            }
            POSFreshnessFooter(
                generatedAt: live?.generatedAt ?? fallback?.generated_at,
                stale: (live?.sync?.stale ?? fallback?.stale) == true,
                staleReasons: live?.sync?.staleReasons ?? fallback?.stale_reasons ?? []
            )
        }
    }

    // MARK: - Asset Value & Benchmark Curve

    private func assetCurveSection(history: [PortfolioHistoryPoint], benchmarks: [PortfolioBenchmarkInfo]) -> some View {
        let hasBenchmark = !selectedBenchmark.isEmpty
        let normalizedMode = hasBenchmark && !comparison.isEmpty
        let portSeries = comparison.first(where: { $0.seriesId == "portfolio" })
        let bmSeries = comparison.first(where: { $0.seriesId == selectedBenchmark })

        return VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("资产变化") {
                Menu {
                    POSCheckMenuItem(title: "资产总值（不对比）", selected: selectedBenchmark.isEmpty) { onReloadComparison("") }
                    ForEach(benchmarks) { bm in
                        POSCheckMenuItem(title: "对比：\(bm.name)", selected: selectedBenchmark == bm.benchmarkId) {
                            onReloadComparison(bm.benchmarkId)
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(selectedBenchmark.isEmpty ? "资产总值" : (benchmarks.first(where: { $0.benchmarkId == selectedBenchmark })?.name ?? "基准对比"))
                            .font(.caption.weight(.medium))
                        Image(systemName: "chevron.up.chevron.down").font(.caption2)
                    }
                    .foregroundStyle(POSTheme.accentText).padding(.horizontal, 10).padding(.vertical, 5)
                    .background(POSTheme.accent.opacity(0.12), in: Capsule())
                }
            }

            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    if normalizedMode, let p = portSeries, let b = bmSeries {
                        let pRet = p.performance?.cumulativeReturn, bRet = b.performance?.cumulativeReturn
                        let spread = (pRet != nil && bRet != nil) ? (pRet! - bRet!) : nil
                        HStack(spacing: POSSpace.m) {
                            MetricMini(title: p.name, value: POSFormat.signedPct(pRet), valueColor: (pRet ?? 0) >= 0 ? POSTheme.goodText : POSTheme.alertText)
                            MetricMini(title: b.name, value: POSFormat.signedPct(bRet), valueColor: (bRet ?? 0) >= 0 ? POSTheme.goodText : POSTheme.alertText)
                            MetricMini(title: "相对超额", value: POSFormat.signedPct(spread), valueColor: (spread ?? 0) >= 0 ? POSTheme.goodText : POSTheme.alertText)
                        }
                    }

                    if normalizedMode { normalizedChartView(comparison) }
                    else if hasBenchmark {
                        Text("正在加载对比曲线，或该基准暂无重叠日期行情")
                            .font(.footnote).foregroundStyle(.secondary).frame(maxWidth: .infinity, minHeight: 160)
                    } else { totalValueChartView(history) }

                    HStack {
                        Text(hasBenchmark ? "纵轴：相对表现（起点 = 100）" : "纵轴：资产总值（CNY）").font(.caption2).foregroundStyle(.secondary)
                        Spacer()
                        if let first = history.first?.valuationDate, let last = history.last?.valuationDate {
                            Text("\(first.dropFirst(5)) – \(last.dropFirst(5))").font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private func totalValueChartView(_ history: [PortfolioHistoryPoint]) -> some View {
        let values = history.map(\.totalValueCny)
        let minV = (values.min() ?? 0) * 0.96, maxV = (values.max() ?? 1) * 1.04
        return Chart(history) { pt in
            AreaMark(x: .value("日期", pt.valuationDate), yStart: .value("底", minV), yEnd: .value("总值", pt.totalValueCny))
                .foregroundStyle(LinearGradient(colors: [POSTheme.accent.opacity(0.22), POSTheme.accent.opacity(0.01)], startPoint: .top, endPoint: .bottom))
            LineMark(x: .value("日期", pt.valuationDate), y: .value("总值", pt.totalValueCny))
                .foregroundStyle(POSTheme.accent).lineStyle(StrokeStyle(lineWidth: 2.2, lineCap: .round, lineJoin: .round))
        }
        .chartYScale(domain: minV...max(maxV, minV + 1)).chartXAxis(.hidden)
        .chartYAxis {
            AxisMarks(position: .leading, values: .automatic(desiredCount: 4)) { val in
                AxisGridLine().foregroundStyle(Color.secondary.opacity(0.15))
                AxisValueLabel { if let d = val.as(Double.self) { Text(fmtAmt(d)).font(.caption2.monospacedDigit()).foregroundStyle(.secondary) } }
            }
        }
        .frame(height: 190)
    }

    private func normalizedChartView(_ series: [PortfolioComparisonSeries]) -> some View {
        let allVals = series.flatMap { $0.points.map(\.normalized) }
        let lo = (allVals.min() ?? 95) - 2, hi = (allVals.max() ?? 105) + 2
        return Chart {
            RuleMark(y: .value("基准线", 100.0)).lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4])).foregroundStyle(Color.secondary.opacity(0.35))
            ForEach(series) { s in
                ForEach(s.points) { pt in
                    LineMark(x: .value("日期", pt.date), y: .value("指数", pt.normalized), series: .value("序列", s.name))
                        .foregroundStyle(s.seriesId == "portfolio" ? POSTheme.accent : POSTheme.caution)
                        .lineStyle(StrokeStyle(lineWidth: s.seriesId == "portfolio" ? 2.4 : 1.7))
                }
            }
        }
        .chartYScale(domain: lo...max(hi, lo + 1)).chartXAxis(.hidden)
        .chartYAxis {
            AxisMarks(position: .leading, values: .automatic(desiredCount: 4)) { val in
                AxisGridLine().foregroundStyle(Color.secondary.opacity(0.15))
                AxisValueLabel { if let d = val.as(Double.self) { Text(String(format: "%.0f", d)).font(.caption2.monospacedDigit()).foregroundStyle(.secondary) } }
            }
        }
        .frame(height: 190)
    }

    // MARK: - Sortable Holdings (O(1) Company Card Index)

    @ViewBuilder
    private func holdingsSection(live: PortfolioDashboardData?, fallback: PortfolioDomainPayload?) -> some View {
        let liveHoldings = live?.portfolio?.holdings ?? []
        let total = live?.portfolio?.totalValueCny ?? 0

        if !liveHoldings.isEmpty {
            let sorted = sortHoldings(liveHoldings, total: total)
            let companyIndex = CompanyLookupIndex(companies: engine.snapshot?.investing?.companies ?? [])
            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSSectionHeader("持仓明细") {
                    Menu {
                        ForEach(HoldingSortKey.allCases) { k in
                            POSCheckMenuItem(title: k.rawValue, selected: sortKey == k) {
                                if sortKey == k { sortDescending.toggle() } else { sortKey = k; sortDescending = (k != .name) }
                            }
                        }
                    } label: {
                        Text("按\(sortKey.rawValue) \(sortDescending ? "↓" : "↑")").font(.caption.weight(.medium)).foregroundStyle(POSTheme.accentText)
                    }
                }
                POSDividedCardList(items: sorted) { h in
                    liveHoldingRow(h, total: total, matchedCompany: companyIndex.match(h))
                }
            }
        } else if let fb = fallback?.holdings, !fb.isEmpty {
            VStack(alignment: .leading, spacing: POSSpace.s) {
                POSSectionHeader("持仓占比")
                POSDividedCardList(items: fb) { h in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(h.name ?? h.ticker ?? "—").font(.subheadline.weight(.semibold))
                            Text("\(h.exchange?.uppercased() ?? "") · \(h.ticker ?? "")").font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        VStack(alignment: .trailing, spacing: 2) {
                            Text(POSFormat.num(h.weightPct, "%", digits: 1)).font(.subheadline.monospacedDigit().weight(.semibold))
                            if let r = h.returnRate {
                                Text(POSFormat.signedPct(r)).font(.caption.monospacedDigit()).foregroundStyle(r >= 0 ? POSTheme.goodText : POSTheme.alertText)
                            }
                        }
                    }.padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
                }
            }
        }
    }

    private func liveHoldingRow(_ h: PortfolioHolding, total: Double, matchedCompany: CompanyCard?) -> some View {
        let weight = h.weightPct ?? ((total > 0 && h.marketValueCny != nil) ? ((h.marketValueCny! / total) * 100.0) : nil)
        let toneColor: Color = h.returnRate.map { $0 >= 0 ? POSTheme.goodText : POSTheme.alertText } ?? .secondary
        let curPrefix = currencySymbol(h.currency)

        return Button {
            POSHaptic.light()
            if let c = matchedCompany { activeCompany = c } else { showExactNumbers.toggle() }
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    HStack(spacing: 6) {
                        Text(h.name ?? h.ticker ?? "—").font(.body.weight(.semibold)).foregroundStyle(.primary).lineLimit(1)
                        if let ticker = h.ticker, !ticker.isEmpty {
                            Text(ticker).font(.caption2.monospacedDigit().weight(.semibold)).foregroundStyle(.secondary)
                                .padding(.horizontal, 6).padding(.vertical, 2).background(POSTheme.nestedSurface, in: Capsule())
                        }
                        if matchedCompany != nil {
                            Image(systemName: "doc.text.fill").font(.caption2).foregroundStyle(POSTheme.accent.opacity(0.8))
                        }
                    }
                    Spacer(minLength: 8)
                    if let mv = h.marketValueCny {
                        Text(fmtAmt(mv)).font(.system(.body, design: .rounded).monospacedDigit().weight(.bold))
                            .foregroundStyle(.primary).lineLimit(1).fixedSize()
                    }
                }

                HStack(alignment: .center, spacing: 8) {
                    HStack(spacing: 8) {
                        if let px = h.price { Text("现 \(curPrefix)\(Self.fmtPrice(px))").font(.caption.monospacedDigit()).foregroundStyle(.secondary) }
                        if let cost = h.averageCost { Text("本 \(curPrefix)\(Self.fmtPrice(cost))").font(.caption.monospacedDigit()).foregroundStyle(.tertiary) }
                    }.lineLimit(1)
                    Spacer(minLength: 8)
                    HStack(spacing: 6) {
                        if let pnl = h.unrealizedPnlCny {
                            Text(fmtAmt(pnl, signed: true)).font(.caption.monospacedDigit().weight(.semibold)).foregroundStyle(toneColor)
                        }
                        if let r = h.returnRate {
                            Text(POSFormat.signedPct(r)).font(.caption2.monospacedDigit().weight(.bold)).foregroundStyle(toneColor)
                                .padding(.horizontal, 6).padding(.vertical, 2).background(toneColor.opacity(0.12), in: Capsule())
                        }
                    }.fixedSize()
                }

                if let w = weight {
                    HStack(spacing: 8) {
                        POSProgressBar(progress: min(1.0, max(0.0, w / 100.0)), tint: POSTheme.accent.opacity(0.75), height: 3,
                                       accessibilityTitle: "持仓占比", accessibilityValueText: String(format: "%.1f%%", w))
                        Text(String(format: "占比 %.1f%%", w)).font(.caption2.monospacedDigit()).foregroundStyle(.tertiary).fixedSize()
                    }
                }
            }
            .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m).contentShape(Rectangle())
        }.buttonStyle(.plain)
    }

    // MARK: - Company Research Section

    @ViewBuilder
    private func researchFooterSection(inv: InvestingDomainPayload) -> some View {
        let allCompanies = inv.companies ?? []
        if !allCompanies.isEmpty {
            let sectors = ["全部"] + (inv.sectors ?? Array(Set(allCompanies.compactMap(\.sector))).sorted())
            let filtered = allCompanies.filter { (!researchHeldOnly || $0.is_held == true) && (selectedSector == "全部" || $0.sector == selectedSector) }
            let groups = VerdictGroup.group(filtered)

            VStack(alignment: .leading, spacing: POSSpace.m) {
                POSSectionHeader("公司研究") {
                    HStack(spacing: 10) {
                        POSChip(title: researchHeldOnly ? "仅看持仓" : "全部 \(allCompanies.count) 家", isSelected: researchHeldOnly, compact: true) {
                            researchHeldOnly.toggle()
                        }
                        Button { POSHaptic.light(); showResearchLibrary = true } label: {
                            Image(systemName: "magnifyingglass").font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                        }.buttonStyle(.plain).accessibilityLabel("搜索公司研究库")
                    }
                }

                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(sectors, id: \.self) { sec in
                            POSChip(title: sec, isSelected: selectedSector == sec, compact: true) { selectedSector = sec }
                        }
                    }
                }

                if groups.isEmpty {
                    POSCard { Text("当前筛选条件下没有公司研究卡").font(.subheadline).foregroundStyle(.secondary).frame(maxWidth: .infinity) }
                } else {
                    ForEach(groups) { grp in
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 6) {
                                POSDot(color: grp.color, size: 7)
                                Text("\(grp.label)（\(grp.items.count)）").font(.caption.weight(.bold)).foregroundStyle(.secondary)
                            }.padding(.leading, 4)
                            POSDividedCardList(items: grp.items) { c in companySummaryRow(c) }
                        }
                    }
                }
            }
        }
    }

    private func companySummaryRow(_ c: CompanyCard) -> some View {
        Button { POSHaptic.light(); activeCompany = c } label: {
            VStack(alignment: .leading, spacing: 5) {
                HStack(alignment: .center, spacing: 6) {
                    Text(c.titleName).font(.subheadline.weight(.semibold)).foregroundStyle(.primary).lineLimit(1)
                    if c.is_held == true { StatusPill(text: "持仓", color: POSTheme.accent) }
                    if let sec = c.sector, !sec.isEmpty {
                        Text(sec).font(.caption2).foregroundStyle(.secondary)
                            .padding(.horizontal, 6).padding(.vertical, 2).background(POSTheme.nestedSurface, in: Capsule())
                    }
                    Spacer(minLength: 4)
                    if let d = c.days_to_review { POSToneLabel(tone: POSFormat.tone(forDaysLeft: d), text: POSFormat.daysLeft(d)) }
                    Image(systemName: "chevron.right").font(.caption2.weight(.semibold)).foregroundStyle(.tertiary)
                }
                if let one = c.one_liner, !one.isEmpty {
                    Text(one).font(.caption).foregroundStyle(.secondary).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 10) {
                    if let pass = c.exclusion_pass_count, let tot = c.exclusion_total_count, tot > 0 {
                        Text("排除线 \(pass)/\(tot)").font(.caption2.monospacedDigit())
                            .foregroundStyle(pass == tot ? POSTheme.goodText : POSTheme.cautionText)
                    }
                    if let prem = c.premise_count, let fals = c.falsification_count, (prem + fals) > 0 {
                        Text("前提 \(prem) · 证伪 \(fals)").font(.caption2.monospacedDigit()).foregroundStyle(.tertiary)
                    }
                    if c.integrity_flag == "concern" {
                        Text("治理需关注").font(.caption2.weight(.medium)).foregroundStyle(POSTheme.cautionText)
                    }
                }
            }
            .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m).contentShape(Rectangle())
        }.buttonStyle(.plain)
    }

    // MARK: - Helpers

    private func fmtAmt(_ value: Double, signed: Bool = false) -> String {
        POSFormat.portfolioAmount(value, exact: showExactNumbers, signed: signed)
    }

    private func currencySymbol(_ cur: String?) -> String {
        switch (cur ?? "").uppercased() { case "USD": "$"; case "HKD": "HK$"; case "CNY", "RMB": "¥"; default: "" }
    }

    private static func fmtPrice(_ v: Double) -> String { v >= 100 ? String(format: "%.1f", v) : String(format: "%.2f", v) }

    private func sortHoldings(_ list: [PortfolioHolding], total: Double) -> [PortfolioHolding] {
        list.sorted { a, b in
            let asc: Bool = {
                switch sortKey {
                case .weight:
                    let wa = a.weightPct ?? (total > 0 ? ((a.marketValueCny ?? 0) / total) * 100 : 0)
                    let wb = b.weightPct ?? (total > 0 ? ((b.marketValueCny ?? 0) / total) * 100 : 0)
                    return wa < wb
                case .pnl: return (a.unrealizedPnlCny ?? -.greatestFiniteMagnitude) < (b.unrealizedPnlCny ?? -.greatestFiniteMagnitude)
                case .returnRate: return (a.returnRate ?? -.greatestFiniteMagnitude) < (b.returnRate ?? -.greatestFiniteMagnitude)
                case .name: return (a.name ?? "") < (b.name ?? "")
                }
            }()
            return sortDescending ? !asc : asc
        }
    }
}

// MARK: - O(1) Company Card Index & Verdict Grouping

private struct CompanyLookupIndex {
    let bySec: [String: CompanyCard]
    let byTicker: [String: CompanyCard]
    let bySlug: [String: CompanyCard]
    let byName: [String: CompanyCard]
    let all: [CompanyCard]

    init(companies: [CompanyCard]) {
        var s: [String: CompanyCard] = [:], t: [String: CompanyCard] = [:]
        var sl: [String: CompanyCard] = [:], n: [String: CompanyCard] = [:]
        for c in companies {
            if let sec = c.pricing_security_id?.trimmingCharacters(in: .whitespaces).lowercased(), !sec.isEmpty { s[sec] = c }
            if let tk = c.ticker?.trimmingCharacters(in: .whitespaces).lowercased(), !tk.isEmpty { t[tk] = c }
            sl[c.slug.lowercased()] = c
            n[c.company.lowercased()] = c
            if let dn = c.display_name?.lowercased(), !dn.isEmpty { n[dn] = c }
        }
        bySec = s; byTicker = t; bySlug = sl; byName = n; all = companies
    }

    func match(_ h: PortfolioHolding) -> CompanyCard? {
        let sec = (h.securityId ?? "").trimmingCharacters(in: .whitespaces).lowercased()
        let tk = (h.ticker ?? "").trimmingCharacters(in: .whitespaces).lowercased()
        let name = (h.name ?? "").trimmingCharacters(in: .whitespaces).lowercased()
        if !sec.isEmpty, let c = bySec[sec] { return c }
        if !tk.isEmpty, let c = byTicker[tk] ?? bySlug[tk] { return c }
        if !name.isEmpty {
            if let c = byName[name] { return c }
            return all.first { c in
                let cn = c.company.lowercased(), dn = (c.display_name ?? "").lowercased()
                return cn.contains(name) || (!dn.isEmpty && name.contains(dn))
            }
        }
        return nil
    }
}

private struct VerdictGroup: Identifiable {
    let id: String, label: String, color: Color, items: [CompanyCard]

    static func group(_ list: [CompanyCard]) -> [VerdictGroup] {
        [
            VerdictGroup(id: "good_business", label: "好生意", color: POSTheme.good, items: list.filter { $0.verdict == "good_business" }),
            VerdictGroup(id: "cannot_judge", label: "看不懂", color: POSTheme.caution, items: list.filter { $0.verdict == "cannot_judge" }),
            VerdictGroup(id: "not_good_business", label: "不是好生意", color: POSTheme.alert, items: list.filter { $0.verdict == "not_good_business" || $0.verdict == "bad_business" }),
        ].filter { !$0.items.isEmpty }
    }
}

// MARK: - Record Trade Sheet & Company Library Sheet

struct PortfolioTradeSheet: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.dismiss) private var dismiss
    let holdings: [PortfolioHolding]
    let onSaved: (PortfolioDashboardData?) -> Void

    enum Mode: String, CaseIterable, Identifiable { case add = "加仓", open = "建仓", sell = "卖出", grant = "授予"; var id: String { rawValue } }

    @State private var mode: Mode = .add
    @State private var selectedSecurityId = ""
    @State private var newName = ""
    @State private var newTicker = ""
    @State private var newExchange = "nasdaq"
    @State private var newCurrency = "USD"
    @State private var amountText = ""
    @State private var quantityText = ""
    @State private var priceText = ""
    @State private var unitCostText = ""
    @State private var occurredDate = Date()
    @State private var isSubmitting = false
    @State private var errorText: String?
    @State private var pendingDraftFingerprint = ""
    @State private var pendingTransactionUID = ""

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Picker("操作", selection: $mode) { ForEach(Mode.allCases) { Text($0.rawValue).tag($0) } }.pickerStyle(.segmented)
                }
                if mode == .open {
                    Section("新标的") {
                        TextField("名称（如 腾讯控股）", text: $newName)
                        TextField("代码（如 0700 / NVDA）", text: $newTicker)
                        Picker("交易所", selection: $newExchange) {
                            Text("美股 · NASDAQ").tag("nasdaq"); Text("美股 · NYSE").tag("nyse")
                            Text("港股 · HKEX").tag("hkex"); Text("A 股 · 上交所").tag("sse")
                            Text("A 股 · 深交所").tag("szse"); Text("非上市 / 期权").tag("private")
                        }
                        .onChange(of: newExchange) { _, next in
                            switch next { case "nasdaq", "nyse": newCurrency = "USD"; case "hkex": newCurrency = "HKD"; case "sse", "szse": newCurrency = "CNY"; default: break }
                        }
                        Picker("币种", selection: $newCurrency) { Text("USD").tag("USD"); Text("HKD").tag("HKD"); Text("CNY").tag("CNY") }
                    }
                } else {
                    Section("标的") {
                        Picker("选择持仓", selection: $selectedSecurityId) {
                            ForEach(holdings) { Text("\($0.name ?? $0.ticker ?? "—") · \($0.ticker ?? "")").tag($0.securityId ?? "") }
                        }
                    }
                }
                Section(mode == .grant ? "归属明细" : "成交明细") {
                    if mode == .add || mode == .open {
                        TextField("成交总额（原币种）", text: $amountText).posKeyboardType(.decimalPad)
                        TextField("成交单价（原币种）", text: $priceText).posKeyboardType(.decimalPad)
                    } else if mode == .sell {
                        TextField("卖出股数", text: $quantityText).posKeyboardType(.decimalPad)
                        TextField("成交单价（原币种）", text: $priceText).posKeyboardType(.decimalPad)
                    } else {
                        TextField("归属数量", text: $quantityText).posKeyboardType(.decimalPad)
                        TextField("单位公允价", text: $priceText).posKeyboardType(.decimalPad)
                        TextField("单位成本（可选）", text: $unitCostText).posKeyboardType(.decimalPad)
                    }
                    DatePicker("日期", selection: $occurredDate, displayedComponents: .date)
                }
                if let errorText { Section { Text(errorText).font(.footnote).foregroundStyle(POSTheme.alertText) } }
            }
            .navigationTitle("记一笔").posNavTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSubmitting ? "保存中…" : "保存") { Task { await submit() } }.disabled(isSubmitting)
                }
            }
            .onAppear { if selectedSecurityId.isEmpty { selectedSecurityId = holdings.first?.securityId ?? "" } }
        }
        .presentationBackground(POSTheme.canvas)
    }

    private func submit() async {
        errorText = nil
        let dateStr = POSDates.dayString(occurredDate)
        let trim = { (s: String) in s.trimmingCharacters(in: .whitespaces) }
        let fp = [mode.rawValue, selectedSecurityId, trim(newName), trim(newTicker), newExchange, newCurrency,
                  trim(amountText), trim(quantityText), trim(priceText), trim(unitCostText), dateStr].joined(separator: "|")
        if fp != pendingDraftFingerprint || pendingTransactionUID.isEmpty {
            pendingDraftFingerprint = fp; pendingTransactionUID = UUID().uuidString.lowercased()
        }
        let uid = pendingTransactionUID

        let subpath: String
        var payload: [String: Any]
        switch mode {
        case .sell:
            guard let qty = Double(quantityText), qty > 0, let px = Double(priceText), px > 0 else { errorText = "请填写有效的卖出股数和成交单价"; return }
            subpath = "/sells"; payload = ["transactionId": "sell-\(uid)", "securityId": selectedSecurityId, "quantity": qty, "price": px, "occurredAt": dateStr]
        case .grant:
            guard let qty = Double(quantityText), qty > 0, let fv = Double(priceText), fv > 0 else { errorText = "请填写有效的归属数量和公允价"; return }
            subpath = "/grants"; payload = ["transactionId": "grant-\(uid)", "securityId": selectedSecurityId, "quantity": qty, "fairValuePerUnit": fv, "occurredAt": dateStr]
            if let uc = Double(unitCostText) { payload["unitCost"] = uc }
        case .add, .open:
            guard let amt = Double(amountText), amt > 0, let px = Double(priceText), px > 0 else { errorText = "请填写有效的成交总额和单价"; return }
            subpath = "/transactions"
            payload = ["transactionId": "txn-\(uid)", "mode": mode == .open ? "open" : "add", "amount": amt, "price": px, "occurredAt": dateStr]
            if mode == .add { payload["securityId"] = selectedSecurityId }
            else {
                payload["name"] = trim(newName); payload["ticker"] = trim(newTicker); payload["exchange"] = newExchange
                payload["currency"] = newCurrency; payload["assetType"] = "stock"; payload["shareClass"] = "common"
            }
        }

        isSubmitting = true; defer { isSubmitting = false }
        let res = await engine.submitPortfolioTrade(subpath: subpath, payload: payload)
        if res.ok {
            pendingTransactionUID = ""; pendingDraftFingerprint = ""
            POSHaptic.success(); POSToastCenter.shared.show(res.message, style: .success)
            onSaved(res.dashboard); dismiss()
        } else {
            POSHaptic.error(); errorText = res.message
        }
    }
}

struct CompanyLibrarySheet: View {
    let inv: InvestingDomainPayload
    let onSelect: (CompanyCard) -> Void
    @State private var query = ""

    private var filtered: [CompanyCard] {
        let all = inv.companies ?? [], q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return all }
        return all.filter {
            $0.titleName.lowercased().contains(q) || $0.company.lowercased().contains(q)
                || ($0.sector ?? "").lowercased().contains(q) || ($0.verdict_label ?? "").lowercased().contains(q)
                || ($0.one_liner ?? "").lowercased().contains(q)
        }
    }

    var body: some View {
        POSSheet(title: "公司生意卡（\(inv.companies?.count ?? 0) 家）") {
            List {
                ForEach(VerdictGroup.group(filtered)) { grp in
                    Section("\(grp.label)（\(grp.items.count)）") {
                        ForEach(grp.items) { c in
                            Button { onSelect(c) } label: {
                                HStack {
                                    VStack(alignment: .leading, spacing: 3) {
                                        HStack(spacing: 6) {
                                            Text(c.titleName).font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
                                            if c.is_held == true { StatusPill(text: "持仓", color: POSTheme.accent) }
                                            if let sec = c.sector, !sec.isEmpty { Text(sec).font(.caption2).foregroundStyle(.secondary) }
                                        }
                                        if let line = c.one_liner, !line.isEmpty {
                                            Text(line).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                                        }
                                    }
                                    Spacer()
                                    if let d = c.days_to_review {
                                        Text(POSFormat.daysLeft(d)).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                    }
                                }
                            }.buttonStyle(.plain)
                        }
                    }
                }
            }
            .posInsetGroupedList()
            .searchable(text: $query, prompt: "搜索公司、行业或结论")
        }
    }
}
