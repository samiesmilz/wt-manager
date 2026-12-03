import SwiftUI
import WTManagerKit

/// The Mascots studio: live interactive stage, cast picker, colour-swatched coats,
/// custom picture uploader, desktop scale, and behaviour controls.
struct MascotsView: View {
    @ObservedObject var store: Store
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var previewMood: String? = nil
    @State private var previewWalk = false
    @State private var stageHop = false

    private static let previewMoods: [(id: String?, label: String, eyes: String, tint: String)] = [
        (nil,        "Live",    "open",   "#3fb27f"),
        ("calm",     "Calm",    "open",   "#3fb27f"),
        ("proud",    "Proud",   "open",   "#3fb27f"),
        ("working",  "Working", "shut",   "#4a9fd8"),
        ("nudging",  "Nudging", "glance", "#e0a33c"),
        ("alarmed",  "Alarmed", "wide",   "#e0604c"),
        ("asleep",   "Asleep",  "shut",   "#8b93a1"),
    ]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Mascots")
                            .font(.system(size: 20, weight: .semibold, design: .rounded))
                        Text("Pick the one that keeps you company. Rub to pet it on the desktop; its face tracks your repos and disk.")
                            .font(.system(size: 11)).foregroundStyle(Palette.muted)
                    }
                    Spacer(minLength: 12)
                    if store.mascot != nil {
                        Button {
                            store.surpriseMascot()
                            bounceStage()
                        } label: {
                            Label("Surprise me", systemImage: "shuffle")
                                .font(.system(size: 11, weight: .medium))
                        }
                        .buttonStyle(.wt(.quiet))
                        .help("Pick a random character and coat")
                    }
                }
                if let mascot = store.mascot {
                    stage(mascot)
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 128), spacing: 12)], spacing: 12) {
                        ForEach(mascot.figures) { card($0, mascot) }
                        if OwnFace.exists { ownCard }
                    }
                    coats(mascot)
                }
                behaviour
            }
            .padding(20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    // MARK: live preview stage

    private func stage(_ mascot: Mascot) -> some View {
        let activeFigure = mascot.figures.first(where: { $0.id == store.figure })
        let rooted = MascotWander.staysRooted(figure: store.figure)
        let moodSpec = Self.previewMoods.first(where: { $0.id == previewMood }) ?? Self.previewMoods[0]
        return HStack(alignment: .center, spacing: 20) {
            ZStack(alignment: .bottom) {
                Ellipse()
                    .fill(Color.black.opacity(0.16))
                    .frame(width: stageHop ? 48 : 66, height: 10)
                    .offset(y: 2)
                if store.usingOwnImage, let image = OwnFace.image(fitting: 96, tint: nil) {
                    Image(nsImage: image).interpolation(.none)
                        .offset(y: stageHop ? -10 : 0)
                } else {
                    LiveStagePortrait(
                        mascot: mascot,
                        figureId: store.figure,
                        coat: store.skin,
                        mood: previewMood ?? store.face?.mood ?? "calm",
                        eyes: previewMood == nil ? (store.face?.eyes ?? "open") : moodSpec.eyes,
                        tint: previewMood == nil ? (store.face?.tint ?? "#3fb27f") : moodSpec.tint,
                        walking: previewWalk && !rooted,
                        still: reduceMotion
                    )
                    .offset(y: stageHop ? -10 : 0)
                }
            }
            .frame(width: 116, height: 110)
            .background(RoundedRectangle(cornerRadius: 12).fill(Palette.ground))
            .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Palette.line))
            .contentShape(RoundedRectangle(cornerRadius: 12))
            .onTapGesture {
                bounceStage()
                store.onPetMascot?()
            }
            .help("Click to pet \(store.currentMascotName)")

            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(store.currentMascotName)
                        .font(.system(size: 16, weight: .semibold, design: .rounded))
                    if !store.usingOwnImage {
                        Text(store.skin)
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(Palette.ink(Palette.mascot))
                            .padding(.horizontal, 7).padding(.vertical, 2)
                            .background(Capsule().fill(Palette.wash(Palette.mascot)))
                    }
                }
                if let tell = activeFigure?.tell {
                    Text(tell.prefix(1).uppercased() + tell.dropFirst())
                        .font(.system(size: 12)).foregroundStyle(Palette.muted)
                } else {
                    Text("Your own custom picture, rendered as crisp pixels.")
                        .font(.system(size: 12)).foregroundStyle(Palette.muted)
                }

                if !store.usingOwnImage {
                    HStack(spacing: 5) {
                        ForEach(Self.previewMoods, id: \.label) { item in
                            let on = previewMood == item.id
                            Button(item.label) { previewMood = item.id }
                                .buttonStyle(.plain)
                                .font(.system(size: 10.5, weight: on ? .semibold : .regular))
                                .padding(.horizontal, 8).padding(.vertical, 4)
                                .foregroundStyle(on ? Palette.ink(Palette.mascot) : Palette.muted)
                                .background(Capsule().fill(on ? Palette.wash(Palette.mascot) : Color.primary.opacity(0.05)))
                                .overlay(Capsule().strokeBorder(on ? Palette.mascot : .clear, lineWidth: 1))
                        }
                    }
                }

                HStack(spacing: 8) {
                    if !store.usingOwnImage && !rooted {
                        Button(previewWalk ? "Standing pose" : "Preview walk") {
                            previewWalk.toggle()
                        }
                        .buttonStyle(.wt(.quiet))
                    }
                    if store.floatingMascot {
                        Button("Pet \(store.currentMascotName)") {
                            bounceStage()
                            store.onPetMascot?()
                        }
                        .buttonStyle(.wt(.quiet))
                        Button(rooted ? "Catch a breeze" : "Take a stroll") {
                            store.onStrollNow?()
                        }
                        .buttonStyle(.wt(.quiet))
                    }
                }
            }
            Spacer(minLength: 0)
        }
        .padding(16)
        .background(RoundedRectangle(cornerRadius: 12).fill(Palette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Palette.line))
    }

    private func bounceStage() {
        guard !reduceMotion else { return }
        withAnimation(.easeOut(duration: 0.16)) { stageHop = true }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) {
            withAnimation(.spring(response: 0.28, dampingFraction: 0.55)) { stageHop = false }
        }
    }

    // MARK: cast

    private func card(_ figure: Mascot.Figure, _ mascot: Mascot) -> some View {
        let selected = store.figure == figure.id
        let coat = selected ? store.skin : store.savedCoat(for: figure.id)
        let still = reduceMotion
        return Button {
            store.selectFigure(figure.id)
            bounceStage()
        } label: {
            VStack(spacing: 8) {
                AnimatedMascotPortrait(mascot: mascot, figureId: figure.id, coat: coat, still: still)
                    .frame(height: 72)
                VStack(spacing: 2) {
                    Text(figure.name).font(.system(size: 12, weight: .semibold))
                    // Two lines' room for every tell, so the cards stay one height.
                    Text(figure.tell).font(.system(size: 11)).foregroundStyle(Palette.muted)
                        .multilineTextAlignment(.center).lineLimit(2)
                        .frame(height: 28, alignment: .top)
                }
            }
            .frame(maxWidth: .infinity).padding(.vertical, 14).padding(.horizontal, 8)
            .background(RoundedRectangle(cornerRadius: 12)
                .fill(selected ? Palette.mascot.opacity(0.10) : Palette.cardFill))
            .overlay(RoundedRectangle(cornerRadius: 12)
                .strokeBorder(selected ? Palette.mascot : Color.primary.opacity(0.08),
                              lineWidth: selected ? 1.5 : 1))
            .contentShape(RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(figure.name), \(figure.tell)")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private var ownCard: some View {
        let selected = store.figure == Store.ownFigure
        return Button { store.selectFigure(Store.ownFigure) } label: {
            VStack(spacing: 8) {
                SwiftUI.Group {
                    if let image = OwnFace.image(fitting: 69, tint: nil) {
                        Image(nsImage: image).interpolation(.none)
                    }
                }
                .frame(height: 72)
                VStack(spacing: 2) {
                    Text("Yours").font(.system(size: 12, weight: .semibold))
                    Text("your own picture").font(.system(size: 11)).foregroundStyle(Palette.muted)
                        .frame(height: 28, alignment: .top)
                }
            }
            .frame(maxWidth: .infinity).padding(.vertical, 14)
            .background(RoundedRectangle(cornerRadius: 12)
                .fill(selected ? Palette.mascot.opacity(0.10) : Palette.cardFill))
            .overlay(RoundedRectangle(cornerRadius: 12)
                .strokeBorder(selected ? Palette.mascot : Color.primary.opacity(0.08),
                              lineWidth: selected ? 1.5 : 1))
            .contentShape(RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Your own picture")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    // MARK: look

    /// What it wears: the coat (remembered per character), or a picture of your own instead.
    @ViewBuilder
    private func coats(_ mascot: Mascot) -> some View {
        divider
        section("Look") {
            if !store.usingOwnImage {
                row("Coat", "Remembered per character. Swatches show fur, shade and highlight.") { EmptyView() }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 102), spacing: 6)], alignment: .leading, spacing: 6) {
                    ForEach(mascot.skins.keys.sorted(), id: \.self) { coat in
                        let on = store.skin == coat
                        let palette = mascot.skins[coat] ?? [:]
                        Button { store.selectSkin(coat) } label: {
                            HStack(spacing: 6) {
                                coatSwatch(palette)
                                Text(coat).font(.system(size: 11, weight: on ? .semibold : .regular))
                                    .lineLimit(1)
                                Spacer(minLength: 0)
                            }
                            .padding(.horizontal, 9).padding(.vertical, 5)
                            .foregroundStyle(on ? Palette.ink(Palette.mascot) : .primary)
                            .background(Capsule().fill(on ? Palette.wash(Palette.mascot) : Color.primary.opacity(0.05)))
                            .overlay(Capsule().strokeBorder(on ? Palette.mascot : .clear, lineWidth: 1))
                            .contentShape(Capsule())
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(on ? .isSelected : [])
                    }
                }
                .padding(.horizontal, 14).padding(.bottom, 12)
                Hairline().padding(.horizontal, 14)
            }
            row("Your own picture", OwnFace.exists ? "Shown in place of a character, with the same status badge."
                                                   : "Any image, drawn as pixels like the cast.") {
                HStack(spacing: 8) {
                    if OwnFace.exists {
                        Button("Forget") {
                            OwnFace.forget()
                            store.selectFigure(mascot.defaultFigure)
                        }
                    }
                    Button(OwnFace.exists ? "Choose another…" : "Choose…") { store.chooseOwnImage() }
                }
                .controlSize(.small)
            }
        }
    }

    private func coatSwatch(_ palette: [String: String]) -> some View {
        HStack(spacing: 1) {
            ForEach(["fur", "fur_dark", "pale"], id: \.self) { slot in
                let c = palette[slot].flatMap(Ink.color).map(Color.init(nsColor:)) ?? Color.secondary.opacity(0.3)
                Rectangle().fill(c).frame(width: 5, height: 10)
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: 2))
        .overlay(RoundedRectangle(cornerRadius: 2).strokeBorder(Color.primary.opacity(0.18), lineWidth: 0.5))
    }

    // MARK: behaviour

    private var behaviour: some View {
        VStack(alignment: .leading, spacing: 22) {
            divider
            section("Behaviour") {
                toggleRow("Show it on the desktop",
                          "A companion that stays when the window is closed. Click to open, drag to move, rub to pet.",
                          $store.floatingMascot)
                Hairline().padding(.horizontal, 14)
                row("Desktop size", "How large the companion sits on your desktop.") {
                    Picker("Desktop size", selection: $store.mascotScale) {
                        Text("Small").tag("small")
                        Text("Medium").tag("medium")
                        Text("Large").tag("large")
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(width: 190)
                }
                .disabled(!store.floatingMascot)
                .opacity(store.floatingMascot ? 1 : 0.5)
                Hairline().padding(.horizontal, 14)
                toggleRow("Let it wander", "Short strolls across the screen now and then. Off with Reduce Motion.",
                          $store.mascotWanders)
                    .disabled(!store.floatingMascot)
                    .opacity(store.floatingMascot ? 1 : 0.5)
                Hairline().padding(.horizontal, 14)
                toggleRow("PR speech bubbles", "Announces merged pull requests and finished reviews right beside the companion.",
                          $store.mergeNudges)
                if store.floatingMascot {
                    Hairline().padding(.horizontal, 14)
                    row("Position", "Put the companion back in its default corner.") {
                        Button("Reset position") { store.onResetMascotPosition?() }
                            .controlSize(.small)
                    }
                }
            }
        }
    }

    // MARK: parts

    private var divider: some View {
        Rectangle().fill(Color.primary.opacity(0.08)).frame(height: 1)
    }

    /// A titled group of rows on one card, the way System Settings does it.
    private func section<C: View>(_ title: String, @ViewBuilder _ content: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title.uppercased())
                .font(.system(size: 11, weight: .semibold)).tracking(0.6)
                .foregroundStyle(Palette.muted)
                .padding(.leading, 2)
            VStack(alignment: .leading, spacing: 0) { content() }
                .background(RoundedRectangle(cornerRadius: 12).fill(Palette.cardFill))
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Palette.line))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// A label with one line of what it means, and its control on the right.
    private func row<C: View>(_ title: String, _ detail: String, @ViewBuilder _ control: () -> C) -> some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 12, weight: .medium))
                Text(detail).font(.system(size: 11)).foregroundStyle(Palette.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            control()
        }
        .padding(.horizontal, 14).padding(.vertical, 11)
    }

    private func toggleRow(_ title: String, _ detail: String, _ isOn: Binding<Bool>) -> some View {
        row(title, detail) {
            Toggle("", isOn: isOn).labelsHidden()
                .toggleStyle(.switch).controlSize(.small)
                .tint(Palette.mascot)
                .accessibilityLabel(title)
        }
    }
}

