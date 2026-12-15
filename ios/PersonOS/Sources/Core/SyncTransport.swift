import Foundation

enum TransportMode: String, Codable, CaseIterable, Sendable, Identifiable {
    case lan, remote
    var id: String { rawValue }
    var label: String { self == .lan ? "局域网直连 (Mac Hub)" : "远程服务端 (预留)" }
    var shortBadge: String { self == .lan ? "局域网" : "云端" }
}

struct EndpointConfig: Codable, Equatable, Sendable {
    static let defaultMacLoopbackURL = "http://127.0.0.1:8790"

    var mode: TransportMode
    var lanPrimaryURL: String
    var lanFallbackURL: String
    var remoteBaseURL: String

    static func isLoopbackURL(_ raw: String) -> Bool {
        guard let host = URL(string: raw.trimmingCharacters(in: .whitespacesAndNewlines))?.host?.lowercased() else {
            return false
        }
        return host == "127.0.0.1" || host == "localhost" || host == "::1"
    }

    func candidateBases() -> [(label: String, base: String)] {
        func clean(_ s: String) -> String {
            var out = s.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            if out.hasSuffix("/api/v1") { out = String(out.dropLast(7)) }
            if !out.isEmpty && !out.contains("://") && out.contains(".ts.net") { out = "https://" + out }
            return out
        }
        switch mode {
        case .lan:
            var out: [(String, String)] = []
            let primary = clean(lanPrimaryURL), fallback = clean(lanFallbackURL)
            if !primary.isEmpty { out.append((Self.isLoopbackURL(primary) ? "本机 Hub" : "局域网主地址", primary)) }
            if !fallback.isEmpty && fallback != primary { out.append(("备选地址", fallback)) }
            return out
        case .remote:
            let remote = clean(remoteBaseURL)
            return remote.isEmpty ? [] : [("远程服务端", remote)]
        }
    }
}

enum TransportError: LocalizedError {
    case noEndpointConfigured
    case unauthorized
    case serverError(Int, String)
    case unreachable(String)

    var errorDescription: String? {
        switch self {
        case .noEndpointConfigured: "请先在「系统」页填写 PersonOS Hub 地址。"
        case .unauthorized: "Bearer Token 未通过验证，请在「系统」页核对 Token。"
        case .serverError(let code, let msg): "\(msg) (HTTP \(code))"
        case .unreachable(let detail): detail
        }
    }

    var isConnectivityFailure: Bool {
        if case .unreachable = self { return true }
        return false
    }

    var isTransientReloadFailure: Bool {
        switch self {
        case .unreachable:
            return true
        case .serverError(let code, _):
            return code == 502 || code == 503 || code == 504
        default:
            return false
        }
    }
}

final class VerifiedBaseCache: @unchecked Sendable {
    static let shared = VerifiedBaseCache()
    private let lock = NSLock()
    private var base: String?
    private var at: Date = .distantPast

    func get(maxAge: TimeInterval = 300) -> String? {
        lock.lock(); defer { lock.unlock() }
        guard let base, Date().timeIntervalSince(at) < maxAge else { return nil }
        return base
    }

    func record(_ newBase: String) {
        lock.lock(); base = newBase; at = Date(); lock.unlock()
    }

    func invalidate(_ failedBase: String) {
        lock.lock(); if base == failedBase { base = nil }; lock.unlock()
    }
}

/// Unified HTTP/SSE failover client shared by `SyncEngine` and `AgentChatStore`.
/// All JSON encoding/decoding happens off `@MainActor` inside this `Sendable` struct.
struct HubHTTPClient: Sendable {
    let config: EndpointConfig
    let token: String

