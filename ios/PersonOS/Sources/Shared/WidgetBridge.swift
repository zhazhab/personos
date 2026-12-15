import Foundation
import os
import Security

private let kcLog = Logger(subsystem: "com.personos.ios", category: "keychain")

/// Unified iOS Keychain helper used by both the main app (Bearer token) and the shared widget store.
enum POSKeychain {
    private static let tokenService = "com.personos.ios.token"
    private static let tokenAccount = "mac-sync-bearer"

    static func saveToken(_ token: String) {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            delete(service: tokenService, account: tokenAccount)
        } else if let data = trimmed.data(using: .utf8) {
            write(service: tokenService, account: tokenAccount, data: data)
        }
    }

    static func loadToken() -> String {
        guard let data = read(service: tokenService, account: tokenAccount),
              let token = String(data: data, encoding: .utf8) else { return "" }
        return token.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func write(service: String, account: String, data: Data, accessGroup: String? = nil) {
        var query = baseQuery(service: service, account: account, accessGroup: accessGroup)
        let attrs: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        var status = SecItemUpdate(query as CFDictionary, attrs as CFDictionary)
        if status == errSecItemNotFound {
            query.merge(attrs) { _, new in new }
            status = SecItemAdd(query as CFDictionary, nil)
        }
        if status == errSecSuccess { return }
        guard let accessGroup else {
            kcLog.error("keychain write \(account, privacy: .public) failed: OSStatus \(status)")
            return
        }
        // Shared group failed (e.g. simulator without entitlements): fall back to default group so app persists.
        kcLog.error("keychain write \(account, privacy: .public) to \(accessGroup, privacy: .public) failed: OSStatus \(status)")
        write(service: service, account: account, data: data, accessGroup: nil)
    }

    static func read(service: String, account: String, accessGroup: String? = nil) -> Data? {
        var q = baseQuery(service: service, account: account, accessGroup: accessGroup)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: AnyObject?
        if SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let data = out as? Data {
            return data
        }
        if accessGroup != nil {
            return read(service: service, account: account, accessGroup: nil)
        }
        return nil
    }

    static func delete(service: String, account: String, accessGroup: String? = nil) {
        SecItemDelete(baseQuery(service: service, account: account, accessGroup: accessGroup) as CFDictionary)
    }

    private static func baseQuery(service: String, account: String, accessGroup: String?) -> [String: Any] {
        var q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        if let accessGroup { q[kSecAttrAccessGroup as String] = accessGroup }
        return q
    }
}

/// Compact daily schedule & fueling brief shared between PersonOS App and PersonOSWidget.
struct WidgetBriefPayload: Codable, Equatable, Sendable {
    var date: String
    var dayCN: String
    var readinessLabel: String
    var readinessLevel: String
    var readinessNote: String
    var hrvText: String
    var sleepText: String
    var cyclingPlan: String
    var cyclingDone: Bool
    var strengthPlan: String
    var strengthDone: Bool
    var tomorrowText: String
    var fuelingTier: String
    var carbRangeText: String
    var proteinRangeText: String
    var onBikeText: String?
    var proteinCurrent: Double
    var proteinGoal: Int
    var waterCurrent: Double
    var waterGoal: Int
    var carbsCurrent: Double? = nil
    var carbsGoal: Int? = nil
    var updatedAtText: String
    var goalsHeadline: String? = nil
    var wkgLine: String? = nil

    static let placeholder = WidgetBriefPayload(
        date: "2026-11-29", dayCN: "周日",
        readinessLabel: "可上强度", readinessLevel: "green", readinessNote: "状态充沛，可以按计划上强度",
        hrvText: "72 ms", sleepText: "7.5 h",
        cyclingPlan: "Z2 有氧骑行 90 分钟", cyclingDone: false,
        strengthPlan: "休息", strengthDone: false,
        tomorrowText: "明天：休息", fuelingTier: "单课训练日",
        carbRangeText: "375–450 g", proteinRangeText: "135–165 g", onBikeText: "骑行中 60–90 g/h",
        proteinCurrent: 65, proteinGoal: 150, waterCurrent: 1400, waterGoal: 2600,
        carbsCurrent: 180, carbsGoal: 410, updatedAtText: "示例数据",
        goalsHeadline: "示例：4.0 W/kg 还差 40 W", wkgLine: "功体比 3.5 / 4.0 W/kg"
    )

