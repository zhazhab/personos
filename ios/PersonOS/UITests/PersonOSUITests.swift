import XCTest

/// End-to-end iOS Simulator UI & geometry regression suite for PersonOS.
/// Runs against an isolated local test Hub (`scripts/ui_test_hub.py`) — zero writes to real user data.
final class PersonOSUITests: XCTestCase {
    private var app: XCUIApplication!
    private var outDir: String = ""

    override func setUpWithError() throws {
        continueAfterFailure = false
        let env = ProcessInfo.processInfo.environment
        outDir = env["PERSONOS_UI_OUT_DIR"] ?? "/tmp/personos-ios-ui-shots"
        try? FileManager.default.createDirectory(atPath: outDir, withIntermediateDirectories: true)

        app = XCUIApplication()
        if let hub = env["PERSONOS_SIM_HUB"], !hub.isEmpty {
            app.launchEnvironment["PERSONOS_SIM_HUB"] = hub
        }
        if let tok = env["PERSONOS_SIM_TOKEN"], !tok.isEmpty {
            app.launchEnvironment["PERSONOS_SIM_TOKEN"] = tok
        }
    }

    private func capture(_ name: String) {
        let shot = XCUIScreen.main.screenshot()
        let attachment = XCTAttachment(screenshot: shot)
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        if !outDir.isEmpty {
            let url = URL(fileURLWithPath: outDir).appendingPathComponent("\(name).png")
            try? shot.pngRepresentation.write(to: url)
        }
    }

    private func waitBriefly(_ seconds: TimeInterval = 0.6) {
        RunLoop.current.run(until: Date().addingTimeInterval(seconds))
    }

