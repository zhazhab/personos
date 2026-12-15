import EventKit
import Foundation
import Observation

/// Native Apple Calendar & Reminders bridge (EventKit, iOS 17+ fullAccess).
/// Never triggers unprompted OS permission alerts on launch; prompts only on explicit user action.
@MainActor
@Observable
final class EventKitManager {
    static let shared = EventKitManager()

    @ObservationIgnored private let store = EKEventStore()
    var calendarAuthorized = false
    var remindersAuthorized = false
    var todayEvents: [CalendarEventItem] = []
    var openReminders: [ReminderItem] = []
    var lastSyncedAt: Date?
    var isLoading = false

    private init() { refreshAuthorizationStatus() }

    func refreshAuthorizationStatus() {
        calendarAuthorized = EKEventStore.authorizationStatus(for: .event) == .fullAccess
        remindersAuthorized = EKEventStore.authorizationStatus(for: .reminder) == .fullAccess
    }

    func requestCalendarAccess() async -> Bool {
        do {
            calendarAuthorized = try await store.requestFullAccessToEvents()
        } catch {
            refreshAuthorizationStatus()
        }
        return calendarAuthorized
    }

    func requestRemindersAccess() async -> Bool {
        do {
            remindersAuthorized = try await store.requestFullAccessToReminders()
        } catch {
            refreshAuthorizationStatus()
        }
        return remindersAuthorized
    }

    func requestAllAndSync(engine: SyncEngine) async -> (Bool, String) {
        let cOk = await requestCalendarAccess()
        let rOk = await requestRemindersAccess()
        guard cOk || rOk else {
            return (false, "未授予日历或提醒事项权限，可在系统「设置 → PersonOS」开启。")
        }
        await refreshAndSyncIfAuthorized(engine: engine)
        return (true, "已连接 Apple 日历与提醒事项")
    }

    func refreshAndSyncIfAuthorized(engine: SyncEngine) async {
        refreshAuthorizationStatus()
        if !calendarAuthorized { todayEvents = [] }
        if !remindersAuthorized { openReminders = [] }
        guard calendarAuthorized || remindersAuthorized else {
            if lastSyncedAt != nil, engine.isConfigured {
                lastSyncedAt = nil
                await engine.syncCalendarPayload(events: [], reminders: [])
            }
            return
        }
        isLoading = true
        defer { isLoading = false }

        let cal = Calendar.current
        let now = Date()
        let startOfToday = cal.startOfDay(for: now)
        let endOfToday = cal.date(byAdding: .day, value: 1, to: startOfToday) ?? now
        let endWindow = cal.date(byAdding: .day, value: 3, to: startOfToday) ?? endOfToday

        var syncedEvents: [CalendarEventItem] = []
        if calendarAuthorized {
            let pred = store.predicateForEvents(withStart: startOfToday, end: endWindow, calendars: nil)
            syncedEvents = store.events(matching: pred).sorted { $0.startDate < $1.startDate }.prefix(30).map { ev in
                CalendarEventItem(
                    id: ev.eventIdentifier ?? UUID().uuidString,
                    title: ev.title ?? "日程",
                    start: POSDates.localISO8601.string(from: ev.startDate),
                    end: POSDates.localISO8601.string(from: ev.endDate),
                    calendar: ev.calendar?.title,
                    location: ev.location,
                    local_time: ev.isAllDay ? "全天" : POSDates.hourMinute.string(from: ev.startDate),
                    local_date: POSDates.dayString(ev.startDate),
                    all_day: ev.isAllDay,
                    is_today: ev.startDate < endOfToday && ev.endDate > startOfToday
                )
            }
            todayEvents = syncedEvents.filter { $0.is_today == true }
        }

        var syncedReminders: [ReminderItem] = []
        if remindersAuthorized {
            let pred = store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: nil)
            let fetched: [EKReminder] = await withCheckedContinuation { cont in
                store.fetchReminders(matching: pred) { cont.resume(returning: $0 ?? []) }
            }
            syncedReminders = fetched.sorted { a, b in
                let da = a.dueDateComponents?.date ?? .distantFuture
                let db = b.dueDateComponents?.date ?? .distantFuture
                return da != db ? da < db : (a.priority > 0 ? a.priority : 99) < (b.priority > 0 ? b.priority : 99)
            }.prefix(30).map { rem in
                let dueDate = rem.dueDateComponents?.date
                return ReminderItem(
                    id: rem.calendarItemIdentifier,
                    title: rem.title ?? "提醒事项",
                    due: dueDate.map { POSDates.localISO8601.string(from: $0) },
                    list: rem.calendar?.title,
                    local_due_date: dueDate.map { POSDates.dayString($0) },
                    priority: rem.priority,
                    overdue: dueDate.map { $0 < now } ?? false,
                    is_today: dueDate.map { $0 >= startOfToday && $0 < endOfToday } ?? false
                )
            }
            openReminders = syncedReminders
        }

        lastSyncedAt = now
        if engine.isConfigured {
            await engine.syncCalendarPayload(events: syncedEvents, reminders: syncedReminders)
        }
    }

    func addReminder(title: String, dueDateISO: String? = nil, notes: String? = nil) async -> (Bool, String) {
        if !remindersAuthorized, !(await requestRemindersAccess()) {
            return (false, "请先在系统设置中允许访问「提醒事项」")
        }
        guard let cal = store.defaultCalendarForNewReminders() else {
            return (false, "未找到默认提醒事项列表")
        }
        let rem = EKReminder(eventStore: store)
        rem.title = title
        rem.notes = notes
        rem.calendar = cal
        if let dueDateISO, !dueDateISO.isEmpty, let d = POSDates.isoDay.date(from: String(dueDateISO.prefix(10))) {
            var gregorian = Calendar(identifier: .gregorian)
            gregorian.timeZone = .current
            var comps = gregorian.dateComponents([.year, .month, .day], from: d)
            comps.calendar = gregorian
            comps.timeZone = .current
            comps.hour = 9
            comps.minute = 0
            rem.startDateComponents = comps
            rem.dueDateComponents = comps
            if let alarmDate = gregorian.date(from: comps) {
                rem.addAlarm(EKAlarm(absoluteDate: alarmDate))
            }
        }
        do {
            try store.save(rem, commit: true)
            await refreshAndSyncIfAuthorized(engine: .shared)
            return (true, "已加入 Apple 提醒事项")
        } catch {
            return (false, "写入提醒失败：\(error.localizedDescription)")
        }
    }

    func addCalendarEvent(title: String, start: Date, durationMinutes: Int = 60, notes: String? = nil) async -> (Bool, String) {
        if !calendarAuthorized, !(await requestCalendarAccess()) {
            return (false, "请先在系统设置中允许访问「日历」")
        }
        guard let cal = store.defaultCalendarForNewEvents else {
            return (false, "未找到默认日历")
        }
        let ev = EKEvent(eventStore: store)
        ev.title = title
        ev.startDate = start
        ev.endDate = start.addingTimeInterval(TimeInterval(max(15, durationMinutes) * 60))
        ev.notes = notes
        ev.calendar = cal
        do {
            try store.save(ev, span: .thisEvent, commit: true)
            await refreshAndSyncIfAuthorized(engine: .shared)
            return (true, "已加入 Apple 日历")
        } catch {
            return (false, "写入日历失败：\(error.localizedDescription)")
        }
    }
}
