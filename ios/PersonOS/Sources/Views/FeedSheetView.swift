import SwiftUI

/// Shared feed item row used by both `TodayTab` (compact) and `FeedSheetView` (full card).
struct FeedItemRow: View {
    @Environment(\.openURL) private var openURL
    let item: FeedItem
    var compact: Bool = false
    var onAskAI: ((String) -> Void)? = nil
    var onOpenCompany: ((String) -> Void)? = nil
    var onFeedAction: ((String, String) -> Void)? = nil

    var body: some View {
        let isSaved = item.saved == true
        VStack(alignment: .leading, spacing: compact ? 6 : 8) {
            HStack(spacing: 6) {
                StatusPill(text: item.topic_label ?? "精选", color: Self.topicColor(item.topic))
                if let co = item.matched_companies?.first, !co.isEmpty {
                    if let slug = item.company_slug, let onOpenCompany {
                        Button { onOpenCompany(slug) } label: { StatusPill(text: co, color: POSTheme.accent) }.buttonStyle(.plain)
                    } else {
                        StatusPill(text: co, color: POSTheme.accent)
                    }
                }
                Spacer()
                Text(Self.sourceAgeLine(item)).font(.caption2).foregroundStyle(.tertiary).lineLimit(1)
            }

            Button { openSafe(item.url) } label: {
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.title)
                        .font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
                        .lineLimit(compact ? 2 : nil).multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                    if let summary = item.summary, !summary.isEmpty {
                        Text(summary).font(.caption).foregroundStyle(.secondary)
                            .lineLimit(compact ? 2 : 3).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            HStack(spacing: 10) {
                actionChip(title: "原文", icon: "arrow.up.right.square", accent: true, pill: !compact) { openSafe(item.url) }
                if !compact, let disc = item.discussion_url, !disc.isEmpty {
                    actionChip(title: "讨论", icon: "bubble.left.and.bubble.right", accent: false, pill: true) { openSafe(disc) }
                }
                if let prompt = item.ai_prompt, !prompt.isEmpty, let onAskAI {
                    actionChip(title: compact ? "问 AI 精读" : "问 AI", icon: "sparkles", accent: !compact, pill: !compact) { onAskAI(prompt) }
                }
                Spacer()
                if let onFeedAction {
                    Button { POSHaptic.light(); onFeedAction(item.id, isSaved ? "unsave" : "save") } label: {
                        Image(systemName: isSaved ? "bookmark.fill" : "bookmark").font(.subheadline)
                            .foregroundStyle(isSaved ? POSTheme.accent : .secondary).frame(width: 30, height: 30)
                    }.buttonStyle(.plain).accessibilityLabel(isSaved ? "取消收藏" : "收藏")

                    Button { POSHaptic.light(); onFeedAction(item.id, "dismiss") } label: {
                        Image(systemName: "eye.slash").font(.subheadline).foregroundStyle(.tertiary).frame(width: 30, height: 30)
                    }.buttonStyle(.plain).accessibilityLabel("不看这条")
                }
            }
        }
        .padding(.vertical, compact ? 2 : 0)
    }

    private func actionChip(title: String, icon: String, accent: Bool, pill: Bool, action: @escaping () -> Void) -> some View {
        Button { POSHaptic.light(); action() } label: {
            Label(title, systemImage: icon)
                .font(.caption.weight(accent ? .semibold : .medium))
                .foregroundStyle(accent ? POSTheme.accentText : .secondary)
                .padding(.horizontal, pill ? 9 : 0).padding(.vertical, pill ? 5 : 0)
                .background(pill ? (accent && title == "原文" ? POSTheme.accent.opacity(0.12) : POSTheme.nestedSurface) : Color.clear, in: Capsule())
        }.buttonStyle(.plain)
    }

    private func openSafe(_ raw: String) {
        guard let url = URL(string: raw), let s = url.scheme?.lowercased(), s == "http" || s == "https" else { return }
        openURL(url)
    }

    static func topicColor(_ topic: String?) -> Color {
        switch topic {
        case "ai_eng": POSTheme.accent
        case "investing": POSTheme.good
        case "forums": POSTheme.caution
        case "fitness": .teal
        default: .secondary
        }
    }

    static func sourceAgeLine(_ item: FeedItem) -> String {
        let src = item.source_name ?? ""
        guard let h = item.age_hours else { return src }
        let age = h < 1 ? "刚刚" : (h < 24 ? "\(Int(h.rounded()))h前" : "\(Int((h / 24).rounded()))天前")
        return src.isEmpty ? age : "\(src) · \(age)"
    }
}

/// Full curated content push browser & source manager.
struct FeedSheetView: View {
    @Environment(SyncEngine.self) var engine
    @Environment(\.dismiss) private var dismiss

