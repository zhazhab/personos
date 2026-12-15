import SwiftUI
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif

// Design tokens, cached codecs & formatters shared by PersonOS App and PersonOSWidget (DESIGN.md §3).

enum JSONCodec {
    static let decoder = JSONDecoder()
    static let encoder = JSONEncoder()
    static let sortedEncoder: JSONEncoder = {
        let e = JSONEncoder()
        e.outputFormatting = [.sortedKeys]
        return e
    }()
}

enum POSTheme {
    // Surfaces (iOS grouped semantics + DESIGN.md §3.1 macOS parity)
    #if os(iOS)
    static let canvas = Color(.systemGroupedBackground)
    static let cardSurface = Color(.secondarySystemGroupedBackground)
    static let nestedSurface = Color(.tertiarySystemGroupedBackground)
    static let documentSurface = Color(.systemBackground)
    static let fill = Color(.tertiarySystemFill)
    static let hairline = Color(.separator)
    #else
    static let canvas = POSColor.posDynamic(light: 0xF2F2F7, dark: 0x000000)
    static let cardSurface = POSColor.posDynamic(light: 0xFFFFFF, dark: 0x1C1C1E)
    static let nestedSurface = POSColor.posDynamic(light: 0xF2F2F7, dark: 0x2C2C2E)
    static let documentSurface = POSColor.posDynamic(light: 0xFFFFFF, dark: 0x1C1C1E)
    static let fill = POSColor.posDynamic(light: 0x787880, dark: 0x767680, lightAlpha: 0.12, darkAlpha: 0.24)
    static let hairline = POSColor.posDynamic(light: 0x3C3C43, dark: 0x545458, lightAlpha: 0.29, darkAlpha: 0.65)
    #endif

    // Accent & Status
    static let accent = Color.blue
    static let accentText = dynamic(light: 0x0062CC, dark: 0x409CFF)
    static let good = Color.green
    static let caution = Color.orange
    static let alert = Color.red
    static let info = Color.blue
    static let goodText = dynamic(light: 0x1B7A35, dark: 0x30D158)
    static let cautionText = dynamic(light: 0xC23C00, dark: 0xFF9F0A)
    static let alertText = dynamic(light: 0xD70015, dark: 0xFF6961)

    // Domains
    static let body = Color.green
    static let recovery = Color.indigo
    static let investing = Color.indigo
    static let cashflow = Color.orange
    static let routines = Color.purple
    static let system = Color.gray
    static let water = Color.teal
    static let protein = Color.indigo
    static let carbs = Color.orange

    static func dynamic(light: UInt32, dark: UInt32) -> Color {
        POSColor.posDynamic(light: light, dark: dark)
    }
}

enum POSRadius {
    static let card: CGFloat = 14
    static let control: CGFloat = 10
}

enum POSSpace {
    static let xs: CGFloat = 4
    static let s: CGFloat = 8
    static let m: CGFloat = 12
    static let l: CGFloat = 16
    static let xl: CGFloat = 20
    static let xxl: CGFloat = 24
    static let xxxl: CGFloat = 32
}

/// Semantic tone: color + accessible text color + symbol (never color alone).
enum POSTone: String, Sendable {
    case good, caution, alert, info, unknown

    init(level: String?) {
        switch level {
        case "green": self = .good
        case "amber": self = .caution
        case "red": self = .alert
        default: self = .unknown
        }
    }

    init(severity: String?) {
        switch severity {
        case "high": self = .alert
        case "medium": self = .caution
        default: self = .info
        }
    }

    var color: Color {
        switch self {
        case .good: POSTheme.good
        case .caution: POSTheme.caution
        case .alert: POSTheme.alert
        case .info: POSTheme.info
        case .unknown: .gray
        }
    }

    var textColor: Color {
        switch self {
        case .good: POSTheme.goodText
        case .caution: POSTheme.cautionText
        case .alert: POSTheme.alertText
        case .info: POSTheme.accentText
        case .unknown: .secondary
        }
    }

    var symbol: String {
        switch self {
        case .good: "checkmark.circle.fill"
        case .caution: "exclamationmark.circle.fill"
        case .alert: "exclamationmark.triangle.fill"
        case .info: "info.circle.fill"
        case .unknown: "questionmark.circle"
        }
    }
}

enum POSReadinessCopy {
    static func label(level: String?) -> String {
        switch level {
        case "green": "可上强度"
        case "amber": "降强度"
        case "red": "以休息为主"
        default: "待同步"
        }
    }

    static func headline(level: String?) -> String {
        switch level {
        case "green": "状态充沛，可以按计划上强度"
        case "amber": "轻度疲劳，今天降强度、控总量"
        case "red": "恢复受压，今天休息或只做极轻有氧"
        default: "还没有今天的恢复数据"
        }
    }
}

/// Single source of truth for water / protein / carbs / calories intake across app, intents & widget.
enum IntakeKind: String, CaseIterable, Sendable, Identifiable {
    case water, protein, carbs, calories

    var id: String { rawValue }

    var title: String {
        switch self {
        case .water: "饮水"
        case .protein: "蛋白"
        case .carbs: "碳水"
        case .calories: "热量"
        }
    }

    var unit: String {
        switch self {
        case .water: "ml"
        case .protein, .carbs: "g"
        case .calories: "kcal"
        }
    }

    var unitCN: String {
        switch self {
        case .water: "毫升"
        case .protein, .carbs: "克"
        case .calories: "千卡"
        }
    }

