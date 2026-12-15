import Foundation
import Observation

/// Local「完成 / 稍后」state for the Today inbox (DESIGN.md §5), stored only on this iPhone.
@MainActor
@Observable
final class InboxState {
    static let shared = InboxState()

    private struct Entry: Codable {
        var doneAt: Double?
        var snoozeUntil: Double?
    }

    private var entries: [String: Entry] = [:]
    @ObservationIgnored private let storageKey = "personos.inbox.state.v1"

    init() {
        if let data = UserDefaults.standard.data(forKey: storageKey),
           let decoded = try? JSONCodec.decoder.decode([String: Entry].self, from: data) {
            entries = decoded
        }
        prune()
    }

    func isHidden(_ id: String, now: Date = Date()) -> Bool {
        guard let e = entries[id] else { return false }
        if e.doneAt != nil { return true }
        return (e.snoozeUntil ?? 0) > now.timeIntervalSince1970
    }

    func markDone(_ id: String) {
        entries[id] = Entry(doneAt: Date().timeIntervalSince1970, snoozeUntil: nil)
        persist()
    }

    func snooze(_ id: String, days: Int = 3, now: Date = Date()) {
        let d = max(1, days)
        let until = Calendar.current.date(byAdding: .day, value: d, to: now) ?? now.addingTimeInterval(Double(d) * 86_400)
        entries[id] = Entry(doneAt: nil, snoozeUntil: until.timeIntervalSince1970)
        persist()
    }

    func restore(_ ids: [String]) {
        for id in ids { entries.removeValue(forKey: id) }
        persist()
    }

    func restoreAll() {
        entries.removeAll()
        persist()
    }

    private func prune(now: Date = Date()) {
        let t = now.timeIntervalSince1970
        let before = entries.count
        entries = entries.filter { _, e in
            if let done = e.doneAt { return t - done < 30 * 86_400 }
            return (e.snoozeUntil ?? 0) > t
        }
        if entries.count != before { persist() }
    }

    private func persist() {
        if let data = try? JSONCodec.encoder.encode(entries) {
            UserDefaults.standard.set(data, forKey: storageKey)
        }
    }
}