    var onAskAI: ((String) -> Void)? = nil
    var onOpenCompany: ((String) -> Void)? = nil

    @State private var selectedTopic = "all"
    @State private var showSourcesSheet = false

    private var feed: FeedDomainPayload? { engine.snapshot?.feed }

    private var filteredItems: [FeedItem] {
        guard let feed, feed.available == true else { return [] }
        if selectedTopic == "saved" { return feed.saved_items ?? [] }
        let all = feed.items ?? []
        return selectedTopic == "all" ? all : all.filter { $0.topic == selectedTopic }
    }

    var body: some View {
        POSSheet(title: "为你精选") {
            Button { POSHaptic.light(); showSourcesSheet = true } label: { Image(systemName: "dot.radiowaves.left.and.right") }
                .accessibilityLabel("管理内容源")
            Button {
                POSHaptic.light()
                Task { let (ok, msg) = await engine.refreshFeed(); POSToastCenter.shared.show(msg, style: ok ? .success : .failure) }
            } label: {
                if engine.isRefreshingFeed { ProgressView().controlSize(.small) } else { Image(systemName: "arrow.clockwise") }
            }
            .disabled(engine.isRefreshingFeed).accessibilityLabel("刷新精选内容")
        } content: {
            ScrollView {
                VStack(alignment: .leading, spacing: POSSpace.l) {
                    topicChipsBar
                    if filteredItems.isEmpty {
                        POSCard {
                            VStack(spacing: POSSpace.m) {
                                Image(systemName: "sparkles.rectangle.stack").font(.title2).foregroundStyle(.secondary)
                                Text(selectedTopic == "saved" ? "还没有收藏内容" : "当前分类暂无精选内容").font(.subheadline.weight(.semibold))
                                Text("点击右上角刷新按钮从各大公司技术博客、土豆姐分享与健身课程源拉取最新内容。")
                                    .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)
                            }.frame(maxWidth: .infinity).padding(.vertical, POSSpace.l)
                        }
                    } else {
                        LazyVStack(spacing: POSSpace.m) {
                            ForEach(filteredItems) { item in
                                POSCard {
                                    FeedItemRow(
                                        item: item,
                                        onAskAI: onAskAI.map { ask in { p in dismiss(); DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) { ask(p) } } },
                                        onOpenCompany: onOpenCompany.map { open in { slug in dismiss(); DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { open(slug) } } },
                                        onFeedAction: { id, act in
                                            Task {
                                                let (ok, msg) = await engine.performFeedAction(id: id, action: act)
                                                POSToastCenter.shared.show(msg, style: ok ? (act == "dismiss" ? .info : .success) : .failure)
                                            }
                                        }
                                    )
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
            }
            .background(POSTheme.canvas)
            .sheet(isPresented: $showSourcesSheet) { FeedSourcesSheet() }
        }
    }

    private var activeTopics: [(String, String)] {
        if let list = feed?.topics, !list.isEmpty {
            return list.map { ($0.id, $0.label) }
        }
        return [("ai_eng", "知识分享"), ("fitness", "健身")]
    }

    private var topicChipsBar: some View {
        let saved = feed?.summary?.saved_count ?? (feed?.saved_items?.count ?? 0)
        let chips: [(String, String)] = [("all", "全部")] + activeTopics + [("saved", saved > 0 ? "收藏 \(saved)" : "收藏")]
        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(chips, id: \.0) { id, label in
                    POSChip(title: label, isSelected: selectedTopic == id, compact: true) { selectedTopic = id }
                }
            }
        }
    }
}

struct FeedSourcesSheet: View {
    @Environment(SyncEngine.self) var engine
    @State private var name = ""
    @State private var url = ""
    @State private var topic = "ai_eng"
    @State private var kind = "rss"
    @State private var isSaving = false

