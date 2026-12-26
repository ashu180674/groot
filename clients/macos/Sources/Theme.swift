// Groot's design language, in one place. Every surface the helper draws (the
// panel, the buddy, the menu bar glyph, the app icon) takes its colours, type
// and shapes from here.
//
// Two surfaces: what Groot says or asks appears in a single panel at the top of
// the screen you're on, and what it draws on the board at its side. One character:
// the seedling, whose leaves show what Groot is doing wherever it appears. One
// accent: the seedling's green, never the system blue. Pollen yellow means only
// "waiting for you".

import AppKit
import SwiftUI

enum Palette {
    /// The accent: buttons, focus, the ticked state. Deep moss on light, sprout on dark.
    static let accent = adaptive(light: 0x2F7A3D, dark: 0x7CCB69)
    /// Text and symbols on the accent.
    static let onAccent = adaptive(light: 0xFFFFFF, dark: 0x13210F)
    /// Something is waiting for the user: a write to review.
    static let waiting = adaptive(light: 0xB7800F, dark: 0xF0BC45)
    /// Something went wrong.
    static let problem = adaptive(light: 0xB3261E, dark: 0xFF8A7A)
    /// The panel's hairline edge.
    static let edge = adaptive(light: 0x000000, dark: 0xFFFFFF, alpha: 0.12)
    /// Quiet fills: secondary buttons, the key caps, a row under the pointer.
    static let wash = adaptive(light: 0x1B2A1E, dark: 0xEEF5E6, alpha: 0.07)
    /// What a card on the board is drawn on: solid, so a chart's colours read the same
    /// over any window.
    static let sheet = adaptive(light: 0xFFFFFF, dark: 0x232824)

    /// The seedling's own colours, the same in light and dark.
    enum Seedling {
        static let body = Color(hex: 0xA3D785)
        static let bodyLight = Color(hex: 0xC4E8A9)
        static let leaf = Color(hex: 0x5DB24F)
        static let leafLight = Color(hex: 0x86CF6E)
        static let ink = Color(hex: 0x1B2A1E)
        /// Wilted: an error.
        static let wiltedBody = Color(hex: 0xE2B08A)
        static let wiltedBodyLight = Color(hex: 0xF0CDAE)
        static let wiltedLeaf = Color(hex: 0xB7814B)
    }

    /// The app icon's tile.
    enum Tile {
        static let top = Color(hex: 0x2E6B3E)
        static let bottom = Color(hex: 0x173D23)
        static let glow = Color(hex: 0x4C9A5C)
        static let dew = Color(hex: 0xEEF5E6)
    }

    static func adaptive(light: UInt32, dark: UInt32, alpha: CGFloat = 1) -> Color {
        Color(
            nsColor: NSColor(name: nil) { appearance in
                let isDark = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
                return NSColor(hex: isDark ? dark : light, alpha: alpha)
            })
    }
}

/// Light, dark, or as the Mac is: the helper's own choice, kept on this Mac
/// only (not in the service's settings). Every colour above follows it.
enum Appearance: String, CaseIterable, Identifiable {
    case system, light, dark

    static let key = "appearance"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .system: "Match System"
        case .light: "Light"
        case .dark: "Dark"
        }
    }

    static var saved: Appearance {
        UserDefaults.standard.string(forKey: key).flatMap(Appearance.init(rawValue:)) ?? .system
    }

    /// Every Groot window, at once: the panel, the buddy, Settings.
    @MainActor func apply() {
        switch self {
        case .system: NSApp.appearance = nil
        case .light: NSApp.appearance = NSAppearance(named: .aqua)
        case .dark: NSApp.appearance = NSAppearance(named: .darkAqua)
        }
    }
}

/// How large Groot's text is: the helper's own choice, kept on this Mac only.
/// A view that shows text takes a new size once it is drawn again, so every
/// window's root is under `followsTextSize()`.
enum TextSize: String, CaseIterable, Identifiable {
    case standard, large, larger

    static let key = "textSize"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .standard: "Standard"
        case .large: "Large"
        case .larger: "Larger"
        }
    }

    var scale: CGFloat {
        switch self {
        case .standard: 1
        case .large: 1.15
        case .larger: 1.3
        }
    }

    static var saved: TextSize {
        UserDefaults.standard.string(forKey: key).flatMap(TextSize.init(rawValue:)) ?? .standard
    }

    /// A length that holds text, at the chosen size.
    static func scaled(_ length: CGFloat) -> CGFloat { (length * saved.scale).rounded() }
}

private struct TextSizeFollower: ViewModifier {
    @AppStorage(TextSize.key) private var size = TextSize.standard

    func body(content: Content) -> some View { content.id(size) }
}

/// Rounded for Groot's own voice (the field, titles, buttons); the plain system
/// face for what is read at length (answers, arguments).
enum Typeface {
    static var field: Font { sized(20, .regular, .rounded) }
    static var title: Font { sized(15, .semibold, .rounded) }
    static var lead: Font { sized(17, .medium, .rounded) }
    static var body: Font { sized(14) }
    /// What Groot answers: larger while it isn't said aloud too.
    static var response: Font { sized(14 * VoiceOutput.textScale()) }
    static var detail: Font { sized(12) }
    static var button: Font { sized(13, .semibold, .rounded) }
    static var key: Font { sized(11, .medium, .rounded) }
    /// Logs, times and scripts.
    static var code: Font { sized(11, .regular, .monospaced) }

    static func sized(_ size: CGFloat, _ weight: Font.Weight = .regular, _ design: Font.Design = .default) -> Font {
        .system(size: size * TextSize.saved.scale, weight: weight, design: design)
    }
}

