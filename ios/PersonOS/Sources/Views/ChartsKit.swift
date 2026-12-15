import Charts
import SwiftUI

// MARK: - Palette & Shared Chart Helpers

enum ChartPalette {
    static let colors: [Color] = [.blue, .orange, .teal, .pink, .purple, .brown, .gray]
    static func color(at index: Int) -> Color { colors[abs(index) % colors.count] }
    static func shortDate(_ iso: String) -> String { POSDates.shortDate(iso) }
    static func shortMonth(_ ym: String) -> String { POSDates.shortMonth(ym) }

    static func sparseIndices(count: Int, maxTicks: Int = 4) -> [Int] {
        guard count > 0 else { return [] }
        guard count > maxTicks, maxTicks >= 2 else { return Array(0..<count) }
        var out: [Int] = []
        for i in 0..<maxTicks {
            let c = min(max(0, Int(round(Double(i) * Double(count - 1) / Double(maxTicks - 1)))), count - 1)
            if out.last != c { out.append(c) }
        }
        return out
    }

    static func indexSelection(labels: [String], selectedLabel: Binding<String?>) -> Binding<Double?> {
        Binding(
            get: { selectedLabel.wrappedValue.flatMap { labels.firstIndex(of: $0) }.map(Double.init) },
            set: { raw in
                guard let raw, !labels.isEmpty else { selectedLabel.wrappedValue = nil; return }
                let lbl = labels[min(max(0, Int(raw.rounded())), labels.count - 1)]
                if selectedLabel.wrappedValue != lbl { selectedLabel.wrappedValue = lbl }
            }
        )
    }

    static func barWidth(for count: Int, compact: Bool = false) -> MarkDimension {
        if compact { return count <= 7 ? .fixed(14) : count <= 16 ? .fixed(9) : .fixed(5) }
        return count <= 7 ? .fixed(18) : count <= 16 ? .fixed(11) : .fixed(6)
    }

    @AxisMarkBuilder
    private static func tickMark(_ text: String, anchor: UnitPoint? = nil) -> some AxisMark {
        AxisTick(length: 4, stroke: StrokeStyle(lineWidth: 0.5))
        AxisValueLabel(anchor: anchor, collisionResolution: .disabled) { Text(text).font(.caption2.monospacedDigit()).fixedSize() }
    }

    @AxisContentBuilder
    static func indexedXAxis(labels: [String], ticks: [Int], pinEdges: Bool = true) -> some AxisContent {
        let valid = ticks.filter { $0 >= 0 && $0 < labels.count }
        if !pinEdges || valid.count <= 1 {
            AxisMarks(preset: .aligned, values: valid.map(Double.init)) { val in
                if let idx = val.as(Double.self).map({ Int($0.rounded()) }), idx >= 0, idx < labels.count { tickMark(labels[idx]) }
            }
        } else {
            let first = valid[0], last = valid[valid.count - 1]
            AxisMarks(values: [Double(first)]) { _ in tickMark(labels[first], anchor: .topLeading) }
            AxisMarks(preset: .aligned, values: valid.dropFirst().map(Double.init)) { val in
                if let idx = val.as(Double.self).map({ Int($0.rounded()) }), idx >= 0, idx < labels.count {
                    tickMark(labels[idx], anchor: idx == last ? .topTrailing : nil)
                }
            }
        }
    }

    @AxisContentBuilder
    static func intXAxis(ticks: [Int], labelFor: @escaping (Int) -> String) -> some AxisContent {
        if ticks.count == 1, let only = ticks.first {
            AxisMarks(preset: .aligned, values: [only]) { _ in tickMark(labelFor(only)) }
        } else if ticks.count >= 2 {
            let first = ticks[0], last = ticks[ticks.count - 1]
            AxisMarks(values: [first]) { _ in tickMark(labelFor(first), anchor: .topLeading) }
            AxisMarks(preset: .aligned, values: Array(ticks.dropFirst())) { val in
                if let idx = val.as(Int.self) { tickMark(labelFor(idx), anchor: idx == last ? .topTrailing : nil) }
            }
        }
    }
}

struct LegendDot: View {
    let color: Color; let text: String; var dashed = false
    var body: some View {
        HStack(spacing: POSSpace.xs) {
            if dashed { Capsule().stroke(color, style: StrokeStyle(lineWidth: 2, dash: [3, 2])).frame(width: 12, height: 2) }
            else { Circle().fill(color).frame(width: 7, height: 7) }
            Text(text)
        }.accessibilityElement(children: .combine)
    }
}

// MARK: - 1. Readiness Detail Sheet

