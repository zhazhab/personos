import Observation
import SwiftUI

struct POSScaleButtonStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !reduceMotion ? 0.98 : 1.0)
            .opacity(configuration.isPressed ? 0.82 : 1.0)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.15), value: configuration.isPressed)
    }
}

extension View {
    func posInsetGroupedList() -> some View {
        self.posGroupedListStyle().scrollContentBackground(.hidden).background(POSTheme.canvas)
    }

    @ViewBuilder
    func posSheetPresentation(_ detents: Set<PresentationDetent> = [.medium, .large]) -> some View {
        #if os(iOS)
        self.presentationDetents(detents).presentationDragIndicator(.visible).presentationBackground(POSTheme.canvas)
        #else
        self.presentationBackground(POSTheme.canvas)
            .frame(minWidth: 540, idealWidth: 640, minHeight: 540, idealHeight: 680)
        #endif
    }

    @ViewBuilder
    func posGlass<S: Shape>(in shape: S, tint: Color? = nil, interactive: Bool = false) -> some View {
        if #available(iOS 26.0, macOS 26.0, *) {
            let glass: Glass = {
                var g: Glass = .regular
                if let tint { g = g.tint(tint) }
                if interactive { g = g.interactive() }
                return g
            }()
            self.glassEffect(glass, in: shape)
        } else {
            self
                .background { if let tint { shape.fill(tint) } }
                .background(.ultraThinMaterial, in: shape)
                .overlay { shape.stroke(Color.primary.opacity(0.08), lineWidth: 0.5) }
                .shadow(color: .black.opacity(0.08), radius: 12, y: 4)
        }
    }
}

struct POSSheet<Leading: View, Content: View>: View {
    @Environment(\.dismiss) private var dismiss
    let title: String; var doneLabel: String = "完成"; var onDone: (() -> Void)? = nil
    @ViewBuilder let leading: Leading; @ViewBuilder let content: Content

    init(title: String, doneLabel: String = "完成", onDone: (() -> Void)? = nil,
         @ViewBuilder leading: () -> Leading, @ViewBuilder content: () -> Content) {
        self.title = title; self.doneLabel = doneLabel; self.onDone = onDone
        self.leading = leading(); self.content = content()
    }

    var body: some View {
        NavigationStack {
            content.navigationTitle(title).posNavTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItemGroup(placement: .posSheetLeading) { leading }
                    ToolbarItem(placement: .posSheetTrailing) { Button(doneLabel) { onDone?(); dismiss() }.fontWeight(.semibold) }
                }
        }
        .presentationBackground(POSTheme.canvas)
        #if os(macOS)
        .frame(minWidth: 520, idealWidth: 620, minHeight: 500, idealHeight: 640)
        #endif
    }
}

extension POSSheet where Leading == EmptyView {
    init(title: String, doneLabel: String = "完成", onDone: (() -> Void)? = nil, @ViewBuilder content: () -> Content) {
        self.init(title: title, doneLabel: doneLabel, onDone: onDone, leading: { EmptyView() }, content: content)
    }
}

struct POSCard<Content: View>: View {
    var padding: CGFloat = POSSpace.l; @ViewBuilder let content: Content
    var body: some View {
        content.padding(padding).frame(maxWidth: .infinity, alignment: .leading)
            .background(POSTheme.cardSurface, in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
    }
}

struct POSDividedCardList<Items: RandomAccessCollection, Row: View>: View where Items.Element: Identifiable {
    let items: Items; var leadingInset: CGFloat = POSSpace.l; var cardPadding: CGFloat = 0
    @ViewBuilder let row: (Items.Element) -> Row
    var body: some View {
        let array = Array(items)
        POSCard(padding: cardPadding) {
            VStack(spacing: 0) {
                ForEach(Array(array.enumerated()), id: \.element.id) { idx, item in
                    row(item); if idx < array.count - 1 { POSDivider(leadingInset: leadingInset) }
                }
            }
        }
    }
}

struct POSSectionHeader<Trailing: View>: View {
    let title: String; @ViewBuilder let trailing: Trailing
    init(_ title: String, @ViewBuilder trailing: () -> Trailing) { self.title = title; self.trailing = trailing() }
    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title).font(.subheadline.weight(.semibold)).foregroundStyle(.secondary).accessibilityAddTraits(.isHeader)
            Spacer(); trailing.font(.subheadline)
        }.padding(.horizontal, POSSpace.xs)
    }
}
extension POSSectionHeader where Trailing == EmptyView { init(_ title: String) { self.title = title; self.trailing = EmptyView() } }