    mutating func applyIntakeDelta(kind: IntakeKind, delta: Double) {
        switch kind {
        case .water: waterCurrent = max(0, waterCurrent + delta)
        case .protein: proteinCurrent = max(0, proteinCurrent + delta)
        case .carbs: carbsCurrent = max(0, (carbsCurrent ?? 0) + delta)
        case .calories: break
        }
        updatedAtText = POSDates.hourMinute.string(from: Date())
    }

    /// Single typed decoder shared by BOTH `SyncEngine` and `PersonOSWidget` from `/api/v1/snapshot` (or `{ snapshot: ... }`).
    static func from(snapshotData data: Data) -> WidgetBriefPayload? {
        guard let root = try? JSONCodec.decoder.decode(WidgetBriefSnapshotEnvelope.self, from: data),
              let body = root.body, body.available == true else { return nil }
        return build(from: body)
    }

    static func build(from body: WidgetBriefBody) -> WidgetBriefPayload {
        let todayStr = POSDates.dayString(Date())
        let week = body.this_week ?? []
        let todayIdx = week.firstIndex(where: { $0.date == todayStr }) ?? week.firstIndex(where: { $0.is_today == true })
        let todaySlot = todayIdx.map { week[$0] }
        let tomorrowSlot = todayIdx.flatMap { $0 + 1 < week.count ? week[$0 + 1] : nil }

        let rd = body.readiness
        let level = rd?.tone ?? rd?.level ?? "unknown"
        let hrvVal = rd?.signals?.hrv?.overnight_value ?? rd?.signals?.hrv?.value
        let sleepVal = rd?.signals?.sleep?.hours
        let actCyc = todaySlot?.actual_cycling?.first
        let actStr = todaySlot?.actual_strength?.first

        let cycPlan: String = actCyc.map { a in
            "已完成 \(a.name ?? "骑行")\(a.tss.map { " · \(Int($0.rounded())) TSS" } ?? "")"
        } ?? (todaySlot?.blueprint_cycling ?? "今日安排未同步")

        let strPlan: String = actStr.map { "已完成 \($0.title ?? "力量")" }
            ?? (todaySlot?.blueprint_strength ?? "今日安排未同步")

        let tomorrowTxt = tomorrowSlot.map { t in
            "明天：骑行 \(t.blueprint_cycling ?? "—") · 力量 \(t.blueprint_strength ?? "—")"
        } ?? "明日课表见周计划"

        let fuel = body.fueling
        let fmtRange: ([Int]?) -> String = { r in (r?.count == 2) ? "\(r![0])–\(r![1]) g" : "—" }
        let onBikeTxt: String? = (fuel?.tier != "rest" && fuel?.on_bike_g_per_h?.count == 2)
            ? fuel?.on_bike_g_per_h.map { "骑行中 \($0[0])–\($0[1]) g/h" } : nil

        let it = body.intake
        let carbsGoalVal: Int? = {
            if let g = it?.carbs_goal_g, g > 0 { return g }
            if let r = fuel?.carb_g_range, r.count == 2 { return Int(((Double(r[0]) + Double(r[1])) / 2.0).rounded()) }
            return nil
        }()
        let wkgLine: String? = body.goals?.items?.first(where: { $0.key == "wkg" }).map { g in
            let core = "\(g.title ?? "功体比") \(g.value_text ?? "—") / \(g.target_text ?? "—")"
            return g.summary.map { "\(core) · \($0)" } ?? core
        }

        return WidgetBriefPayload(
            date: todaySlot?.date ?? body.as_of_date ?? todayStr,
            dayCN: todaySlot?.day_cn ?? "",
            readinessLabel: rd?.label ?? POSReadinessCopy.label(level: level),
            readinessLevel: level,
            readinessNote: rd?.headline ?? POSReadinessCopy.headline(level: level),
            hrvText: hrvVal.map { String(format: "%.0f ms", $0) } ?? "—",
            sleepText: sleepVal.map { String(format: "%.1f h", $0) } ?? "—",
            cyclingPlan: cycPlan, cyclingDone: actCyc != nil,
            strengthPlan: strPlan, strengthDone: actStr != nil,
            tomorrowText: tomorrowTxt,
            fuelingTier: fuel?.tier_label ?? "—",
            carbRangeText: fmtRange(fuel?.carb_g_range),
            proteinRangeText: fmtRange(fuel?.protein_g_range),
            onBikeText: onBikeTxt,
            proteinCurrent: it?.protein_g ?? 0, proteinGoal: it?.protein_goal_g ?? 0,
            waterCurrent: it?.water_ml ?? 0, waterGoal: it?.water_goal_ml ?? 0,
            carbsCurrent: it?.carbs_g, carbsGoal: carbsGoalVal,
            updatedAtText: POSDates.hourMinute.string(from: Date()),
            goalsHeadline: body.goals?.headline,
            wkgLine: wkgLine
        )
    }
}

