import SwiftUI
import WidgetKit

// MARK: - Timeline Entry & Provider

struct DailyBriefEntry: TimelineEntry {
    let date: Date
    let brief: WidgetBriefPayload?
    var isSample: Bool = false
    var isStale: Bool { guard let brief, !isSample else { return false }; return brief.date != POSDates.dayString(date) }
}

struct PersonOSBriefProvider: TimelineProvider {
    func placeholder(in context: Context) -> DailyBriefEntry {
        DailyBriefEntry(date: Date(), brief: .placeholder, isSample: true)
    }

    func getSnapshot(in context: Context, completion: @escaping (DailyBriefEntry) -> Void) {
        if let cached = SharedWidgetStore.loadBrief() {
            completion(DailyBriefEntry(date: Date(), brief: cached))
        } else {
            completion(DailyBriefEntry(date: Date(), brief: context.isPreview ? .placeholder : nil, isSample: context.isPreview))
        }
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<DailyBriefEntry>) -> Void) {
        Task {
            let live = await fetchLiveBriefIfReachable()
            let brief = live ?? SharedWidgetStore.loadBrief()
            if let live { SharedWidgetStore.saveBrief(live) }
            let now = Date()
            let nextRefresh = Calendar.current.date(byAdding: .minute, value: 30, to: now) ?? now.addingTimeInterval(1800)
            var entries = [DailyBriefEntry(date: now, brief: brief)]
            if brief != nil, let midnight = Calendar.current.nextDate(after: now, matching: DateComponents(hour: 0, minute: 0), matchingPolicy: .nextTime) {
                entries.append(DailyBriefEntry(date: midnight, brief: brief))
            }
            completion(Timeline(entries: entries, policy: .after(nextRefresh)))
        }
    }

    private func fetchLiveBriefIfReachable() async -> WidgetBriefPayload? {
        guard let conn = SharedWidgetStore.loadConnection(), !conn.bearerToken.isEmpty else { return nil }
        let bases = [conn.lanPrimaryURL, conn.lanFallbackURL]
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/")) }
            .filter { !$0.isEmpty }
        for base in bases {
            guard let url = URL(string: base + "/api/v1/snapshot") else { continue }
            var req = URLRequest(url: url, timeoutInterval: 4.5)
            req.setValue("Bearer \(conn.bearerToken)", forHTTPHeaderField: "Authorization")
            if let (data, resp) = try? await URLSession.shared.data(for: req),
               let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
               let brief = WidgetBriefPayload.from(snapshotData: data) {
                return brief
            }
        }
        return nil
    }
}

// MARK: - Type & Formatting Helpers

private enum WidgetType {
    static let caption = Font.system(size: 11)
    static let captionStrong = Font.system(size: 11, weight: .semibold)
    static let body = Font.system(size: 13)
    static let bodyStrong = Font.system(size: 13, weight: .semibold)
    static let number = Font.system(size: 13, weight: .semibold, design: .rounded).monospacedDigit()
    static let hero = Font.system(size: 17, weight: .bold)
}

private enum WidgetLook {
    static let staleLabel = "非今日数据"
    static func tone(_ b: WidgetBriefPayload) -> POSTone { POSTone(level: b.readinessLevel) }
    static func ratio(_ cur: Double, _ goal: Int) -> Double { goal > 0 ? min(1, max(0, cur / Double(goal))) : 0 }

    static func metricText(_ b: WidgetBriefPayload, kind: IntakeKind) -> String {
        switch kind {
        case .water:
            return b.waterGoal > 0 ? String(format: "%.1f / %.1f L", b.waterCurrent / 1000, Double(b.waterGoal) / 1000) : "\(Int(b.waterCurrent)) ml"
        case .protein:
            return b.proteinGoal > 0 ? "\(Int(b.proteinCurrent)) / \(b.proteinGoal) g" : "\(Int(b.proteinCurrent)) g"
        case .carbs:
            guard let curRaw = b.carbsCurrent else { return b.carbsGoal.flatMap { $0 > 0 ? "缺数据 / \($0) g" : nil } ?? "缺数据" }
            let cur = Int(curRaw.rounded())
            return b.carbsGoal.flatMap { $0 > 0 ? "\(cur) / \($0) g" : nil } ?? "\(cur) g"
        case .calories:
            return "—"
        }
    }

    static func currentAndGoal(_ b: WidgetBriefPayload, kind: IntakeKind) -> (Double, Int) {
        switch kind {
        case .water: (b.waterCurrent, b.waterGoal)
        case .protein: (b.proteinCurrent, b.proteinGoal)
        case .carbs: (b.carbsCurrent ?? 0, b.carbsGoal ?? 0)
        case .calories: (0, 0)
        }
    }

