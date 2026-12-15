import Foundation

// MARK: - Upload & Outbox Payloads (Encodable / Codable)

struct SleepStagesUpload: Encodable, Sendable {
    var deep_hours, rem_hours, core_hours, awake_hours, in_bed_hours: Double?
}

struct DailyHealthUpload: Encodable, Sendable {
    var date: String
    var resting_hr, hrv_sdnn, hrv_sdnn_overnight, sleep_hours: Double?
    var sleep_stages: SleepStagesUpload?
    var weight_kg, body_fat_pct, lean_mass_kg, abdomen_cm: Double?
    var steps: Int?
    var active_kcal, basal_kcal, spo2_pct, respiratory_rate, wrist_temp_c, vo2max, walking_hr_avg, hr_recovery_1m: Double?
}

struct WorkoutUpload: Encodable, Sendable {
    var date, start, type, source: String
    var duration_min, active_kcal, distance_km, avg_hr: Double?
}

struct HealthPushPayload: Encodable, Sendable {
    var schema = "body-tracing-ios-v1"
    var device_name, generated_at: String
    var days: [DailyHealthUpload]
    var workouts: [WorkoutUpload]
}

struct CheckinPayload: Codable, Sendable {
    var date: String
    var weight_kg, body_fat_pct, abdomen_cm: Double?
    var fatigue, soreness, sleep_quality: Int?
    var note: String?
}

struct FoodLogEntry: Codable, Equatable, Sendable, Identifiable {
    var id: String { "\(name)-\(portion ?? "")-\(Int(calories ?? 0))" }
    var name: String
    var portion: String?
    var calories, protein_g, carbs_g, fat_g, water_ml: Double?
}

struct IntakeLogRequest: Codable, Sendable {
    var action: String
    var id: String? = nil
    var kind: String?
    var amount: Double?
    var note: String?
    var foods: [FoodLogEntry]? = nil
}

struct RoutineSchedule: Codable, Sendable, Equatable {
    var kind: String? = nil
    var type: String? = nil
    var time: String? = nil
    var run_at: String? = nil
    var weekday: Int? = nil
    var hour: Int? = nil
    var minute: Int? = nil
    var catch_up_hours: Double? = nil
    var every_hours: Double? = nil
}

struct RoutineRunRequest: Encodable, Sendable {
    var id: String
    var sync, offline: Bool?
}

struct RoutineUpdateRequest: Encodable, Sendable {
    var id: String
    var enabled: Bool?
    var schedule: RoutineSchedule?
}

struct CalendarEventItem: Codable, Sendable, Identifiable {
    var id, title: String
    var start, end, calendar, location, local_time, local_date: String?
    var all_day, is_today: Bool?
}

struct ReminderItem: Codable, Sendable, Identifiable {
    var id, title: String
    var due, list, local_due_date: String?
    var priority: Int?
    var overdue, is_today: Bool?
}

// MARK: - API v1 Responses (Decodable)

struct HubEndpoints: Decodable, Equatable, Sendable {
    var bonjour_url, lan_ip_url, tailscale_url: String?
}

struct PingResponse: Decodable, Sendable {
    var ok: Bool
    var service, api_version: String?
    var boot_id, started_at, git_sha: String?
    var draining: Bool?
    var active_runs: Int?
    var endpoints: HubEndpoints?
}

/// Unified response for snapshot-returning mutations (health push, checkin, intake, triage, routines, feed, cashflow).
struct SnapshotMutationResponse: Decodable, Sendable {
    var ok: Bool
    var undone: Bool?
    var message: String?
    var snapshot: PersonOSSnapshot?
    var error: String?
}

struct RoutineRunResponse: Decodable, Sendable {
    var ok: Bool
    var result: RoutineRunBrief?
    var snapshot: PersonOSSnapshot?
    var error: String?
}

struct PersonOSDocument: Decodable, Sendable, Identifiable {
    var id: String { "\(domain)::\(path)" }
    var domain, path, markdown: String
}

/// Decodes raw `/api/v1/snapshot` JSON or `{ "snapshot": ... }` mutation payloads directly from disk.
struct StoredSnapshotEnvelope: Decodable, Sendable {
    let snapshot: PersonOSSnapshot
    private enum CodingKeys: String, CodingKey { case snapshot }

