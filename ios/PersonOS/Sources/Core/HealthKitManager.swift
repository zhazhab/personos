import Foundation
import Observation
#if os(iOS)
import HealthKit
import os
import UIKit

private let hkLog = Logger(subsystem: "com.personos.ios", category: "healthkit")
#endif

enum HealthSyncError: LocalizedError {
    case unavailable, deviceLocked

    var errorDescription: String? {
        switch self {
        case .unavailable: "当前设备不支持 Apple 健康（HealthKit）。"
        case .deviceLocked: "iPhone 当前处于锁屏保护状态，解锁后将自动同步健康数据。"
        }
    }
}

/// Reads Apple Health / Apple Watch metrics with proper deduplication and concurrent off-MainActor queries.
#if os(iOS)
@MainActor
@Observable
final class HealthKitManager {
    static let shared = HealthKitManager()
    @ObservationIgnored nonisolated private let store = HKHealthStore()
    var isAuthorized = UserDefaults.standard.bool(forKey: "bt.hkAuthorized")
    var statusMessage = "尚未请求健康权限"

    @ObservationIgnored private var observerQueries: [HKObserverQuery] = []
    @ObservationIgnored private var lastBackgroundTrigger: Date = .distantPast

    static var readTypes: Set<HKObjectType> {
        let ids: [HKQuantityTypeIdentifier] = [
            .heartRate, .restingHeartRate, .heartRateVariabilitySDNN, .bodyMass, .bodyFatPercentage,
            .leanBodyMass, .waistCircumference, .stepCount, .activeEnergyBurned, .basalEnergyBurned,
            .oxygenSaturation, .respiratoryRate, .vo2Max, .appleSleepingWristTemperature,
            .walkingHeartRateAverage, .heartRateRecoveryOneMinute,
        ]
        var types = Set<HKObjectType>(ids.compactMap { HKObjectType.quantityType(forIdentifier: $0) })
        if let sleep = HKObjectType.categoryType(forIdentifier: .sleepAnalysis) { types.insert(sleep) }
        types.insert(HKObjectType.workoutType())
        return types
    }

    static var writeTypes: Set<HKSampleType> {
        let ids: [HKQuantityTypeIdentifier] = [.dietaryWater, .dietaryProtein, .dietaryCarbohydrates, .dietaryEnergyConsumed]
        return Set(ids.compactMap { HKObjectType.quantityType(forIdentifier: $0) })
    }

    func requestAuthorization() async throws {
        guard HKHealthStore.isHealthDataAvailable() else { throw HealthSyncError.unavailable }
        try await store.requestAuthorization(toShare: Self.writeTypes, read: Self.readTypes)
        isAuthorized = true
        UserDefaults.standard.set(true, forKey: "bt.hkAuthorized")
        statusMessage = "已授权读写 Apple 健康"
    }

    nonisolated private static func intakeType(_ kind: String) -> (HKQuantityType, HKUnit)? {
        switch IntakeKind(rawValue: kind) {
        case .water: HKObjectType.quantityType(forIdentifier: .dietaryWater).map { ($0, .literUnit(with: .milli)) }
        case .protein: HKObjectType.quantityType(forIdentifier: .dietaryProtein).map { ($0, .gram()) }
        case .carbs: HKObjectType.quantityType(forIdentifier: .dietaryCarbohydrates).map { ($0, .gram()) }
        case .calories: HKObjectType.quantityType(forIdentifier: .dietaryEnergyConsumed).map { ($0, .kilocalorie()) }
        case nil: nil
        }
    }

    @discardableResult
    func saveIntakeSample(kind: String, amount: Double) async -> UUID? {
        guard HKHealthStore.isHealthDataAvailable(), amount > 0,
              let (qType, unit) = Self.intakeType(kind),
              store.authorizationStatus(for: qType) == .sharingAuthorized else { return nil }
        let now = Date()
        let sample = HKQuantitySample(type: qType, quantity: HKQuantity(unit: unit, doubleValue: amount), start: now, end: now)
        do {
            try await store.save(sample)
            return sample.uuid
        } catch {
            hkLog.error("save intake \(kind, privacy: .public) failed: \(error.localizedDescription, privacy: .public)")
            return nil
        }
    }

    @discardableResult
    func deleteIntakeSample(kind: String, uuid: UUID) async -> Bool {
        guard let (qType, _) = Self.intakeType(kind) else { return false }
        do {
            _ = try await store.deleteObjects(of: qType, predicate: HKQuery.predicateForObject(with: uuid))
            return true
        } catch {
            hkLog.error("delete intake \(kind, privacy: .public) failed: \(error.localizedDescription, privacy: .public)")
            return false
        }
    }