struct POSDivider: View {
    var leadingInset: CGFloat = 0
    var body: some View { Rectangle().fill(POSTheme.hairline).frame(height: 0.5).padding(.leading, leadingInset) }
}

struct POSDomainGate<Content: View>: View {
    @Environment(SyncEngine.self) var engine
    let isAvailable: Bool; let systemImage, unconfiguredMessage, unavailableTitle, unavailableMessage: String
    var onPair: (() -> Void)? = nil; @ViewBuilder let content: Content
    var body: some View {
        if isAvailable { content }
        else if engine.snapshot == nil && !engine.hasLoadedCache { ProgressView().padding(.top, POSSpace.xxxl) }
        else if !engine.isConfigured, let onPair {
            POSEmptyState(title: "尚未连接 Mac", systemImage: "link.badge.plus", message: unconfiguredMessage, actionTitle: "前往配对", action: onPair)
        } else { POSEmptyState(title: unavailableTitle, systemImage: systemImage, message: unavailableMessage) }
    }
}

struct POSTintedPillButton: View {
    let title: String; var systemImage: String? = nil; var tint: Color = POSTheme.accent; var prominent = false; let action: () -> Void
    var body: some View {
        Button { POSHaptic.light(); action() } label: {
            HStack(spacing: POSSpace.xs) { if let systemImage { Image(systemName: systemImage) }; Text(title).lineLimit(1) }
                .font(.subheadline.weight(.semibold)).padding(.horizontal, POSSpace.l).frame(minHeight: 36)
                .background(prominent ? tint : tint.opacity(0.15), in: Capsule())
                .foregroundStyle(prominent ? Color.white : Color.primary).frame(minHeight: 44).contentShape(Rectangle())
        }.buttonStyle(POSScaleButtonStyle())
    }
}

struct POSAsyncButton: View {
    let title: String; var systemImage: String? = nil; var tint: Color = POSTheme.accent
    var fullWidth = true; var disabled = false; let action: () async -> Void
    @State private var isRunning = false
    var body: some View {
        Button {
            guard !isRunning else { return }; isRunning = true
            Task { await action(); isRunning = false }
        } label: {
            HStack(spacing: 6) {
                if fullWidth { Spacer() }
                if isRunning { ProgressView().controlSize(.small).tint(.white) }
                else {
                    if let systemImage { Image(systemName: systemImage).font(.subheadline.weight(.semibold)) }
                    Text(title).font(.subheadline.weight(.semibold))
                }
                if fullWidth { Spacer() }
            }
            .padding(.horizontal, fullWidth ? 0 : 14).padding(.vertical, 9)
            .background(disabled ? Color.secondary.opacity(0.28) : tint, in: RoundedRectangle(cornerRadius: POSRadius.control, style: .continuous))
            .foregroundStyle(.white)
        }.buttonStyle(POSScaleButtonStyle()).disabled(isRunning || disabled)
    }
}

struct POSCopyButton: View {
    let text: String; var showLabel = false; var accessibilityTitle = "复制"
    @State private var copied = false
    var body: some View {
        Button {
            POSClipboard.copy(text); POSHaptic.selection(); copied = true
            Task { try? await Task.sleep(nanoseconds: 1_500_000_000); copied = false }
        } label: {
            if showLabel {
                Label(copied ? "已复制" : "复制", systemImage: copied ? "checkmark" : "doc.on.doc")
                    .font(.caption2.weight(.medium)).foregroundStyle(copied ? POSTheme.goodText : .secondary)
                    .padding(.vertical, 4).padding(.horizontal, 6).contentShape(Rectangle())
            } else {
                Image(systemName: copied ? "checkmark" : "doc.on.doc").font(.caption)
                    .foregroundStyle(copied ? POSTheme.goodText : .secondary).frame(width: 28, height: 28).contentShape(Rectangle())
            }
        }.buttonStyle(.plain).accessibilityLabel(accessibilityTitle)
    }
}