struct ReadinessDetailSheet: View {
    let bodyData: BodyDomainPayload
    var onJumpChart: (BodyChartMode) -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        POSSheet(title: "恢复详情") {
            List {
                if let rd = bodyData.readiness {
                    Section("今日训练准入 · \(bodyData.as_of_date.map(POSDates.shortDate) ?? "")") {
                        VStack(alignment: .leading, spacing: POSSpace.s) {
                            POSToneLabel(tone: rd.toneValue, text: rd.displayLabel)
                            Text(rd.displayHeadline).font(.title3.weight(.semibold))
                        }.padding(.vertical, POSSpace.xs)
                        ForEach(rd.reasons ?? [], id: \.self) { Text($0).font(.subheadline).foregroundStyle(.secondary) }
                    }
                    if let sig = rd.signals {
                        Section("依据") {
                            signalNavRow("夜间 HRV", value: POSFormat.hrv(sig.hrv?.overnight_value ?? sig.hrv?.value),
                                         sub: "28 天基线 \(POSFormat.hrv(sig.hrv?.baseline_28d))", mode: .hrv)
                            signalNavRow("静息心率", value: POSFormat.num(sig.rhr?.value, "bpm", digits: 0),
                                         sub: "28 天基线 \(POSFormat.num(sig.rhr?.baseline_28d, "bpm"))", mode: .rhr)
                            signalNavRow("夜间睡眠", value: POSFormat.num(sig.sleep?.hours, "h"),
                                         sub: bodyData.goalsData?.sleep?.target_hours.map { "目标 \(POSFormat.num($0, "h"))" } ?? "", mode: .sleep)
                            signalNavRow("骑行体能", value: "CTL \(POSFormat.num(bodyData.cycling?.ctl, digits: 0)) · TSB \(POSFormat.signed(bodyData.cycling?.tsb, digits: 0))",
                                         sub: "FTP \(POSFormat.num(bodyData.cycling?.ftp, "W", digits: 0)) · \(POSFormat.num(bodyData.cycling?.wkg, "W/kg", digits: 2))", mode: .pmc)
                            signalNavRow("体重与体脂", value: "\(POSFormat.num(bodyData.body_composition?.weight_kg, "kg")) · \(POSFormat.num(bodyData.body_composition?.body_fat_pct, "%"))",
                                         sub: bodyData.goalsData?.item("weight")?.target_text.map { "目标 \($0)" }
                                            ?? bodyData.body_composition?.target_weight_kg.map { "目标 \($0) kg" } ?? "", mode: .weight)
                        }
                    }
                }
                if let fuel = bodyData.fueling, let line = IntakeQuickLogCard.fuelingLine(fuel) {
                    Section("今日补给") { Text(line).font(.subheadline) }
                }
            }.posInsetGroupedList()
        }
    }

    private func signalNavRow(_ title: String, value: String, sub: String, mode: BodyChartMode) -> some View {
        Button { dismiss(); onJumpChart(mode) } label: {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.subheadline.weight(.medium)).foregroundStyle(.primary)
                    if !sub.isEmpty { Text(sub).font(.caption).foregroundStyle(.secondary) }
                }
                Spacer()
                Text(value).font(.system(.subheadline, design: .rounded).monospacedDigit().weight(.semibold)).foregroundStyle(.primary)
                Image(systemName: "chevron.right").font(.caption).foregroundStyle(.tertiary)
            }.frame(minHeight: 44).contentShape(Rectangle())
        }.buttonStyle(.plain).accessibilityElement(children: .combine)
    }
}

// MARK: - 2. Body Trend Charts (Inline + 30d Expanded Sheet)

enum BodyChartMode: String, CaseIterable, Identifiable {
    case hrv = "HRV", pmc = "体能", sleep = "睡眠", rhr = "静息心率", tss = "骑行负荷", weight = "体重"
    var id: String { rawValue }
}

struct BodyChartTargets: Equatable {
    var sleepHours, weightMid: Double?; var weightLabel: String?
    static func from(_ bodyData: BodyDomainPayload) -> BodyChartTargets {
        let goals = bodyData.goalsData
        var t = BodyChartTargets(sleepHours: goals?.sleep?.target_hours)
        if let range = goals?.weight?.target_range, let lo = range.first {
            let hi = range.count >= 2 ? range[1] : lo
            t.weightMid = (lo + hi) / 2
            t.weightLabel = goals?.item("weight")?.target_text ?? (range.count >= 2 ? "\(POSFormat.num(lo))–\(POSFormat.num(hi)) kg" : "\(POSFormat.num(lo)) kg")
        } else if let p = POSFormat.targetRange(bodyData.body_composition?.target_weight_kg) {
            t.weightMid = p.mid; t.weightLabel = "\(p.label) kg"
        }
        return t
    }
}

struct BodyTelemetryChartCard: View {
    let series: [DailySeriesPoint]; let readiness: ReadinessSummary?; var targets = BodyChartTargets(); @Binding var mode: BodyChartMode
    @State private var rangeDays = 14; @State private var selectedDate: String?; @State private var showFullSheet = false

    var body: some View {
        BodyChartPanel(slice: Array(series.suffix(rangeDays)), readiness: readiness, targets: targets, mode: $mode,
                       selectedDate: $selectedDate, chartHeight: 200, rangeDays: $rangeDays, onExpand: { showFullSheet = true })
            .sheet(isPresented: $showFullSheet) {
                ExpandedBodyChartSheet(series: series, readiness: readiness, targets: targets, mode: $mode)
            }
    }

    static func latestPoint(in slice: [DailySeriesPoint], mode: BodyChartMode) -> DailySeriesPoint? {
        switch mode {
        case .hrv: slice.last(where: { ($0.hrv_overnight ?? $0.hrv) != nil }) ?? slice.last
        case .pmc: slice.last(where: { $0.ctl != nil || $0.atl != nil || $0.tsb != nil }) ?? slice.last
        case .sleep: slice.last(where: { ($0.sleep_hours ?? 0) > 0 || ($0.deep_hours ?? 0) > 0 }) ?? slice.last
        case .rhr: slice.last(where: { $0.rhr != nil }) ?? slice.last
        case .tss: slice.last(where: { ($0.tss ?? 0) > 0 }) ?? slice.last
        case .weight: slice.last(where: { $0.weight_kg != nil }) ?? slice.last
        }
    }

