import AppKit
import SwiftUI

/// One palette, used wherever the thing it describes appears.
///
/// Colour here is not decoration — it is the fastest channel the window has, and
/// spending it on anything other than meaning makes it useless for meaning. So
/// every hue is owned by exactly one idea: a branch that is blocked is the same
/// red in the tile that counts it, in its status dot, in its filter chip and in its row. You
/// learn the vocabulary once.
///
/// Saturated colour is reserved for small marks — dots, icons, bar segments.
/// Anything filling area gets the same hue at low opacity, so a window with
/// eight colours in it still reads as calm. And anything *read* — a word, a
/// number — never gets the mark colour itself: measured against a light window,
/// every status hue fails as text (1.9–3.3:1 against the 4.5 a small label
/// needs). Text takes the `ink` variant, the same hue pulled toward the ground's
/// opposite until it passes, in both appearances.
enum Palette {
    static let brand = Color(red: 0.16, green: 0.39, blue: 0.82)
    /// Semantic, and deliberately not a rainbow: red and orange are the only
    /// warm colours, so warmth always means "this wants something from you".
    static func status(_ s: String) -> Color {
        switch s {
        case "blocked", "review": return Color(red: 0.88, green: 0.32, blue: 0.28)
        case "stale":             return Color(red: 0.91, green: 0.62, blue: 0.20)
        case "waiting":           return Color(red: 0.36, green: 0.66, blue: 0.86)
        case "draft":             return Color(red: 0.55, green: 0.58, blue: 0.66)
        case "active":            return Color(red: 0.35, green: 0.72, blue: 0.55)
        case "merged":            return Color(red: 0.58, green: 0.46, blue: 0.82)
        case "empty":             return Color(red: 0.58, green: 0.60, blue: 0.66)
        case "trunk":             return Color(red: 0.30, green: 0.66, blue: 0.68)
        default:                  return Color.secondary
        }
    }

    /// The cast's own colour: the wordmark's rust, as the mascots are drawn.
    static let mascot = Color(red: 0.72, green: 0.36, blue: 0.17)

    static let reclaim = Color(red: 0.30, green: 0.70, blue: 0.52)
    static let risk    = Color(red: 0.91, green: 0.55, blue: 0.20)

    /// The engine names an idea, not a colour: the palette owns the mapping.
    static func tint(named name: String) -> Color {
        switch name {
        case "reclaim": return reclaim
        case "risk":    return risk
        case "neutral": return Color(red: 0.55, green: 0.58, blue: 0.66)
        default:        return status(name)
        }
    }

    // MARK: ink — the same hues, for reading

    /// A mark colour made readable as text. In a light appearance the hue is
    /// pulled 38% toward black; in a dark one 18% toward white. Measured: those
    /// are the smallest pulls at which every hue in this palette clears 4.5:1
    /// against a translucent window in that appearance.
    static func ink(_ mark: Color) -> Color {
        dynamic(light: pull(mark, toward: .black, by: 0.38),
                dark: pull(mark, toward: .white, by: 0.18))
    }

    static func ink(status s: String) -> Color { ink(status(s)) }
    static let inkReclaim = ink(reclaim)
    static let inkRisk = ink(risk)

    /// Text that is quieter than the main text but still meant to be read.
    /// Apple's `.secondary` measures 3.85:1 in a light appearance, `.tertiary`
    /// 1.9 and `.quaternary` 1.25 — the last two are not text colours. This is
    /// primary at 62%, which is 5.9 light and 6.5 dark.
    static let muted = Color.primary.opacity(0.62)
    /// Decoration only — chevrons, hairlines, placeholders. Never a word.
    static let faint = Color.primary.opacity(0.32)

    /// The ground of a tinted card, and its edge. A 6% wash is invisible on a
    /// light window (1.05:1 against the ground); these are the values at which
    /// the wash is seen as a surface in both appearances without becoming a fill.
    static func wash(_ tint: Color) -> Color {
        dynamic(light: tint.opacity(0.10), dark: tint.opacity(0.13))
    }
    static func edge(_ tint: Color) -> Color {
        dynamic(light: tint.opacity(0.22), dark: tint.opacity(0.28))
    }

