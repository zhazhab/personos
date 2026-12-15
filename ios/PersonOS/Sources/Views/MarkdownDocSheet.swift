import SwiftUI
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif

/// Native Apple-Books-style Markdown reader for PersonOS documents with offline cache support.
struct MarkdownDocSheet: View {
    @Environment(SyncEngine.self) var engine
    let request: DocSheetRequest

    @State private var markdownText = ""
    @State private var isLoading = true
    @State private var fromCache = false
    @State private var errorMsg: String?
    @State private var pendingConfirm: RoutineDraftConfirmPrompt?

    private var matchedRoutineDraft: (routine: RoutineBrief, run: RoutineRunBrief)? {
        guard request.domain == "routines" else { return nil }
        for r in engine.snapshot?.routines?.routines ?? [] {
            guard r.id != "memory_dream", let run = r.latest_run, run.doc_path == request.path else { continue }
            if (run.awaiting_confirmation == true && run.status == "ok") || run.confirmed_at != nil {
                return (r, run)
            }
        }
        return nil
    }

    var body: some View {
        POSSheet(title: request.title) {
            ScrollView {
                VStack(alignment: .leading, spacing: POSSpace.m) {
                    HStack {
                        if !request.subtitle.isEmpty {
                            Text(request.subtitle).font(.footnote).foregroundStyle(.secondary)
                        }
                        Spacer()
                        if fromCache { POSToneLabel(tone: .caution, text: "离线缓存") }
                    }
                    if isLoading {
                        ProgressView().frame(maxWidth: .infinity, alignment: .center).padding(.top, 56)
                    } else if let err = errorMsg {
                        POSEmptyState(title: "文档暂时打不开", systemImage: "doc.text", message: err)
                    } else {
                        MarkdownBlocksView(markdown: markdownText)
                    }
                }
                .padding(.horizontal, POSSpace.xl).padding(.vertical, POSSpace.l)
            }
            .background(POSTheme.documentSurface)
            .safeAreaInset(edge: .bottom, spacing: 0) {
                if let match = matchedRoutineDraft {
                    draftActionBar(routine: match.routine, run: match.run)
                }
            }
            .task {
                isLoading = true
                let res = await engine.fetchDocument(domain: request.domain, path: request.path)
                markdownText = res.doc?.markdown ?? ""; fromCache = res.fromCache; errorMsg = res.error; isLoading = false
            }
            .alert(
                pendingConfirm?.title ?? "",
                isPresented: Binding(get: { pendingConfirm != nil }, set: { if !$0 { pendingConfirm = nil } }),
                presenting: pendingConfirm
            ) { prompt in
                Button("取消", role: .cancel) { pendingConfirm = nil }
                Button(prompt.buttonTitle, role: prompt.isDestructive ? .destructive : nil) {
                    Task {
                        let (ok, msg) = await engine.confirmRoutineDraft(
                            routineId: prompt.routineId, runId: prompt.runId, action: prompt.action
                        )
                        POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
                    }
                }
            } message: { prompt in
                Text(prompt.message)
            }
        }
    }