    static func waterShort(_ b: WidgetBriefPayload) -> String {
        b.waterCurrent >= 1000 ? String(format: "%.1fL", b.waterCurrent / 1000) : "\(Int(b.waterCurrent.rounded()))ml"
    }

    static func dateLine(_ b: WidgetBriefPayload, stale: Bool) -> String {
        let day = "\(b.dayCN) \(POSDates.shortDate(b.date))".trimmingCharacters(in: .whitespaces)
        return stale ? "\(staleLabel) · \(day)" : "今天 · \(day)"
    }
}

// MARK: - Shared Pieces

private struct ReadinessChip: View {
    let brief: WidgetBriefPayload
    var body: some View {
        let tone = WidgetLook.tone(brief)
        HStack(spacing: 3) { Image(systemName: tone.symbol); Text(brief.readinessLabel).lineLimit(1) }
            .font(WidgetType.captionStrong).foregroundStyle(tone.textColor)
            .padding(.horizontal, 7).padding(.vertical, 3)
            .background(tone.color.opacity(0.15), in: Capsule())
    }
}

private struct IntakeBar: View {
    let brief: WidgetBriefPayload
    let kind: IntakeKind
    let stale: Bool

    var body: some View {
        let (cur, goal) = WidgetLook.currentAndGoal(brief, kind: kind)
        let progress = stale ? 0 : WidgetLook.ratio(cur, goal)
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Text(kind.title).font(WidgetType.caption).foregroundStyle(.secondary)
                Spacer(minLength: 4)
                Text(WidgetLook.metricText(brief, kind: kind)).font(WidgetType.captionStrong.monospacedDigit()).foregroundStyle(.primary).lineLimit(1)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color(.tertiarySystemFill))
                    Capsule().fill(kind.tint).frame(width: geo.size.width * progress)
                }
            }.frame(height: 5)
        }
    }
}

private struct QuickLogLink: View {
    let kind: IntakeKind
    let amount: Int

    var body: some View {
        Link(destination: PersonOSRoute.logIntake(kind: kind.rawValue, amount: Double(amount)).url) {
            Text("+\(amount) \(kind.unit)")
                .font(WidgetType.captionStrong.monospacedDigit()).foregroundStyle(.primary).lineLimit(1)
                .frame(maxWidth: .infinity, minHeight: 26)
                .background(kind.tint.opacity(0.18), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
    }
}

private struct PlanLine: View {
    let icon, text: String
    let done: Bool
    var font: Font = WidgetType.bodyStrong

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: done ? "checkmark.circle.fill" : icon)
                .font(WidgetType.caption).foregroundStyle(done ? POSTheme.good : .secondary).frame(width: 14)
            Text(text).font(font).foregroundStyle(.primary).lineLimit(1)
        }
    }
}

// MARK: - Root & Family Views

struct PersonOSWidgetEntryView: View {
    @Environment(\.widgetFamily) var family
    var entry: DailyBriefEntry

    var body: some View {
        Group {
            if let brief = entry.brief {
                switch family {
                case .systemSmall: SmallDailyWidget(brief: brief, stale: entry.isStale)
                case .systemLarge: LargeDailyWidget(brief: brief, stale: entry.isStale)
                case .accessoryRectangular: LockScreenRectangularWidget(brief: brief, stale: entry.isStale)
                default: MediumDailyWidget(brief: brief, stale: entry.isStale)
                }
            } else {
                UnsyncedWidget(family: family)
            }
        }
        .widgetURL(PersonOSRoute.today.url)
    }
}

private struct UnsyncedWidget: View {
    let family: WidgetFamily
    var body: some View {
        if family == .accessoryRectangular {
            VStack(alignment: .leading, spacing: 2) {
                Text("PersonOS · 未同步").font(.headline)
                Text("打开 App 连接 Mac").font(.caption).foregroundStyle(.secondary)
            }.containerBackground(for: .widget) { Color.clear }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                Label("PersonOS", systemImage: "sun.max").font(WidgetType.captionStrong).foregroundStyle(.secondary)
                Text("未同步").font(WidgetType.hero)
                Text("打开 PersonOS 连接 Mac 后，这里显示今天的安排和补给").font(WidgetType.caption).foregroundStyle(.secondary).lineLimit(3)
                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity, alignment: .leading).padding(14)
            .containerBackground(for: .widget) { Color(.systemBackground) }
        }
    }
}