    static func summaryText(for pt: DailySeriesPoint, mode: BodyChartMode) -> String {
        let d = POSDates.shortDate(pt.date)
        return switch mode {
        case .hrv: "\(d) · HRV \(POSFormat.hrv(pt.hrv_overnight ?? pt.hrv)) · 静息心率 \(POSFormat.num(pt.rhr, "bpm", digits: 0))"
        case .pmc: "\(d) · CTL \(POSFormat.num(pt.ctl, digits: 0)) · ATL \(POSFormat.num(pt.atl, digits: 0)) · TSB \(POSFormat.signed(pt.tsb, digits: 0))"
        case .sleep: "\(d) · \(POSFormat.num(pt.sleep_hours, "h"))（深睡 \(POSFormat.num(pt.deep_hours, "h")) · REM \(POSFormat.num(pt.rem_hours, "h"))）"
        case .rhr: "\(d) · 静息心率 \(POSFormat.num(pt.rhr, "bpm", digits: 0)) · 睡眠 \(POSFormat.num(pt.sleep_hours, "h"))"
        case .tss: "\(d) · \(Int((pt.tss ?? 0).rounded())) TSS · \(POSFormat.num(pt.ride_hours, "h"))"
        case .weight: "\(d) · 体重 \(POSFormat.num(pt.weight_kg, "kg")) · 体脂 \(POSFormat.num(pt.body_fat_pct, "%"))"
        }
    }
}

private struct BodyChartPanel: View {
    let slice: [DailySeriesPoint]; let readiness: ReadinessSummary?; let targets: BodyChartTargets
    @Binding var mode: BodyChartMode; @Binding var selectedDate: String?
    let chartHeight: CGFloat; var rangeDays: Binding<Int>? = nil; var onExpand: (() -> Void)? = nil

    private var activePoint: DailySeriesPoint? {
        selectedDate.flatMap { k in slice.first(where: { POSDates.shortDate($0.date) == k }) }
            ?? BodyTelemetryChartCard.latestPoint(in: slice, mode: mode)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: onExpand == nil ? POSSpace.m : POSSpace.s) {
            HStack(spacing: POSSpace.xs) {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: POSSpace.xs) {
                        ForEach(BodyChartMode.allCases) { m in POSChip(title: m.rawValue, isSelected: mode == m) { mode = m; selectedDate = nil } }
                    }
                }
                if let onExpand {
                    Button { POSHaptic.light(); onExpand() } label: {
                        Image(systemName: "arrow.up.left.and.arrow.down.right").font(.subheadline.weight(.semibold))
                            .frame(width: 44, height: 44).contentShape(Rectangle())
                    }.buttonStyle(.plain).accessibilityLabel("放大图表")
                }
            }
            HStack(alignment: .center, spacing: POSSpace.s) {
                if let pt = activePoint {
                    Text(BodyTelemetryChartCard.summaryText(for: pt, mode: mode))
                        .font(.subheadline.monospacedDigit().weight(.semibold)).lineLimit(2).minimumScaleFactor(0.85)
                }
                if let rangeDays {
                    Spacer(minLength: POSSpace.xs)
                    Picker("时间范围", selection: rangeDays) { Text("14 天").tag(14); Text("30 天").tag(30) }
                        .pickerStyle(.segmented).fixedSize()
                        .onChange(of: rangeDays.wrappedValue) { _, _ in POSHaptic.selection(); selectedDate = nil }
                }
            }
            BodyChartCanvas(mode: mode, slice: slice, readiness: readiness, targets: targets, selectedDate: $selectedDate)
                .frame(height: chartHeight).onChange(of: selectedDate) { _, v in if v != nil { POSHaptic.selection() } }
            BodyChartLegendBar(mode: mode, readiness: readiness, targets: targets)
        }
    }
}

private struct ExpandedBodyChartSheet: View {
    let series: [DailySeriesPoint]; let readiness: ReadinessSummary?; let targets: BodyChartTargets
    @Binding var mode: BodyChartMode; @State private var selectedDate: String?

    private var slice: [DailySeriesPoint] { Array(series.suffix(30)) }
    private var activePoint: DailySeriesPoint? {
        selectedDate.flatMap { k in slice.first(where: { POSDates.shortDate($0.date) == k }) }
            ?? BodyTelemetryChartCard.latestPoint(in: slice, mode: mode)
    }

