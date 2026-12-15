import Charts
import SwiftUI

/// 统一「财务」Tab（总览 | 投资 | 收支），收口净资产、证券持仓、流动现金与负债锚点、月度收支与订阅。
struct FinanceTab: View {
    @Environment(SyncEngine.self) var engine
    @Binding var scope: FinanceScope
    @Binding var activeDoc: DocSheetRequest?
    @Binding var showSystemSheet: Bool
    var onAskAI: ((String) -> Void)? = nil

    @State private var showExactNumbers = false
    @State private var liveFinance: FinanceOverviewPayload?
    @State private var liveDashboard: PortfolioDashboardData?
    @State private var comparison: [PortfolioComparisonSeries] = []
    @State private var selectedBenchmark = "sp-500"
    @State private var benchmarkReqSeq = 0
    @State private var benchmarkTask: Task<Void, Never>?

    @State private var isRefreshing = false
    @State private var showTradeSheet = false
    @State private var showCreateAccountSheet = false
    @State private var calibratingAccount: CashflowAccountItem?
    @State private var showResearchLibrary = false
    @State private var activeCompany: CompanyCard?
    @State private var showTransactionsSheet = false
    @State private var sheetInitialMonth: String?
    @State private var sheetInitialCategory: String?

    private var effectiveFinance: FinanceOverviewPayload? {
        liveFinance ?? engine.snapshot?.financeData
    }

    private var effectiveAccountsOverview: CashflowAccountsOverview? {
        effectiveFinance?.accounts_overview ?? engine.snapshot?.cashflow?.accounts_overview
    }

    private var allAccounts: [CashflowAccountItem] {
        effectiveAccountsOverview?.accounts ?? []
    }