    init(from decoder: Decoder) throws {
        if let c = try? decoder.container(keyedBy: CodingKeys.self), c.contains(.snapshot),
           let inner = try? c.decode(PersonOSSnapshot.self, forKey: .snapshot) {
            snapshot = inner
        } else {
            snapshot = try PersonOSSnapshot(from: decoder)
        }
    }
}

/// Decodes `T` leniently so evolving optional blocks never fail the whole snapshot.
struct Lossy<T: Decodable & Sendable>: Decodable, Sendable {
    var value: T?
    init(_ value: T?) { self.value = value }
    init(from decoder: Decoder) throws { value = try? T(from: decoder) }
}

// MARK: - Unified PersonOS Snapshot (/api/v1/snapshot)

struct PersonOSSnapshot: Decodable, Sendable {
    var generated_at: String?
    var triage_queue: [TriageItem]?
    var triage_archived_count: Int?
    var calendar: CalendarDomainPayload?
    var feed: FeedDomainPayload?
    var body: BodyDomainPayload?
    var portfolio: PortfolioDomainPayload?
    var investing: InvestingDomainPayload?
    var cashflow: CashflowDomainPayload?
    var finance: Lossy<FinanceOverviewPayload>?
    var system: SystemDomainPayload?
    var routines: RoutinesDomainPayload?
    var endpoints: HubEndpoints?

    var financeData: FinanceOverviewPayload? {
        guard let f = finance?.value, f.available != false else { return nil }
        return f
    }
}

struct CalendarDomainPayload: Decodable, Sendable {
    var events: [CalendarEventItem]?
    var reminders: [ReminderItem]?
}

// MARK: - Feed Domain

struct FeedDomainPayload: Decodable, Sendable {
    var available: Bool?
    var topics: [FeedTopicInfo]?
    var summary: FeedSummary?
    var highlights, items, saved_items: [FeedItem]?
    var sources: [FeedSourceInfo]?
}

struct FeedTopicInfo: Decodable, Sendable, Identifiable {
    var id, label: String
}

struct FeedSummary: Decodable, Sendable {
    var visible_count, saved_count: Int?
}

struct FeedItem: Decodable, Sendable, Identifiable {
    var id, title, url: String
    var discussion_url, summary, source_name, topic, topic_label, company_slug, ai_prompt: String?
    var age_hours: Double?
    var matched_companies: [String]?
    var saved: Bool?
}

struct FeedSourceInfo: Decodable, Sendable, Identifiable {
    var id, name: String
    var topic, topic_label, status: String?
    var enabled, builtin: Bool?
    var count: Int?
}

// MARK: - Triage & Routines

struct TriageDocRef: Decodable, Sendable, Hashable {
    var domain, path, title: String
}

struct TriageItem: Decodable, Sendable, Identifiable {
    var serverID, kind, domain_label, company_slug, detail, action_label, action_prompt: String?
    var reminder_title, reminder_due_date, action_lens, action_doc, routine_id, run_id: String?
    var severity, domain, title: String
    var can_remind: Bool?
    var doc: TriageDocRef?
    var confirmation: RoutineConfirmationMeta?

    var id: String { serverID ?? "\(domain)-\(title)" }

    enum CodingKeys: String, CodingKey {
        case serverID = "id"
        case kind, severity, domain, domain_label, company_slug, title, detail, action_label, action_prompt, reminder_title, reminder_due_date, can_remind, action_lens, action_doc, doc, routine_id, run_id, confirmation
    }

    var docRequest: DocSheetRequest? {
        let subtitle = switch kind {
        case "review": "生意卡"
        case "routine_draft": "训练计划草稿"
        default: domain_label ?? ""
        }
        if let d = doc, !d.path.isEmpty {
            return DocSheetRequest(domain: d.domain, path: d.path, title: d.title, subtitle: subtitle)
        }
        guard let parts = action_doc?.split(separator: "|", omittingEmptySubsequences: false).map(String.init),
              parts.count >= 3, !parts[1].isEmpty else { return nil }
        return DocSheetRequest(domain: parts[0], path: parts[1], title: parts[2], subtitle: subtitle)
    }
}

struct RoutinesDomainPayload: Decodable, Sendable {
    var available: Bool?
    var enabled_count, due_count, error_count: Int?
    var next_upcoming: RoutineUpcoming?
    var upcoming_timeline: [RoutineTimelineItem]?
    var system_schedules: [SystemScheduleItem]?
    var routines: [RoutineBrief]?
}

