import Foundation
import ImageIO
import SwiftUI
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif
import UniformTypeIdentifiers

// Cross-platform UIKit / AppKit compatibility layer shared by PersonOS (iOS),
// PersonOSWidget (iOS extension), and PersonOSMac (macOS).
// NOTE: Keep free of `UIApplication.shared` so App Extensions (PersonOSWidget) compile cleanly.

#if canImport(UIKit)
typealias POSColor = UIColor
typealias POSImage = UIImage
typealias POSFont = UIFont
#elseif canImport(AppKit)
typealias POSColor = NSColor
typealias POSImage = NSImage
typealias POSFont = NSFont
#endif

// MARK: - Color Helpers

extension POSColor {
    convenience init(rgb: UInt32, alpha: CGFloat = 1.0) {
        self.init(
            red: CGFloat((rgb >> 16) & 0xFF) / 255.0,
            green: CGFloat((rgb >> 8) & 0xFF) / 255.0,
            blue: CGFloat(rgb & 0xFF) / 255.0,
            alpha: alpha
        )
    }

    static var posLabel: POSColor {
        #if canImport(UIKit)
        .label
        #else
        .labelColor
        #endif
    }

    static func posDynamic(light: UInt32, dark: UInt32, lightAlpha: CGFloat = 1.0, darkAlpha: CGFloat = 1.0) -> Color {
        #if canImport(UIKit)
        Color(UIColor { traits in
            traits.userInterfaceStyle == .dark
                ? UIColor(rgb: dark, alpha: darkAlpha)
                : UIColor(rgb: light, alpha: lightAlpha)
        })
        #else
        Color(NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return isDark
                ? NSColor(rgb: dark, alpha: darkAlpha)
                : NSColor(rgb: light, alpha: lightAlpha)
        })
        #endif
    }
}

extension POSFont {
    static var posPreferredBody: POSFont {
        #if canImport(UIKit)
        .preferredFont(forTextStyle: .body)
        #else
        .preferredFont(forTextStyle: .body, options: [:])
        #endif
    }
}

// MARK: - Image Helpers

extension Image {
    init(posImage: POSImage) {
        #if canImport(UIKit)
        self.init(uiImage: posImage)
        #else
        self.init(nsImage: posImage)
        #endif
    }
}

extension POSImage {
    nonisolated static func posFrom(cgImage: CGImage) -> POSImage {
        #if canImport(UIKit)
        UIImage(cgImage: cgImage)
        #else
        NSImage(cgImage: cgImage, size: NSSize(width: cgImage.width, height: cgImage.height))
        #endif
    }

    nonisolated var posPixelCost: Int {
        #if canImport(UIKit)
        max(1, Int(size.width * size.height * scale * scale * 4))
        #else
        let w = max(1, cgImage(forProposedRect: nil, context: nil, hints: nil)?.width ?? Int(size.width))
        let h = max(1, cgImage(forProposedRect: nil, context: nil, hints: nil)?.height ?? Int(size.height))
        return max(1, w * h * 4)
        #endif
    }

    nonisolated func posResized(to targetSize: CGSize) -> POSImage {
        #if canImport(UIKit)
        let fmt = UIGraphicsImageRendererFormat()
        fmt.scale = 1
        return UIGraphicsImageRenderer(size: targetSize, format: fmt).image { _ in
            self.draw(in: CGRect(origin: .zero, size: targetSize))
        }
        #else
        guard let cg = self.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return self }
        let width = max(1, Int(targetSize.width.rounded()))
        let height = max(1, Int(targetSize.height.rounded()))
        let colorSpace = cg.colorSpace ?? CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else { return self }
        ctx.interpolationQuality = .high
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: width, height: height))
        guard let outCG = ctx.makeImage() else { return self }
        return NSImage(cgImage: outCG, size: NSSize(width: width, height: height))
        #endif
    }

    nonisolated func posJPEGData(compressionQuality: CGFloat) -> Data? {
        #if canImport(UIKit)
        self.jpegData(compressionQuality: compressionQuality)
        #else
        guard let cg = self.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return nil }
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else {
            return nil
        }
        let opts = [kCGImageDestinationLossyCompressionQuality: compressionQuality] as CFDictionary
        CGImageDestinationAddImage(dest, cg, opts)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return data as Data
        #endif
    }
}