struct POSChip: View {
    let title: String; let isSelected: Bool; var compact = false; let action: () -> Void
    var body: some View {
        Button { POSHaptic.selection(); action() } label: {
            Text(title).font((compact ? Font.caption : Font.subheadline).weight(isSelected ? .semibold : .regular))
                .padding(.horizontal, compact ? 10 : POSSpace.m).padding(.vertical, compact ? 5 : 6)
                .background(isSelected ? (compact ? POSTheme.accent.opacity(0.16) : POSTheme.accent) : (compact ? POSTheme.cardSurface : POSTheme.fill), in: Capsule())
                .foregroundStyle(isSelected ? (compact ? POSTheme.accentText : Color.white) : (compact ? Color.secondary : Color.primary))
                .frame(minHeight: compact ? 30 : 44).contentShape(Rectangle())
        }.buttonStyle(.plain).accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}

struct POSCheckRow: View {
    let title: String; var subtitle: String? = nil; let selected: Bool; let action: () -> Void
    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.body.weight(selected ? .semibold : .regular)).foregroundStyle(.primary)
                    if let subtitle, !subtitle.isEmpty { Text(subtitle).font(.caption).foregroundStyle(.secondary) }
                }
                Spacer()
                if selected { Image(systemName: "checkmark").font(.subheadline.weight(.semibold)).foregroundStyle(POSTheme.accent) }
            }
        }
    }
}

struct POSCheckMenuItem: View {
    let title: String; let selected: Bool; var unselectedIcon: String? = nil; let action: () -> Void
    var body: some View {
        Button(action: action) {
            if selected { Label(title, systemImage: "checkmark") }
            else if let icon = unselectedIcon { Label(title, systemImage: icon) }
            else { Text(title) }
        }
    }
}

struct POSInlineReplyBar: View {
    let placeholder: String; var buttonTitle = "回复"; var prominent = true; let onSubmit: (String) async -> Bool
    @State private var text = ""; @State private var isSubmitting = false
    private var trimmed: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
    var body: some View {
        HStack(spacing: 8) {
            TextField(placeholder, text: $text).font(.footnote).padding(.horizontal, 10).padding(.vertical, 7)
                .background(POSTheme.fill, in: RoundedRectangle(cornerRadius: 9, style: .continuous)).disabled(isSubmitting)
            Button {
                let ans = trimmed; guard !ans.isEmpty, !isSubmitting else { return }; isSubmitting = true
                Task { if await onSubmit(ans) { text = "" }; isSubmitting = false }
            } label: {
                Group {
                    if isSubmitting { ProgressView().controlSize(.mini).tint(prominent ? .white : POSTheme.accent) }
                    else { Text(buttonTitle).font(.footnote.weight(.semibold)) }
                }
                .padding(.horizontal, 12).padding(.vertical, 7)
                .background(prominent ? POSTheme.accent : POSTheme.accent.opacity(0.15), in: Capsule())
                .foregroundStyle(prominent ? .white : POSTheme.accentText)
            }.buttonStyle(.plain).disabled(isSubmitting || trimmed.isEmpty)
        }
    }
}

struct POSDisclosureBlock<Content: View>: View {
    let title: String; @State private var expanded: Bool; @ViewBuilder let content: Content
    init(_ title: String, initiallyExpanded: Bool = false, @ViewBuilder content: () -> Content) {
        self.title = title; _expanded = State(initialValue: initiallyExpanded); self.content = content()
    }
    var body: some View { DisclosureGroup(title, isExpanded: $expanded) { content.padding(.top, 6) }.font(.subheadline.weight(.semibold)) }
}