struct RoutineUpcoming: Decodable, Sendable {
    var id, name, schedule_label, next_trigger: String?
    var next_in_seconds: Int?
}

struct RoutineTimelineItem: Decodable, Sendable, Identifiable {
    var routineID: String
    var name, trigger_at, executor, executor_label, push_mode, schedule_label, kind: String?
    var in_seconds: Int?

    var id: String { "\(routineID)-\(trigger_at ?? "")" }

    enum CodingKeys: String, CodingKey {
        case routineID = "id"
        case name, trigger_at, in_seconds, executor, executor_label, push_mode, schedule_label, kind
    }
}

struct SystemScheduleItem: Decodable, Sendable, Identifiable {
    var label, name, what, schedule_label: String
    var next_trigger: String?
    var next_in_seconds: Int?
    var keep_alive: Bool?

    var id: String { label }
}

struct RoutineBrief: Decodable, Sendable, Identifiable {
    var id: String
    var name, description, goal, kind, executor, executor_label, push_mode, ask_ai_prompt, schedule_label: String?
    var next_trigger, skip_slot, skipped_trigger, last_success_at: String?
    var next_in_seconds: Int?
    var next_runs: [String]?
    var enabled, due, skipped_next: Bool?
    var schedule: RoutineSchedule?
    var latest_run: RoutineRunBrief?
}

struct RoutineConfirmationMeta: Decodable, Sendable {
    var kind, proposal_status, action_label, status_note: String?
    var strength_week: Int?
    var has_xunji_changes: Bool?
    var xunji_changes: [String]?
    var blockers: [String]?
}

struct RoutineRunBrief: Decodable, Sendable {
    var run_id, routine_id, status, title, summary, finished_at, doc_path, coach_prompt: String?
    var awaiting_confirmation: Bool?
    var confirmed_at, confirmation_status, confirmation_note: String?
    var confirmation: RoutineConfirmationMeta?
    var executed_count: Int?
}

// MARK: - Body Domain

struct BodyDomainPayload: Decodable, Sendable {
    var available: Bool?
    var reason, as_of_date: String?
    var readiness: ReadinessSummary?
    var body_composition: BodyCompositionSummary?
    var cycling: CyclingPayload?
    var strength: StrengthPayload?
    var this_week: [WeekDaySummary]?
    var intake: IntakeSummary?
    var energy_today: BodyEnergyToday?
    var latest_strength_report: StrengthReport?
    var fueling: FuelingTarget?
    var series_30d: [DailySeriesPoint]?
    var research_briefs: [ResearchBrief]?
    var goals: Lossy<GoalsPayload>?

    var goalsData: GoalsPayload? {
        guard let g = goals?.value, g.available != false else { return nil }
        return g
    }
}

struct GoalsPayload: Decodable, Sendable {
    var available: Bool?
    var as_of, headline: String?
    var items: [GoalItem]?
    var wkg: GoalWkg?
    var weight: GoalWeight?
    var sleep: GoalSleep?

    func item(_ key: String) -> GoalItem? { items?.first { $0.key == key } }
}

struct GoalItem: Decodable, Sendable, Identifiable {
    var key: String
    var title, status, value_text, target_text, summary, detail, nudge: String?
    var progress_pct: Double?
    var id: String { key }
    var tone: POSTone { POSTone(rawValue: status ?? "") ?? .unknown }
}

struct GoalWkg: Decodable, Sendable { var target: Double? }
struct GoalWeight: Decodable, Sendable { var target_range: [Double]? }
struct GoalSleep: Decodable, Sendable { var target_hours: Double? }

struct DailySeriesPoint: Decodable, Sendable, Identifiable {
    var id: String { date }
    var date: String
    var weekday: String?
    var hrv_overnight, hrv, rhr, sleep_hours, deep_hours, rem_hours, core_hours: Double?
    var weight_kg, body_fat_pct, tss, ride_hours, ctl, atl, tsb: Double?
    var steps: Int?
}

struct SeilerTID: Decodable, Sendable {
    var z1_pct, z2_pct, z3_pct, polarization_index: Double?
    var classification: String?
}

struct ReadinessSummary: Decodable, Sendable {
    var level, label, headline, tone: String?
    var reasons: [String]?
    var data_lag_days: Int?
    var signals: ReadinessSignals?