    /// The ground under a selected sidebar row. Accent, not grey, so the rail
    /// says which app it belongs to — but faint, because a selection marks
    /// where you are and does not need to be seen from across the room.
    static let selection = dynamic(light: Color.accentColor.opacity(0.14),
                                   dark: Color.accentColor.opacity(0.24))

    /// The design's solid grounds: a white page, a warm rail beside it, and
    /// one hairline colour, each with its dark counterpart.
    static let ground = dynamic(light: Color(red: 1, green: 1, blue: 1),
                                dark: Color(red: 0.110, green: 0.106, blue: 0.098))
    static let rail = dynamic(light: Color(red: 0.961, green: 0.953, blue: 0.937),
                              dark: Color(red: 0.090, green: 0.086, blue: 0.078))
    static let line = dynamic(light: Color(red: 0.906, green: 0.890, blue: 0.863),
                              dark: Color(red: 0.227, green: 0.216, blue: 0.200))
    static let cardFill = dynamic(light: Color(red: 1, green: 1, blue: 1),
                                  dark: Color(red: 0.149, green: 0.141, blue: 0.133))
    /// The filled button: dark ink on light ground, light ink on dark ground
    /// so `Palette.onAction` (`#FFFFFF` / `#1C1B19`) always holds high contrast.
    static let action = dynamic(light: Color(red: 0.122, green: 0.114, blue: 0.102),
                                dark: Color(red: 0.925, green: 0.910, blue: 0.882))
    static let rust = dynamic(light: Color(red: 0.659, green: 0.310, blue: 0.133),
                              dark: Color(red: 0.878, green: 0.576, blue: 0.373))

    /// Quiet material for information cards. Colour identifies the topic on
    /// the small mark; the reading surface stays consistent across topics.
    static let surface = dynamic(light: Color.white.opacity(0.72),
                                 dark: Color.white.opacity(0.055))

    /// Solid ground for a badge that carries white text. Constant, not dynamic:
    /// a lighter red in the dark appearance would lose the white on top of it.
    static let badge = pull(status("blocked"), toward: .black, by: 0.25)

    // MARK: categorical

    /// Distinct hues for repos in the disk breakdown. Opacity steps of one hue
    /// read as "more" and "less" of the same thing, which is exactly the wrong
    /// reading for categories that are merely different.
    static let categorical: [Color] = [
        Color(red: 0.36, green: 0.60, blue: 0.86),
        Color(red: 0.38, green: 0.74, blue: 0.58),
        Color(red: 0.90, green: 0.63, blue: 0.27),
        Color(red: 0.72, green: 0.52, blue: 0.84),
        Color(red: 0.88, green: 0.44, blue: 0.42),
        Color(red: 0.34, green: 0.70, blue: 0.72),
        Color(red: 0.80, green: 0.56, blue: 0.44),
        Color(red: 0.52, green: 0.60, blue: 0.72),
    ]

    static func categorical(_ i: Int) -> Color { categorical[i % categorical.count] }

    // MARK: mechanics

    /// A colour that resolves per appearance, the way system colours do. SwiftUI
    /// has no scheme-aware `Color` of its own; AppKit's dynamic provider follows
    /// the view's effective appearance, which is what `preferredColorScheme`
    /// sets on the window.
    static func dynamic(light: Color, dark: Color) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return NSColor(isDark ? dark : light)
        })
    }

    private static func pull(_ c: Color, toward target: NSColor, by k: CGFloat) -> Color {
        guard let a = NSColor(c).usingColorSpace(.sRGB),
              let b = target.usingColorSpace(.sRGB) else { return c }
        return Color(nsColor: NSColor(srgbRed: a.redComponent + (b.redComponent - a.redComponent) * k,
                                      green: a.greenComponent + (b.greenComponent - a.greenComponent) * k,
                                      blue: a.blueComponent + (b.blueComponent - a.blueComponent) * k,
                                      alpha: 1))
    }
}