    var body: some View {
        POSSheet(title: "30 天趋势") {
            ScrollView {
                VStack(alignment: .leading, spacing: POSSpace.l) {
                    POSCard { BodyChartPanel(slice: slice, readiness: readiness, targets: targets, mode: $mode, selectedDate: $selectedDate, chartHeight: 280) }
                    if let pt = activePoint {
                        POSCard {
                            VStack(alignment: .leading, spacing: POSSpace.s) {
                                Text("\(pt.date) \(pt.weekday ?? "")").font(.subheadline.weight(.semibold))
                                POSMetricGrid(columns: 4) {
                                    POSStatTile(label: "夜间 HRV", value: POSFormat.hrv(pt.hrv_overnight ?? pt.hrv), tint: POSTheme.recovery)
                                    POSStatTile(label: "静息心率", value: POSFormat.num(pt.rhr, "bpm", digits: 0), tint: .pink)
                                    POSStatTile(label: "睡眠", value: POSFormat.num(pt.sleep_hours, "h"), tint: POSTheme.recovery)
                                    POSStatTile(label: "TSS", value: POSFormat.num(pt.tss, "", digits: 0), tint: .orange)
                                    POSStatTile(label: "CTL 体能", value: POSFormat.num(pt.ctl, digits: 0))
                                    POSStatTile(label: "ATL 疲劳", value: POSFormat.num(pt.atl, digits: 0))
                                    POSStatTile(label: "TSB 状态", value: POSFormat.signed(pt.tsb, digits: 0))
                                    POSStatTile(label: "步数", value: pt.steps.map { "\($0)" } ?? "—")
                                }
                            }
                        }
                    }
                }.padding(POSSpace.l)
            }.background(POSTheme.canvas)
        }
    }
}

private struct BodyChartCanvas: View {
    let mode: BodyChartMode; let slice: [DailySeriesPoint]; let readiness: ReadinessSummary?; let targets: BodyChartTargets; @Binding var selectedDate: String?
    var body: some View {
        switch mode {
        case .hrv:
            let pts = slice.compactMap { pt in (pt.hrv_overnight ?? pt.hrv).map { (POSDates.shortDate(pt.date), $0) } }
            let base = readiness?.signals?.hrv?.baseline_28d
            IndexedLineTrendChart(points: pts, baseline: base, color: POSTheme.recovery, filled: true, minFloor: 0, pad: 8, yLabel: "HRV",
                                  emptyText: "这段时间没有 HRV 记录", a11yLabel: "夜间 HRV 趋势",
                                  a11yValue: "最新 \(POSFormat.hrv(pts.last?.1))\(base.map { "，28 天基线 \(POSFormat.hrv($0))" } ?? "")", selectedDate: $selectedDate)
        case .rhr:
            let pts = slice.compactMap { pt in pt.rhr.map { (POSDates.shortDate(pt.date), $0) } }
            IndexedLineTrendChart(points: pts, baseline: readiness?.signals?.rhr?.baseline_28d, color: .pink, filled: false, minFloor: 35, pad: 4, yLabel: "RHR",
                                  emptyText: "这段时间没有静息心率数据", a11yLabel: "静息心率趋势",
                                  a11yValue: "最新 \(POSFormat.num(pts.last?.1, "bpm", digits: 0))", selectedDate: $selectedDate)
        case .pmc: PMCChartView(slice: slice, selectedDate: $selectedDate)
        case .sleep: SleepStagesChartView(slice: slice, targetHours: targets.sleepHours, selectedDate: $selectedDate)
        case .tss: TSSChartView(slice: slice, selectedDate: $selectedDate)
        case .weight: WeightChartView(slice: slice, targetMid: targets.weightMid, targetLabel: targets.weightLabel, selectedDate: $selectedDate)
        }
    }
}

private struct BodyChartLegendBar: View {
    let mode: BodyChartMode; let readiness: ReadinessSummary?; let targets: BodyChartTargets
    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: POSSpace.m) {
                switch mode {
                case .hrv:
                    LegendDot(color: POSTheme.recovery, text: "夜间 HRV")
                    if let b = readiness?.signals?.hrv?.baseline_28d { LegendDot(color: .secondary, text: "28 天基线 \(POSFormat.hrv(b))", dashed: true) }
                case .pmc:
                    LegendDot(color: .blue, text: "CTL 长期体能"); LegendDot(color: .orange, text: "ATL 短期疲劳", dashed: true); LegendDot(color: .gray, text: "TSB 柱：零线上方为恢复")
                case .sleep:
                    LegendDot(color: .indigo, text: "深睡"); LegendDot(color: .teal, text: "REM"); LegendDot(color: .blue.opacity(0.45), text: "核心")
                    if let t = targets.sleepHours { LegendDot(color: .secondary, text: "目标 \(POSFormat.num(t, "h"))", dashed: true) }
                case .rhr:
                    LegendDot(color: .pink, text: "静息心率（越低越好）")
                    if let b = readiness?.signals?.rhr?.baseline_28d { LegendDot(color: .secondary, text: "28 天基线 \(Int(b.rounded()))", dashed: true) }
                case .tss: LegendDot(color: .orange, text: "每日骑行训练压力（TSS）")
                case .weight:
                    LegendDot(color: POSTheme.body, text: "晨起体重"); LegendDot(color: .blue, text: "7 日均线", dashed: true)
                    if let lbl = targets.weightLabel { LegendDot(color: .secondary, text: "目标 \(lbl)", dashed: true) }
                }
            }.font(.caption).foregroundStyle(.secondary)
        }
    }
}

private struct SelectionRule: ChartContent {
    let selectedIndex: Int?
    var body: some ChartContent {
        if let idx = selectedIndex {
            RuleMark(x: .value("选中", Double(idx))).foregroundStyle(Color.secondary.opacity(0.6)).lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
        }
    }
}