    var displayLabel: String { label ?? POSReadinessCopy.label(level: level) }
    var displayHeadline: String { headline ?? POSReadinessCopy.headline(level: level) }
    var toneValue: POSTone { POSTone(level: tone ?? level) }
}

struct ReadinessSignals: Decodable, Sendable {
    var hrv, rhr, sleep, wrist_temp: SignalDetail?
}

struct SignalDetail: Decodable, Sendable {
    var value, overnight_value, hours, baseline_28d, delta_pct_vs_28d, delta_bpm_vs_28d, delta_c_vs_28d: Double?
}

struct BodyCompositionSummary: Decodable, Sendable {
    var weight_kg, body_fat_pct: Double?
    var weight_date, target_weight_kg: String?
}

struct CyclingPayload: Decodable, Sendable {
    var ftp, wkg, target_wkg, ctl, tsb, acwr, tss_7d: Double?
    var seiler_tid_28d: SeilerTID?
    var power_curves: PowerCurvesPayload?
    var recent_activities: [RideActivity]?
}

struct PowerCurvesPayload: Decodable, Sendable {
    var anchors: [PowerCurveAnchor]?
}

struct PowerCurveAnchor: Decodable, Sendable, Identifiable {
    var id: Int { sec }
    var sec: Int
    var label, cp_label: String
    var all, oneYear, d42: PowerCurveWindowValue?

    enum CodingKeys: String, CodingKey {
        case sec, label, cp_label, all
        case oneYear = "1y"
        case d42 = "42d"
    }
}

struct PowerCurveWindowValue: Decodable, Sendable {
    var watts, wkg: Double?
    var activity_id, activity_name: String?
}

struct RideActivity: Decodable, Sendable, Identifiable {
    var id: String { activity_id ?? "\(date ?? "")-\(name ?? "")-\(tss ?? 0)" }
    var activity_id, date, type, name: String?
    var distance_km, tss, avg_power, normalized_power, avg_hr, elevation_m: Double?

    enum CodingKeys: String, CodingKey {
        case activity_id = "id"
        case date, type, name, distance_km, tss, avg_power, normalized_power, avg_hr, elevation_m
    }
}

struct RideTelemetryPayload: Decodable, Sendable {
    var summary: RideTelemetrySummary
    var samples: [RideTelemetrySample]
    var route: [[Double]]?
}

struct RideTelemetrySummary: Decodable, Sendable {
    var id: String
    var name, date: String?
    var duration_sec: Int?
    var distance_km, elevation_m, tss, avg_power, normalized_power, avg_hr, avg_cadence, avg_speed_kmh, decoupling: Double?
    var has_gps, has_power, has_hr, has_cadence, has_speed, has_altitude: Bool?
}

struct RideTelemetrySample: Decodable, Sendable, Identifiable {
    var id: Int { idx }
    var idx: Int
    var t_min, dist_km, watts, hr, cad, speed_kmh, alt_m, lat, lng: Double?
}

struct RideSheetRequest: Identifiable, Hashable {
    var id: String { activityId }
    var activityId, title: String
}

struct StrengthPayload: Decodable, Sendable {
    var current_week, completed_sessions_total, recorded_sessions_total, planned_sessions_total: Int?
    var phase_label: String?
    var latest_e1rm: [String: E1RMEntry]?
}

struct E1RMEntry: Decodable, Sendable, Identifiable {
    var id: String { variant ?? date ?? UUID().uuidString }
    var date, variant: String?
    var e1rm: Double?
}

struct StrengthReport: Decodable, Sendable {
    var date: String?
    var exercises: [StrengthReportExercise]?
}

struct StrengthReportExercise: Decodable, Sendable, Identifiable {
    var id: String { exercise }
    var exercise: String
    var best_e1rm, delta_e1rm: Double?
    var is_new_pr: Bool?
}

struct IntakeSummary: Decodable, Sendable {
    var water_ml, carbs_g, calories_kcal: Double?
    var water_goal_ml, carbs_goal_g: Int?
    var protein_g: Double
    var protein_goal_g: Int
    var foods_today: [FoodLogEntry]?
}

struct BodyEnergyToday: Decodable, Sendable {
    var date: String?
    var is_today, same_day_ready: Bool?
    var basal_kcal, active_kcal, total_burn_kcal, intake_kcal, target_deficit_kcal, target_intake_kcal, remaining_kcal: Double?
    var recommended_carbs_g, recommended_protein_g: Int?
}