/// Minimal `Decodable` projection of `/api/v1/snapshot` (or wrapped `{ snapshot: ... }`) shared by App & Widget.
struct WidgetBriefSnapshotEnvelope: Decodable, Sendable {
    let body: WidgetBriefBody?

    private enum CodingKeys: String, CodingKey { case body, snapshot }
    private struct Inner: Decodable { let body: WidgetBriefBody? }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let wrapped = try? c.decodeIfPresent(Inner.self, forKey: .snapshot), let b = wrapped.body {
            body = b
        } else {
            body = try c.decodeIfPresent(WidgetBriefBody.self, forKey: .body)
        }
    }
}

struct WidgetBriefBody: Decodable, Sendable {
    struct Readiness: Decodable, Sendable {
        struct Signals: Decodable, Sendable {
            struct Val: Decodable, Sendable { var value: Double?; var overnight_value: Double?; var hours: Double? }
            var hrv: Val?; var sleep: Val?
        }
        var level: String?; var label: String?; var headline: String?; var tone: String?; var signals: Signals?
    }
    struct Day: Decodable, Sendable {
        struct Cyc: Decodable, Sendable { var name: String?; var tss: Double? }
        struct Str: Decodable, Sendable { var title: String? }
        var date: String?; var day_cn: String?; var is_today: Bool?
        var blueprint_cycling: String?; var blueprint_strength: String?
        var actual_cycling: [Cyc]?; var actual_strength: [Str]?
    }
    struct Fueling: Decodable, Sendable {
        var tier: String?; var tier_label: String?
        var carb_g_range: [Int]?; var protein_g_range: [Int]?; var on_bike_g_per_h: [Int]?
    }
    struct Intake: Decodable, Sendable {
        var water_ml: Double?; var water_goal_ml: Int?
        var protein_g: Double?; var protein_goal_g: Int?
        var carbs_g: Double?; var carbs_goal_g: Int?
    }
    struct Goals: Decodable, Sendable {
        struct Item: Decodable, Sendable { var key: String; var title: String?; var value_text: String?; var target_text: String?; var summary: String? }
        var headline: String?; var items: [Item]?
    }

    var available: Bool?
    var as_of_date: String?
    var readiness: Readiness?
    var this_week: [Day]?
    var fueling: Fueling?
    var intake: Intake?
    var goals: Goals?
}

struct WidgetConnectionInfo: Codable, Equatable, Sendable {
    var lanPrimaryURL: String
    var lanFallbackURL: String
    var bearerToken: String
}

enum SharedWidgetStore {
    private static let service = "com.personos.ios.widgetstore"
    private static let briefAccount = "daily-brief-v1"
    private static let connAccount = "hub-connection-v1"
    private static let sharedSuffix = "com.personos.ios.shared"

    private static var accessGroup: String? {
        guard let prefix = Bundle.main.object(forInfoDictionaryKey: "AppIdentifierPrefix") as? String,
              !prefix.isEmpty, !prefix.contains("$(") else { return nil }
        return prefix + sharedSuffix
    }

    static func saveBrief(_ brief: WidgetBriefPayload) {
        guard let data = try? JSONCodec.encoder.encode(brief) else { return }
        POSKeychain.write(service: service, account: briefAccount, data: data, accessGroup: accessGroup)
    }

    static func loadBrief() -> WidgetBriefPayload? {
        guard let data = POSKeychain.read(service: service, account: briefAccount, accessGroup: accessGroup) else { return nil }
        return try? JSONCodec.decoder.decode(WidgetBriefPayload.self, from: data)
    }

    static func saveConnection(_ info: WidgetConnectionInfo) {
        guard let data = try? JSONCodec.encoder.encode(info) else { return }
        POSKeychain.write(service: service, account: connAccount, data: data, accessGroup: accessGroup)
    }

    static func loadConnection() -> WidgetConnectionInfo? {
        guard let data = POSKeychain.read(service: service, account: connAccount, accessGroup: accessGroup) else { return nil }
        return try? JSONCodec.decoder.decode(WidgetConnectionInfo.self, from: data)
    }
}