private struct IndexedLineTrendChart: View {
    let points: [(String, Double)]; let baseline: Double?; let color: Color; let filled: Bool
    let minFloor, pad: Double; let yLabel, emptyText, a11yLabel, a11yValue: String; @Binding var selectedDate: String?

    var body: some View {
        if points.isEmpty { ChartEmptyText(text: emptyText) } else { chartBody }
    }

    private var chartBody: some View {
        let labels = points.map(\.0), vals = points.map(\.1) + (baseline.map { [$0] } ?? [])
        let lo = max(minFloor, (vals.min() ?? 40) - pad), hi = (vals.max() ?? 100) + pad
        let xDomain: ClosedRange<Double> = points.count <= 1 ? -0.5...0.5 : 0.0...Double(points.count - 1)
        let ticks = ChartPalette.sparseIndices(count: points.count)
        let selIdx = selectedDate.flatMap { labels.firstIndex(of: $0) }
        return Chart {
            if let base = baseline { RuleMark(y: .value("基线", base)).lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4])).foregroundStyle(Color.secondary.opacity(0.7)) }
            ForEach(Array(points.enumerated()), id: \.offset) { idx, pt in
                if filled { AreaMark(x: .value("日期", Double(idx)), y: .value(yLabel, pt.1)).foregroundStyle(color.opacity(0.12)).interpolationMethod(.catmullRom) }
                LineMark(x: .value("日期", Double(idx)), y: .value(yLabel, pt.1)).foregroundStyle(color).lineStyle(StrokeStyle(lineWidth: 2)).interpolationMethod(.catmullRom)
                PointMark(x: .value("日期", Double(idx)), y: .value(yLabel, pt.1)).foregroundStyle(color).symbolSize(selectedDate == pt.0 ? 60 : 14)
            }
            SelectionRule(selectedIndex: selIdx)
        }
        .chartYScale(domain: lo...hi).chartXScale(domain: xDomain)
        .chartXSelection(value: ChartPalette.indexSelection(labels: labels, selectedLabel: $selectedDate))
        .chartXAxis { ChartPalette.indexedXAxis(labels: labels, ticks: ticks) }
        .accessibilityLabel(a11yLabel).accessibilityValue(a11yValue)
    }
}

private struct PMCChartView: View {
    let slice: [DailySeriesPoint]; @Binding var selectedDate: String?
    private var valid: [DailySeriesPoint] { slice.filter { $0.ctl != nil || $0.atl != nil || $0.tsb != nil } }

    var body: some View {
        let pts = valid
        if pts.isEmpty { ChartEmptyText(text: "这段时间没有 CTL / ATL / TSB 数据") } else { chart(pts) }
    }

    private func chart(_ valid: [DailySeriesPoint]) -> some View {
        let labels = valid.map { POSDates.shortDate($0.date) }, barW = ChartPalette.barWidth(for: valid.count, compact: true)
        let xDomain: ClosedRange<Double> = -0.5...(Double(max(valid.count - 1, 0)) + 0.5)
        let ticks = ChartPalette.sparseIndices(count: valid.count), selIdx = selectedDate.flatMap { labels.firstIndex(of: $0) }
        return Chart {
            RuleMark(y: .value("零线", 0)).foregroundStyle(Color.secondary.opacity(0.5)).lineStyle(StrokeStyle(lineWidth: 1))
            ForEach(Array(valid.enumerated()), id: \.offset) { idx, pt in
                let x = Double(idx)
                if let tsb = pt.tsb { BarMark(x: .value("日期", x), y: .value("TSB", tsb), width: barW).foregroundStyle(Color.gray.opacity(selectedDate == labels[idx] ? 0.6 : 0.3)).cornerRadius(2) }
                if let ctl = pt.ctl { LineMark(x: .value("日期", x), y: .value("数值", ctl), series: .value("指标", "CTL")).foregroundStyle(.blue).lineStyle(StrokeStyle(lineWidth: 2.2)) }
                if let atl = pt.atl { LineMark(x: .value("日期", x), y: .value("数值", atl), series: .value("指标", "ATL")).foregroundStyle(.orange).lineStyle(StrokeStyle(lineWidth: 2, dash: [5, 3])) }
            }
            SelectionRule(selectedIndex: selIdx)
        }
        .chartXScale(domain: xDomain)
        .chartXSelection(value: ChartPalette.indexSelection(labels: labels, selectedLabel: $selectedDate))
        .chartXAxis { ChartPalette.indexedXAxis(labels: labels, ticks: ticks, pinEdges: valid.count >= 6) }
        .accessibilityLabel("骑行体能趋势：CTL、ATL 与 TSB")
        .accessibilityValue("最新 CTL \(POSFormat.num(valid.last?.ctl, digits: 0))，ATL \(POSFormat.num(valid.last?.atl, digits: 0))，TSB \(POSFormat.signed(valid.last?.tsb, digits: 0))")
    }
}

private struct SleepStagesChartView: View {
    let slice: [DailySeriesPoint]; let targetHours: Double?; @Binding var selectedDate: String?
    private struct StageSegment: Identifiable { let id: String; let dayIndex: Int; let date, stage: String; let hours: Double }

