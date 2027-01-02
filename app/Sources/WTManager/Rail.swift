import SwiftUI
import WTManagerKit

/// The places in the window, down its left edge. What is inside the place you
/// are in is the top bar's job (`TopBar.tabs`).
struct Rail: View {
    @ObservedObject var store: Store
    /// As wide as the window's own buttons, so the name above the page and the
    /// page itself start on one line.
    static let width: CGFloat = TopBar.buttons

    var body: some View {
        VStack(spacing: 4) {
            place("Space", .space, .space, key: "1")
            place("Clean up", .folders, .folders, key: "2", count: store.safeFolderCount, of: "safe to delete")
            place("Running", .running, .running, key: "3", count: store.runningCount, of: "running")
            place("Kept files", .kept, .kept, key: "4")
            Spacer(minLength: 8)
            place("Mascots", .mascots, .mascots)
            item("Settings", .settings, on: false, help: "Settings (⌘,)") { store.showingSettings = true }
        }
        .padding(.vertical, 12)
        .frame(width: Self.width)
        .frame(maxHeight: .infinity)
        .background(Palette.rail)
        .overlay(alignment: .trailing) { Rectangle().fill(Palette.line).frame(width: 1) }
        .accessibilityElement(children: .contain).accessibilityLabel("Places")
    }

    private func place(_ title: String, _ page: Store.Page, _ glyph: RailGlyph, key: String = "", count: Int = 0, of: String = "") -> some View {
        item(title, glyph, on: store.page == page, count: count,
             help: title + (key.isEmpty ? "" : " (⌘\(key))") + (count > 0 ? " · \(count) \(of)" : "")) { store.go(page) }
    }

    private func item(_ title: String, _ glyph: RailGlyph, on: Bool, count: Int = 0, help: String,
                      action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 5) {
                RailIcon(glyph: glyph, on: on)
                    .overlay(alignment: .topTrailing) {
                        if count > 0 {
                            Text(count > 99 ? "99+" : "\(count)").font(.system(size: 10, weight: .bold)).monospacedDigit()
                                .foregroundStyle(Palette.onAction).padding(.horizontal, 4).frame(minWidth: 16, minHeight: 16)
                                .background(Capsule().fill(Palette.action)).fixedSize().offset(x: 14, y: -7)
                        }
                    }
                Text(title).font(.system(size: TypeScale.caption, weight: on ? .semibold : .medium)).lineLimit(1)
            }
            .foregroundStyle(on ? Color.primary : Palette.muted)
            .frame(width: Self.width - 14, height: 58)
            .background(RoundedRectangle(cornerRadius: 10).fill(on ? Palette.cardFill : Color.clear))
            .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(on ? Palette.line : Color.clear, lineWidth: 1))
        }
        .buttonStyle(RowButtonStyle(radius: 10))
        .help(help).accessibilityLabel(help)
        .accessibilityAddTraits(on ? .isSelected : [])
    }
}

/// The app's own icons, drawn on a 24-point square. Each has one part that
/// turns rust when you are there.
enum RailGlyph {
    case space, folders, running, kept, mascots, settings

    /// The outline.
    var line: Path {
        Path { p in
            func box(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ r: CGFloat) {
                p.addRoundedRect(in: CGRect(x: x, y: y, width: w, height: h), cornerSize: CGSize(width: r, height: r), style: .continuous)
            }
            func run(_ pts: (CGFloat, CGFloat)...) { p.addLines(pts.map { CGPoint(x: $0.0, y: $0.1) }) }
            func bend(_ pts: [(CGFloat, CGFloat)], _ r: CGFloat) {
                for i in 1..<(pts.count - 1) {
                    p.addArc(tangent1End: CGPoint(x: pts[i].0, y: pts[i].1), tangent2End: CGPoint(x: pts[i + 1].0, y: pts[i + 1].1), radius: r)
                }
                p.addLine(to: CGPoint(x: pts[pts.count - 1].0, y: pts[pts.count - 1].1))
            }
            switch self {
            case .space: // the disk map
                box(3, 3, 9, 18, 2.5); box(15, 13, 6, 8, 2.2)
            case .folders: // a folder, checked
                p.move(to: CGPoint(x: 3, y: 12))
                bend([(3, 12), (3, 4.5), (9.5, 4.5), (11.5, 7), (21, 7), (21, 19.5), (3, 19.5), (3, 12)], 2.2)
            case .running: // a screen with a pulse
                box(2.5, 3.5, 19, 13.5, 3); run((8.5, 20.5), (15.5, 20.5))
            case .kept: // a box with its lid on
                box(2.5, 4, 19, 5, 1.6)
                p.move(to: CGPoint(x: 4.5, y: 9))
                bend([(4.5, 9), (4.5, 20), (19.5, 20), (19.5, 9)], 2.4)
            case .mascots: // a small creature
                p.move(to: CGPoint(x: 12, y: 20.5))
                bend([(12, 20.5), (4, 20.5), (4, 3.5), (9, 7.5), (15, 7.5), (20, 3.5), (20, 20.5), (12, 20.5)], 1.6)
            case .settings: // two sliders
                run((3, 8), (12.4, 8)); run((18.6, 8), (21, 8)); run((3, 16), (5.4, 16)); run((11.6, 16), (21, 16))
            }
        }
    }

    /// The part that says what it is, and whether it is filled or drawn.
    var mark: (path: Path, filled: Bool) {
        func run(_ pts: (CGFloat, CGFloat)...) -> Path { Path { $0.addLines(pts.map { CGPoint(x: $0.0, y: $0.1) }) } }
        switch self {
        case .space: return (Path(roundedRect: CGRect(x: 14.2, y: 2.2, width: 7.6, height: 8), cornerRadius: 2.4, style: .continuous), true)
        case .folders: return (run((8.4, 13.2), (11, 15.8), (15.8, 10.8)), false)
        case .running: return (run((6, 10.4), (8.8, 10.4), (10.6, 7), (13.2, 13.4), (14.8, 10.4), (18, 10.4)), false)
        case .kept: return (run((9.4, 13), (14.6, 13)), false)
        case .mascots: return (Path { $0.addEllipse(in: CGRect(x: 7.6, y: 11.2, width: 2.4, height: 3.4)); $0.addEllipse(in: CGRect(x: 14, y: 11.2, width: 2.4, height: 3.4)) }, true)
        case .settings: return (Path { $0.addEllipse(in: CGRect(x: 13, y: 5.5, width: 5, height: 5)); $0.addEllipse(in: CGRect(x: 6, y: 13.5, width: 5, height: 5)) }, false)
        }
    }
}

struct RailIcon: View {
    let glyph: RailGlyph
    let on: Bool
    private static let pen = StrokeStyle(lineWidth: 1.7, lineCap: .round, lineJoin: .round)
    var body: some View {
        let mark = glyph.mark, ink = on ? Palette.rust : Palette.muted
        ZStack {
            glyph.line.stroke(on ? Color.primary : Palette.muted, style: Self.pen)
            if mark.filled { mark.path.fill(ink) } else { mark.path.stroke(ink, style: Self.pen) }
        }
        .frame(width: 24, height: 24)
        .accessibilityHidden(true)
    }
}