struct FuelingTarget: Decodable, Sendable {
    var tier, tier_label: String?
    var carb_g_range, protein_g_range, on_bike_g_per_h: [Int]?
    var recommended_carbs_g, recommended_protein_g: Int?
}

struct ResearchBrief: Decodable, Sendable, Identifiable {
    var id: String { doc_path }
    var date, title, doc_path: String
}

struct WeekDaySummary: Decodable, Sendable, Identifiable {
    var id: String { date }
    var date, day_cn, blueprint_cycling, blueprint_strength: String
    var is_today: Bool
    var actual_cycling: [DayCyclingActual]?
    var actual_strength: [DayStrengthActual]?
    var health: DayHealthMini?
}

struct DayCyclingActual: Decodable, Sendable { var name: String?; var tss: Double? }
struct DayStrengthActual: Decodable, Sendable { var title: String? }
struct DayHealthMini: Decodable, Sendable {
    var sleep_hours, hrv_sdnn, hrv_sdnn_overnight, resting_hr, weight_kg: Double?
    var steps: Int?
}

// MARK: - Portfolio & Investing Domains

struct PortfolioDomainPayload: Decodable, Sendable {
    var available, stale: Bool?
    var generated_at: String?
    var stale_reasons: [String]?
    var performance: PortfolioPerformance?
    var holdings: [PortfolioHolding]?
}

struct PortfolioPerformance: Decodable, Sendable {
    var sinceInception, year, month, annualized: Double?
    var annualizedStatus: String?
}

/// Unified holding model covering both privacy-mode snapshot ratios and live Portfolio dashboard figures.
struct PortfolioHolding: Decodable, Sendable, Identifiable {
    var id: String { securityId ?? ticker ?? name ?? UUID().uuidString }
    var securityId, name, ticker, exchange, currency: String?
    var weightPct, returnRate, price, averageCost, marketValueCny, unrealizedPnlCny: Double?
}

struct PortfolioDashboardData: Decodable, Sendable {
    var generatedAt: String?
    var portfolio: PortfolioLiveSummary?
    var performance: PortfolioPerformance?
    var history: [PortfolioHistoryPoint]?
    var benchmarks: [PortfolioBenchmarkInfo]?
    var sync: PortfolioSyncInfo?
}

struct PortfolioLiveSummary: Decodable, Sendable {
    var totalValueCny: Double?
    var coverage: PortfolioCoverage?
    var holdingPnl: PortfolioHoldingPnl?
    var holdings: [PortfolioHolding]?
}

struct PortfolioCoverage: Decodable, Sendable { var pricedHoldings, totalHoldings: Int? }
struct PortfolioHoldingPnl: Decodable, Sendable { var amountCny: Double?; var coveredHoldings, totalHoldings: Int? }
struct PortfolioHistoryPoint: Decodable, Sendable, Identifiable { var id: String { valuationDate }; var valuationDate: String; var totalValueCny: Double }
struct PortfolioBenchmarkInfo: Decodable, Sendable, Identifiable { var id: String { benchmarkId }; var benchmarkId, name: String }
struct PortfolioSyncInfo: Decodable, Sendable { var stale: Bool?; var staleReasons: [String]? }

struct PortfolioComparisonSeries: Decodable, Sendable, Identifiable {
    var id: String { seriesId }
    var seriesId, name: String
    var performance: PortfolioComparisonPerf?
    var points: [PortfolioNormalizedPoint]
}

struct PortfolioComparisonPerf: Decodable, Sendable { var cumulativeReturn: Double? }
struct PortfolioNormalizedPoint: Decodable, Sendable, Identifiable { var id: String { date }; var date: String; var normalized: Double }
struct PortfolioActionResponse: Decodable, Sendable { var errors: [String]?; var dashboard: PortfolioDashboardData? }

struct InvestingDomainPayload: Decodable, Sendable {
    var available: Bool?
    var companies: [CompanyCard]?
    var sectors: [String]?
}