    func latestBodyComposition() async -> (weightKg: Double?, bodyFatPct: Double?, date: Date?) {
        guard HKHealthStore.isHealthDataAvailable(), UIApplication.shared.isProtectedDataAvailable else {
            return (nil, nil, nil)
        }
        async let weight = latestQuantity(.bodyMass, unit: .gramUnit(with: .kilo))
        async let fat = latestQuantity(.bodyFatPercentage, unit: .percent())
        let (w, f) = await (weight, fat)
        return (w.map { Self.round($0.1, 2) }, f.map { Self.round($0.1 * 100.0, 1) }, [w?.0, f?.0].compactMap { $0 }.max())
    }

    nonisolated private func latestQuantity(_ id: HKQuantityTypeIdentifier, unit: HKUnit) async -> (Date, Double)? {
        guard let qType = HKObjectType.quantityType(forIdentifier: id) else { return nil }
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierEndDate, ascending: false)
        return await withCheckedContinuation { cont in
            let q = HKSampleQuery(sampleType: qType, predicate: nil, limit: 1, sortDescriptors: [sort]) { _, samples, _ in
                cont.resume(returning: (samples as? [HKQuantitySample])?.first.map { ($0.endDate, $0.quantity.doubleValue(for: unit)) })
            }
            store.execute(q)
        }
    }

    func startBackgroundObservers(onNewData: @escaping @MainActor @Sendable () async -> Void) {
        guard HKHealthStore.isHealthDataAvailable(), observerQueries.isEmpty else { return }
        let watched: [(HKSampleType, HKUpdateFrequency, TimeInterval)] = [
            (HKObjectType.workoutType(), .immediate, 120),
            HKObjectType.categoryType(forIdentifier: .sleepAnalysis).map { ($0, .hourly, 900) },
            HKObjectType.quantityType(forIdentifier: .heartRateVariabilitySDNN).map { ($0, .hourly, 900) },
            HKObjectType.quantityType(forIdentifier: .restingHeartRate).map { ($0, .hourly, 900) },
            HKObjectType.quantityType(forIdentifier: .bodyMass).map { ($0, .hourly, 900) },
        ].compactMap { $0 }

        for (sampleType, freq, minInterval) in watched {
            let query = HKObserverQuery(sampleType: sampleType, predicate: nil) { [weak self] _, completion, error in
                if let error {
                    hkLog.error("observer \(sampleType.identifier, privacy: .public) failed: \(error.localizedDescription, privacy: .public)")
                    completion()
                    return
                }
                Task { @MainActor in
                    defer { completion() }
                    guard let self, Date().timeIntervalSince(self.lastBackgroundTrigger) > minInterval,
                          UIApplication.shared.isProtectedDataAvailable else { return }
                    self.lastBackgroundTrigger = Date()
                    await onNewData()
                }
            }
            store.execute(query)
            observerQueries.append(query)
            store.enableBackgroundDelivery(for: sampleType, frequency: freq) { ok, error in
                if !ok || error != nil {
                    hkLog.error("enableBackgroundDelivery \(sampleType.identifier, privacy: .public) failed: \(error?.localizedDescription ?? "unknown", privacy: .public)")
                }
            }
        }
    }

    // MARK: - Concurrent Off-MainActor Payload Collection

    private struct DailyPatch: Sendable {
        let day: String
        let apply: @Sendable (inout DailyHealthUpload) -> Void
    }

    private struct QuantitySpec: Sendable {
        let id: HKQuantityTypeIdentifier
        let unit: HKUnit
        let average: Bool
        let scale: Double
        let digits: Int
        let set: @Sendable (inout DailyHealthUpload, Double) -> Void
    }

    nonisolated private static func quantitySpecs() -> [QuantitySpec] {
        let bpm = HKUnit.count().unitDivided(by: .minute())
        let kg = HKUnit.gramUnit(with: .kilo)
        let vo2 = HKUnit.literUnit(with: .milli).unitDivided(by: kg.unitMultiplied(by: .minute()))
        return [
            QuantitySpec(id: .restingHeartRate, unit: bpm, average: false, scale: 1, digits: 1) { $0.resting_hr = $1 },
            QuantitySpec(id: .bodyMass, unit: kg, average: false, scale: 1, digits: 2) { $0.weight_kg = $1 },
            QuantitySpec(id: .bodyFatPercentage, unit: .percent(), average: false, scale: 100, digits: 2) { $0.body_fat_pct = $1 },
            QuantitySpec(id: .leanBodyMass, unit: kg, average: false, scale: 1, digits: 2) { $0.lean_mass_kg = $1 },
            QuantitySpec(id: .waistCircumference, unit: .meterUnit(with: .centi), average: false, scale: 1, digits: 1) { $0.abdomen_cm = $1 },
            QuantitySpec(id: .oxygenSaturation, unit: .percent(), average: true, scale: 100, digits: 1) { $0.spo2_pct = $1 },
            QuantitySpec(id: .respiratoryRate, unit: bpm, average: true, scale: 1, digits: 2) { $0.respiratory_rate = $1 },
            QuantitySpec(id: .vo2Max, unit: vo2, average: false, scale: 1, digits: 2) { $0.vo2max = $1 },
            QuantitySpec(id: .appleSleepingWristTemperature, unit: .degreeCelsius(), average: false, scale: 1, digits: 2) { $0.wrist_temp_c = $1 },
            QuantitySpec(id: .walkingHeartRateAverage, unit: bpm, average: false, scale: 1, digits: 1) { $0.walking_hr_avg = $1 },
            QuantitySpec(id: .heartRateRecoveryOneMinute, unit: bpm, average: false, scale: 1, digits: 1) { $0.hr_recovery_1m = $1 },
        ]
    }

    nonisolated func collectPayload(daysBack: Int) async throws -> HealthPushPayload {
        guard HKHealthStore.isHealthDataAvailable() else { throw HealthSyncError.unavailable }
        let (protectedAvailable, deviceName) = await MainActor.run {
            (UIApplication.shared.isProtectedDataAvailable, UIDevice.current.name)
        }
        guard protectedAvailable else { throw HealthSyncError.deviceLocked }

        let cal = Calendar.current
        let now = Date()
        let startOfToday = cal.startOfDay(for: now)
        let startDate = cal.date(byAdding: .day, value: -(max(daysBack, 1) - 1), to: startOfToday) ?? startOfToday
        let sleepStart = cal.date(byAdding: .hour, value: -12, to: startDate) ?? startDate

        // Launch all 17 HealthKit IPC queries concurrently off @MainActor!
        async let workoutsTask = queryWorkouts(start: startDate, end: now)
        async let patchesTask: [DailyPatch] = withTaskGroup(of: [DailyPatch].self) { group in
            let cumSpecs: [(HKQuantityTypeIdentifier, HKUnit, @Sendable (inout DailyHealthUpload, Double) -> Void)] = [
                (.stepCount, .count(), { $0.steps = Int($1.rounded()) }),
                (.activeEnergyBurned, .kilocalorie(), { $0.active_kcal = Self.round($1, 2) }),
                (.basalEnergyBurned, .kilocalorie(), { $0.basal_kcal = Self.round($1, 2) }),
            ]
            for (id, unit, setter) in cumSpecs {
                group.addTask {
                    let map = await self.queryCumulativeDaily(id, unit: unit, start: startDate, end: now)
                    return map.map { d, v in DailyPatch(day: d) { setter(&$0, v) } }
                }
            }
            for spec in Self.quantitySpecs() {
                group.addTask {
                    let samples = await self.queryQuantitySamples(spec.id, unit: spec.unit, start: startDate, end: now)
                    return Self.groupByDay(samples).compactMap { d, vals in
                        let raw: Double? = spec.average
                            ? (vals.isEmpty ? nil : vals.reduce(0) { $0 + $1.1 * spec.scale } / Double(vals.count))
                            : vals.last.map { $0.1 * spec.scale }
                        guard let raw else { return nil }
                        let val = Self.round(raw, spec.digits)
                        return DailyPatch(day: d) { spec.set(&$0, val) }
                    }
                }
            }
            group.addTask {
                let samples = await self.queryQuantitySamples(.heartRateVariabilitySDNN, unit: .secondUnit(with: .milli), start: startDate, end: now)
                return Self.groupByDay(samples).map { d, vals in
                    let allAvg = vals.isEmpty ? nil : Self.round(vals.reduce(0) { $0 + $1.1 } / Double(vals.count), 2)
                    let over = vals.filter { cal.component(.hour, from: $0.0) <= 8 }
                    let overAvg = over.isEmpty ? nil : Self.round(over.reduce(0) { $0 + $1.1 } / Double(over.count), 2)
                    return DailyPatch(day: d) {
                        if let allAvg { $0.hrv_sdnn = allAvg }
                        if let overAvg { $0.hrv_sdnn_overnight = overAvg }
                    }
                }
            }
            group.addTask {
                let sleepByDay = await self.querySleepStages(start: sleepStart, end: now)
                return sleepByDay.map { d, pair in
                    DailyPatch(day: d) { $0.sleep_hours = pair.0; $0.sleep_stages = pair.1 }
                }
            }
            var merged: [DailyPatch] = []
            for await batch in group { merged.append(contentsOf: batch) }
            return merged
        }

        let (patches, workouts) = await (patchesTask, workoutsTask)
        var dayMap: [String: DailyHealthUpload] = [:]
        for p in patches {
            var item = dayMap[p.day] ?? DailyHealthUpload(date: p.day)
            p.apply(&item)
            dayMap[p.day] = item
        }
        return HealthPushPayload(
            device_name: deviceName,
            generated_at: now.formatted(.iso8601),
            days: dayMap.keys.sorted().compactMap { dayMap[$0] },
            workouts: workouts
        )
    }

    // MARK: - Nonisolated Query Helpers

    nonisolated private func queryCumulativeDaily(_ id: HKQuantityTypeIdentifier, unit: HKUnit, start: Date, end: Date) async -> [String: Double] {
        guard let qType = HKObjectType.quantityType(forIdentifier: id) else { return [:] }
        let pred = HKQuery.predicateForSamples(withStart: start, end: end, options: .strictStartDate)
        let anchor = Calendar.current.startOfDay(for: start)
        return await withCheckedContinuation { cont in
            let q = HKStatisticsCollectionQuery(quantityType: qType, quantitySamplePredicate: pred, options: .cumulativeSum, anchorDate: anchor, intervalComponents: DateComponents(day: 1))
            q.initialResultsHandler = { _, collection, _ in
                var out: [String: Double] = [:]
                collection?.enumerateStatistics(from: start, to: end) { stats, _ in
                    if let val = stats.sumQuantity()?.doubleValue(for: unit), val > 0 {
                        out[Self.dayString(stats.startDate)] = val
                    }
                }
                cont.resume(returning: out)
            }
            store.execute(q)
        }
    }

    nonisolated private func queryQuantitySamples(_ id: HKQuantityTypeIdentifier, unit: HKUnit, start: Date, end: Date) async -> [(Date, Double)] {
        guard let qType = HKObjectType.quantityType(forIdentifier: id) else { return [] }
        let pred = HKQuery.predicateForSamples(withStart: start, end: end, options: .strictStartDate)
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierEndDate, ascending: true)
        return await withCheckedContinuation { cont in
            let q = HKSampleQuery(sampleType: qType, predicate: pred, limit: HKObjectQueryNoLimit, sortDescriptors: [sort]) { _, samples, _ in
                cont.resume(returning: (samples as? [HKQuantitySample] ?? []).map { ($0.endDate, $0.quantity.doubleValue(for: unit)) })
            }
            store.execute(q)
        }
    }

    nonisolated private func querySleepStages(start: Date, end: Date) async -> [String: (Double, SleepStagesUpload)] {
        guard let sleepType = HKObjectType.categoryType(forIdentifier: .sleepAnalysis) else { return [:] }
        let pred = HKQuery.predicateForSamples(withStart: start, end: end, options: .strictStartDate)
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: true)
        let rawSamples: [HKCategorySample] = await withCheckedContinuation { cont in
            let q = HKSampleQuery(sampleType: sleepType, predicate: pred, limit: HKObjectQueryNoLimit, sortDescriptors: [sort]) { _, samples, _ in
                cont.resume(returning: samples as? [HKCategorySample] ?? [])
            }
            store.execute(q)
        }

        let cal = Calendar.current
        var buckets: [String: [String: [(TimeInterval, TimeInterval)]]] = [:]
        for s in rawSamples where s.endDate > s.startDate {
            let stage: String? = switch HKCategoryValueSleepAnalysis(rawValue: s.value) {
            case .asleepDeep: "deep"
            case .asleepREM: "rem"
            case .asleepCore: "core"
            case .asleepUnspecified: "unspecified"
            case .awake: "awake"
            case .inBed: "in_bed"
            default: nil
            }
            guard let stage else { continue }
            let wake = (cal.component(.hour, from: s.startDate) >= 18 && cal.isDate(s.startDate, inSameDayAs: s.endDate))
                ? (cal.date(byAdding: .day, value: 1, to: s.endDate) ?? s.endDate) : s.endDate
            buckets[Self.dayString(wake), default: [:]][stage, default: []].append((s.startDate.timeIntervalSince1970, s.endDate.timeIntervalSince1970))
        }

        var result: [String: (Double, SleepStagesUpload)] = [:]
        for (day, map) in buckets {
            let asleep = Self.mergedHours(["deep", "rem", "core", "unspecified"].flatMap { map[$0] ?? [] })
            guard asleep > 0 else { continue }
            let h: (String) -> Double? = { let v = Self.mergedHours(map[$0] ?? []); return v > 0 ? v : nil }
            result[day] = (asleep, SleepStagesUpload(deep_hours: h("deep"), rem_hours: h("rem"), core_hours: h("core"), awake_hours: h("awake"), in_bed_hours: h("in_bed")))
        }
        return result
    }

    nonisolated private func queryWorkouts(start: Date, end: Date) async -> [WorkoutUpload] {
        let pred = HKQuery.predicateForSamples(withStart: start, end: end, options: .strictStartDate)
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: false)
        let items: [HKWorkout] = await withCheckedContinuation { cont in
            let q = HKSampleQuery(sampleType: HKObjectType.workoutType(), predicate: pred, limit: 200, sortDescriptors: [sort]) { _, samples, _ in
                cont.resume(returning: samples as? [HKWorkout] ?? [])
            }
            store.execute(q)
        }
        let energyType = HKQuantityType(.activeEnergyBurned)
        let hrType = HKQuantityType(.heartRate)
        let hrUnit = HKUnit.count().unitDivided(by: .minute())
        return items.map { w in
            WorkoutUpload(
                date: Self.dayString(w.startDate),
                start: w.startDate.formatted(.iso8601),
                type: Self.workoutName(w.workoutActivityType),
                source: w.sourceRevision.source.name,
                duration_min: Self.round(w.duration / 60.0, 1),
                active_kcal: (w.statistics(for: energyType)?.sumQuantity()?.doubleValue(for: .kilocalorie())).map { Self.round($0, 1) },
                distance_km: (w.totalDistance?.doubleValue(for: .meterUnit(with: .kilo))).map { Self.round($0, 2) },
                avg_hr: (w.statistics(for: hrType)?.averageQuantity()?.doubleValue(for: hrUnit)).map { Self.round($0, 1) }
            )
        }
    }

    nonisolated private static func groupByDay(_ rows: [(Date, Double)]) -> [String: [(Date, Double)]] {
        Dictionary(grouping: rows) { dayString($0.0) }
    }

    nonisolated private static func mergedHours(_ intervals: [(TimeInterval, TimeInterval)]) -> Double {
        let ordered = intervals.filter { $0.1 > $0.0 }.sorted { $0.0 < $1.0 }
        guard var cur = ordered.first else { return 0 }
        var total: TimeInterval = 0
        for iv in ordered.dropFirst() {
            if iv.0 <= cur.1 { cur.1 = max(cur.1, iv.1) }
            else { total += cur.1 - cur.0; cur = iv }
        }
        total += cur.1 - cur.0
        return round(total / 3600.0, 2)
    }

    /// Thread-safe Gregorian `yyyy-MM-dd` formatting safe to invoke concurrently across `TaskGroup` workers.
    nonisolated private static func dayString(_ date: Date) -> String {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = .current
        let c = cal.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }

    nonisolated private static func workoutName(_ t: HKWorkoutActivityType) -> String {
        switch t {
        case .traditionalStrengthTraining: "TraditionalStrengthTraining"
        case .functionalStrengthTraining: "FunctionalStrengthTraining"
        case .cycling: "Cycling"
        case .running: "Running"
        case .walking: "Walking"
        case .swimming: "Swimming"
        case .hiking: "Hiking"
        case .coreTraining: "CoreTraining"
        default: "Workout_\(t.rawValue)"
        }
    }

    nonisolated private static func round(_ v: Double, _ digits: Int) -> Double {
        let scale = digits == 1 ? 10.0 : 100.0
        return (v * scale).rounded() / scale
    }
}
#else
/// Lightweight read-only no-op implementation on macOS (HealthKit data is synced via iPhone).
@MainActor
@Observable
final class HealthKitManager {
    static let shared = HealthKitManager()
    var isAuthorized = false
    var statusMessage = "macOS 端通过 iPhone 同步 Apple 健康数据"

    func requestAuthorization() async throws {
        throw HealthSyncError.unavailable
    }

    @discardableResult
    func saveIntakeSample(kind: String, amount: Double) async -> UUID? { nil }

    @discardableResult
    func deleteIntakeSample(kind: String, uuid: UUID) async -> Bool { false }

    func latestBodyComposition() async -> (weightKg: Double?, bodyFatPct: Double?, date: Date?) {
        (nil, nil, nil)
    }

    func startBackgroundObservers(onNewData: @escaping @MainActor @Sendable () async -> Void) {}

    nonisolated func collectPayload(daysBack: Int) async throws -> HealthPushPayload {
        throw HealthSyncError.unavailable
    }
}
#endif