/// The type scale. Five sizes; a sixth is a sign the hierarchy is being asked
/// to do a layout's job. Body copy never goes below `caption`, which is the
/// system's own small-text size.
enum TypeScale {
    static let caption: CGFloat = 11
    static let secondary: CGFloat = 12
    static let body: CGFloat = 13
    static let section: CGFloat = 15
    static let title: CGFloat = 20
}

/// Two radii: controls and rows, then cards and sheets.
enum Radius {
    static let control: CGFloat = 8
    static let card: CGFloat = 12
}

/// Hover and press for a row or a list entry. A plain button gives neither, and
/// a row that does not answer the pointer reads as a label; one that does not
/// answer a press reads as broken for the fraction of a second it takes to act.
struct RowButtonStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    var radius: CGFloat = 8
    var inset: CGFloat = 0
    @State private var hover = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .background(
                RoundedRectangle(cornerRadius: radius)
                    .fill(configuration.isPressed ? Palette.pressFill : (hover ? Palette.hoverFill : Color.clear))
                    .padding(.horizontal, inset)
            )
            .contentShape(Rectangle())
            .onHover { hover = $0 }
            .scaleEffect(configuration.isPressed && !reduceMotion ? 0.995 : 1)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.10), value: configuration.isPressed)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: hover)
    }
}

struct PrimaryActionStyle: ButtonStyle {
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .foregroundStyle(.white)
            .padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 8)
                .fill(Palette.brand.opacity(enabled ? (configuration.isPressed ? 0.82 : 1) : 0.38)))
            .contentShape(Rectangle())
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

// MARK: the design's controls

extension Palette {
    private static func hex(_ v: UInt32) -> Color {
        Color(red: Double((v >> 16) & 0xFF) / 255, green: Double((v >> 8) & 0xFF) / 255, blue: Double(v & 0xFF) / 255)
    }
    /// Text on a filled primary button.
    static let onAction = dynamic(light: hex(0xFFFFFF), dark: hex(0x1C1B19))
    static let danger = dynamic(light: hex(0xB93A26), dark: hex(0xC4452F))
    /// The border of an outlined control: a step darker than a card's hairline.
    static let controlLine = dynamic(light: hex(0xCFC9BF), dark: hex(0x5A554E))
    static let quiet = dynamic(light: hex(0xF5F3EF), dark: hex(0x2E2B28))
    static let warnFill = dynamic(light: hex(0xFBF4EA), dark: hex(0x33291C))
    static let warnLine = dynamic(light: hex(0xEBD9BF), dark: hex(0x5A4526))
    static let safeInk = dynamic(light: hex(0x23694A), dark: hex(0x7FD1A6))
    static let agentInk = dynamic(light: hex(0x1F5FA8), dark: hex(0x8DBBF0))
    static let riskInk = dynamic(light: hex(0x9A4B00), dark: hex(0xF0B26B))
    /// What a row, an entry or a quiet button turns under the pointer, and
    /// one step further when pressed: the rail's warm tone, not a grey veil.
    static let hoverFill = dynamic(light: hex(0xF3F0EA), dark: hex(0x2C2926))
    static let pressFill = dynamic(light: hex(0xE9E5DD), dark: hex(0x37332F))
    /// The groove the page tabs sit in.
    static let track = dynamic(light: hex(0xE9E4DA), dark: hex(0x0F0E0D))
    /// The disk map's tiles: green can go, sand wants a look, and the palest
    /// stays where it is.
    static let tileClear = dynamic(light: hex(0xBFE3CF), dark: hex(0x24533D))
    static let tileLook = dynamic(light: hex(0xEDE4D3), dark: hex(0x3E382F))
    static let tileFixed = dynamic(light: hex(0xF3F1ED), dark: hex(0x272522))
    static let field = dynamic(light: hex(0xFAF9F7), dark: hex(0x262422))
}