    var icon: String {
        switch self {
        case .water: "drop.fill"
        case .protein: "fork.knife"
        case .carbs: "flame.fill"
        case .calories: "flame.fill"
        }
    }

    var cardIcon: String {
        self == .carbs ? "takeoutbag.and.cup.and.straw.fill" : icon
    }

    var tint: Color {
        switch self {
        case .water: POSTheme.water
        case .protein: POSTheme.protein
        case .carbs: POSTheme.carbs
        case .calories: POSTheme.alert
        }
    }

    var step: Int {
        switch self {
        case .water, .calories: 50
        case .carbs: 10
        case .protein: 5
        }
    }

    var validRange: ClosedRange<Double> {
        switch self {
        case .water: 10...3000
        case .protein: 1...200
        case .carbs: 1...400
        case .calories: 1...3000
        }
    }

    var allowsDeepLink: Bool { self != .calories }

    func formatAmount(_ amount: Double) -> String {
        "\(Int(amount.rounded())) \(unit) \(title)"
    }

    static func formatAmount(kind: String, amount: Double) -> String {
        (IntakeKind(rawValue: kind) ?? .protein).formatAmount(amount)
    }

    var validationHint: String {
        "\(title)单次需在 \(Int(validRange.lowerBound))–\(Int(validRange.upperBound)) \(unit) 之间"
    }
}

/// Cached formatters (creating DateFormatter per call is expensive in hot paths).
enum POSDates {
    private static func makeFormatter(_ format: String, locale: String = "en_US_POSIX") -> DateFormatter {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: locale)
        f.timeZone = .current
        f.dateFormat = format
        return f
    }

    static let isoDay: DateFormatter = makeFormatter("yyyy-MM-dd")
    static let monthDayTime: DateFormatter = makeFormatter("MM-dd HH:mm")
    static let hourMinute: DateFormatter = makeFormatter("HH:mm")
    static let zhMonthDayWeekday: DateFormatter = makeFormatter("M月d日 EEEE", locale: "zh_CN")

    static let iso8601: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    static let iso8601NoFraction: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    static let localISO8601: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.timeZone = .current
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    static func dayString(_ date: Date) -> String { isoDay.string(from: date) }

    static func shortDate(_ iso: String) -> String {
        iso.count >= 10 ? String(iso.prefix(10).suffix(5)) : iso
    }

    static func shortMonth(_ ym: String) -> String {
        let parts = ym.split(separator: "-")
        if parts.count == 2, let m = Int(parts[1]) { return "\(m)月" }
        return ym.count >= 5 ? String(ym.suffix(5)) : ym
    }

    static func parseISO(_ raw: String?) -> Date? {
        guard let raw, !raw.isEmpty else { return nil }
        return iso8601.date(from: raw) ?? iso8601NoFraction.date(from: raw)
    }

    static func relative(_ date: Date, now: Date = Date()) -> String {
        let secs = now.timeIntervalSince(date)
        if secs < 60 { return "刚刚" }
        if secs < 3600 { return "\(Int(secs / 60)) 分钟前" }
        let cal = Calendar.current
        if cal.isDateInToday(date) { return "\(Int(secs / 3600)) 小时前" }
        if cal.isDateInYesterday(date) { return "昨天 \(hourMinute.string(from: date))" }
        return String(monthDayTime.string(from: date).prefix(5))
    }

    private static let zhWeekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"]

    static func nextRunLabel(_ iso: String?, compact: Bool = false, now: Date = Date()) -> String {
        guard let date = parseISO(iso) else { return "仅手动运行" }
        let cal = Calendar.current
        let startNow = cal.startOfDay(for: now)
        let startTarget = cal.startOfDay(for: date)
        let dayDiff = cal.dateComponents([.day], from: startNow, to: startTarget).day ?? 0
        let md = String(monthDayTime.string(from: date).prefix(5))
        let hm = hourMinute.string(from: date)
        let wdIdx = max(0, min(6, (cal.component(.weekday, from: date) - 1)))
        let exact: String = {
            if dayDiff == 0 { return "今天 \(md) \(hm)" }
            if dayDiff == 1 { return "明天 \(md) \(hm)" }
            if dayDiff > 1 && dayDiff < 7 { return "\(zhWeekdays[wdIdx]) \(md) \(hm)" }
            return "\(md) \(zhWeekdays[wdIdx]) \(hm)"
        }()
        let diff = date.timeIntervalSince(now)
        if compact || diff <= 0 { return exact }
        let totalMins = max(1, Int((diff / 60.0).rounded()))
        let cd: String = {
            if totalMins < 60 { return "\(totalMins) 分钟后" }
            if totalMins < 24 * 60 {
                let h = totalMins / 60, m = totalMins % 60
                return (m >= 10 && h < 6) ? "\(h) 小时 \(m) 分后" : "\(Int((Double(totalMins) / 60.0).rounded())) 小时后"
            }
            let days = totalMins / (24 * 60), remH = Int((Double(totalMins % (24 * 60)) / 60.0).rounded())
            return (remH > 0 && days < 4) ? "\(days) 天 \(remH) 小时后" : "\(days) 天后"
        }()
        return "\(exact) · \(cd)"
    }

    static func pushModeLabel(_ mode: String?) -> String {
        switch (mode ?? "").lowercased() {
        case "asked": return "有变动才提醒"
        case "silent": return "静默记录"
        default: return "完成后提醒"
        }
    }
}