/// Isolated pulse observer for the live studio stage.
private struct LiveStagePortrait: View {
    let mascot: Mascot
    let figureId: String
    let coat: String
    let mood: String
    let eyes: String
    let tint: String
    let walking: Bool
    let still: Bool
    @ObservedObject private var pulse = Pulse.shared

    var body: some View {
        let frame = still ? 0 : (walking ? pulse.tick % 16 : pulse.wag)
        let activeEyes = !still && eyes == "open" && pulse.blinking ? "shut" : eyes
        if let image = mascot.image(figure: figureId, gauge: 0, eyes: activeEyes, frame: frame,
                                    skin: coat, tint: tint, fitting: 96, mood: mood,
                                    detailed: true, showSignal: true, walking: walking) {
            Image(nsImage: image).interpolation(.none)
        }
    }
}

/// Isolated pulse observer so the 4.5 Hz animation tick only redraws the
/// character portraits rather than re-evaluating the entire Mascots page.
private struct AnimatedMascotPortrait: View {
    let mascot: Mascot
    let figureId: String
    let coat: String
    let still: Bool
    @ObservedObject private var pulse = Pulse.shared

    var body: some View {
        if let image = mascot.image(figure: figureId, gauge: 0,
                                    eyes: !still && pulse.blinking ? "shut" : "open",
                                    frame: still ? 0 : pulse.wag, skin: coat, tint: "#3fb27f",
                                    fitting: 69, detailed: true, showSignal: false) {
            Image(nsImage: image).interpolation(.none)
        }
    }
}