    private static let streamSession: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 180
        cfg.timeoutIntervalForResource = 7 * 24 * 3600
        cfg.waitsForConnectivity = false
        return URLSession(configuration: cfg)
    }()

    private static let notSentCodes: Set<URLError.Code> = [
        .cannotFindHost, .cannotConnectToHost, .dnsLookupFailed, .notConnectedToInternet,
        .secureConnectionFailed, .appTransportSecurityRequiresSecureConnection, .unsupportedURL, .badURL,
    ]

    private static func supportsIdempotentTimeoutRetry(_ path: String) -> Bool {
        let base = path.split(separator: "?", maxSplits: 1).first.map(String.init) ?? path
        return base.hasPrefix("/api/v1/body/") || [
            "/api/v1/portfolio/transactions", "/api/v1/portfolio/sells", "/api/v1/portfolio/grants",
            "/api/v1/agent/chat", "/api/v1/agent/queue",
        ].contains(base)
    }

    static func buildPath(_ path: String, query: [URLQueryItem]) -> String {
        guard !query.isEmpty else { return path }
        var comps = URLComponents()
        comps.path = path
        comps.queryItems = query
        return comps.string ?? path
    }

    // MARK: - High-Level Typed Requests

    func get<T: Decodable>(_ path: String, query: [URLQueryItem] = [], timeout: TimeInterval? = nil) async throws -> (T, Data, String) {
        let (data, via) = try await requestData(path: Self.buildPath(path, query: query), timeout: timeout)
        return (try JSONCodec.decoder.decode(T.self, from: data), data, via)
    }

    func post<Body: Encodable, T: Decodable>(
        _ path: String,
        body: Body,
        idempotencyKey: String? = nil,
        timeout: TimeInterval? = nil
    ) async throws -> (T, Data, String) {
        let raw = try JSONCodec.encoder.encode(body)
        return try await postRaw(path, body: raw, idempotencyKey: idempotencyKey, timeout: timeout)
    }

    func postRaw<T: Decodable>(
        _ path: String,
        body: Data = Data("{}".utf8),
        idempotencyKey: String? = nil,
        timeout: TimeInterval? = nil
    ) async throws -> (T, Data, String) {
        let (data, via) = try await requestData(path: path, method: "POST", body: body, idempotencyKey: idempotencyKey, timeout: timeout)
        return (try JSONCodec.decoder.decode(T.self, from: data), data, via)
    }

    func postJSON<T: Decodable>(
        _ path: String,
        json: [String: Any],
        idempotencyKey: String? = nil,
        timeout: TimeInterval? = nil
    ) async throws -> (T, Data, String) {
        let raw = try JSONSerialization.data(withJSONObject: json)
        return try await postRaw(path, body: raw, idempotencyKey: idempotencyKey, timeout: timeout)
    }

    // MARK: - Core Failover Execution

    func requestData(
        path: String,
        method: String = "GET",
        body: Data? = nil,
        idempotencyKey: String? = nil,
        timeout: TimeInterval? = nil
    ) async throws -> (Data, String) {
        let (data, http, via) = try await requestRaw(
            path: path, method: method, body: body, idempotencyKey: idempotencyKey, timeout: timeout
        )
        guard (200...299).contains(http.statusCode) else {
            let msg = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["error"] as? String
            throw TransportError.serverError(http.statusCode, msg ?? "请求失败")
        }
        return (data, via)
    }

    func requestRaw(
        path: String,
        method: String = "GET",
        body: Data? = nil,
        idempotencyKey: String? = nil,
        timeout: TimeInterval? = nil
    ) async throws -> (Data, HTTPURLResponse, String) {
        let candidates = orderedCandidates()
        guard !candidates.isEmpty else { throw TransportError.noEndpointConfigured }

        let isRead = method == "GET"
        let allowTimeoutRetry = !isRead && Self.supportsIdempotentTimeoutRetry(path)
        let effectiveKey = allowTimeoutRetry ? (idempotencyKey ?? UUID().uuidString) : idempotencyKey
        var cleanToken = token.trimmingCharacters(in: .whitespacesAndNewlines)

        var lastErr: Error?
        for (idx, item) in candidates.enumerated() {
            let effTimeout = timeout ?? ((isRead && idx == 0 && candidates.count > 1) ? 5 : 18)
            #if os(macOS)
            if cleanToken.isEmpty && EndpointConfig.isLoopbackURL(item.base),
               let fetched = await Self.fetchLoopbackPairingToken(base: item.base) {
                cleanToken = fetched
                await MainActor.run { SyncEngine.shared.adoptAutoFetchedToken(fetched) }
            }
            #endif
            guard let url = URL(string: item.base + path) else { continue }
            var req = URLRequest(url: url, timeoutInterval: effTimeout)
            req.httpMethod = method
            if !cleanToken.isEmpty { req.setValue("Bearer \(cleanToken)", forHTTPHeaderField: "Authorization") }
            if let effectiveKey { req.setValue(effectiveKey, forHTTPHeaderField: "Idempotency-Key") }
            if let body {
                req.httpBody = body
                req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            }
            do {
                let initial = try await URLSession.shared.data(for: req)
                var data = initial.0
                guard var http = initial.1 as? HTTPURLResponse else {
                    throw TransportError.unreachable("无效的服务端响应")
                }
                #if os(macOS)
                if http.statusCode == 401 && EndpointConfig.isLoopbackURL(item.base),
                   let refreshed = await Self.fetchLoopbackPairingToken(base: item.base),
                   refreshed != cleanToken {
                    cleanToken = refreshed
                    await MainActor.run { SyncEngine.shared.adoptAutoFetchedToken(refreshed) }
                    req.setValue("Bearer \(cleanToken)", forHTTPHeaderField: "Authorization")
                    let retry = try await URLSession.shared.data(for: req)
                    guard let retryHTTP = retry.1 as? HTTPURLResponse else {
                        throw TransportError.unreachable("无效的服务端响应")
                    }
                    data = retry.0; http = retryHTTP
                }
                #endif
                if http.statusCode == 401 { throw TransportError.unauthorized }
                VerifiedBaseCache.shared.record(item.base)
                return (data, http, item.label)
            } catch let urlErr as URLError {
                lastErr = urlErr
                VerifiedBaseCache.shared.invalidate(item.base)
                let safeRetry = allowTimeoutRetry && effectiveKey != nil && urlErr.code == .timedOut && idx < candidates.count - 1
                if !isRead && !Self.notSentCodes.contains(urlErr.code) && !safeRetry {
                    throw TransportError.unreachable(urlErr.localizedDescription)
                }
            } catch {
                throw error
            }
        }
        throw TransportError.unreachable(lastErr?.localizedDescription ?? "无法连接到 Mac PersonOS Hub（请确认处于同一局域网且 Mac 未休眠）")
    }

    func openStream(
        path: String,
        method: String = "GET",
        body: Data? = nil,
        idempotencyKey: String? = nil
    ) async throws -> (URLSession.AsyncBytes, URLResponse, String) {
        let candidates = orderedCandidates()
        guard !candidates.isEmpty else { throw TransportError.noEndpointConfigured }
        var cleanToken = token.trimmingCharacters(in: .whitespacesAndNewlines)

        var lastErr: Error?
        for (idx, item) in candidates.enumerated() {
            #if os(macOS)
            if cleanToken.isEmpty && EndpointConfig.isLoopbackURL(item.base),
               let fetched = await Self.fetchLoopbackPairingToken(base: item.base) {
                cleanToken = fetched
                await MainActor.run { SyncEngine.shared.adoptAutoFetchedToken(fetched) }
            }
            #endif
            let recentlyVerified = VerifiedBaseCache.shared.get(maxAge: 90) == item.base
            if idx < candidates.count - 1 && !recentlyVerified {
                if await !quickProbe(base: item.base, token: cleanToken) { continue }
                VerifiedBaseCache.shared.record(item.base)
            }
            guard let url = URL(string: item.base + path) else { continue }
            var req = URLRequest(url: url, timeoutInterval: 180)
            req.httpMethod = method
            if !cleanToken.isEmpty { req.setValue("Bearer \(cleanToken)", forHTTPHeaderField: "Authorization") }
            req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
            if let idem = idempotencyKey, !idem.isEmpty { req.setValue(idem, forHTTPHeaderField: "Idempotency-Key") }
            if let body {
                req.httpBody = body
                req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            }
            do {
                let (bytes, resp) = try await Self.streamSession.bytes(for: req)
                #if os(macOS)
                if let http = resp as? HTTPURLResponse, http.statusCode == 401, EndpointConfig.isLoopbackURL(item.base),
                   let refreshed = await Self.fetchLoopbackPairingToken(base: item.base),
                   refreshed != cleanToken {
                    cleanToken = refreshed
                    await MainActor.run { SyncEngine.shared.adoptAutoFetchedToken(refreshed) }
                    req.setValue("Bearer \(cleanToken)", forHTTPHeaderField: "Authorization")
                    let retry = try await Self.streamSession.bytes(for: req)
                    VerifiedBaseCache.shared.record(item.base)
                    return (retry.0, retry.1, item.label)
                }
                #endif
                VerifiedBaseCache.shared.record(item.base)
                return (bytes, resp, item.label)
            } catch let urlErr as URLError {
                lastErr = urlErr
                VerifiedBaseCache.shared.invalidate(item.base)
                let safeTimeoutRetry = method == "GET" || (idempotencyKey?.isEmpty == false)
                let canFailover = idx < candidates.count - 1 && (Self.notSentCodes.contains(urlErr.code) || (safeTimeoutRetry && urlErr.code == .timedOut))
                if !canFailover { throw TransportError.unreachable(urlErr.localizedDescription) }
            } catch {
                throw error
            }
        }
        throw TransportError.unreachable(lastErr?.localizedDescription ?? "无法连接到 Mac PersonOS Hub")
    }

    /// Silenty waits with short exponential backoff (0.3s -> 0.6s -> 1.2s -> 1.5s, up to `maxWaitSeconds`)
    /// until `/api/v1/ping` reports `ok == true` and `draining != true`.
    func waitForHubReady(maxWaitSeconds: TimeInterval = 15.0, previousBootID: String? = nil) async -> (ready: Bool, via: String?, ping: PingResponse?) {
        let delaysNs: [UInt64] = [300_000_000, 600_000_000, 1_200_000_000, 1_500_000_000]
        let deadline = Date().addingTimeInterval(max(1.0, maxWaitSeconds))
        var step = 0
        var sameBootStable = 0
        let prevBoot = (previousBootID ?? "").trimmingCharacters(in: .whitespacesAndNewlines)

        while Date() < deadline {
            if Task.isCancelled { return (false, nil, nil) }
            let delay = delaysNs[min(step, delaysNs.count - 1)]
            step += 1
            try? await Task.sleep(nanoseconds: delay)
            if Task.isCancelled { return (false, nil, nil) }
            do {
                let (ping, _, via): (PingResponse, Data, String) = try await get("/api/v1/ping", timeout: 4.0)
                guard ping.ok && (ping.draining != true) else {
                    sameBootStable = 0
                    continue
                }
                if !prevBoot.isEmpty, let curBoot = ping.boot_id, !curBoot.isEmpty, curBoot == prevBoot {
                    sameBootStable += 1
                    if sameBootStable < 2 { continue }
                }
                return (true, via, ping)
            } catch {
                continue
            }
        }
        return (false, nil, nil)
    }

    private func orderedCandidates() -> [(label: String, base: String)] {
        var list = config.candidateBases()
        if list.count > 1, let cached = VerifiedBaseCache.shared.get(),
           let idx = list.firstIndex(where: { $0.base == cached }), idx > 0 {
            list.insert(list.remove(at: idx), at: 0)
        }
        return list
    }

    private func quickProbe(base: String, token: String) async -> Bool {
        guard let url = URL(string: base + "/api/v1/ping") else { return false }
        var req = URLRequest(url: url, timeoutInterval: 3.5)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        return ((try? await URLSession.shared.data(for: req))?.1 is HTTPURLResponse)
    }

    #if os(macOS)
    /// Loopback-only auto-bootstrap for macOS desktop app (reads local `/api/pairing`, zero pairing friction).
    static func fetchLoopbackPairingToken(base: String) async -> String? {
        guard EndpointConfig.isLoopbackURL(base), let url = URL(string: base + "/api/pairing") else { return nil }
        var req = URLRequest(url: url, timeoutInterval: 3.5)
        req.httpMethod = "GET"
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let raw = obj["token"] as? String else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }
    #endif
}