    private var dayData: (labels: [String], segments: [StageSegment]) {
        var labels: [String] = [], segs: [StageSegment] = []
        for pt in slice {
            let d = (pt.deep_hours ?? 0) > 0 ? pt.deep_hours : nil, r = (pt.rem_hours ?? 0) > 0 ? pt.rem_hours : nil, c = (pt.core_hours ?? 0) > 0 ? pt.core_hours : nil
            guard d != nil || r != nil || c != nil else { continue }
            let idx = labels.count, lbl = POSDates.shortDate(pt.date); labels.append(lbl)
            if let d { segs.append(.init(id: "\(lbl)-d", dayIndex: idx, date: lbl, stage: "深睡", hours: d)) }
            if let r { segs.append(.init(id: "\(lbl)-r", dayIndex: idx, date: lbl, stage: "REM", hours: r)) }
            if let c { segs.append(.init(id: "\(lbl)-c", dayIndex: idx, date: lbl, stage: "核心", hours: c)) }
        }
        return (labels, segs)
    }

    var body: some View {
        let data = dayData
        if data.segments.isEmpty { ChartEmptyText(text: "这段时间没有睡眠分期数据") } else { chart(labels: data.labels, segments: data.segments) }
    }

    private func chart(labels: [String], segments: [StageSegment]) -> some View {
        let barW = ChartPalette.barWidth(for: labels.count), xDomain: ClosedRange<Double> = -0.5...(Double(max(labels.count - 1, 0)) + 0.5)
        let ticks = ChartPalette.sparseIndices(count: labels.count), selIdx = selectedDate.flatMap { labels.firstIndex(of: $0) }
        return Chart {
            if let target = targetHours { RuleMark(y: .value("目标", target)).lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4])).foregroundStyle(Color.secondary.opacity(0.7)) }
            ForEach(segments) { seg in
                BarMark(x: .value("日期", Double(seg.dayIndex)), y: .value("小时", seg.hours), width: barW)
                    .foregroundStyle(by: .value("分期", seg.stage)).opacity(selectedDate == nil || selectedDate == seg.date ? 1.0 : 0.4).cornerRadius(2)
            }
            SelectionRule(selectedIndex: selIdx)
        }
        .chartForegroundStyleScale(["深睡": Color.indigo, "REM": Color.teal, "核心": Color.blue.opacity(0.45)]).chartLegend(.hidden)
        .chartXScale(domain: xDomain).chartXSelection(value: ChartPalette.indexSelection(labels: labels, selectedLabel: $selectedDate))
        .chartXAxis { ChartPalette.indexedXAxis(labels: labels, ticks: ticks, pinEdges: labels.count >= 6) }
        .accessibilityLabel("睡眠分期")
        .accessibilityValue("最近一晚 \(POSFormat.num(slice.last(where: { $0.sleep_hours != nil })?.sleep_hours, "小时"))\(targetHours.map { "，目标 \(POSFormat.num($0, "小时"))" } ?? "")")
    }
}

private struct TSSChartView: View {
    let slice: [DailySeriesPoint]; @Binding var selectedDate: String?
    var body: some View {
        let labels = slice.map { POSDates.shortDate($0.date) }, barW = ChartPalette.barWidth(for: slice.count)
        let xDomain: ClosedRange<Double> = -0.5...(Double(max(slice.count - 1, 0)) + 0.5)
        let ticks = ChartPalette.sparseIndices(count: slice.count), selIdx = selectedDate.flatMap { labels.firstIndex(of: $0) }
        let total = slice.reduce(0) { $0 + ($1.tss ?? 0) }
        Chart {
            ForEach(Array(slice.enumerated()), id: \.offset) { idx, pt in
                BarMark(x: .value("日期", Double(idx)), y: .value("TSS", pt.tss ?? 0), width: barW)
                    .foregroundStyle(Color.orange).opacity(selectedDate == nil || selectedDate == labels[idx] ? 1.0 : 0.4).cornerRadius(3)
            }
            SelectionRule(selectedIndex: selIdx)
        }
        .chartXScale(domain: xDomain).chartXSelection(value: ChartPalette.indexSelection(labels: labels, selectedLabel: $selectedDate))
        .chartXAxis { ChartPalette.indexedXAxis(labels: labels, ticks: ticks, pinEdges: slice.count >= 6) }
        .accessibilityLabel("每日骑行训练压力").accessibilityValue("这段时间合计 \(Int(total.rounded())) TSS")
    }
}

private struct WeightChartView: View {
    let slice: [DailySeriesPoint]; let targetMid: Double?; let targetLabel: String?; @Binding var selectedDate: String?
    @State private var cachedPoints: [(Int, String, Double)] = []; @State private var cachedMA: [(Int, Double)] = []
    private var cacheKey: String { "\(slice.count)|\(slice.first?.date ?? "")|\(slice.last?.date ?? "")|\(slice.last?.weight_kg ?? -1)" }

    private func recompute() {
        var pts: [(Int, String, Double)] = [], dated: [(Int, TimeInterval, Double)] = []
        for pt in slice {
            guard let w = pt.weight_kg else { continue }
            let idx = pts.count; pts.append((idx, POSDates.shortDate(pt.date), w))
            if let d = POSDates.isoDay.date(from: String(pt.date.prefix(10))) { dated.append((idx, d.timeIntervalSinceReferenceDate, w)) }
        }
        var ma: [(Int, Double)] = [], left = 0, runningSum = 0.0
        for right in dated.indices {
            runningSum += dated[right].2
            while left < right && dated[right].1 - dated[left].1 >= 7 * 86_400 { runningSum -= dated[left].2; left += 1 }
            ma.append((dated[right].0, runningSum / Double(right - left + 1)))
        }
        cachedPoints = pts; cachedMA = ma
    }