enum Metrics {
    static let panelWidth: CGFloat = 600
    static let panelRadius: CGFloat = 24
    static let gutter: CGFloat = 18
    static let headerHeight: CGFloat = 60
    /// The tallest a scrolling body (an answer, the to-dos) grows before it scrolls.
    static let bodyMaxHeight: CGFloat = 380
    static let seedlingInHeader: CGFloat = 36
    /// Grouped content: the arguments to review, a card of settings.
    static let cardRadius: CGFloat = 12
    /// Text fields and rows under the pointer.
    static let fieldRadius: CGFloat = 8
}

extension Color {
    init(hex: UInt32) {
        self.init(nsColor: NSColor(hex: hex))
    }
}

extension NSColor {
    convenience init(hex: UInt32, alpha: CGFloat = 1) {
        self.init(
            srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
            blue: CGFloat(hex & 0xFF) / 255, alpha: alpha)
    }
}

// MARK: - Components

/// Capsule buttons. Primary is the one thing to do next, and destructive takes its
/// place where nothing brings back what goes; there is at most one.
struct GrootButtonStyle: ButtonStyle {
    enum Kind { case primary, secondary, destructive }
    let kind: Kind

    func makeBody(configuration: Configuration) -> some View {
        Pill(kind: kind, configuration: configuration)
    }

    private struct Pill: View {
        let kind: Kind
        let configuration: Configuration
        @Environment(\.isEnabled) private var isEnabled

        var body: some View {
            configuration.label
                .font(Typeface.button)
                .padding(.horizontal, 16)
                .frame(height: TextSize.scaled(30))
                .foregroundStyle(kind == .secondary ? Color.primary : Palette.onAccent)
                .background(Capsule().fill(fill))
                .opacity(isEnabled ? (configuration.isPressed ? 0.75 : 1) : 0.4)
                .contentShape(Capsule())
        }

        private var fill: Color {
            switch kind {
            case .primary: Palette.accent
            case .secondary: Palette.wash
            case .destructive: Palette.problem
            }
        }
    }
}

extension ButtonStyle where Self == GrootButtonStyle {
    static var primary: GrootButtonStyle { GrootButtonStyle(kind: .primary) }
    static var secondary: GrootButtonStyle { GrootButtonStyle(kind: .secondary) }
}

/// A switch that shows its colour in a window that isn't in front, as the board never is:
/// there the Mac's own is grey whether it is on or off.
struct BoardSwitchStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View {
        Button { configuration.isOn.toggle() } label: {
            Capsule()
                .fill(configuration.isOn ? Palette.accent : Color.secondary.opacity(0.4))
                .frame(width: 34, height: 20)
                .overlay(alignment: configuration.isOn ? .trailing : .leading) {
                    Circle().fill(.white).padding(2).shadow(color: .black.opacity(0.2), radius: 1, y: 0.5)
                }
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityRepresentation { Toggle(isOn: configuration.$isOn) { configuration.label } }
    }
}

extension ToggleStyle where Self == BoardSwitchStyle {
    static var board: BoardSwitchStyle { BoardSwitchStyle() }
}

/// A key and what it does: "esc  close".
struct KeyHint: View {
    let key: String
    let does: String

    var body: some View {
        HStack(spacing: 5) {
            Text(key)
                .font(Typeface.key)
                .padding(.horizontal, 5)
                .frame(minWidth: 18, minHeight: TextSize.scaled(17))
                .background(RoundedRectangle(cornerRadius: 4, style: .continuous).fill(Palette.wash))
            Text(does).font(Typeface.key)
        }
        .foregroundStyle(.secondary)
    }
}

/// A small round button holding one symbol: close, restore, remove.
/// `filled` puts it in the accent, for the one thing to do next.
struct IconButton: View {
    let symbol: String
    let help: String
    var filled = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 10, weight: .bold))
                .frame(width: 22, height: 22)
                .foregroundStyle(filled ? Palette.onAccent : Color.secondary)
                .background(Circle().fill(filled ? Palette.accent : Palette.wash))
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help(help)
    }
}

/// A short label in a quiet capsule: "Yours", "Set in the environment".
struct Tag: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(Typeface.key)
            .foregroundStyle(.secondary)
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(Capsule().fill(Palette.wash))
    }
}

/// Grouped rows on a quiet fill, divided by hairlines.
struct Card<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 0) { content }
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous).fill(Palette.wash))
    }
}

/// A text field on the window's own background, ringed in the accent while typing;
/// one that can't be changed sits on the quiet fill instead.
private struct FieldChrome: ViewModifier {
    @FocusState private var focused: Bool
    @Environment(\.isEnabled) private var isEnabled

    func body(content: Content) -> some View {
        content
            .textFieldStyle(.plain)
            .font(Typeface.body)
            .focused($focused)
            .padding(.horizontal, 9)
            .frame(height: TextSize.scaled(28))
            .background(
                RoundedRectangle(cornerRadius: Metrics.fieldRadius, style: .continuous)
                    .fill(isEnabled ? Color(nsColor: .controlBackgroundColor) : Palette.wash)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Metrics.fieldRadius, style: .continuous)
                    .strokeBorder(focused ? Palette.accent : Palette.edge, lineWidth: focused ? 1.5 : 1)
            )
    }
}

extension View {
    /// Groot's text field: `TextField(...).grootField()`.
    func grootField() -> some View { modifier(FieldChrome()) }

    /// Drawn again, at the new size, when the text size changes.
    func followsTextSize() -> some View { modifier(TextSizeFollower()) }
}