/// Unified company research card covering both snapshot list summary and `/api/v1/investing/company` detail.
struct CompanyCard: Decodable, Sendable, Identifiable {
    var id: String { slug }
    var slug, company, doc_path: String
    var display_name, sector, ticker, pricing_security_id: String?
    var is_held, integrity_is_alert: Bool?
    var verdict, verdict_label, verdict_status, verdict_status_label: String?
    var exclusion_result, exclusion_label, integrity_flag, integrity_label: String?
    var data_through, next_review, one_liner, payback_doc_path: String?
    var days_to_review, premise_count, falsification_count, exclusion_pass_count, exclusion_total_count: Int?
    // Detail-only blocks
    var payback: CompanyPaybackSummary?
    var exclusion_rows: [CompanyExclusionRow]?
    var triggers: CompanyTriggersBlock?
    var bad_business_check, business_breakdown, contradictions, management_points: [CompanyBulletPoint]?
    var five_questions: [CompanyFiveQuestion]?
    var bear_case, management_summary: String?

    var titleName: String { display_name ?? company }
}

struct CompanyDetailResponse: Decodable, Sendable { var company: CompanyCard?; var error: String? }
struct CompanyExclusionRow: Decodable, Sendable, Identifiable { var id: String { name }; var name, ten_year, recent, verdict, status: String }
struct CompanyTriggerItem: Decodable, Sendable, Identifiable { var id: String { "\(title)-\(detail.prefix(20))" }; var title, detail: String; var latest_reading: String? }
struct CompanyTriggersBlock: Decodable, Sendable { var premise, falsification: [CompanyTriggerItem]? }
struct CompanyPaybackSummary: Decodable, Sendable { var neutral_cash_range, stress_cash_range, growth_10y_range: String? }
struct CompanyBulletPoint: Decodable, Sendable, Identifiable { var id: String { "\(title)-\(detail.prefix(24))" }; var title, detail: String }
struct CompanyFiveQuestion: Decodable, Sendable, Identifiable { var id: String { index }; var index, question, answer: String }

// MARK: - Cashflow & System Domains

struct CashflowDomainPayload: Decodable, Sendable {
    var available: Bool?
    var reason, generated_at: String?
    var summary: CashflowSummary?
    var analytics: CashflowAnalytics?
    var transfers: CashflowTransfersPayload?
    var subscriptions: [CashflowSubscription]?
    var months_series: [CashflowMonthPoint]?
    var recent_transactions: [CashflowTransaction]?
    var accounts_overview: CashflowAccountsOverview?
}

// MARK: - Unified Finance & Lightweight Accounts

struct CashflowAccountsOverview: Decodable, Sendable {
    var schema_version: Int?
    var as_of_date: String?
    var stale_threshold_days, accounts_count, calibrated_accounts_count: Int?
    var liquid_cash_cny, illiquid_assets_cny, credit_due_cny, loans_cny, total_liabilities_cny: Double?
    var has_cash_anchor, has_illiquid_anchor, has_liabilities_anchor, has_any_account: Bool?
    var stale_accounts: [CashflowStaleAccount]?
    var accounts: [CashflowAccountItem]?
}

struct CashflowAccountItem: Decodable, Sendable, Identifiable, Hashable {
    var id: String { account_id }
    var account_id, name, type: String
    var type_label, category_group, group_label, institution, currency, note: String?
    var is_liability, is_core_cash, is_stale, is_auto, archived: Bool?
    var balance_cny: Double?
    var as_of, recorded_at, last_note, source, source_label: String?
    var stale_days, anchors_count: Int?
}

struct CashflowStaleAccount: Decodable, Sendable, Identifiable {
    var id: String { account_id }
    var account_id, name, type: String
    var type_label, last_as_of: String?
    var stale_days: Int?
    var is_core_cash: Bool?
    var balance_cny: Double?
}

struct FinanceOverviewPayload: Decodable, Sendable {
    var available: Bool?
    var privacy_mode, generated_at, as_of_date: String?
    var portfolio_available, cashflow_available: Bool?
    var portfolio_generated_at, portfolio_valuation_date, cashflow_generated_at: String?
    var net_worth_complete: Bool?
    var net_worth_note: String?
    var has_cash_anchor, has_liabilities_anchor, has_illiquid_anchor, has_any_account: Bool?
    var accounts_count, stale_accounts_count: Int?
    var net_worth_cny, total_assets_cny, total_liabilities_cny: Double?
    var securities_cny, holding_pnl_cny: Double?
    var holding_pnl_covered, holding_pnl_total: Int?
    var liquid_cash_cny, illiquid_assets_cny, credit_due_cny, loans_cny: Double?
    var portfolio_performance: PortfolioPerformance?
    var allocation: FinanceAllocation?
    var monthly_spend: FinanceMonthlySpend?
    var runway_months: Double?
    var runway_missing_reason: String?
    var attention_items: [FinanceAttentionItem]?
    var missing_hints: [String]?
    var trend: FinanceTrend?
    var accounts_overview: CashflowAccountsOverview?
}