    var body: some View {
        Group { if cachedPoints.isEmpty { ChartEmptyText(text: "这段时间没有称重记录") } else { chartBody } }
            .onAppear { recompute() }.onChange(of: cacheKey) { _, _ in recompute() }
    }

    private var chartBody: some View {
        let labels = cachedPoints.map(\.1), vals = cachedPoints.map(\.2) + (targetMid.map { [$0] } ?? [])
        let lo = (vals.min() ?? 70) - 1, hi = (vals.max() ?? 80) + 1, sparse = cachedPoints.count <= 5
        let xDomain: ClosedRange<Double> = sparse ? -0.5...(Double(max(cachedPoints.count - 1, 0)) + 0.5) : 0.0...Double(cachedPoints.count - 1)
        let ticks = ChartPalette.sparseIndices(count: cachedPoints.count), selIdx = selectedDate.flatMap { labels.firstIndex(of: $0) }
        return Chart {
            if let target = targetMid {
                RuleMark(y: .value("目标", target)).lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4])).foregroundStyle(Color.secondary.opacity(0.7))
                    .annotation(position: .top, alignment: .leading) { Text("目标 \(targetLabel ?? POSFormat.num(target, "kg"))").font(.caption2).foregroundStyle(.secondary) }
            }
            ForEach(cachedPoints, id: \.0) { idx, label, val in
                LineMark(x: .value("日期", Double(idx)), y: .value("体重", val), series: .value("类型", "体重")).foregroundStyle(POSTheme.body).lineStyle(StrokeStyle(lineWidth: 2))
                PointMark(x: .value("日期", Double(idx)), y: .value("体重", val)).foregroundStyle(POSTheme.body).symbolSize(selectedDate == label ? 64 : 24)
            }
            if cachedMA.count >= 2 {
                ForEach(cachedMA, id: \.0) { idx, val in
                    LineMark(x: .value("日期", Double(idx)), y: .value("体重", val), series: .value("类型", "7 日均线")).foregroundStyle(.blue).lineStyle(StrokeStyle(lineWidth: 1.6, dash: [5, 3]))
                }
            }
            SelectionRule(selectedIndex: selIdx)
        }
        .chartYScale(domain: lo...hi).chartXScale(domain: xDomain)
        .chartXSelection(value: ChartPalette.indexSelection(labels: labels, selectedLabel: $selectedDate))
        .chartXAxis { ChartPalette.indexedXAxis(labels: labels, ticks: ticks, pinEdges: !sparse) }
        .accessibilityLabel("体重趋势")
        .accessibilityValue("最新 \(POSFormat.num(cachedPoints.last?.2, "公斤"))\(targetLabel.map { "，目标 \($0)" } ?? "")")
    }
}

private struct ChartEmptyText: View {
    let text: String
    var body: some View { Text(text).font(.subheadline).foregroundStyle(.secondary).frame(maxWidth: .infinity, maxHeight: .infinity) }
}

// MARK: - 3. Training Intensity, Strength e1RM & Monthly Cashflow

