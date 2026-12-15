import Foundation

/// `personos://` deep links shared by the widget (builds them) and the app (opens them).
enum PersonOSRoute: Equatable, Sendable {
    case today
    case body(scope: String?)
    case finance(scope: String?)
    case routines
    case system
    case chat
    case logIntake(kind: String, amount: Double)

    static let scheme = "personos"

    static let bodyScopeAliases: [String: String] = [
        "vitals": "vitals", "trends": "vitals", "趋势": "vitals",
        "cycling": "cycling", "骑行": "cycling",
        "strength": "strength", "力量": "strength",
        "schedule": "schedule", "课表": "schedule",
    ]

    static let financeScopeAliases: [String: String] = [
        "overview": "overview", "总览": "overview",
        "investing": "investing", "portfolio": "investing", "投资": "investing",
        "cashflow": "cashflow", "bills": "cashflow", "收支": "cashflow", "账单": "cashflow",
    ]

    init?(url: URL) {
        guard url.scheme?.lowercased() == Self.scheme else { return nil }
        let host = (url.host ?? "").lowercased()
        let firstPath = url.pathComponents.first(where: { $0 != "/" })?.removingPercentEncoding
        switch host {
        case "", "today", "pulse": self = .today
        case "body":
            let scope = firstPath.flatMap { Self.bodyScopeAliases[$0.lowercased()] ?? Self.bodyScopeAliases[$0] }
            self = .body(scope: scope)
        case "finance":
            let scope = firstPath.flatMap { Self.financeScopeAliases[$0.lowercased()] ?? Self.financeScopeAliases[$0] }
            self = .finance(scope: scope)
        case "investing", "portfolio": self = .finance(scope: "investing")
        case "cashflow": self = .finance(scope: "cashflow")
        case "routines": self = .routines
        case "system": self = .system
        case "chat", "agent": self = .chat
        case "log":
            let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
            let rawKind = items.first(where: { $0.name == "kind" })?.value ?? ""
            let amount = items.first(where: { $0.name == "amount" })?.value.flatMap(Double.init) ?? 0
            guard let kind = IntakeKind(rawValue: rawKind), kind.allowsDeepLink, kind.validRange.contains(amount) else { return nil }
            self = .logIntake(kind: kind.rawValue, amount: amount)
        default: self = .today
        }
    }

    var url: URL {
        var comps = URLComponents()
        comps.scheme = Self.scheme
        switch self {
        case .today: comps.host = "today"
        case .body(let scope):
            comps.host = "body"
            if let scope { comps.path = "/" + scope }
        case .finance(let scope):
            comps.host = "finance"
            if let scope { comps.path = "/" + scope }
        case .routines: comps.host = "routines"
        case .system: comps.host = "system"
        case .chat: comps.host = "chat"
        case .logIntake(let kind, let amount):
            comps.host = "log"
            comps.queryItems = [
                URLQueryItem(name: "kind", value: kind),
                URLQueryItem(name: "amount", value: String(Int(amount.rounded()))),
            ]
        }
        return comps.url ?? URL(string: "personos://today")!
    }
}