    private var sources: [FeedSourceInfo] { engine.snapshot?.feed?.sources ?? [] }
    private var topicChoices: [(String, String)] {
        if let list = engine.snapshot?.feed?.topics, !list.isEmpty {
            return list.map { ($0.id, $0.label) }
        }
        return [("ai_eng", "知识分享"), ("fitness", "健身")]
    }

    var body: some View {
        POSSheet(title: "管理内容源") {
            Form {
                Section("添加自定义源（支持公司 Blog RSS / YouTube / X 合规 RSSHub）") {
                    TextField("源名称，如 X · @poteto", text: $name)
                    TextField("https://... (RSS / Atom / RSSHub)", text: $url)
                        .posKeyboardType(.URL).posNoAutocapitalization().autocorrectionDisabled()
                    Picker("分类", selection: $topic) {
                        ForEach(topicChoices, id: \.0) { id, lbl in
                            Text(lbl).tag(id)
                        }
                    }
                    Picker("格式", selection: $kind) {
                        Text("RSS / Atom / RSSHub").tag("rss")
                        Text("Discourse 论坛 JSON").tag("discourse_top")
                        Text("YouTube 频道 Atom").tag("youtube_atom")
                    }
                    Button(isSaving ? "保存中…" : "添加关注源") {
                        POSHaptic.light()
                        Task {
                            isSaving = true
                            let (ok, msg) = await engine.manageFeedSource(payload: [
                                "action": "add", "name": name.trimmingCharacters(in: .whitespacesAndNewlines),
                                "url": url.trimmingCharacters(in: .whitespacesAndNewlines), "topic": topic, "kind": kind,
                            ])
                            isSaving = false
                            POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
                            if ok {
                                name = ""; url = ""
                                let (refOk, refMsg) = await engine.refreshFeed()
                                if !refOk { POSToastCenter.shared.show("源已保存，但拉取失败：\(refMsg)", style: .failure) }
                            }
                        }
                    }
                    .font(.subheadline.weight(.semibold))
                    .disabled(isSaving || url.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                Section("已配置数据源（\(sources.count) 个）") {
                    ForEach(sources) { src in
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text(src.name).font(.subheadline.weight(.medium)).lineLimit(1)
                                    if let cnt = src.count, src.status == "ok" { Text("\(cnt) 条").font(.caption2.monospacedDigit()).foregroundStyle(.secondary) }
                                    else if src.status == "pending" { Text("待拉取").font(.caption2).foregroundStyle(POSTheme.accentText) }
                                    else if src.status == "error" { Text("异常").font(.caption2).foregroundStyle(POSTheme.alertText) }
                                }
                                Text(src.topic_label ?? src.topic ?? "").font(.caption2).foregroundStyle(.tertiary)
                            }
                            Spacer()
                            Toggle("", isOn: Binding(get: { src.enabled ?? true }, set: { next in
                                POSHaptic.selection()
                                Task {
                                    let (ok, msg) = await engine.manageFeedSource(payload: ["action": "toggle", "id": src.id, "enabled": next])
                                    if !ok { POSToastCenter.shared.show(msg, style: .failure) }
                                }
                            })).labelsHidden()
                        }
                        .swipeActions(edge: .trailing) {
                            if src.builtin == false {
                                Button(role: .destructive) {
                                    Task {
                                        let (ok, msg) = await engine.manageFeedSource(payload: ["action": "delete", "id": src.id])
                                        POSToastCenter.shared.show(msg, style: ok ? .info : .failure)
                                    }
                                } label: { Label("删除", systemImage: "trash") }
                            }
                        }
                    }
                }
            }
        }
    }
}