private struct SmallDailyWidget: View {
    let brief: WidgetBriefPayload; let stale: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(WidgetLook.dateLine(brief, stale: stale)).font(WidgetType.caption).foregroundStyle(stale ? POSTheme.cautionText : .secondary).lineLimit(1)
            ReadinessChip(brief: brief)
            VStack(alignment: .leading, spacing: 3) {
                PlanLine(icon: "figure.outdoor.cycle", text: brief.cyclingPlan, done: brief.cyclingDone, font: WidgetType.captionStrong)
                PlanLine(icon: "dumbbell.fill", text: brief.strengthPlan, done: brief.strengthDone, font: WidgetType.captionStrong)
            }
            Spacer(minLength: 0)
            IntakeBar(brief: brief, kind: .water, stale: stale)
            IntakeBar(brief: brief, kind: .protein, stale: stale)
        }
        .padding(13).containerBackground(for: .widget) { Color(.systemBackground) }
    }
}

private struct MediumDailyWidget: View {
    let brief: WidgetBriefPayload; let stale: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Text(WidgetLook.dateLine(brief, stale: stale)).font(WidgetType.captionStrong).foregroundStyle(stale ? POSTheme.cautionText : .secondary).lineLimit(1)
                Spacer(minLength: 4)
                ReadinessChip(brief: brief)
            }
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 5) {
                    PlanLine(icon: "figure.outdoor.cycle", text: brief.cyclingPlan, done: brief.cyclingDone)
                    PlanLine(icon: "dumbbell.fill", text: brief.strengthPlan, done: brief.strengthDone)
                    Spacer(minLength: 0)
                    Text(brief.readinessNote).font(WidgetType.caption).foregroundStyle(.secondary).lineLimit(2)
                }.frame(maxWidth: .infinity, alignment: .leading)

                VStack(alignment: .leading, spacing: 5) {
                    IntakeBar(brief: brief, kind: .water, stale: stale)
                    QuickLogLink(kind: .water, amount: 300)
                    IntakeBar(brief: brief, kind: .protein, stale: stale)
                    QuickLogLink(kind: .protein, amount: 25)
                }.frame(width: 128)
            }
        }
        .padding(14).containerBackground(for: .widget) { Color(.systemBackground) }
    }
}

private struct LargeDailyWidget: View {
    let brief: WidgetBriefPayload; let stale: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(stale ? "\(WidgetLook.staleLabel)，打开 App 同步" : "今天的安排与补给")
                        .font(WidgetType.captionStrong).foregroundStyle(stale ? POSTheme.cautionText : .secondary)
                    Text("\(brief.dayCN) \(POSDates.shortDate(brief.date))").font(WidgetType.hero)
                }
                Spacer(); ReadinessChip(brief: brief)
            }
            Text(brief.readinessNote).font(WidgetType.body).foregroundStyle(.primary).lineLimit(2)
            HStack(spacing: 8) {
                statBox("夜间 HRV", brief.hrvText); statBox("昨晚睡眠", brief.sleepText); statBox("补给", brief.fuelingTier)
            }
            VStack(alignment: .leading, spacing: 6) {
                PlanLine(icon: "figure.outdoor.cycle", text: "骑行：\(brief.cyclingPlan)", done: brief.cyclingDone)
                PlanLine(icon: "dumbbell.fill", text: "力量：\(brief.strengthPlan)", done: brief.strengthDone)
            }
            .padding(10).frame(maxWidth: .infinity, alignment: .leading)
            .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 12, style: .continuous))

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("碳水 \(brief.carbRangeText) · 蛋白 \(brief.proteinRangeText)").font(WidgetType.captionStrong.monospacedDigit()).lineLimit(1)
                    Spacer(minLength: 4)
                    if let onBike = brief.onBikeText { Text(onBike).font(WidgetType.caption).foregroundStyle(.secondary).lineLimit(1) }
                }
                ForEach([(IntakeKind.water, 300), (.protein, 25), (.carbs, 50)], id: \.0) { kind, amt in
                    HStack(alignment: .bottom, spacing: 8) {
                        IntakeBar(brief: brief, kind: kind, stale: stale)
                        QuickLogLink(kind: kind, amount: amt).frame(width: 76)
                    }
                }
            }
            .padding(10).frame(maxWidth: .infinity, alignment: .leading)
            .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 12, style: .continuous))

            if let goal = brief.wkgLine ?? brief.goalsHeadline {
                Label(goal, systemImage: "target").font(WidgetType.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 0)
            HStack {
                Text(brief.tomorrowText).font(WidgetType.caption).foregroundStyle(.secondary).lineLimit(1)
                Spacer(minLength: 4)
                Text("更新 \(brief.updatedAtText)").font(WidgetType.caption.monospacedDigit()).foregroundStyle(.secondary)
            }
        }
        .padding(15).containerBackground(for: .widget) { Color(.systemBackground) }
    }

    private func statBox(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(WidgetType.caption).foregroundStyle(.secondary)
            Text(value).font(WidgetType.number).foregroundStyle(.primary).lineLimit(1).minimumScaleFactor(0.85)
        }
        .padding(.horizontal, 8).padding(.vertical, 6).frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