// MARK: - Clipboard & Haptics

enum POSClipboard {
    @MainActor
    static func copy(_ text: String) {
        #if canImport(UIKit)
        UIPasteboard.general.string = text
        #elseif canImport(AppKit)
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(text, forType: .string)
        #endif
    }
}

@MainActor
enum POSHaptic {
    #if os(iOS)
    private static let impactLight = UIImpactFeedbackGenerator(style: .light)
    private static let selectionGen = UISelectionFeedbackGenerator()
    private static let notifyGen = UINotificationFeedbackGenerator()
    static func light() { impactLight.impactOccurred() }
    static func selection() { selectionGen.selectionChanged() }
    static func success() { notifyGen.notificationOccurred(.success) }
    static func warning() { notifyGen.notificationOccurred(.warning) }
    static func error() { notifyGen.notificationOccurred(.error) }
    #else
    static func light() {}
    static func selection() {}
    static func success() {}
    static func warning() {}
    static func error() {}
    #endif
}

// MARK: - SwiftUI Cross-Platform Modifiers & Placements

enum POSNavTitleDisplayMode {
    case automatic, inline, large
}

enum POSKeyboardType {
    case `default`, decimalPad, numberPad, URL
}

extension ToolbarItemPlacement {
    static var posTopBarLeading: ToolbarItemPlacement {
        #if os(iOS)
        .topBarLeading
        #else
        .navigation
        #endif
    }

    static var posTopBarTrailing: ToolbarItemPlacement {
        #if os(iOS)
        .topBarTrailing
        #else
        .primaryAction
        #endif
    }

    static var posSheetLeading: ToolbarItemPlacement {
        #if os(iOS)
        .topBarLeading
        #else
        .cancellationAction
        #endif
    }

    static var posSheetTrailing: ToolbarItemPlacement {
        #if os(iOS)
        .topBarTrailing
        #else
        .confirmationAction
        #endif
    }
}

extension View {
    @ViewBuilder
    func posNavTitleDisplayMode(_ mode: POSNavTitleDisplayMode) -> some View {
        #if os(iOS)
        switch mode {
        case .automatic: self.navigationBarTitleDisplayMode(.automatic)
        case .inline: self.navigationBarTitleDisplayMode(.inline)
        case .large: self.navigationBarTitleDisplayMode(.large)
        }
        #else
        self
        #endif
    }

    @ViewBuilder
    func posKeyboardType(_ type: POSKeyboardType) -> some View {
        #if os(iOS)
        switch type {
        case .default: self.keyboardType(.default)
        case .decimalPad: self.keyboardType(.decimalPad)
        case .numberPad: self.keyboardType(.numberPad)
        case .URL: self.keyboardType(.URL)
        }
        #else
        self
        #endif
    }

    @ViewBuilder
    func posNoAutocapitalization() -> some View {
        #if os(iOS)
        self.textInputAutocapitalization(.never)
        #else
        self
        #endif
    }

    @ViewBuilder
    func posScrollDismissesKeyboardInteractively() -> some View {
        #if os(iOS)
        self.scrollDismissesKeyboard(.interactively)
        #else
        self
        #endif
    }

    @ViewBuilder
    func posNavigationBarToolbarBackground() -> some View {
        #if os(iOS)
        self.toolbarBackground(.automatic, for: .navigationBar)
        #else
        self
        #endif
    }

    @ViewBuilder
    func posGroupedListStyle() -> some View {
        #if os(iOS)
        self.listStyle(.insetGrouped)
        #else
        self.listStyle(.inset)
        #endif
    }

    @ViewBuilder
    func posCompactListSectionSpacing() -> some View {
        #if os(iOS)
        self.listSectionSpacing(.compact)
        #else
        self
        #endif
    }

    @ViewBuilder
    func posSearchable(text: Binding<String>, prompt: String) -> some View {
        #if os(iOS)
        self.searchable(text: text, placement: .navigationBarDrawer(displayMode: .automatic), prompt: prompt)
        #else
        self.searchable(text: text, placement: .automatic, prompt: prompt)
        #endif
    }
}