    /// 1. Verify Chat screen geometry (composer pinned at bottom, never floating to top),
    ///    real typing + Return key sends, streaming SSE reply + intake confirmation card rendering,
    ///    and Model Sheet + History Drawer flows.
    func test01_ChatLayoutReturnSendAndSheets() throws {
        app.launch()

        let screenH = app.frame.height
        XCTAssertGreaterThan(screenH, 500, "App window height should be valid")

        // 1. Verify bottom Persona-style Model Pill loads friendly display name (not raw ID!) and sits inside bottom composer
        let modelPill = app.buttons["chat.modelPill"].firstMatch
        XCTAssertTrue(modelPill.waitForExistence(timeout: 8), "底部输入卡内模型切换胶囊未出现")
        XCTAssertGreaterThan(
            modelPill.frame.minY,
            screenH * 0.55,
            "模型选择器应位于底部输入卡工具栏内，而非顶在导航栏！minY=\(modelPill.frame.minY), screenH=\(screenH)"
        )
        waitBriefly(0.6)
        let modelVal = (modelPill.value as? String) ?? modelPill.label
        XCTAssertTrue(
            modelVal.contains("Gemini 4 Neon"),
            "模型胶囊未展示友好可读名称: value=\(modelVal)"
        )
        XCTAssertFalse(
            modelVal.contains("gemini-4-neon-xhigh"),
            "模型胶囊不应直接裸露原始模型 ID: \(modelVal)"
        )

        // 2. Verify composer input sits strictly at bottom (catches floating-to-top safeAreaInset regressions!)
        let inputField = app.textViews["chat.input"].exists
            ? app.textViews["chat.input"].firstMatch
            : app.textFields["chat.input"].firstMatch
        XCTAssertTrue(inputField.waitForExistence(timeout: 5), "底部聊天输入框未出现")
        XCTAssertGreaterThan(
            inputField.frame.minY,
            screenH * 0.65,
            "输入框飘离底部！minY=\(inputField.frame.minY), screenH=\(screenH)"
        )
        XCTAssertLessThan(
            inputField.frame.height,
            140,
            "输入框高度异常撑大: height=\(inputField.frame.height)"
        )

        waitBriefly(0.5)
        capture("ios_01_chat_welcome")

        // 3. Tap composer, type real Chinese query, and press Return (`\n`) to verify Return-Key-Sends!
        inputField.tap()
        waitBriefly(0.4)
        let promptText = "今天训练和补给怎么安排"
        inputField.typeText(promptText + "\n")

        // 4. Assert user bubble renders visibly ABOVE the composer and streaming reply completes
        let userBubble = app.staticTexts[promptText].firstMatch
        XCTAssertTrue(userBubble.waitForExistence(timeout: 6), "回车发送失败：未在对话区出现用户消息气泡")

        let replyHeading = app.staticTexts["核心结论"].firstMatch
        XCTAssertTrue(replyHeading.waitForExistence(timeout: 10), "SSE 流式回复未在 10 秒内渲染完成")

        let intakeCard = app.staticTexts["确认记入"].firstMatch
        XCTAssertTrue(intakeCard.waitForExistence(timeout: 4), "饮食/补水确认卡片未渲染")
        let carbsItem = app.staticTexts["米饭"].firstMatch
        XCTAssertTrue(carbsItem.waitForExistence(timeout: 3), "饮食确认卡片未渲染碳水项")

        waitBriefly(0.5)
        let liveInput = app.textViews["chat.input"].exists
            ? app.textViews["chat.input"].firstMatch
            : app.textFields["chat.input"].firstMatch
        XCTAssertGreaterThan(
            liveInput.frame.minY,
            screenH * 0.65,
            "发送后输入框应保持在底部，实际 minY=\(liveInput.frame.minY)"
        )
        XCTAssertLessThanOrEqual(
            replyHeading.frame.maxY,
            liveInput.frame.minY + 4,
            "对话内容被输入框遮挡！replyMaxY=\(replyHeading.frame.maxY), inputMinY=\(liveInput.frame.minY)"
        )

        // Ensure jump-to-bottom button is hidden when already at bottom
        let jumpBtn = app.buttons["chat.jumpBottom"].firstMatch
        XCTAssertFalse(jumpBtn.exists, "已在对话最底部时不应显示回到底部按钮")

        capture("ios_02_chat_active")

        // 5. Verify Quote-Reply: open Quote Selection Sheet -> pick paragraph segment -> preview bar -> send quoted reply!
        let quoteBtn = app.buttons["chat.quoteButton"].firstMatch
        XCTAssertTrue(quoteBtn.waitForExistence(timeout: 4), "消息下方引用回复按钮未显示")
        quoteBtn.tap()
        XCTAssertTrue(app.navigationBars["选择引用片段"].waitForExistence(timeout: 4), "引用片段选择弹窗未打开")
        waitBriefly(0.4)
        capture("ios_03_quote_sheet")
        let segBtn = app.buttons["quote.segment.1"].exists
            ? app.buttons["quote.segment.1"].firstMatch
            : app.buttons["quote.segment.0"].firstMatch
        XCTAssertTrue(segBtn.waitForExistence(timeout: 3), "引用段落选项未出现")
        segBtn.tap()

        let quotePreview = app.otherElements["chat.quotePreview"].exists
            ? app.otherElements["chat.quotePreview"].firstMatch
            : app.buttons["chat.quoteClear"].firstMatch
        XCTAssertTrue(quotePreview.waitForExistence(timeout: 4), "输入框上方未出现引用预览条")
        waitBriefly(0.4)
        let quoteInput = app.textViews["chat.input"].exists
            ? app.textViews["chat.input"].firstMatch
            : app.textFields["chat.input"].firstMatch
        quoteInput.tap()
        waitBriefly(0.3)
        quoteInput.typeText("针对这段再细说下\n")
        XCTAssertTrue(app.staticTexts["针对引用片段的补充"].waitForExistence(timeout: 10), "引用回复未收到对应响应")

        // 6. Verify Mid-Run Sending (send follow-up WHILE streaming -> queue strip visible -> auto-drain finishes!)
        let slowInput = app.textViews["chat.input"].exists
            ? app.textViews["chat.input"].firstMatch
            : app.textFields["chat.input"].firstMatch
        slowInput.tap()
        waitBriefly(0.3)
        slowInput.typeText("排队测试：慢慢分析负荷\n")

        let stopBtn = app.buttons["chat.stopButton"].firstMatch
        XCTAssertTrue(stopBtn.waitForExistence(timeout: 5), "慢速任务未进入执行中状态")

        // Type and send a second message WHILE the first is still running!
        let busyInput = app.textViews["chat.input"].exists
            ? app.textViews["chat.input"].firstMatch
            : app.textFields["chat.input"].firstMatch
        busyInput.tap()
        waitBriefly(0.2)
        busyInput.typeText("执行中追加提问\n")

        let queueSteer = app.buttons["chat.queueSteer.0"].firstMatch
        XCTAssertTrue(queueSteer.waitForExistence(timeout: 5), "执行中发送未进入待发送队列条")
        waitBriefly(0.3)
        capture("ios_04_midrun_queue")

        // Wait for queued follow-up to auto-execute AND verify 2nd assistant echo + queue clear + stream end
        let queuedUserBubble = app.staticTexts["执行中追加提问"].firstMatch
        XCTAssertTrue(queuedUserBubble.waitForExistence(timeout: 14), "待发送队列消息未在上一轮结束后发出")
        let queuedReply = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "已收到「执行中追加提问」")).firstMatch
        XCTAssertTrue(queuedReply.waitForExistence(timeout: 10), "待发送队列消息未在上一轮结束后收到助手回复")
        let queueDisappeared = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: queueSteer)
        let stopDisappeared = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: stopBtn)
        XCTAssertEqual(XCTWaiter.wait(for: [queueDisappeared, stopDisappeared], timeout: 8), .completed, "第二轮完成后队列条或停止按钮未清除")
        waitBriefly(0.4)

        // 7. Verify Background Subagent Dispatch & Inspector Sheet
        let subInput = app.textViews["chat.input"].exists
            ? app.textViews["chat.input"].firstMatch
            : app.textFields["chat.input"].firstMatch
        subInput.tap()
        waitBriefly(0.3)
        subInput.typeText("派后台子任务深挖近4周训练\n")

        let subDetailBtn = app.buttons["查看详情"].firstMatch
        XCTAssertTrue(subDetailBtn.waitForExistence(timeout: 10), "主会话未渲染后台子 Agent 卡片")
        waitBriefly(0.5)
        capture("ios_05_subagent_card")
        subDetailBtn.tap()
        XCTAssertTrue(app.staticTexts["结论摘要"].waitForExistence(timeout: 10), "后台子 Agent 详情页未展示结论摘要")
        waitBriefly(0.4)
        capture("ios_06_subagent_sheet")
        app.buttons["完成"].firstMatch.tap()
        waitBriefly(0.4)

        // 8. Open Model Dropdown -> Searchable Model Sheet -> dismiss (check opaque background!)
        modelPill.tap()
        let searchAllBtn = app.buttons["搜索全部模型…"].firstMatch
        XCTAssertTrue(searchAllBtn.waitForExistence(timeout: 4), "模型下拉菜单未展开")
        searchAllBtn.tap()
        XCTAssertTrue(app.navigationBars["选择模型"].waitForExistence(timeout: 4), "全部模型搜索面板未打开")
        waitBriefly(0.4)
        capture("ios_07_model_sheet")
        app.buttons["完成"].firstMatch.tap()
        waitBriefly(0.4)

        // 9. Trigger Active Context Compaction via top-right compact button -> verify divider & insights sheet!
        let compactBtn = app.buttons["chat.compactButton"].firstMatch
        XCTAssertTrue(compactBtn.waitForExistence(timeout: 4), "右上角整理上下文按钮未找到")
        compactBtn.tap()
        let dividerText = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "开启第 2 窗口")).firstMatch
        XCTAssertTrue(dividerText.waitForExistence(timeout: 8), "整理上下文后未渲染第 2 窗口压缩分隔线")
        waitBriefly(0.4)

        let titleBtn = app.buttons["chat.titleButton"].firstMatch
        XCTAssertTrue(titleBtn.waitForExistence(timeout: 4), "顶栏主会话标题按钮未找到")
        titleBtn.tap()
        XCTAssertTrue(app.navigationBars["主会话上下文"].waitForExistence(timeout: 4), "主会话上下文统计弹窗未打开")
        XCTAssertTrue(app.buttons["insights.compactButton"].waitForExistence(timeout: 3), "主会话上下文弹窗缺少立即整理上下文按钮")
        waitBriefly(0.4)
        capture("ios_08b_insights_sheet")
        let memBtn = app.buttons["insights.memoryButton"].firstMatch
        if memBtn.waitForExistence(timeout: 2) {
            memBtn.tap()
            XCTAssertTrue(app.navigationBars["长期记忆与偏好"].waitForExistence(timeout: 4), "长期记忆与偏好弹窗未打开")
            waitBriefly(0.5)
            capture("ios_08c_memory_sheet")
            app.buttons["完成"].firstMatch.tap()
            waitBriefly(0.4)
        } else {
            app.buttons["完成"].firstMatch.tap()
            waitBriefly(0.4)
        }

        // 10. Open History Drawer -> verify single main session & archive section -> dismiss (check opaque background!)
        let historyBtn = app.buttons["chat.historyButton"].firstMatch
        XCTAssertTrue(historyBtn.waitForExistence(timeout: 4), "左上角历史对话按钮未找到")
        historyBtn.tap()
        XCTAssertTrue(app.navigationBars["对话记录"].waitForExistence(timeout: 4), "历史对话抽屉未打开")
        XCTAssertTrue(app.buttons["history.mainRow"].waitForExistence(timeout: 4), "对话记录抽屉缺少唯一主会话行")
        waitBriefly(0.4)
        capture("ios_08_history_sheet")
        app.buttons["完成"].firstMatch.tap()
    }

    /// 2. Navigate across all 4 domain tabs (对话 | 今天 | 身体 | 财务), test Finance 3-segment switcher & balance calibration sheet, and System sheet.
    func test02_AllDomainTabsAndSystemSheet() throws {
        app.launch()
        let tabBar = app.tabBars.firstMatch
        XCTAssertTrue(tabBar.waitForExistence(timeout: 8), "底部原生 TabBar 未显示")
        XCTAssertEqual(tabBar.buttons.count, 4, "主导航应瘦身为 4 个 Tab（对话 | 今天 | 身体 | 财务），实际: \(tabBar.buttons.count)")
        XCTAssertTrue(tabBar.buttons["财务"].exists, "底部 TabBar 缺少统一的「财务」Tab")
        XCTAssertFalse(tabBar.buttons["投资"].exists, "旧独立「投资」Tab 不应再出现在底栏")
        XCTAssertFalse(tabBar.buttons["账单"].exists, "旧独立「账单」Tab 不应再出现在底栏")

        // 今天
        tabBar.buttons["今天"].tap()
        XCTAssertTrue(app.navigationBars["今天"].waitForExistence(timeout: 5), "今天页未加载")
        waitBriefly(1.0)
        capture("ios_09_today")

        // 向下滚动验证「为你精选」并打开全部精选 Sheet（隔离测试源）
        let feedAllBtn = app.buttons["today.feedAllButton"].firstMatch
        for _ in 0..<6 where !feedAllBtn.isHittable {
            app.swipeUp()
            waitBriefly(0.25)
        }
        XCTAssertTrue(feedAllBtn.waitForExistence(timeout: 4), "今天页未找到为你精选入口按钮")
        feedAllBtn.tap()
        XCTAssertTrue(app.navigationBars["为你精选"].waitForExistence(timeout: 4), "为你精选 Sheet 未打开")
        waitBriefly(0.5)
        capture("ios_14_feed_sheet")
        app.buttons["完成"].firstMatch.tap()
        waitBriefly(0.3)

        // 验证今天页底部统一的「财务」概览行与「定时任务」入口行
        let financeOverviewRow = app.buttons["today.financeRow"].firstMatch
        for _ in 0..<6 where !financeOverviewRow.isHittable {
            app.swipeUp()
            waitBriefly(0.25)
        }
        XCTAssertTrue(financeOverviewRow.waitForExistence(timeout: 4), "今天页底部未找到统一「财务」概览行")

        let routinesRow = app.buttons["today.routinesRow"].firstMatch
        for _ in 0..<4 where !routinesRow.isHittable {
            app.swipeUp()
            waitBriefly(0.25)
        }
        XCTAssertTrue(routinesRow.waitForExistence(timeout: 4), "今天页未找到定时任务入口行")
        routinesRow.tap()
        XCTAssertTrue(app.navigationBars["定时任务"].waitForExistence(timeout: 5), "定时任务 Sheet 未打开")
        let planRow = app.buttons["routines.row.weekly_training_plan"].firstMatch
        XCTAssertTrue(planRow.waitForExistence(timeout: 5), "定时任务页未渲染单层任务行")
        XCTAssertTrue(app.buttons["routines.row.daily_morning_brief"].exists, "定时任务页缺少每日晨报与饮食目标行")
        XCTAssertTrue(app.buttons["routines.row.memory_dream"].exists, "定时任务页缺少每晚整理对话记忆行")
        XCTAssertTrue(app.buttons["routines.row.agent_e2e_morning"].exists, "定时任务页缺少自定义 AI 任务行")
        XCTAssertFalse(app.staticTexts["即将执行"].exists, "定时任务页不应再渲染重复的「即将执行」区块")
        let rawComLeak = app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "com.personos.")).firstMatch
        XCTAssertFalse(rawComLeak.exists, "定时任务页不应裸露 com.personos.* 标识")
        waitBriefly(0.6)
        capture("ios_15_routines")

        // 点击任意任务行打开「任务详情 Sheet」并验收核心内容与操作
        planRow.tap()
        XCTAssertTrue(app.navigationBars["任务详情"].waitForExistence(timeout: 5), "点击任务行未打开任务详情 Sheet")
        XCTAssertTrue(app.buttons["routineDetail.runButton"].waitForExistence(timeout: 4), "任务详情 Sheet 缺少立即运行按钮")
        XCTAssertTrue(app.buttons["routineDetail.reportButton"].exists, "任务详情 Sheet 缺少查看完整报告入口")
        XCTAssertTrue(app.buttons["routineDetail.editButton"].exists, "任务详情 Sheet 缺少修改排期按钮")
        waitBriefly(0.5)
        capture("ios_15b_routine_detail")
        app.buttons["routineDetail.doneButton"].firstMatch.tap()
        waitBriefly(0.4)
        app.buttons["完成"].firstMatch.tap()
        waitBriefly(0.3)

        // 身体
        tabBar.buttons["身体"].tap()
        XCTAssertTrue(app.navigationBars["身体"].waitForExistence(timeout: 5), "身体页未加载")
        waitBriefly(0.8)
        capture("ios_10_body")

        // 财务（统一 3 分段：总览 | 投资 | 收支 + 余额校准 Sheet）
        tabBar.buttons["财务"].tap()
        XCTAssertTrue(app.navigationBars["财务"].waitForExistence(timeout: 5), "财务页未加载")
        let scopePicker = app.segmentedControls["finance.scopePicker"].exists
            ? app.segmentedControls["finance.scopePicker"].firstMatch
            : app.segmentedControls.firstMatch
        XCTAssertTrue(scopePicker.waitForExistence(timeout: 5), "财务顶部三段切换控件未出现")
        XCTAssertTrue(scopePicker.buttons["总览"].exists && scopePicker.buttons["投资"].exists && scopePicker.buttons["收支"].exists, "财务三段切换缺少 总览/投资/收支")
        waitBriefly(0.8)
        capture("ios_11_finance_overview")

        // 切换到「投资」段
        scopePicker.buttons["投资"].tap()
        waitBriefly(0.8)
        capture("ios_11b_finance_investing")

        // 切换到「收支」段并验收账户快照 + 余额校准 Sheet
        scopePicker.buttons["收支"].tap()
        let acctRow = app.buttons["finance.accountRow.cmb_debit"].firstMatch
        for _ in 0..<4 where !acctRow.isHittable {
            app.swipeUp()
            waitBriefly(0.25)
        }
        XCTAssertTrue(acctRow.waitForExistence(timeout: 5), "财务收支段未找到招行储蓄卡账户快照行")
        waitBriefly(0.5)
        capture("ios_12_finance_cashflow")

        acctRow.tap()
        XCTAssertTrue(app.navigationBars["校准余额"].waitForExistence(timeout: 5), "点击账户行未弹出校准余额 Sheet")
        let balInput = app.textFields["finance.balanceInput"].firstMatch
        XCTAssertTrue(balInput.waitForExistence(timeout: 4), "校准余额 Sheet 缺少金额输入框")
        waitBriefly(0.4)
        capture("ios_12b_balance_sheet")

        balInput.tap()
        waitBriefly(0.2)
        let curVal = (balInput.value as? String) ?? ""
        let clearSeq = String(repeating: XCUIKeyboardKey.delete.rawValue, count: max(10, curVal.count + 2))
        balInput.typeText(clearSeq + "68000")
        let saveBtn = app.buttons["finance.balanceSaveButton"].firstMatch
        XCTAssertTrue(saveBtn.waitForExistence(timeout: 3), "校准余额 Sheet 缺少保存按钮")
        saveBtn.tap()
        let sheetClosed = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: app.navigationBars["校准余额"])
        XCTAssertEqual(XCTWaiter.wait(for: [sheetClosed], timeout: 8), .completed, "余额校准保存后 Sheet 未关闭")
        waitBriefly(0.5)

        // 设置 sheet
        let gearBtn = app.buttons["system.gearButton"].firstMatch
        XCTAssertTrue(gearBtn.waitForExistence(timeout: 4), "右上角设置按钮未找到")
        gearBtn.tap()
        XCTAssertTrue(app.navigationBars["设置"].waitForExistence(timeout: 4), "设置 sheet 未打开")
        XCTAssertTrue(app.switches["system.chatNotifyToggle"].waitForExistence(timeout: 4), "设置页未渲染对话完成提醒开关")
        waitBriefly(0.6)
        capture("ios_13_system")
        app.buttons["完成"].firstMatch.tap()
    }
}