struct POSDot: View {
    let color: Color; var size: CGFloat = 8
    var body: some View { Circle().fill(color).frame(width: size, height: size).accessibilityHidden(true) }
}

struct POSToneLabel: View {
    let tone: POSTone; let text: String
    var body: some View { Label(text, systemImage: tone.symbol).font(.caption.weight(.semibold)).foregroundStyle(tone.textColor).labelStyle(.titleAndIcon) }
}

struct POSHeroStat: View {
    let label, value: String; var unit: String? = nil; var valueColor: Color = .primary
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(.footnote).foregroundStyle(.secondary)
            HStack(alignment: .firstTextBaseline, spacing: POSSpace.xs) {
                Text(value).font(.system(.largeTitle, design: .rounded).weight(.bold).monospacedDigit())
                    .foregroundStyle(valueColor).lineLimit(1).minimumScaleFactor(0.7).contentTransition(.numericText())
                if let unit, !unit.isEmpty { Text(unit).font(.subheadline).foregroundStyle(.secondary) }
            }
        }.accessibilityElement(children: .combine)
    }
}

struct POSStatTile: View {
    let label, value: String; var tint: Color? = nil
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: POSSpace.xs) { if let tint { POSDot(color: tint, size: 6) }; Text(label).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
            Text(value).font(.system(.subheadline, design: .rounded).weight(.semibold).monospacedDigit())
                .foregroundStyle(.primary).lineLimit(1).minimumScaleFactor(0.85).contentTransition(.numericText())
        }
        .padding(.horizontal, 10).padding(.vertical, POSSpace.s).frame(maxWidth: .infinity, alignment: .leading)
        .background(POSTheme.nestedSurface, in: RoundedRectangle(cornerRadius: POSRadius.control, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}

struct POSMetricGrid<Content: View>: View {
    var columns = 4; @ViewBuilder let content: Content; @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    var body: some View {
        let count = dynamicTypeSize >= .xLarge ? min(2, columns) : columns
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: POSSpace.s), count: count), spacing: POSSpace.s) { content }
    }
}

struct POSProgressBar: View {
    let progress: Double; var tint: Color = POSTheme.accent; var height: CGFloat = 6
    var accessibilityTitle = ""; var accessibilityValueText: String? = nil
    var body: some View {
        let clamped = min(1.0, max(0.0, progress.isFinite ? progress : 0))
        GeometryReader { geo in
            ZStack(alignment: .leading) { Capsule().fill(POSTheme.fill); Capsule().fill(tint).frame(width: geo.size.width * clamped) }
        }
        .frame(height: height).accessibilityElement().accessibilityLabel(accessibilityTitle)
        .accessibilityValue(accessibilityValueText ?? "\(Int((clamped * 100).rounded()))%")
    }
}

struct POSToast: Identifiable, Equatable {
    enum Style: Equatable {
        case success, queued, failure, info
        var icon: String { switch self { case .success: "checkmark.circle.fill"; case .queued: "tray.and.arrow.up.fill"; case .failure: "exclamationmark.triangle.fill"; case .info: "info.circle.fill" } }
        var color: Color { switch self { case .success: POSTheme.good; case .queued: POSTheme.caution; case .failure: POSTheme.alert; case .info: POSTheme.accent } }
    }
    let id = UUID(); let message: String; let style: Style; let actionTitle: String?
    static func == (lhs: POSToast, rhs: POSToast) -> Bool { lhs.id == rhs.id }
}

@MainActor
@Observable
final class POSToastCenter {
    static let shared = POSToastCenter()
    private(set) var current: POSToast?
    @ObservationIgnored private var action: (() async -> Void)?
    @ObservationIgnored private var dismissTask: Task<Void, Never>?