    @ViewBuilder
    private func draftActionBar(routine: RoutineBrief, run: RoutineRunBrief) -> some View {
        let conf = run.confirmation
        let isBlocked = conf?.proposal_status == "blocked"
        let isConfirming = engine.confirmingRoutineId == routine.id
        VStack(spacing: 0) {
            POSDivider()
            if run.awaiting_confirmation == true && run.status == "ok" {
                VStack(alignment: .leading, spacing: POSSpace.s) {
                    if let note = conf?.status_note, !note.isEmpty {
                        Text(note)
                            .font(.caption)
                            .foregroundStyle(isBlocked ? POSTheme.alertText : .secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    HStack(spacing: POSSpace.s) {
                        Button {
                            POSHaptic.light()
                            if conf?.has_xunji_changes == true {
                                pendingConfirm = .forConfirm(routineId: routine.id, runId: run.run_id, confirmation: conf)
                            } else {
                                Task {
                                    let (ok, msg) = await engine.confirmRoutineDraft(routineId: routine.id, runId: run.run_id, action: "confirm")
                                    POSToastCenter.shared.show(msg, style: ok ? .success : .failure)
                                }
                            }
                        } label: {
                            HStack(spacing: 6) {
                                if isConfirming { ProgressView().controlSize(.mini).tint(.white) }
                                else { Image(systemName: "checkmark.circle.fill").font(.subheadline) }
                                Text(isConfirming ? "确认中…" : (conf?.action_label ?? "确认计划"))
                                    .font(.subheadline.weight(.semibold))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 10)
                            .foregroundStyle(.white)
                            .background(isBlocked ? Color.gray : POSTheme.accent, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        }
                        .buttonStyle(.plain)
                        .disabled(isBlocked || engine.confirmingRoutineId != nil)

                        Button {
                            POSHaptic.light()
                            pendingConfirm = .forDismiss(routineId: routine.id, runId: run.run_id)
                        } label: {
                            Text("忽略")
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 14).padding(.vertical, 10)
                                .background(POSTheme.fill, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        }
                        .buttonStyle(.plain)
                        .disabled(engine.confirmingRoutineId != nil)
                    }
                }
                .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
            } else if run.confirmed_at != nil {
                let dismissed = run.confirmation_status == "dismissed"
                HStack(spacing: 8) {
                    Image(systemName: dismissed ? "minus.circle.fill" : "checkmark.seal.fill")
                        .foregroundStyle(dismissed ? Color.secondary : POSTheme.good)
                    Text(run.confirmation_note ?? (dismissed ? "已忽略本次草稿" : "已确认"))
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(.primary)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
            }
        }
        .background(POSTheme.cardSurface)
    }
}

// MARK: - Bounded Markdown Parse & Inline AttributedString Cache

final class MarkdownRenderCache: @unchecked Sendable {
    static let shared = MarkdownRenderCache()

    private final class Box<T> { let value: T; init(_ v: T) { value = v } }

    private let inlineCache: NSCache<NSString, Box<AttributedString>> = {
        let c = NSCache<NSString, Box<AttributedString>>(); c.countLimit = 800; return c
    }()
    private let blocksCache: NSCache<NSString, Box<[MarkdownBlock]>> = {
        let c = NSCache<NSString, Box<[MarkdownBlock]>>(); c.countLimit = 160; return c
    }()

    private static let localFileLinkRegex = try? NSRegularExpression(pattern: #"\[([^\]]+)\]\(file:///[^)]+\)"#)
    private static let orderedItemRegex = try? NSRegularExpression(pattern: #"^(\d+\.)\s+(.+)$"#)

    static func stripLocalFileLinks(_ raw: String) -> String {
        guard raw.contains("file:///"), let re = localFileLinkRegex else { return raw }
        return re.stringByReplacingMatches(in: raw, range: NSRange(raw.startIndex..<raw.endIndex, in: raw), withTemplate: "`$1`")
    }

    func inline(_ raw: String) -> AttributedString {
        guard !raw.isEmpty else { return AttributedString() }
        if !raw.contains("*") && !raw.contains("`") && !raw.contains("[") && !raw.contains("_") && !raw.contains("~") && !raw.contains("http") {
            return AttributedString(raw)
        }
        let key = raw as NSString
        if let hit = inlineCache.object(forKey: key) { return hit.value }
        let cleaned = Self.stripLocalFileLinks(raw)
        let parsed = (try? AttributedString(markdown: cleaned, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(cleaned)
        if raw.count <= 2400 { inlineCache.setObject(Box(parsed), forKey: key) }
        return parsed
    }

    func blocks(for markdown: String, cacheResult: Bool = true) -> [MarkdownBlock] {
        guard !markdown.isEmpty else { return [] }
        guard cacheResult else { return Self.parseBlocks(markdown) }
        let key = cacheKey(for: markdown)
        if let hit = blocksCache.object(forKey: key) { return hit.value }
        let parsed = Self.parseBlocks(markdown)
        blocksCache.setObject(Box(parsed), forKey: key)
        return parsed
    }

    private func cacheKey(for text: String) -> NSString {
        var h: UInt64 = 14695981039346656037
        for b in text.utf8 { h ^= UInt64(b); h &*= 1099511628211 }
        return "\(text.utf8.count):\(h)" as NSString
    }

    static func parseBlocks(_ markdown: String, startID: Int = 0) -> [MarkdownBlock] {
        var out: [MarkdownBlock] = []
        var idx = startID, inCode = false, codeLang = ""
        var codeBuf: [String] = [], paraBuf: [String] = [], tableBuf: [String] = []

        func flushPara() {
            guard !paraBuf.isEmpty else { return }
            out.append(.paragraph(id: idx, text: paraBuf.joined(separator: "\n")))
            idx += 1; paraBuf.removeAll(keepingCapacity: true)
        }

        func flushTable() {
            guard !tableBuf.isEmpty else { return }
            defer { tableBuf.removeAll(keepingCapacity: true) }
            let rows: [[String]] = tableBuf.compactMap { row in
                var s = row.trimmingCharacters(in: .whitespaces)
                if s.hasPrefix("|") { s.removeFirst() }
                if s.hasSuffix("|") { s.removeLast() }
                let cols = s.components(separatedBy: "|").map { $0.trimmingCharacters(in: .whitespaces) }
                return cols.isEmpty ? nil : cols
            }
            guard rows.count >= 2 else { out.append(.paragraph(id: idx, text: tableBuf.joined(separator: "\n"))); idx += 1; return }
            let isSep = rows[1].allSatisfy { !$0.isEmpty && $0.replacingOccurrences(of: "-", with: "").replacingOccurrences(of: ":", with: "").isEmpty }
            out.append(.table(id: idx, headers: rows[0], rows: Array(rows.dropFirst(isSep ? 2 : 1))))
            idx += 1
        }

        for line in markdown.components(separatedBy: .newlines) {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("```") {
                flushPara(); flushTable()
                if inCode {
                    out.append(.code(id: idx, language: codeLang, text: codeBuf.joined(separator: "\n")))
                    idx += 1; codeBuf.removeAll(keepingCapacity: true); codeLang = ""; inCode = false
                } else {
                    codeLang = String(t.dropFirst(3)).trimmingCharacters(in: .whitespaces); inCode = true
                }
                continue
            }
            if inCode { codeBuf.append(line); continue }
            if t.hasPrefix("|") && t.filter({ $0 == "|" }).count >= 2 { flushPara(); tableBuf.append(t); continue }
            else if !tableBuf.isEmpty { flushTable() }
            if t.isEmpty { flushPara(); continue }
            if t == "---" || t == "***" || t == "___" { flushPara(); out.append(.rule(id: idx)); idx += 1; continue }

            if t.hasPrefix("#### ") { flushPara(); out.append(.heading(id: idx, level: 3, text: String(t.dropFirst(5)))); idx += 1 }
            else if t.hasPrefix("### ") { flushPara(); out.append(.heading(id: idx, level: 3, text: String(t.dropFirst(4)))); idx += 1 }
            else if t.hasPrefix("## ") { flushPara(); out.append(.heading(id: idx, level: 2, text: String(t.dropFirst(3)))); idx += 1 }
            else if t.hasPrefix("# ") { flushPara(); out.append(.heading(id: idx, level: 1, text: String(t.dropFirst(2)))); idx += 1 }
            else if t.hasPrefix("> ") { flushPara(); out.append(.quote(id: idx, text: String(t.dropFirst(2)))); idx += 1 }
            else if t.hasPrefix("- ") || t.hasPrefix("* ") { flushPara(); out.append(.bullet(id: idx, marker: "•", text: String(t.dropFirst(2)))); idx += 1 }
            else if let re = orderedItemRegex,
                    let m = re.firstMatch(in: t, range: NSRange(t.startIndex..<t.endIndex, in: t)),
                    let r1 = Range(m.range(at: 1), in: t), let r2 = Range(m.range(at: 2), in: t) {
                flushPara(); out.append(.bullet(id: idx, marker: String(t[r1]), text: String(t[r2]))); idx += 1
            } else { paraBuf.append(t) }
        }
        flushPara(); flushTable()
        if inCode && !codeBuf.isEmpty { out.append(.code(id: idx, language: codeLang, text: codeBuf.joined(separator: "\n"))) }
        return out
    }
}

enum MarkdownBlock: Identifiable, Equatable {
    case heading(id: Int, level: Int, text: String)
    case code(id: Int, language: String, text: String)
    case quote(id: Int, text: String)
    case bullet(id: Int, marker: String, text: String)
    case table(id: Int, headers: [String], rows: [[String]])
    case rule(id: Int)
    case paragraph(id: Int, text: String)

    var id: Int {
        switch self {
        case .heading(let id, _, _), .code(let id, _, _), .quote(let id, _),
             .bullet(let id, _, _), .table(let id, _, _), .rule(let id), .paragraph(let id, _): id
        }
    }

    var quotableText: String? {
        switch self {
        case .heading(_, _, let t), .code(_, _, let t), .quote(_, let t), .bullet(_, _, let t), .paragraph(_, let t):
            let s = t.trimmingCharacters(in: .whitespacesAndNewlines)
            return s.isEmpty ? nil : s
        case .table(_, let h, let rows):
            let joined = ([h] + rows).map { $0.joined(separator: " | ") }.joined(separator: "\n")
            return joined.isEmpty ? nil : joined
        case .rule: return nil
        }
    }
}

struct MarkdownBlocksView: View, Equatable {
    let markdown: String
    var chatReadingScale: Bool = true
    var onQuoteSelection: ((String) -> Void)? = nil

    static func == (lhs: MarkdownBlocksView, rhs: MarkdownBlocksView) -> Bool {
        lhs.markdown == rhs.markdown && lhs.chatReadingScale == rhs.chatReadingScale
    }

    static func extractQuoteSegments(from markdown: String) -> [String] {
        MarkdownRenderCache.shared.blocks(for: markdown).compactMap(\.quotableText)
    }

    var body: some View {
        let blocks = MarkdownRenderCache.shared.blocks(for: markdown, cacheResult: true)
        if blocks.count > 16 {
            LazyVStack(alignment: .leading, spacing: 11) { blockRows(blocks) }
        } else {
            VStack(alignment: .leading, spacing: 11) { blockRows(blocks) }
        }
    }

    private func blockRows(_ blocks: [MarkdownBlock]) -> some View {
        ForEach(blocks) { block in
            MarkdownSingleBlockView(block: block, chatReadingScale: chatReadingScale, onQuoteSelection: onQuoteSelection).equatable()
        }
    }
}

struct MarkdownSingleBlockView: View, Equatable {
    let block: MarkdownBlock
    let chatReadingScale: Bool
    let onQuoteSelection: ((String) -> Void)?

    static func == (lhs: MarkdownSingleBlockView, rhs: MarkdownSingleBlockView) -> Bool {
        lhs.block == rhs.block && lhs.chatReadingScale == rhs.chatReadingScale
    }

    private var baseFont: Font { chatReadingScale ? .body : .subheadline }

    var body: some View {
        switch block {
        case .heading(_, let level, let text):
            Text(MarkdownRenderCache.shared.inline(text))
                .font(level == 1 ? .title3.bold() : level == 2 ? .headline : .subheadline.weight(.semibold))
                .foregroundStyle(.primary).padding(.top, level == 1 ? 8 : 5).textSelection(.enabled)
        case .code(_, let language, let text):
            MarkdownCodeCard(language: language, code: text, onQuote: onQuoteSelection)
        case .quote(_, let text):
            HStack(alignment: .top, spacing: 10) {
                RoundedRectangle(cornerRadius: 2).fill(POSTheme.accent.opacity(0.65)).frame(width: 3)
                Text(MarkdownRenderCache.shared.inline(text)).font(.subheadline).foregroundStyle(.secondary)
                    .lineSpacing(3).fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }.padding(.vertical, 2)
        case .bullet(_, let marker, let text):
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(marker).font(marker == "•" ? baseFont : .subheadline.monospacedDigit().weight(.medium)).foregroundStyle(.secondary)
                Text(MarkdownRenderCache.shared.inline(text)).font(baseFont).lineSpacing(4)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }
        case .table(_, let headers, let rows):
            MarkdownTableCard(headers: headers, rows: rows) { MarkdownRenderCache.shared.inline($0) }
        case .rule:
            POSDivider().padding(.vertical, 4)
        case .paragraph(_, let text):
            Text(MarkdownRenderCache.shared.inline(text)).font(baseFont).lineSpacing(5)
                .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
        }
    }
}

private struct MarkdownCodeCard: View {
    let language, code: String
    var onQuote: ((String) -> Void)? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                Text(language.isEmpty ? "code" : language).font(.caption2.monospaced()).foregroundStyle(.secondary)
                Spacer()
                if let onQuote {
                    Button { onQuote(code) } label: {
                        Label("引用", systemImage: "quote.opening").font(.caption2.weight(.medium)).foregroundStyle(.secondary)
                            .padding(.vertical, 4).padding(.horizontal, 6).contentShape(Rectangle())
                    }.buttonStyle(.plain)
                }
                POSCopyButton(text: code, showLabel: true)
            }
            .padding(.horizontal, 12).padding(.top, 8).padding(.bottom, 4)

            ScrollView(.horizontal, showsIndicators: false) {
                Text(code).font(.system(.footnote, design: .monospaced)).textSelection(.enabled)
                    .padding(.horizontal, 12).padding(.bottom, 10)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(POSTheme.nestedSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

/// Scrollable character-range selectable text view with "引用回复" menu for QuoteSelectionSheet.
#if os(iOS)
struct SelectableQuoteTextView: UIViewRepresentable {
    let attributedText: NSAttributedString
    let onQuote: (String) -> Void
    var onSelectionChange: ((String) -> Void)? = nil

    func makeCoordinator() -> Coordinator { Coordinator(onQuote: onQuote, onSelectionChange: onSelectionChange) }

    func makeUIView(context: Context) -> UITextView {
        let tv = UITextView()
        tv.isEditable = false; tv.isSelectable = true; tv.isScrollEnabled = true
        tv.backgroundColor = .clear
        tv.textContainerInset = UIEdgeInsets(top: 12, left: 12, bottom: 12, right: 12)
        tv.textContainer.lineFragmentPadding = 0
        tv.adjustsFontForContentSizeCategory = true
        tv.dataDetectorTypes = []
        tv.delegate = context.coordinator
        tv.attributedText = attributedText
        return tv
    }

    func updateUIView(_ uiView: UITextView, context: Context) {
        context.coordinator.onQuote = onQuote; context.coordinator.onSelectionChange = onSelectionChange
        if !uiView.attributedText.isEqual(to: attributedText) {
            let prev = uiView.selectedRange
            uiView.attributedText = attributedText
            if prev.location + prev.length <= attributedText.length { uiView.selectedRange = prev }
        }
    }

    final class Coordinator: NSObject, UITextViewDelegate {
        var onQuote: (String) -> Void
        var onSelectionChange: ((String) -> Void)?
        init(onQuote: @escaping (String) -> Void, onSelectionChange: ((String) -> Void)?) {
            self.onQuote = onQuote; self.onSelectionChange = onSelectionChange
        }

        func textViewDidChangeSelection(_ textView: UITextView) {
            guard let onSelectionChange else { return }
            let r = textView.selectedRange
            guard r.length > 0, let ns = textView.attributedText?.string as NSString?, r.location + r.length <= ns.length else {
                onSelectionChange(""); return
            }
            onSelectionChange(ns.substring(with: r).trimmingCharacters(in: .whitespacesAndNewlines))
        }

        func textView(_ textView: UITextView, editMenuForTextIn range: NSRange, suggestedActions: [UIMenuElement]) -> UIMenu? {
            guard range.length > 0, let ns = textView.attributedText?.string as NSString?, range.location + range.length <= ns.length else {
                return UIMenu(children: suggestedActions)
            }
            let selected = ns.substring(with: range).trimmingCharacters(in: .whitespacesAndNewlines)
            guard !selected.isEmpty else { return UIMenu(children: suggestedActions) }
            let quoteAction = UIAction(title: "引用回复", image: UIImage(systemName: "quote.opening")) { [weak textView] _ in
                textView?.selectedRange = NSRange(location: 0, length: 0)
                self.onQuote(selected)
            }
            return UIMenu(children: [quoteAction] + suggestedActions)
        }
    }
}
#else
struct SelectableQuoteTextView: NSViewRepresentable {
    let attributedText: NSAttributedString
    let onQuote: (String) -> Void
    var onSelectionChange: ((String) -> Void)? = nil

    func makeCoordinator() -> Coordinator { Coordinator(onQuote: onQuote, onSelectionChange: onSelectionChange) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        let tv = QuoteContextTextView()
        tv.isEditable = false
        tv.isSelectable = true
        tv.drawsBackground = false
        tv.textContainerInset = NSSize(width: 12, height: 12)
        tv.isVerticallyResizable = true
        tv.isHorizontallyResizable = false
        tv.autoresizingMask = [.width]
        tv.textContainer?.widthTracksTextView = true
        tv.delegate = context.coordinator
        tv.onQuoteAction = { [weak coordinator = context.coordinator] text in
            coordinator?.onQuote(text)
        }
        tv.textStorage?.setAttributedString(attributedText)
        scroll.documentView = tv
        return scroll
    }

    func updateNSView(_ nsView: NSScrollView, context: Context) {
        context.coordinator.onQuote = onQuote
        context.coordinator.onSelectionChange = onSelectionChange
        guard let tv = nsView.documentView as? QuoteContextTextView else { return }
        tv.onQuoteAction = { [weak coordinator = context.coordinator] text in
            coordinator?.onQuote(text)
        }
        if tv.attributedString() != attributedText {
            let prev = tv.selectedRange()
            tv.textStorage?.setAttributedString(attributedText)
            if prev.location + prev.length <= attributedText.length {
                tv.setSelectedRange(prev)
            }
        }
    }

    final class Coordinator: NSObject, NSTextViewDelegate {
        var onQuote: (String) -> Void
        var onSelectionChange: ((String) -> Void)?
        init(onQuote: @escaping (String) -> Void, onSelectionChange: ((String) -> Void)?) {
            self.onQuote = onQuote; self.onSelectionChange = onSelectionChange
        }

        func textViewDidChangeSelection(_ notification: Notification) {
            guard let onSelectionChange, let tv = notification.object as? NSTextView else { return }
            let r = tv.selectedRange()
            let ns = tv.string as NSString
            guard r.length > 0, r.location + r.length <= ns.length else {
                onSelectionChange(""); return
            }
            onSelectionChange(ns.substring(with: r).trimmingCharacters(in: .whitespacesAndNewlines))
        }
    }

    private final class QuoteContextTextView: NSTextView {
        var onQuoteAction: ((String) -> Void)?

        override func menu(for event: NSEvent) -> NSMenu? {
            let base = super.menu(for: event) ?? NSMenu()
            let r = selectedRange()
            let ns = string as NSString
            if r.length > 0, r.location + r.length <= ns.length {
                let selected = ns.substring(with: r).trimmingCharacters(in: .whitespacesAndNewlines)
                if !selected.isEmpty {
                    let item = NSMenuItem(title: "引用回复", action: #selector(handleQuoteSelection), keyEquivalent: "")
                    item.target = self
                    item.representedObject = selected
                    base.insertItem(NSMenuItem.separator(), at: 0)
                    base.insertItem(item, at: 0)
                }
            }
            return base
        }

        @objc private func handleQuoteSelection(_ sender: NSMenuItem) {
            guard let text = sender.representedObject as? String, !text.isEmpty else { return }
            setSelectedRange(NSRange(location: 0, length: 0))
            onQuoteAction?(text)
        }
    }
}
#endif

private struct MarkdownTableCard: View {
    let headers: [String]
    let rows: [[String]]
    let inline: (String) -> AttributedString

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 12) {
                    ForEach(headers.indices, id: \.self) { c in
                        Text(inline(headers[c])).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                            .frame(minWidth: 68, alignment: .leading)
                    }
                }
                .padding(.horizontal, 12).padding(.vertical, 8).background(POSTheme.fill.opacity(0.6))

                ForEach(rows.indices, id: \.self) { r in
                    POSDivider()
                    HStack(spacing: 12) {
                        ForEach(headers.indices, id: \.self) { c in
                            Text(inline(c < rows[r].count ? rows[r][c] : "")).font(.footnote).foregroundStyle(.primary)
                                .frame(minWidth: 68, alignment: .leading)
                        }
                    }
                    .padding(.horizontal, 12).padding(.vertical, 8)
                }
            }
        }
        .background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}