/// The four buttons the design draws. Drawn here rather than left to the
/// system's bordered styles, so a button looks the same in every window,
/// sheet and offscreen render, in both appearances.
struct WTButtonStyle: ButtonStyle {
    enum Kind { case primary, secondary, quiet, danger }
    var kind: Kind = .secondary
    /// The quiet button's size on any kind, for tight places like a bubble.
    var compact = false
    /// As wide as its card, for the one action a card is about.
    var wide = false
    @Environment(\.isEnabled) private var enabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var hover = false

    func makeBody(configuration: Configuration) -> some View {
        let small: Bool = kind == .quiet || compact
        let pressed: Bool = configuration.isPressed
        let filled: Bool = kind == .primary || kind == .danger
        return configuration.label
            .font(.system(size: small ? 12 : 13, weight: .semibold))
            .lineLimit(1).fixedSize(horizontal: !wide, vertical: true)
            .foregroundStyle(ink)
            .padding(.horizontal, small ? 11 : 16).padding(.vertical, small ? 6 : 9)
            .background(RoundedRectangle(cornerRadius: 8)
                .fill(filled ? fill : (pressed ? Palette.pressFill : (hover && enabled ? hoverTone : fill))))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(stroke, lineWidth: 1))
            // A filled button lifts under the pointer and settles when pressed.
            .brightness(filled && enabled ? (pressed ? -0.06 : (hover ? 0.07 : 0)) : 0)
            .scaleEffect(pressed && !reduceMotion ? 0.98 : 1)
            .opacity(enabled ? 1 : 0.45)
            .contentShape(Rectangle())
            .onHover { hover = $0 }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: hover)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.08), value: pressed)
    }

    private var hoverTone: Color { kind == .quiet ? Palette.pressFill : Palette.hoverFill }

    private var ink: Color {
        switch kind {
        case .primary: return Palette.onAction
        case .danger: return .white
        case .secondary, .quiet: return Color.primary
        }
    }
    private var fill: Color {
        switch kind {
        case .primary: return Palette.action
        case .danger: return Palette.danger
        case .secondary: return Palette.cardFill
        case .quiet: return Palette.quiet
        }
    }
    private var stroke: Color {
        switch kind {
        case .primary: return Palette.action
        case .danger: return Palette.danger
        case .secondary: return Palette.controlLine
        case .quiet: return Palette.line
        }
    }
}

extension ButtonStyle where Self == WTButtonStyle {
    static func wt(_ kind: WTButtonStyle.Kind, compact: Bool = false, wide: Bool = false) -> WTButtonStyle {
        WTButtonStyle(kind: kind, compact: compact, wide: wide)
    }
}

/// An uppercase group label, as above every card in the design.
struct GroupLabel: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text.uppercased())
            .font(.system(size: 11, weight: .semibold)).tracking(0.5)
            .foregroundStyle(Palette.muted)
    }
}

/// The design's card: white, 12pt corners, a warm hairline.
struct CardBox<Content: View>: View {
    @ViewBuilder var content: () -> Content
    var body: some View {
        VStack(alignment: .leading, spacing: 0) { content() }
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 12).fill(Palette.cardFill))
            .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Palette.line, lineWidth: 1))
    }
}

/// The trash button: neutral at rest, red under the pointer, so what it does
/// is plain before the click.
struct TrashButtonStyle: ButtonStyle {
    var side: CGFloat = 32
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var hover = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .foregroundStyle(hover ? Palette.danger : Color.primary)
            .frame(width: side, height: side)
            .background(RoundedRectangle(cornerRadius: 8)
                .fill(hover ? Palette.danger.opacity(configuration.isPressed ? 0.18 : 0.10) : Palette.cardFill))
            .overlay(RoundedRectangle(cornerRadius: 8)
                .strokeBorder(hover ? Palette.danger.opacity(0.55) : Palette.line, lineWidth: 1))
            .scaleEffect(configuration.isPressed && !reduceMotion ? 0.96 : 1)
            .contentShape(Rectangle())
            .onHover { hover = $0 }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: hover)
    }
}

/// A size that counts up to where it lands.
struct CountUp: View, Animatable {
    var kb: Double
    var animatableData: Double {
        get { kb }
        set { kb = newValue }
    }
    var body: some View { Text(Store.human(Int(kb))) }
}
