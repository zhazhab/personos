import SwiftUI

/// Structured, decision-first Company Business Card viewer.
struct CompanyResearchCardSheet: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.dismiss) private var dismiss

    let slug: String
    let fallbackCard: CompanyCard?
    var onOpenDoc: ((DocSheetRequest) -> Void)?
    var onAskAI: ((String) -> Void)?

    @State private var detail: CompanyCard?
    @State private var isLoading = true
    @State private var errorText: String?

    private var titleText: String { detail?.titleName ?? fallbackCard?.titleName ?? slug }

    var body: some View {
        POSSheet(title: titleText) {
            if let docPath = detail?.doc_path ?? fallbackCard?.doc_path {
                Button("原文") {
                    openDocAfterDismiss(DocSheetRequest(domain: "wiki", path: docPath, title: titleText, subtitle: "生意卡原文"))
                }.font(.subheadline)
            }
        } content: {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: POSSpace.l) {
                    if isLoading && detail == nil {
                        ProgressView("正在解析研究卡…").frame(maxWidth: .infinity, minHeight: 200)
                    } else if let d = detail {
                        verdictHeaderCard(d)
                        if let pb = d.payback { paybackCard(pb, docPath: d.payback_doc_path, title: d.titleName) }
                        if let tr = d.triggers, !((tr.premise ?? []).isEmpty && (tr.falsification ?? []).isEmpty) { triggersSection(tr) }
                        if let rows = d.exclusion_rows, !rows.isEmpty { exclusionSection(rows) }
                        if let bear = d.bear_case, !bear.isEmpty { bearCaseSection(bear) }
                        deepDiveDisclosures(d)
                        actionsFooter(d)
                    } else {
                        POSEmptyState(title: "暂时无法解析研究卡", systemImage: "doc.text.magnifyingglass", message: errorText ?? "可先查看原始生意卡文档。")
                    }
                }
                .padding(.horizontal, POSSpace.l).padding(.top, POSSpace.s).padding(.bottom, POSSpace.xxxl)
            }
            .background(POSTheme.canvas)
            .task {
                isLoading = true
                let res = await engine.fetchCompanyDetail(slug: slug)
                detail = res.detail; errorText = res.error; isLoading = false
            }
        }
    }

    private func openDocAfterDismiss(_ req: DocSheetRequest) {
        dismiss()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { onOpenDoc?(req) }
    }

    private func verdictHeaderCard(_ d: CompanyCard) -> some View {
        let vColor: Color = switch d.verdict {
        case "good_business": POSTheme.good
        case "not_good_business", "bad_business": POSTheme.alert
        default: POSTheme.caution
        }
        return POSCard {
            VStack(alignment: .leading, spacing: POSSpace.m) {
                HStack(spacing: 8) {
                    Text(d.verdict_label ?? "未定").font(.subheadline.weight(.bold))
                        .padding(.horizontal, 10).padding(.vertical, 4)
                        .background(vColor.opacity(0.18), in: Capsule()).foregroundStyle(vColor)
                    if d.is_held == true { StatusPill(text: "当前持仓", color: POSTheme.accent) }
                    if let st = d.verdict_status_label, !st.isEmpty {
                        StatusPill(text: st, color: d.verdict_status == "draft" ? POSTheme.caution : POSTheme.good)
                    }
                    if let sec = d.sector, !sec.isEmpty { StatusPill(text: sec, color: .secondary) }
                    Spacer()
                    if let days = d.days_to_review { POSToneLabel(tone: POSFormat.tone(forDaysLeft: days), text: POSFormat.daysLeft(days)) }
                }
                if let one = d.one_liner, !one.isEmpty {
                    Text(one).font(.subheadline).lineSpacing(3).fixedSize(horizontal: false, vertical: true)
                }
                POSDivider()
                HStack(spacing: POSSpace.m) {
                    if let excl = d.exclusion_label, !excl.isEmpty {
                        let pass = d.exclusion_result == "pass"
                        let watch = d.exclusion_result == "watch" || d.exclusion_result == "insufficient_history"
                        Label(excl, systemImage: pass ? "checkmark.shield.fill" : "exclamationmark.shield.fill")
                            .font(.caption.weight(.medium)).foregroundStyle(pass ? POSTheme.goodText : (watch ? POSTheme.cautionText : POSTheme.alertText))
                    }
                    if let integ = d.integrity_label, !integ.isEmpty {
                        let veto = d.integrity_flag == "veto" || d.integrity_flag == "fail"
                        let alert = d.integrity_is_alert == true || veto || d.integrity_flag == "concern"
                        Label(integ, systemImage: alert ? "exclamationmark.triangle.fill" : "checkmark.circle")
                            .font(.caption.weight(.medium)).foregroundStyle(veto ? POSTheme.alertText : (alert ? POSTheme.cautionText : .secondary))
                    }
                    Spacer()
                    if let thru = d.data_through, !thru.isEmpty {
                        Text("截至 \(thru)").font(.caption2.monospacedDigit()).foregroundStyle(.tertiary)
                    }
                }
            }
        }
    }

    private func paybackCard(_ pb: CompanyPaybackSummary, docPath: String?, title: String) -> some View {
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("回本卡关键底牌") {
                if let docPath {
                    Button("看回本卡") {
                        openDocAfterDismiss(DocSheetRequest(domain: "wiki", path: docPath, title: "\(title) · 回本卡", subtitle: "Owner Payback"))
                    }.font(.caption.weight(.semibold)).foregroundStyle(POSTheme.accentText)
                }
            }
            POSCard {
                POSMetricGrid(columns: 3) {
                    POSStatTile(label: "中性股东现金", value: pb.neutral_cash_range ?? "—", tint: POSTheme.accent)
                    POSStatTile(label: "压力端现金", value: pb.stress_cash_range ?? "—", tint: POSTheme.caution)
                    POSStatTile(label: "10年增速假设", value: pb.growth_10y_range ?? "—", tint: POSTheme.good)
                }
            }
        }
    }

    private func triggersSection(_ tr: CompanyTriggersBlock) -> some View {
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("核心跟踪与证伪线") { Text("什么证据会改判").font(.caption).foregroundStyle(.secondary) }
            if let premise = tr.premise, !premise.isEmpty {
                triggerCard("前提破位线（当下假设破了立刻复核）", icon: "bolt.trianglebadge.exclamationmark.fill", items: premise, accent: POSTheme.alert, textAccent: POSTheme.alertText)
            }
            if let fals = tr.falsification, !fals.isEmpty {
                triggerCard("终局证伪线（中长期结果验收）", icon: "scope", items: fals, accent: POSTheme.caution, textAccent: POSTheme.cautionText)
            }
        }
    }

    private func triggerCard(_ title: String, icon: String, items: [CompanyTriggerItem], accent: Color, textAccent: Color) -> some View {
        POSCard {
            VStack(alignment: .leading, spacing: POSSpace.m) {
                Label(title, systemImage: icon).font(.caption.weight(.bold)).foregroundStyle(textAccent)
                ForEach(Array(items.enumerated()), id: \.element.id) { idx, item in
                    VStack(alignment: .leading, spacing: 5) {
                        Text(item.title).font(.subheadline.weight(.semibold))
                        Text(item.detail).font(.caption).foregroundStyle(.secondary).lineSpacing(2).fixedSize(horizontal: false, vertical: true)
                        if let reading = item.latest_reading, !reading.isEmpty {
                            HStack(alignment: .top, spacing: 6) {
                                Text("最新读数").font(.caption2.weight(.bold)).foregroundStyle(accent)
                                    .padding(.horizontal, 6).padding(.vertical, 2).background(accent.opacity(0.14), in: Capsule())
                                Text(reading).font(.caption).fixedSize(horizontal: false, vertical: true)
                            }.padding(.top, 2)
                        }
                    }
                    if idx < items.count - 1 { POSDivider() }
                }
            }
        }
    }

    private func exclusionSection(_ rows: [CompanyExclusionRow]) -> some View {
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("排除线体检（十年底子）")
            POSDividedCardList(items: rows, leadingInset: 48) { r in
                let isPass = r.status == "pass", isFail = r.status == "fail"
                HStack(alignment: .top, spacing: POSSpace.m) {
                    Image(systemName: isFail ? "xmark.circle.fill" : (isPass ? "checkmark.circle.fill" : "exclamationmark.circle.fill"))
                        .foregroundStyle(isFail ? POSTheme.alert : (isPass ? POSTheme.good : POSTheme.caution)).font(.body).padding(.top, 2)
                    VStack(alignment: .leading, spacing: 3) {
                        HStack {
                            Text(r.name).font(.subheadline.weight(.semibold))
                            Spacer()
                            Text(r.verdict).font(.caption.weight(.semibold))
                                .foregroundStyle(isFail ? POSTheme.alertText : (isPass ? POSTheme.goodText : POSTheme.cautionText))
                        }
                        Text("十年：\(r.ten_year)").font(.caption.monospacedDigit()).fixedSize(horizontal: false, vertical: true)
                        if !r.recent.isEmpty && r.recent != "—" {
                            Text("近期：\(r.recent)").font(.caption2.monospacedDigit()).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
                .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
            }
        }
    }

    private func bearCaseSection(_ bear: String) -> some View {
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("最强反方（Bear Case）")
            POSCard {
                HStack(alignment: .top, spacing: POSSpace.s) {
                    RoundedRectangle(cornerRadius: 2).fill(POSTheme.alert).frame(width: 3)
                    Text(bear).font(.footnote).lineSpacing(3).fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    private func deepDiveDisclosures(_ d: CompanyCard) -> some View {
        VStack(alignment: .leading, spacing: POSSpace.s) {
            POSSectionHeader("深度拆解（按需展开）")
            POSCard {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    if let biz = d.business_breakdown, !biz.isEmpty {
                        POSDisclosureBlock("业务拆解与苦生意反证") {
                            VStack(alignment: .leading, spacing: 10) {
                                ForEach(biz) { bulletBlock($0) }
                                if let bad = d.bad_business_check, !bad.isEmpty { POSDivider(); ForEach(bad) { bulletBlock($0) } }
                            }
                        }
                    }
                    if let qs = d.five_questions, !qs.isEmpty {
                        POSDivider()
                        POSDisclosureBlock("五个核心问题（护城河 / 定价 / 现金）") {
                            VStack(alignment: .leading, spacing: 12) {
                                ForEach(qs) { q in
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text("\(q.index). \(q.question)").font(.footnote.weight(.bold))
                                        Text(q.answer).font(.caption).foregroundStyle(.secondary).lineSpacing(2).fixedSize(horizontal: false, vertical: true)
                                    }
                                }
                            }
                        }
                    }
                    if let cont = d.contradictions, !cont.isEmpty {
                        POSDivider()
                        POSDisclosureBlock("数字和故事矛盾吗") { VStack(alignment: .leading, spacing: 10) { ForEach(cont) { bulletBlock($0) } } }
                    }
                    if !(d.management_summary ?? "").isEmpty || !(d.management_points ?? []).isEmpty {
                        POSDivider()
                        POSDisclosureBlock("管理层与股东") {
                            VStack(alignment: .leading, spacing: 10) {
                                if let sum = d.management_summary, !sum.isEmpty {
                                    Text(sum).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                                }
                                ForEach(d.management_points ?? []) { bulletBlock($0) }
                            }
                        }
                    }
                }
            }
        }
    }

    private func bulletBlock(_ b: CompanyBulletPoint) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            if !b.title.isEmpty { Text(b.title).font(.caption.weight(.bold)) }
            Text(b.detail).font(.caption).foregroundStyle(.secondary).lineSpacing(2).fixedSize(horizontal: false, vertical: true)
        }
    }

    private func actionsFooter(_ d: CompanyCard) -> some View {
        VStack(spacing: POSSpace.s) {
            if let onAskAI {
                POSTintedPillButton(title: "带这张卡问 AI 复核", systemImage: "sparkles", tint: POSTheme.accent, prominent: true) {
                    let prompt = "请对照 \(d.titleName) 的生意卡前提破位线和终局证伪线，帮我复核最新公开进展、核心风险和下一步观察重点。"
                    dismiss(); DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { onAskAI(prompt) }
                }
            }
            POSTintedPillButton(title: "加入复核提醒", systemImage: "bell.badge.plus", tint: POSTheme.caution) {
                Task {
                    let (_, msg) = await EventKitManager.shared.addReminder(title: "复核 \(d.titleName) 生意卡", dueDateISO: d.next_review, notes: d.one_liner)
                    POSToastCenter.shared.show(msg, style: .info)
                }
            }
        }
    }
}
