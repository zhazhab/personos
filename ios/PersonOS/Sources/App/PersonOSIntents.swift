#if os(iOS)
import AppIntents
import Foundation

// Siri / Shortcuts / Action Button: 「记录饮水」「记录蛋白」「记录碳水」.

struct LogWaterIntent: AppIntent {
    static var title: LocalizedStringResource = "记录饮水"
    static var description = IntentDescription("在 PersonOS 记录一次饮水，写入 Apple 健康并同步到 Mac。")
    static var openAppWhenRun = false

    @Parameter(title: "毫升", default: 300, inclusiveRange: (10, 3000)) var amount: Int
    static var parameterSummary: some ParameterSummary { Summary("记录 \(\.$amount) 毫升饮水") }

    @MainActor func perform() async throws -> some IntentResult & ProvidesDialog {
        .result(dialog: "\(await IntakeLogActions.log(kind: IntakeKind.water.rawValue, amount: Double(amount)))")
    }
}

struct LogProteinIntent: AppIntent {
    static var title: LocalizedStringResource = "记录蛋白"
    static var description = IntentDescription("在 PersonOS 记录一次蛋白质摄入，写入 Apple 健康并同步到 Mac。")
    static var openAppWhenRun = false

    @Parameter(title: "克", default: 25, inclusiveRange: (1, 200)) var amount: Int
    static var parameterSummary: some ParameterSummary { Summary("记录 \(\.$amount) 克蛋白") }

    @MainActor func perform() async throws -> some IntentResult & ProvidesDialog {
        .result(dialog: "\(await IntakeLogActions.log(kind: IntakeKind.protein.rawValue, amount: Double(amount)))")
    }
}

struct LogCarbsIntent: AppIntent {
    static var title: LocalizedStringResource = "记录碳水"
    static var description = IntentDescription("在 PersonOS 记录一次碳水摄入，写入 Apple 健康并同步到 Mac。")
    static var openAppWhenRun = false

    @Parameter(title: "克", default: 50, inclusiveRange: (1, 400)) var amount: Int
    static var parameterSummary: some ParameterSummary { Summary("记录 \(\.$amount) 克碳水") }

    @MainActor func perform() async throws -> some IntentResult & ProvidesDialog {
        .result(dialog: "\(await IntakeLogActions.log(kind: IntakeKind.carbs.rawValue, amount: Double(amount)))")
    }
}

struct PersonOSShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: LogWaterIntent(), phrases: ["用 \(.applicationName) 记录饮水", "在 \(.applicationName) 记一杯水", "Log water in \(.applicationName)"], shortTitle: "记录饮水", systemImageName: "drop.fill")
        AppShortcut(intent: LogProteinIntent(), phrases: ["用 \(.applicationName) 记录蛋白", "在 \(.applicationName) 记录蛋白质", "Log protein in \(.applicationName)"], shortTitle: "记录蛋白", systemImageName: "fork.knife")
        AppShortcut(intent: LogCarbsIntent(), phrases: ["用 \(.applicationName) 记录碳水", "在 \(.applicationName) 记录碳水化合物", "Log carbs in \(.applicationName)"], shortTitle: "记录碳水", systemImageName: "flame.fill")
    }
}
#endif