    func show(_ message: String, style: POSToast.Style = .success, actionTitle: String? = nil, action: (() async -> Void)? = nil) {
        dismissTask?.cancel(); self.action = action
        let toast = POSToast(message: message, style: style, actionTitle: action == nil ? nil : actionTitle)
        current = toast
        dismissTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            guard !Task.isCancelled, let self, self.current?.id == toast.id else { return }
            self.current = nil; self.action = nil
        }
    }
    func performAction() { guard let act = action else { return }; dismiss(); Task { await act() } }
    func dismiss() { dismissTask?.cancel(); current = nil; action = nil }
}

struct POSToastOverlay: View {
    var center: POSToastCenter = .shared; @Environment(\.accessibilityReduceMotion) private var reduceMotion
    var body: some View {
        VStack {
            if let toast = center.current {
                HStack(spacing: POSSpace.m) {
                    Image(systemName: toast.style.icon).foregroundStyle(toast.style.color)
                    Text(toast.message).font(.subheadline.weight(.medium)).foregroundStyle(.primary).lineLimit(2)
                    if let title = toast.actionTitle {
                        Button(title) { center.performAction() }.font(.subheadline.weight(.semibold)).foregroundStyle(POSTheme.accentText).frame(minWidth: 44, minHeight: 44)
                    }
                }
                .padding(.leading, POSSpace.l).padding(.trailing, toast.actionTitle == nil ? POSSpace.l : POSSpace.s)
                .frame(minHeight: 44).posGlass(in: Capsule(), interactive: true).padding(.horizontal, POSSpace.l).padding(.top, 56)
                .transition(reduceMotion ? .opacity : .move(edge: .top).combined(with: .opacity))
                .onTapGesture { center.dismiss() }.accessibilityElement(children: .contain).accessibilityAddTraits(.isStaticText)
            }
            Spacer()
        }
        .animation(reduceMotion ? nil : .spring(response: 0.3, dampingFraction: 0.9), value: center.current)
        .allowsHitTesting(center.current != nil)
    }
}

struct POSErrorBanner: View {
    let message: String; let onRetry: () -> Void; let onDismiss: () -> Void
    var body: some View {
        HStack(alignment: .top, spacing: POSSpace.m) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(POSTheme.alert).padding(.top, 2)
            Text(message).font(.subheadline).foregroundStyle(.primary).frame(maxWidth: .infinity, alignment: .leading).fixedSize(horizontal: false, vertical: true)
            Button("重试", action: onRetry).font(.subheadline.weight(.semibold)).foregroundStyle(POSTheme.accentText).frame(minWidth: 44, minHeight: 44)
            Button(action: onDismiss) { Image(systemName: "xmark").font(.subheadline.weight(.semibold)).foregroundStyle(.secondary).frame(width: 44, height: 44) }
                .accessibilityLabel("关闭提示")
        }
        .padding(.leading, POSSpace.l).padding(.vertical, POSSpace.xs)
        .posGlass(in: RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
        .padding(.horizontal, POSSpace.l).accessibilityElement(children: .contain)
    }
}

struct POSEmptyState: View {
    let title, systemImage, message: String; var actionTitle: String? = nil; var action: (() -> Void)? = nil
    var body: some View {
        ContentUnavailableView { Label(title, systemImage: systemImage) } description: { Text(message) } actions: {
            if let actionTitle, let action { Button(actionTitle, action: action).buttonStyle(.borderedProminent).controlSize(.large) }
        }
    }
}

struct POSFreshnessFooter: View {
    let generatedAt: String?; var stale = false; var staleReasons: [String] = []
    var body: some View {
        let date = POSDates.parseISO(generatedAt)
        HStack(spacing: POSSpace.s) {
            if stale { POSToneLabel(tone: .caution, text: "已过期") }
            Text(date.map { "数据截至 \(POSDates.monthDayTime.string(from: $0)) · \(POSDates.relative($0))" } ?? "数据时间未知")
                .font(.footnote).foregroundStyle(.secondary)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, POSSpace.xs).accessibilityElement(children: .combine)
        .accessibilityHint(stale && !staleReasons.isEmpty ? staleReasons.joined(separator: "，") : "")
    }
}