    var body: some View {
        let fin = effectiveFinance
        let hasAnyData = fin?.available == true
            || liveDashboard?.portfolio != nil
            || engine.snapshot?.portfolio?.available == true
            || engine.snapshot?.investing?.available == true
            || engine.snapshot?.cashflow?.available == true

        NavigationStack {
            ScrollView {
                LazyVStack(spacing: POSSpace.xl) {
                    Picker("板块", selection: $scope) {
                        ForEach(FinanceScope.allCases) { Text($0.rawValue).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    .controlSize(.large)
                    .accessibilityIdentifier("finance.scopePicker")
                    .onChange(of: scope) { _, _ in POSHaptic.selection() }

                    switch scope {
                    case .overview:
                        POSDomainGate(
                            isAvailable: hasAnyData || engine.isConfigured,
                            systemImage: "yensign.circle",
                            unconfiguredMessage: "配对后这里会汇总你的净资产、投资收益、流动现金安全垫与本月收支。",
                            unavailableTitle: "财务数据暂不可用",
                            unavailableMessage: "Mac 上还没有可读的投资或账单快照。下拉可重新同步。",
                            onPair: { showSystemSheet = true }
                        ) {
                            overviewSegment(fin: fin)
                        }
                    case .investing:
                        InvestingSegmentContent(
                            showExactNumbers: $showExactNumbers,
                            liveDashboard: $liveDashboard,
                            comparison: $comparison,
                            selectedBenchmark: $selectedBenchmark,
                            showResearchLibrary: $showResearchLibrary,
                            activeCompany: $activeCompany,
                            onReloadComparison: reloadComparison,
                            onPair: { showSystemSheet = true }
                        )
                    case .cashflow:
                        CashflowSegmentContent(
                            showExactNumbers: $showExactNumbers,
                            accountsOverview: effectiveAccountsOverview,
                            onOpenTransactions: { m, cat in openTransactions(month: m, category: cat) },
                            onTapAccount: { acct in calibratingAccount = acct },
                            onAddAccount: { showCreateAccountSheet = true },
                            onPair: { showSystemSheet = true }
                        )
                    }
                }
                .padding(.horizontal, POSSpace.l).padding(.top, POSSpace.s).padding(.bottom, POSSpace.xxxl)
            }
            .background(POSTheme.canvas)
            .navigationTitle("财务")
            .toolbar { toolbarContent }
            .refreshable { await refreshAllData(silent: false) }
            .task {
                if liveFinance == nil || liveDashboard == nil {
                    await loadInitialData()
                }
            }
            .sheet(isPresented: $showTradeSheet) {
                PortfolioTradeSheet(holdings: liveDashboard?.portfolio?.holdings ?? []) { fresh in
                    if let fresh { liveDashboard = fresh }
                    reloadComparison(for: selectedBenchmark)
                    Task { await reloadFinanceOverview() }
                }
            }
            .sheet(isPresented: $showCreateAccountSheet) {
                FinanceAccountCreateSheet { updatedFin in
                    if let updatedFin { liveFinance = updatedFin }
                }
            }
            .sheet(item: $calibratingAccount) { acct in
                BalanceCalibrationSheet(account: acct) { updatedFin in
                    if let updatedFin { liveFinance = updatedFin }
                }
            }
            .sheet(isPresented: $showResearchLibrary) {
                if let inv = engine.snapshot?.investing {
                    CompanyLibrarySheet(inv: inv) { company in
                        showResearchLibrary = false
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { activeCompany = company }
                    }
                }
            }
            .sheet(item: $activeCompany) { company in
                CompanyResearchCardSheet(slug: company.slug, fallbackCard: company, onOpenDoc: { activeDoc = $0 }, onAskAI: onAskAI)
            }
            .sheet(isPresented: $showTransactionsSheet) {
                if let cf = engine.snapshot?.cashflow {
                    CashflowTransactionsSheet(cf: cf, initialMonth: sheetInitialMonth, initialCategory: sheetInitialCategory)
                }
            }
        }
    }

    // MARK: - Toolbar

    @ToolbarContentBuilder
    private var toolbarContent: some ToolbarContent {
        ToolbarItemGroup(placement: .posTopBarTrailing) {
            Button { POSHaptic.light(); showExactNumbers.toggle() } label: {
                Image(systemName: showExactNumbers ? "eye.slash" : "eye").font(.body)
            }
            .accessibilityLabel(showExactNumbers ? "切换缩写金额" : "显示精确金额")
            .accessibilityIdentifier("finance.eyeButton")

            Menu {
                Button {
                    POSHaptic.light()
                    showCreateAccountSheet = true
                } label: {
                    Label("新增账户 / 录入余额", systemImage: "plus.circle")
                }
                if let firstAcct = allAccounts.first(where: { $0.is_stale == true }) ?? allAccounts.first {
                    Button {
                        POSHaptic.light()
                        calibratingAccount = firstAcct
                    } label: {
                        Label("校准余额（\(firstAcct.name)）", systemImage: "slider.horizontal.3")
                    }
                }
                Divider()
                Button {
                    POSHaptic.light()
                    showTradeSheet = true
                } label: {
                    Label("记一笔投资交易", systemImage: "chart.line.uptrend.xyaxis")
                }
            } label: {
                Image(systemName: "plus").font(.body)
            }
            .accessibilityLabel("快捷录入")
            .accessibilityIdentifier("finance.addMenu")

            Button {
                POSHaptic.light()
                if scope == .investing {
                    showResearchLibrary = true
                } else {
                    openTransactions()
                }
            } label: {
                Image(systemName: "magnifyingglass").font(.body)
            }
            .accessibilityLabel(scope == .investing ? "搜索公司研究库" : "检索消费明细")
            .accessibilityIdentifier("finance.searchButton")

            Button {
                POSHaptic.light()
                Task { await triggerToolbarRefresh() }
            } label: {
                if isRefreshing { ProgressView().controlSize(.small) } else { Image(systemName: "arrow.clockwise").font(.body) }
            }
            .disabled(isRefreshing)
            .accessibilityLabel("刷新财务数据")
            .accessibilityIdentifier("finance.refreshButton")

            ConnectionToolbarButton(showSystemSheet: $showSystemSheet)
        }
    }

    // MARK: - Data Loading

    private func openTransactions(month: String? = nil, category: String? = nil) {
        sheetInitialMonth = month; sheetInitialCategory = category; showTransactionsSheet = true
    }

    private func reloadComparison(for benchmarkId: String) {
        benchmarkTask?.cancel(); benchmarkReqSeq += 1
        let seq = benchmarkReqSeq
        selectedBenchmark = benchmarkId; comparison = []
        guard !benchmarkId.isEmpty else { return }
        benchmarkTask = Task {
            let fetched = await engine.fetchPortfolioComparison(benchmarkId: benchmarkId)
            guard !Task.isCancelled, benchmarkReqSeq == seq, selectedBenchmark == benchmarkId else { return }
            comparison = fetched
        }
    }

    private func reloadFinanceOverview() async {
        if let ov = await engine.fetchFinanceOverview() {
            liveFinance = ov
        }
    }

    private func loadInitialData() async {
        async let finTask = engine.fetchFinanceOverview()
        async let dashTask = engine.fetchPortfolioDashboard()
        let (fin, dash) = await (finTask, dashTask)
        if let fin { liveFinance = fin }
        if let dash {
            liveDashboard = dash
            if !selectedBenchmark.isEmpty, let bms = dash.benchmarks, !bms.contains(where: { $0.benchmarkId == selectedBenchmark }) {
                selectedBenchmark = bms.first?.benchmarkId ?? ""
            }
            reloadComparison(for: selectedBenchmark)
        }
    }

    private func refreshAllData(silent: Bool) async {
        async let snapTask: Void = engine.fetchSnapshotOnly(silent: silent)
        async let finTask = engine.fetchFinanceOverview()
        async let dashTask = engine.fetchPortfolioDashboard()
        let (_, fin, dash) = await (snapTask, finTask, dashTask)
        if let fin { liveFinance = fin }
        if let dash {
            liveDashboard = dash
            reloadComparison(for: selectedBenchmark)
        }
    }

    private func triggerToolbarRefresh() async {
        guard !isRefreshing else { return }
        isRefreshing = true; defer { isRefreshing = false }
        switch scope {
        case .investing:
            let res = await engine.refreshPortfolioMarket()
            if let dash = res.dashboard { liveDashboard = dash; reloadComparison(for: selectedBenchmark) }
            await reloadFinanceOverview()
            POSToastCenter.shared.show(res.message, style: res.ok ? .success : .failure)
        case .cashflow:
            let (ok, msg) = await engine.rebuildCashflow()
            await reloadFinanceOverview()
            POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
        case .overview:
            await refreshAllData(silent: false)
            POSToastCenter.shared.show("财务总览已刷新", style: .success)
        }
    }

    // MARK: - Overview Segment

    @ViewBuilder
    private func overviewSegment(fin: FinanceOverviewPayload?) -> some View {
        let hasCashAnchor = fin?.has_cash_anchor == true
        let hasAnyAcct = fin?.has_any_account == true
        let netWorth = fin?.net_worth_cny ?? liveDashboard?.portfolio?.totalValueCny
        let totalAssets = fin?.total_assets_cny ?? liveDashboard?.portfolio?.totalValueCny
        let totalLiab = fin?.total_liabilities_cny ?? 0
        let securities = fin?.securities_cny ?? liveDashboard?.portfolio?.totalValueCny
        let holdingPnl = fin?.holding_pnl_cny ?? liveDashboard?.portfolio?.holdingPnl?.amountCny
        let liquidCash = fin?.liquid_cash_cny
        let runway = fin?.runway_months
        let spendMonth = fin?.monthly_spend?.focus_month ?? engine.snapshot?.cashflow?.analytics?.focus_month
        let spendAmt = fin?.monthly_spend?.focus_month_spend_cny ?? engine.snapshot?.cashflow?.analytics?.focus_month_total_cny ?? engine.snapshot?.cashflow?.summary?.focus_month_spend_cny
        let spendMom = fin?.monthly_spend?.focus_month_mom_pct ?? engine.snapshot?.cashflow?.analytics?.focus_month_mom_pct

        // 1. Net Worth Hero Card
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    HStack(alignment: .top, spacing: POSSpace.s) {
                        Button { POSHaptic.light(); showExactNumbers.toggle() } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                HStack(spacing: 6) {
                                    Text("净资产（点按切换）")
                                        .font(.caption).foregroundStyle(.secondary)
                                    if fin?.net_worth_complete == true {
                                        StatusPill(text: "全自动汇总", color: POSTheme.good)
                                    }
                                }
                                Text(netWorth.map { fmtAmt($0) } ?? "—")
                                    .font(.system(.largeTitle, design: .rounded).monospacedDigit().weight(.bold))
                                    .foregroundStyle(.primary)
                                    .contentTransition(.numericText())
                                    .accessibilityIdentifier("finance.netWorthValue")
                            }
                        }
                        .buttonStyle(.plain)

                        Spacer(minLength: 4)

                        if let pnl = holdingPnl {
                            VStack(alignment: .trailing, spacing: 3) {
                                Text("持仓盈亏").font(.caption).foregroundStyle(.secondary)
                                Text(fmtAmt(pnl, signed: true))
                                    .font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.bold))
                                    .foregroundStyle(pnl >= 0 ? POSTheme.goodText : POSTheme.alertText)
                            }
                        }
                    }

                    HStack(spacing: POSSpace.l) {
                        HStack(spacing: 4) {
                            Text("总资产").font(.caption).foregroundStyle(.secondary)
                            Text(totalAssets.map { fmtAmt($0) } ?? "—")
                                .font(.caption.monospacedDigit().weight(.semibold))
                                .foregroundStyle(.primary)
                        }
                        HStack(spacing: 4) {
                            Text("总负债").font(.caption).foregroundStyle(.secondary)
                            Text(fmtAmt(totalLiab))
                                .font(.caption.monospacedDigit().weight(.semibold))
                                .foregroundStyle(totalLiab > 0 ? POSTheme.alertText : .secondary)
                        }
                        if let cnt = fin?.accounts_count, cnt > 0 {
                            Spacer()
                            Text("\(cnt) 个自动账户").font(.caption2.monospacedDigit()).foregroundStyle(.tertiary)
                        }
                    }

                    if let note = fin?.net_worth_note, !note.isEmpty {
                        Text(note).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            POSFreshnessFooter(generatedAt: fin?.generated_at ?? engine.snapshot?.generated_at)
        }

        // 2. Three Tappable Core Metric Tiles
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSMetricGrid(columns: 3) {
                overviewMetricTile(
                    title: "金融投资",
                    value: securities.map { fmtAmt($0) } ?? "—",
                    sub: fin?.portfolio_performance?.sinceInception.map { "TWR \(POSFormat.signedPct($0))" } ?? "点击看持仓",
                    subColor: (fin?.portfolio_performance?.sinceInception ?? 0) >= 0 ? POSTheme.goodText : POSTheme.alertText,
                    tint: POSTheme.investing,
                    id: "finance.tile.investing"
                ) {
                    scope = .investing
                }

                overviewMetricTile(
                    title: "流动现金",
                    value: hasCashAnchor ? (liquidCash.map { fmtAmt($0) } ?? "—") : "暂未同步",
                    sub: {
                        if let rw = runway { return "安全垫 \(String(format: "%.1f", rw)) 月" }
                        if hasCashAnchor { return "已自动同步" }
                        return "随短信自动同步"
                    }(),
                    subColor: runway != nil ? POSTheme.goodText : .secondary,
                    tint: POSTheme.good,
                    id: "finance.tile.cash"
                ) {
                    scope = .cashflow
                }

                overviewMetricTile(
                    title: spendMonth.map { "\(POSDates.shortMonth($0))消费" } ?? "本月消费",
                    value: spendAmt.map { fmtAmt($0) } ?? "—",
                    sub: spendMom.map { "环比 \(POSFormat.signedPct($0))" } ?? "点击看收支",
                    subColor: (spendMom ?? 0) > 10 ? POSTheme.alertText : ((spendMom ?? 0) < 0 ? POSTheme.goodText : .secondary),
                    tint: POSTheme.cashflow,
                    id: "finance.tile.spend"
                ) {
                    scope = .cashflow
                }
            }
        }

        // 3. Minimal Horizontal Stacked Asset-Allocation Bar
        if let alloc = fin?.allocation, let items = alloc.items, !items.isEmpty {
            allocationSection(items: items)
        }

        // 4. Trend Chart
        let trendPoints: [FinanceTrendPoint] = {
            if let pts = fin?.trend?.points, !pts.isEmpty { return pts }
            return (liveDashboard?.history ?? []).map { FinanceTrendPoint(date: $0.valuationDate, value_cny: $0.totalValueCny) }
        }()
        if trendPoints.count >= 2 {
            trendSection(points: trendPoints, label: fin?.trend?.label ?? "金融投资市值趋势")
        }

        // 5. Conditional Financial Attention Items (hidden when empty)
        let alerts = fin?.attention_items ?? []
        if !alerts.isEmpty {
            attentionSection(items: alerts)
        }
    }

    private func overviewMetricTile(
        title: String, value: String, sub: String, subColor: Color, tint: Color, id: String,
        action: @escaping () -> Void
    ) -> some View {
        Button { POSHaptic.light(); action() } label: {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 5) {
                    POSDot(color: tint, size: 6)
                    Text(title).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                Text(value)
                    .font(.system(.headline, design: .rounded).monospacedDigit().weight(.bold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.72)
                    .contentTransition(.numericText())
                Text(sub)
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(subColor)
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
            }
            .padding(POSSpace.m)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(POSScaleButtonStyle())
        .accessibilityIdentifier(id)
    }

    private func allocationSection(items: [FinanceAllocationItem]) -> some View {
        let activeItems = items.filter { ($0.pct ?? 0) > 0 }
        let totalPct = max(1.0, activeItems.reduce(0.0) { $0 + ($1.pct ?? 0) })

        return VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("资产结构") {
                Text("不含负债").font(.caption).foregroundStyle(.secondary)
            }
            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    GeometryReader { geo in
                        HStack(spacing: 2) {
                            if activeItems.isEmpty {
                                RoundedRectangle(cornerRadius: 5, style: .continuous)
                                    .fill(POSTheme.fill)
                                    .frame(maxWidth: .infinity)
                            } else {
                                ForEach(activeItems) { item in
                                    let ratio = CGFloat((item.pct ?? 0) / totalPct)
                                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                                        .fill(allocationColor(item.key))
                                        .frame(width: max(6, (geo.size.width - CGFloat(max(0, activeItems.count - 1) * 2)) * ratio))
                                }
                            }
                        }
                    }
                    .frame(height: 10)
                    .clipShape(Capsule())

                    POSMetricGrid(columns: 3) {
                        ForEach(items) { item in
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 5) {
                                    POSDot(color: allocationColor(item.key), size: 7)
                                    Text(item.label).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                }
                                Text(String(format: "%.1f%%", item.pct ?? 0))
                                    .font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.bold))
                                    .foregroundStyle(.primary)
                                if item.calibrated == true, let amt = item.amount_cny {
                                    Text(fmtAmt(amt)).font(.caption2.monospacedDigit()).foregroundStyle(.secondary).lineLimit(1)
                                } else {
                                    Text("—").font(.caption2).foregroundStyle(.tertiary)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
            }
        }
    }

    private func trendSection(points: [FinanceTrendPoint], label: String) -> some View {
        let values = points.map(\.value_cny)
        let minV = (values.min() ?? 0) * 0.97
        let maxV = (values.max() ?? 1) * 1.03

        return VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("资产趋势") {
                Button("对比基准") { POSHaptic.light(); scope = .investing }
                    .font(.caption.weight(.medium))
                    .foregroundStyle(POSTheme.accentText)
                    .buttonStyle(.plain)
            }
            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    Chart(points) { pt in
                        AreaMark(
                            x: .value("日期", pt.date),
                            yStart: .value("底", minV),
                            yEnd: .value("资产", pt.value_cny)
                        )
                        .foregroundStyle(LinearGradient(
                            colors: [POSTheme.investing.opacity(0.22), POSTheme.investing.opacity(0.01)],
                            startPoint: .top, endPoint: .bottom
                        ))
                        LineMark(x: .value("日期", pt.date), y: .value("资产", pt.value_cny))
                            .foregroundStyle(POSTheme.investing)
                            .lineStyle(StrokeStyle(lineWidth: 2.2, lineCap: .round, lineJoin: .round))
                    }
                    .chartYScale(domain: minV...max(maxV, minV + 1))
                    .chartXAxis(.hidden)
                    .chartYAxis {
                        AxisMarks(position: .leading, values: .automatic(desiredCount: 4)) { val in
                            AxisGridLine().foregroundStyle(Color.secondary.opacity(0.15))
                            AxisValueLabel {
                                if let d = val.as(Double.self) {
                                    Text(fmtAmt(d)).font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                    .frame(height: 170)

                    HStack {
                        Text(label).font(.caption2).foregroundStyle(.secondary)
                        Spacer()
                        if let first = points.first?.date, let last = points.last?.date {
                            Text("\(POSDates.shortDate(first)) – \(POSDates.shortDate(last))")
                                .font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private func attentionSection(items: [FinanceAttentionItem]) -> some View {
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("财务待关注") {
                Text("\(items.count) 项").font(.caption.monospacedDigit()).foregroundStyle(POSTheme.cautionText)
            }
            POSDividedCardList(items: items) { item in
                let tone = POSTone(severity: item.severity)
                VStack(alignment: .leading, spacing: POSSpace.s) {
                    Button {
                        POSHaptic.light()
                        if let aid = item.account_id, let acct = allAccounts.first(where: { $0.account_id == aid }) {
                            calibratingAccount = acct
                        } else if item.target_segment == "investing" {
                            scope = .investing
                        } else {
                            scope = .cashflow
                        }
                    } label: {
                        HStack(alignment: .top, spacing: POSSpace.m) {
                            Image(systemName: tone.symbol)
                                .font(.subheadline)
                                .foregroundStyle(tone.color)
                                .frame(width: 20)
                                .padding(.top, 2)
                            VStack(alignment: .leading, spacing: 3) {
                                Text(item.title).font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
                                if let d = item.detail, !d.isEmpty {
                                    Text(d).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                                }
                            }
                            Spacer(minLength: 6)
                            Image(systemName: "chevron.right").font(.caption2.weight(.semibold)).foregroundStyle(.tertiary).padding(.top, 3)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)

                    HStack(spacing: POSSpace.s) {
                        Button {
                            POSHaptic.light()
                            Task {
                                let res = await engine.dismissFinanceAttention(id: item.id, rawAlertId: item.raw_alert_id, action: "dismiss")
                                if let fin = res.finance { liveFinance = fin }
                                POSToastCenter.shared.show(res.message, style: res.ok ? .success : .failure)
                            }
                        } label: {
                            Label("已处理", systemImage: "checkmark")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(POSTheme.goodText)
                                .padding(.horizontal, 10).padding(.vertical, 5)
                                .background(POSTheme.good.opacity(0.12), in: Capsule())
                        }
                        .buttonStyle(.plain)

                        if let label = item.action_label, !label.isEmpty {
                            Button {
                                POSHaptic.light()
                                if let aid = item.account_id, let acct = allAccounts.first(where: { $0.account_id == aid }) {
                                    calibratingAccount = acct
                                } else if item.target_segment == "investing" {
                                    scope = .investing
                                } else {
                                    scope = .cashflow
                                }
                            } label: {
                                Text(label)
                                    .font(.caption.weight(.medium))
                                    .foregroundStyle(POSTheme.accentText)
                                    .padding(.horizontal, 10).padding(.vertical, 5)
                                    .background(POSTheme.accent.opacity(0.10), in: Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.leading, 32)
                }
                .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
            }
        }
    }

    // MARK: - Formatting

    private func fmtAmt(_ value: Double, signed: Bool = false) -> String {
        POSFormat.portfolioAmount(value, exact: showExactNumbers, signed: signed)
    }

    private func allocationColor(_ key: String) -> Color {
        switch key {
        case "securities": POSTheme.investing
        case "liquid_cash": POSTheme.good
        case "illiquid_assets": POSTheme.accent
        default: .secondary
        }
    }
}

// MARK: - Minimal Opaque Balance Calibration Sheet

struct BalanceCalibrationSheet: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.dismiss) private var dismiss

    let account: CashflowAccountItem
    let onSaved: (FinanceOverviewPayload?) -> Void

    @State private var balanceText: String
    @State private var asOfDate = Date()
    @State private var noteText = ""
    @State private var isSubmitting = false
    @State private var errorText: String?

    init(account: CashflowAccountItem, onSaved: @escaping (FinanceOverviewPayload?) -> Void) {
        self.account = account
        self.onSaved = onSaved
        if let bal = account.balance_cny {
            let isWhole = abs(bal.rounded() - bal) < 0.005
            _balanceText = State(initialValue: isWhole ? String(format: "%.0f", bal) : String(format: "%.2f", bal))
        } else {
            _balanceText = State(initialValue: "")
        }
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("账户") {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(account.name).font(.headline)
                            Text([account.type_label, account.institution].compactMap { ($0 ?? "").isEmpty ? nil : $0 }.joined(separator: " · "))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        if let prev = account.balance_cny {
                            VStack(alignment: .trailing, spacing: 2) {
                                Text("上次校准").font(.caption2).foregroundStyle(.secondary)
                                Text(POSFormat.cny(prev)).font(.footnote.monospacedDigit().weight(.semibold))
                            }
                        }
                    }
                }

                Section(account.is_liability == true ? "当前待还余额（CNY）" : "当前最新余额（CNY）") {
                    TextField("输入最新余额（元）", text: $balanceText)
                        .posKeyboardType(.decimalPad)
                        .font(.system(.title3, design: .rounded).monospacedDigit().weight(.semibold))
                        .accessibilityIdentifier("finance.balanceInput")
                    DatePicker("校准日期", selection: $asOfDate, displayedComponents: .date)
                    TextField("备注（可选，如发薪后校准）", text: $noteText)
                }

                if let errorText {
                    Section {
                        Text(errorText).font(.footnote).foregroundStyle(POSTheme.alertText)
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(POSTheme.canvas)
            .navigationTitle("校准余额")
            .posNavTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSubmitting ? "保存中…" : "保存") {
                        Task { await save() }
                    }
                    .fontWeight(.semibold)
                    .disabled(isSubmitting)
                    .accessibilityIdentifier("finance.balanceSaveButton")
                }
            }
        }
        .presentationBackground(POSTheme.canvas)
        #if os(macOS)
        .frame(minWidth: 460, idealWidth: 500, minHeight: 360, idealHeight: 420)
        #endif
    }

    private func save() async {
        errorText = nil
        let cleaned = balanceText.replacingOccurrences(of: ",", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard let bal = Double(cleaned), bal.isFinite, bal >= 0 else {
            errorText = "请输入有效的非负金额数字"
            return
        }
        isSubmitting = true
        let res = await engine.recordFinanceBalance(
            accountId: account.account_id,
            balanceCny: bal,
            asOf: POSDates.dayString(asOfDate),
            note: noteText
        )
        isSubmitting = false
        if res.ok {
            POSHaptic.success()
            POSToastCenter.shared.show(res.message, style: .success)
            onSaved(res.finance)
            dismiss()
        } else {
            POSHaptic.error()
            errorText = res.message
        }
    }
}

// MARK: - Minimal Opaque Add Account Sheet

struct FinanceAccountCreateSheet: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.dismiss) private var dismiss

    let onSaved: (FinanceOverviewPayload?) -> Void

    private static let accountTypes: [(id: String, label: String)] = [
        ("debit", "储蓄卡（流动现金）"),
        ("mmf", "货基 · 余额宝 / 零钱通 / 朝朝宝"),
        ("brokerage_cash", "券商闲置现金"),
        ("credit", "信用卡待还（负债）"),
        ("housing_fund", "公积金（非流动资产）"),
        ("loan", "房贷 / 消费贷（负债）"),
    ]

    @State private var name = ""
    @State private var type = "debit"
    @State private var institution = ""
    @State private var balanceText = ""
    @State private var noteText = ""
    @State private var isSubmitting = false
    @State private var errorText: String?

    var body: some View {
        NavigationStack {
            Form {
                Section("账户信息") {
                    TextField("账户名称（如 招行工资卡 / 余额宝）", text: $name)
                        .accessibilityIdentifier("finance.accountNameInput")
                    Picker("账户类型", selection: $type) {
                        ForEach(Self.accountTypes, id: \.id) { item in
                            Text(item.label).tag(item.id)
                        }
                    }
                    TextField("机构（可选，如 招商银行 / 支付宝）", text: $institution)
                }

                Section("当前余额锚点（CNY）") {
                    TextField("当前余额（元，可选填）", text: $balanceText)
                        .posKeyboardType(.decimalPad)
                        .accessibilityIdentifier("finance.accountBalanceInput")
                    TextField("备注（可选）", text: $noteText)
                }

                if let errorText {
                    Section {
                        Text(errorText).font(.footnote).foregroundStyle(POSTheme.alertText)
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(POSTheme.canvas)
            .navigationTitle("新增账户")
            .posNavTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSubmitting ? "保存中…" : "保存") {
                        Task { await save() }
                    }
                    .fontWeight(.semibold)
                    .disabled(isSubmitting)
                    .accessibilityIdentifier("finance.accountSaveButton")
                }
            }
        }
        .presentationBackground(POSTheme.canvas)
        #if os(macOS)
        .frame(minWidth: 480, idealWidth: 520, minHeight: 400, idealHeight: 460)
        #endif
    }

    private func save() async {
        errorText = nil
        let trimmedName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedName.isEmpty else {
            errorText = "请填写账户名称"
            return
        }
        #if os(macOS)
        let source = "macos_manual"
        #else
        let source = "ios_manual"
        #endif
        var payload: [String: Any] = [
            "name": trimmedName,
            "type": type,
            "institution": institution.trimmingCharacters(in: .whitespacesAndNewlines),
            "note": noteText.trimmingCharacters(in: .whitespacesAndNewlines),
            "as_of": POSDates.dayString(Date()),
            "source": source,
        ]
        let cleanedBal = balanceText.replacingOccurrences(of: ",", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanedBal.isEmpty {
            guard let bal = Double(cleanedBal), bal.isFinite, bal >= 0 else {
                errorText = "请输入有效的非负余额数字"
                return
            }
            payload["balance_cny"] = bal
        }

        isSubmitting = true
        let res = await engine.upsertFinanceAccount(payload: payload)
        isSubmitting = false
        if res.ok {
            POSHaptic.success()
            POSToastCenter.shared.show(res.message, style: .success)
            onSaved(res.finance)
            dismiss()
        } else {
            POSHaptic.error()
            errorText = res.message
        }
    }
}