struct FinanceAllocation: Decodable, Sendable {
    var securities_pct, liquid_cash_pct, illiquid_assets_pct: Double?
    var items: [FinanceAllocationItem]?
}

struct FinanceAllocationItem: Decodable, Sendable, Identifiable {
    var id: String { key }
    var key, label: String
    var tone: String?
    var pct: Double?
    var calibrated: Bool?
    var amount_cny: Double?
}

struct FinanceMonthlySpend: Decodable, Sendable {
    var focus_month, current_month: String?
    var focus_month_mom_pct, focus_month_spend_cny, current_month_spend_cny: Double?
    var avg_monthly_spend_6m_cny, estimated_monthly_subs_cny, estimated_annual_subs_cny: Double?
    var avg_months_used, active_subscriptions_count, at_risk_subscriptions_count: Int?
}

struct FinanceTrend: Decodable, Sendable {
    var label, start_date, end_date: String?
    var available: Bool?
    var points: [FinanceTrendPoint]?
}

struct FinanceTrendPoint: Decodable, Sendable, Identifiable {
    var id: String { date }
    var date: String
    var value_cny: Double
}

struct FinanceAttentionItem: Decodable, Sendable, Identifiable {
    var id, kind, severity, title: String
    var raw_alert_id, detail, target_segment, account_id, action_label: String?
}

struct FinanceMutationResponse: Decodable, Sendable {
    var ok: Bool
    var message: String?
    var finance: FinanceOverviewPayload?
    var snapshot: PersonOSSnapshot?
    var error: String?
}

struct CashflowTransfersPayload: Decodable, Sendable {
    var total_inflow_cny, total_outflow_cny, total_internal_cny: Double?
    var recent: [CashflowTransferItem]?
}

struct CashflowTransferItem: Decodable, Sendable, Identifiable {
    var id, label: String
    var date, transfer_kind: String?
    var amount_cny: Double?
}

struct CashflowMonthPoint: Decodable, Sendable, Identifiable {
    var id: String { month }
    var month: String
    var total_cny: Double
    var mom_pct: Double?
    var categories, category_shares: [String: Double]?
}

struct CashflowCategoryTotal: Decodable, Sendable, Identifiable {
    var id: String { category }
    var category: String
    var total_cny: Double
    var share_pct, monthly_avg_cny: Double?
}

struct CashflowAnalytics: Decodable, Sendable {
    var focus_month, period_start, period_end: String?
    var months_covered: Int?
    var focus_month_total_cny, focus_month_mom_pct, period_total_cny, monthly_avg_cny, fixed_subs_share_pct, annual_subs_cny: Double?
    var category_totals: [CashflowCategoryTotal]?
}

struct CashflowTransactionsResponse: Decodable, Sendable {
    var total_matched: Int?
    var net_spend_cny: Double?
    var transactions: [CashflowTransaction]?
}

struct CashflowSummary: Decodable, Sendable {
    var at_risk_subscriptions_count, months_covered: Int?
    var estimated_monthly_subs_cny, estimated_annual_subs_cny, current_month_spend_cny, focus_month_spend_cny, period_total_cny, monthly_avg_cny: Double?
    var current_month, focus_month: String?
}

struct CashflowSubscription: Decodable, Sendable, Identifiable {
    var id: String { "\(service)-\(cycle ?? "")" }
    var service: String
    var cycle, currency, status, next_date, note: String?
    var amount, amount_cny_est: Double?
    var days_until: Int?
}

struct CashflowTransaction: Decodable, Sendable, Identifiable {
    var id, merchant: String
    var date, category, direction: String?
    var amount_cny: Double?
}

struct SystemDomainPayload: Decodable, Sendable {
    var host: String?
    var error_count, warning_count, ok_count: Int?
    var checks: [SystemCheck]?
}

struct SystemCheck: Decodable, Sendable, Identifiable {
    var id: String { "\(level)-\(message)" }
    var level, message: String
}

struct DocSheetRequest: Identifiable, Hashable {
    var id: String { "\(domain)::\(path)" }
    var domain, path, title, subtitle: String
}