struct SeilerPolarizationCard: View {
    let seiler: SeilerTID
    var body: some View {
        let z1 = seiler.z1_pct ?? 0, z2 = seiler.z2_pct ?? 0, z3 = seiler.z3_pct ?? 0, total = max(z1 + z2 + z3, 1)
        let zones: [(String, Double, Double)] = [("Z1 有氧", z1, 0.35), ("Z2 阈值", z2, 0.65), ("Z3 高强度", z3, 1.0)]
        VStack(alignment: .leading, spacing: POSSpace.s) {
            HStack {
                Text("近 28 天强度分布").font(.subheadline.weight(.semibold)); Spacer()
                if let cls = seiler.classification {
                    let cn: String = switch cls.lowercased() { case "polarized": "极化型"; case "pyramidal": "金字塔型"; case "threshold": "阈值型"; default: cls }
                    StatusPill(text: "\(cn) · PI \(POSFormat.num(seiler.polarization_index, "", digits: 2))", color: POSTheme.accent)
                }
            }
            GeometryReader { geo in
                HStack(spacing: 2) { ForEach(zones, id: \.0) { z in Rectangle().fill(Color.blue.opacity(z.2)).frame(width: max(0, geo.size.width * (z.1 / total) - 2)) } }
                    .clipShape(Capsule())
            }.frame(height: 12).accessibilityHidden(true)
            HStack(spacing: POSSpace.s) {
                ForEach(zones, id: \.0) { z in
                    HStack(spacing: POSSpace.xs) { RoundedRectangle(cornerRadius: 2).fill(Color.blue.opacity(z.2)).frame(width: 10, height: 10); Text("\(z.0) \(POSFormat.num(z.1, "%", digits: 0))") }
                    if z.0 != zones.last?.0 { Spacer(minLength: POSSpace.xs) }
                }
            }.font(.caption.monospacedDigit()).foregroundStyle(.secondary).lineLimit(1).minimumScaleFactor(0.85)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("近 28 天强度分布：Z1 有氧 \(Int(z1.rounded()))%，Z2 阈值 \(Int(z2.rounded()))%，Z3 高强度 \(Int(z3.rounded()))%")
    }
}

struct StrengthE1RMChartCard: View {
    let entries: [E1RMEntry]
    private func labelFor(_ v: String?) -> String {
        switch v { case "bench": "杠铃卧推"; case "low_bar_squat": "低杠深蹲"; case "deadlift": "传统硬拉"; case "paused_deficit": "暂停垫高硬拉"; default: v ?? "主项" }
    }
    var body: some View {
        let sorted = entries.sorted { ($0.e1rm ?? 0) > ($1.e1rm ?? 0) }
        if !sorted.isEmpty {
            let maxVal = max(20.0, (sorted.compactMap(\.e1rm).max() ?? 100.0) * 1.26)
            Chart(sorted) { item in
                BarMark(x: .value("e1RM", item.e1rm ?? 0), y: .value("动作", labelFor(item.variant))).foregroundStyle(Color.blue).cornerRadius(4)
                    .annotation(position: .trailing) { Text(POSFormat.num(item.e1rm, "kg")).font(.caption.monospacedDigit().weight(.semibold)).foregroundStyle(.secondary) }
            }
            .chartXScale(domain: 0...maxVal).chartXAxis(.hidden).chartYAxis { AxisMarks { _ in AxisValueLabel().font(.caption) } }
            .frame(height: CGFloat(max(96, sorted.count * 38))).accessibilityLabel("主项估算一次最大重量")
            .accessibilityValue(sorted.map { "\(labelFor($0.variant)) \(POSFormat.num($0.e1rm, "公斤"))" }.joined(separator: "，"))
        }
    }
}

struct MonthlyCashflowChartCard: View {
    let months: [CashflowMonthPoint]; @Binding var selectedMonth: String?; @State private var rawSelection: Double?

    var body: some View {
        let recent = Array(months.suffix(7))
        if recent.isEmpty { ChartEmptyText(text: "暂无月度数据") } else { content(recent: recent) }
    }

    private func content(recent: [CashflowMonthPoint]) -> some View {
        let active = recent.first { $0.month == selectedMonth }
        return VStack(alignment: .leading, spacing: POSSpace.s) {
            HStack {
                if let ap = active { Text("\(ap.month) · 共 \(POSFormat.cny(ap.total_cny))").font(.subheadline.monospacedDigit().weight(.semibold)) }
                else if let lp = recent.last { Text("最近 \(lp.month) · \(POSFormat.cny(lp.total_cny))").font(.subheadline.monospacedDigit()).foregroundStyle(.secondary) }
                Spacer()
                if selectedMonth != nil {
                    Button("清除") { POSHaptic.light(); selectedMonth = nil; rawSelection = nil }
                        .font(.subheadline.weight(.semibold)).foregroundStyle(POSTheme.accentText).frame(minWidth: 44, minHeight: 44).buttonStyle(.plain)
                }
            }
            barChart(recent: recent)
            if let cats = active?.categories, !cats.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) { ForEach(cats.sorted(by: { $0.value > $1.value }), id: \.key) { k, v in StatusPill(text: "\(k) ¥\(Int(v.rounded()))", color: POSTheme.cashflow) } }
                }
            }
        }
    }

    private func barChart(recent: [CashflowMonthPoint]) -> some View {
        let labels = recent.map { POSDates.shortMonth($0.month) }, barW = ChartPalette.barWidth(for: recent.count)
        let hi = max(200, (recent.map(\.total_cny).max() ?? 500) * 1.24), xDomain: ClosedRange<Double> = -0.5...(Double(max(recent.count - 1, 0)) + 0.5)
        let ticks = ChartPalette.sparseIndices(count: recent.count, maxTicks: 7)
        return Chart(Array(recent.enumerated()), id: \.offset) { idx, m in
            let isSel = selectedMonth == m.month
            BarMark(x: .value("月份", Double(idx)), y: .value("金额", m.total_cny), width: barW)
                .foregroundStyle(isSel ? POSTheme.accent : POSTheme.cashflow).opacity(selectedMonth == nil || isSel ? 1.0 : 0.35).cornerRadius(5)
                .annotation(position: .top) { Text(POSFormat.compactCNY(m.total_cny)).font(.caption2.monospacedDigit()).foregroundStyle(.secondary) }
        }
        .chartYScale(domain: 0...hi).chartYAxis(.hidden).chartXScale(domain: xDomain)
        .chartXAxis { ChartPalette.indexedXAxis(labels: labels, ticks: ticks, pinEdges: false) }
        .chartXSelection(value: $rawSelection)
        .onChange(of: rawSelection) { _, val in
            guard let val, !recent.isEmpty else { return }
            let hit = recent[min(max(0, Int(val.rounded())), recent.count - 1)]
            if selectedMonth != hit.month { POSHaptic.selection(); selectedMonth = hit.month }
        }
        .frame(height: 170).accessibilityLabel("月度消费")
        .accessibilityValue(recent.map { "\($0.month) \(POSFormat.cny($0.total_cny))" }.joined(separator: "，"))
    }
}
