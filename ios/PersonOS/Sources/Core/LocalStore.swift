import Foundation

enum OutboxOperation: Codable, Sendable, Identifiable {
    case intake(id: UUID, createdAt: Date, payload: IntakeLogRequest)
    case checkin(id: UUID, createdAt: Date, payload: CheckinPayload)

    var id: UUID {
        switch self {
        case .intake(let id, _, _), .checkin(let id, _, _): id
        }
    }
}

/// Persists raw HTTP JSON responses (zero re-encoding overhead) and offline outbox mutations in Application Support.
enum LocalStore {
    private static let ioQueue = DispatchQueue(label: "com.personos.ios.localstore", qos: .utility)

    private static let baseDir: URL = {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let dir = appSupport.appendingPathComponent("PersonOS", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }()

    private static func subdir(_ name: String) -> URL {
        let dir = baseDir.appendingPathComponent(name, isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private static var snapshotURL: URL { baseDir.appendingPathComponent("latest_snapshot.json") }
    private static var outboxURL: URL { baseDir.appendingPathComponent("offline_outbox.json") }
    private static var chatConfigURL: URL { baseDir.appendingPathComponent("agent_config.json") }
    private static var chatMainURL: URL { baseDir.appendingPathComponent("chat_main.json") }

    private static func writeInBackground(_ data: Data, to url: URL) {
        ioQueue.async { try? data.write(to: url, options: .atomic) }
    }

    static func saveSnapshotData(_ data: Data) {
        writeInBackground(data, to: snapshotURL)
    }

    static func loadSnapshot() -> PersonOSSnapshot? {
        guard let data = try? Data(contentsOf: snapshotURL) else { return nil }
        return (try? JSONCodec.decoder.decode(StoredSnapshotEnvelope.self, from: data))?.snapshot
    }

    static func saveChatConfigData(_ data: Data) { writeInBackground(data, to: chatConfigURL) }
    static func loadChatConfig() -> AgentHarnessConfig? {
        guard let data = try? Data(contentsOf: chatConfigURL) else { return nil }
        return try? JSONCodec.decoder.decode(AgentHarnessConfig.self, from: data)
    }

    static func saveChatMainData(_ data: Data) { writeInBackground(data, to: chatMainURL) }
    static func loadChatMain() -> AgentThreadDetail? {
        guard let data = try? Data(contentsOf: chatMainURL) else { return nil }
        return try? JSONCodec.decoder.decode(AgentThreadDetail.self, from: data)
    }

    static func saveDocumentData(_ data: Data, domain: String, path: String) {
        writeInBackground(data, to: subdir("docs").appendingPathComponent(safeKey("\(domain)__\(path)") + ".json"))
    }

    static func loadDocument(domain: String, path: String) -> PersonOSDocument? {
        let file = subdir("docs").appendingPathComponent(safeKey("\(domain)__\(path)") + ".json")
        guard let data = try? Data(contentsOf: file) else { return nil }
        return try? JSONCodec.decoder.decode(PersonOSDocument.self, from: data)
    }

    static func saveRideTelemetryData(_ data: Data, activityId: String) {
        writeInBackground(data, to: subdir("rides").appendingPathComponent("\(safeKey(activityId)).json"))
    }

    static func loadRideTelemetry(activityId: String) -> RideTelemetryPayload? {
        let file = subdir("rides").appendingPathComponent("\(safeKey(activityId)).json")
        guard let data = try? Data(contentsOf: file) else { return nil }
        return try? JSONCodec.decoder.decode(RideTelemetryPayload.self, from: data)
    }

    static func loadOutbox() -> [OutboxOperation] {
        guard let data = try? Data(contentsOf: outboxURL) else { return [] }
        return (try? JSONCodec.decoder.decode([OutboxOperation].self, from: data)) ?? []
    }

    static func saveOutbox(_ items: [OutboxOperation]) {
        ioQueue.async {
            if let data = try? JSONCodec.encoder.encode(items) {
                try? data.write(to: outboxURL, options: .atomic)
            }
        }
    }

    private static func safeKey(_ raw: String) -> String {
        raw.replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: ":", with: "_")
            .replacingOccurrences(of: " ", with: "_")
    }
}