private struct LockScreenRectangularWidget: View {
    let brief: WidgetBriefPayload; let stale: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 1) {
            HStack(spacing: 4) {
                Image(systemName: WidgetLook.tone(brief).symbol)
                Text(stale ? "PersonOS · \(WidgetLook.staleLabel)" : "PersonOS · \(brief.readinessLabel)").font(.headline).lineLimit(1)
            }
            Text("骑行 \(brief.cyclingPlan) · 力量 \(brief.strengthPlan)").font(.caption).lineLimit(1)
            Text("水 \(WidgetLook.waterShort(brief)) · 蛋 \(Int(brief.proteinCurrent.rounded()))g · 碳 \(brief.carbsCurrent.map { "\(Int($0.rounded()))g" } ?? "—")")
                .font(.caption.monospacedDigit()).foregroundStyle(.secondary).lineLimit(1)
        }.containerBackground(for: .widget) { Color.clear }
    }
}

private struct IntakeRingWidgetView: View {
    let entry: DailyBriefEntry
    let kind: IntakeKind

    var body: some View {
        let brief = entry.brief
        let usable = brief != nil && !entry.isStale
        let (cur, goal) = brief.map { WidgetLook.currentAndGoal($0, kind: kind) } ?? (0, 0)
        let ratio = usable ? WidgetLook.ratio(cur, goal) : 0
        Gauge(value: ratio) {
            Image(systemName: kind.icon)
        } currentValueLabel: {
            Text(usable && goal > 0 ? "\(Int((ratio * 100).rounded()))%" : "—").monospacedDigit()
        }
        .gaugeStyle(.accessoryCircularCapacity)
        .widgetURL(PersonOSRoute.today.url)
        .containerBackground(for: .widget) { Color.clear }
        .accessibilityLabel("今日\(kind.title)")
        .accessibilityValue(usable ? brief.map { WidgetLook.metricText($0, kind: kind) } ?? "未同步" : "未同步")
    }
}

// MARK: - Widget Configurations

struct PersonOSDailyWidget: Widget {
    let kind = "PersonOSDailyWidget"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: PersonOSBriefProvider()) { PersonOSWidgetEntryView(entry: $0) }
            .configurationDisplayName("PersonOS 今天")
            .description("今天的训练准入、骑行与力量安排、补给目标，中尺寸以上可一键记录饮水、蛋白与碳水。")
            .supportedFamilies([.systemSmall, .systemMedium, .systemLarge, .accessoryRectangular])
            .contentMarginsDisabled()
    }
}

struct PersonOSWaterRingWidget: Widget {
    let kind = "PersonOSWaterRing"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: PersonOSBriefProvider()) { IntakeRingWidgetView(entry: $0, kind: .water) }
            .configurationDisplayName("饮水进度").description("锁屏显示今天的饮水完成度。").supportedFamilies([.accessoryCircular])
    }
}

struct PersonOSProteinRingWidget: Widget {
    let kind = "PersonOSProteinRing"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: PersonOSBriefProvider()) { IntakeRingWidgetView(entry: $0, kind: .protein) }
            .configurationDisplayName("蛋白进度").description("锁屏显示今天的蛋白完成度。").supportedFamilies([.accessoryCircular])
    }
}

struct PersonOSCarbsRingWidget: Widget {
    let kind = "PersonOSCarbsRing"
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: PersonOSBriefProvider()) { IntakeRingWidgetView(entry: $0, kind: .carbs) }
            .configurationDisplayName("碳水进度").description("锁屏显示今天的碳水完成度。").supportedFamilies([.accessoryCircular])
    }
}

@main
struct PersonOSWidgetBundle: WidgetBundle {
    var body: some Widget {
        PersonOSDailyWidget(); PersonOSWaterRingWidget(); PersonOSProteinRingWidget(); PersonOSCarbsRingWidget()
    }
}
