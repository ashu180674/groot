// Groot's seedling: round body, two leaves on a short stem, two dot eyes. It is
// the only character Groot has, and its leaves say what Groot is doing wherever
// it appears: by the cursor (the buddy), in the panel's header, in the menu bar
// and, still and idle, as the app icon (`clients/macos/icon/`).
//
//   idle       leaves at rest, swaying a little
//   listening  leaves raised, the body pulsing with your voice
//   thinking   leaves turning
//   speaking   leaves bobbing, the mouth talking
//   error      wilted: leaves drooping, autumn colours
//   stopped    a shrug

import AppKit
import SwiftUI

enum BuddyState {
    case idle, listening, thinking, speaking, error, stopped
}

/// What every seedling on screen shows: Groot's state and, while it listens,
/// how loud the microphone is.
@MainActor
final class SeedlingModel: ObservableObject {
    @Published var state = BuddyState.idle
    /// Microphone loudness while listening, 0 to 1.
    @Published var level: Float = 0
}

/// The seedling, animated: redrawn every frame at any size.
struct SeedlingView: View {
    @ObservedObject var model: SeedlingModel
    var size: CGFloat = Seedling.size

    var body: some View {
        TimelineView(.animation) { timeline in
            Seedling(state: model.state, level: model.level, t: timeline.date.timeIntervalSinceReferenceDate)
                .scaleEffect(size / Seedling.size)
                .frame(width: size, height: size)
        }
    }
}

/// The seedling at one moment, drawn in a 48-point square. Its parts have
/// whole-point sizes: SwiftUI rounds frames to pixels, which would make two
/// 4.5-point eyes come out different sizes.
struct Seedling: View {
    enum Style {
        /// In colour, with a face.
        case color
        /// One colour with the eyes cut out, for the menu bar.
        case glyph
    }

    nonisolated static let size: CGFloat = 48

    let state: BuddyState
    var level: Float = 0
    /// Seconds, driving the animations; a fixed value gives one still frame.
    let t: Double
    var style = Style.color

    var body: some View {
        ZStack {
            leaves
                .offset(y: -13)
            bulb
                .offset(y: 7)
        }
        .scaleEffect(style == .glyph ? 1 : breathing)
        .frame(width: Self.size, height: Self.size)
    }

    private var wilted: Bool { state == .error }

    private var breathing: CGFloat {
        switch state {
        case .listening: 1 + CGFloat(level) * 0.15
        default: 1 + 0.03 * sin(2 * .pi * t / 3)
        }
    }

    /// The angle each leaf makes with the stem, by state. The glyph holds the
    /// pose without moving.
    private var spread: Double {
        let moving = style == .color
        return switch state {
        case .idle: 32 + (moving ? 5 * sin(t * 1.5) : 0)
        case .listening: 52
        case .thinking: 30
        case .speaking: 42 + (moving ? 6 * sin(t * 6) : 0)
        case .error: -28
        case .stopped: 18 + (moving ? 25 * abs(sin(t * 8)) : 0)
        }
    }

    private var leafFill: AnyShapeStyle {
        switch (style, wilted) {
        case (.glyph, _): AnyShapeStyle(Color.black)
        case (.color, true): AnyShapeStyle(Palette.Seedling.wiltedLeaf)
        case (.color, false):
            AnyShapeStyle(
                LinearGradient(
                    colors: [Palette.Seedling.leafLight, Palette.Seedling.leaf], startPoint: .top,
                    endPoint: .bottom))
        }
    }

    private var bodyFill: AnyShapeStyle {
        switch (style, wilted) {
        case (.glyph, _): AnyShapeStyle(Color.black)
        case (.color, true):
            AnyShapeStyle(
                LinearGradient(
                    colors: [Palette.Seedling.wiltedBodyLight, Palette.Seedling.wiltedBody], startPoint: .top,
                    endPoint: .bottom))
        case (.color, false):
            AnyShapeStyle(
                LinearGradient(
                    colors: [Palette.Seedling.bodyLight, Palette.Seedling.body], startPoint: .top,
                    endPoint: .bottom))
        }
    }

    private var leaves: some View {
        let spin = state == .thinking && style == .color ? (t * 180).truncatingRemainder(dividingBy: 360) : 0
        return ZStack {
            Capsule()
                .fill(leafFill)
                .frame(width: 3, height: 12)
                .offset(y: 5)
            // A positive spread lifts each leaf's outer tip; a negative one droops it.
            leaf.rotationEffect(.degrees(spread), anchor: .trailing).offset(x: -6.5)
            leaf.rotationEffect(.degrees(-spread), anchor: .leading).offset(x: 6.5)
        }
        .rotation3DEffect(.degrees(spin), axis: (x: 0, y: 1, z: 0))
    }

    private var leaf: some View {
        Ellipse()
            .fill(leafFill)
            .frame(width: 13, height: 8)
    }

    /// The round body, with its face.
    @ViewBuilder
    private var bulb: some View {
        switch style {
        case .color:
            ZStack {
                Circle()
                    .fill(bodyFill)
                    .frame(width: 30, height: 30)
                face
            }
        case .glyph:
            // The eyes are holes, so the glyph reads in a light or a dark menu bar.
            ZStack {
                Circle().fill(bodyFill).frame(width: 30, height: 30)
                eyes(size: 6, blinking: false).blendMode(.destinationOut)
            }
            .compositingGroup()
        }
    }

    private var face: some View {
        // A blink every four seconds.
        let blinking = t.truncatingRemainder(dividingBy: 4) < 0.12
        return ZStack {
            eyes(size: 5, blinking: blinking)
            mouth.offset(y: 7)
        }
    }

    private func eyes(size: CGFloat, blinking: Bool) -> some View {
        HStack(spacing: 8) {
            eye(size: size, blinking: blinking)
            eye(size: size, blinking: blinking)
        }
        .offset(y: -2)
    }

    private func eye(size: CGFloat, blinking: Bool) -> some View {
        Circle()
            .fill(Palette.Seedling.ink)
            .frame(width: size, height: size)
            .scaleEffect(x: 1, y: blinking ? 0.15 : 1)
    }

    @ViewBuilder
    private var mouth: some View {
        if state == .speaking {
            Capsule()
                .fill(Palette.Seedling.ink)
                .frame(width: 6, height: 2 + 3 * abs(sin(t * 11)))
        } else {
            Smile(frown: wilted)
                .stroke(Palette.Seedling.ink, style: StrokeStyle(lineWidth: 1.4, lineCap: .round))
                .frame(width: 7, height: 3)
        }
    }

    /// The menu bar's picture of a state: a template image macOS tints for a
    /// light or dark menu bar. Made once per state.
    @MainActor
    static func glyph(_ state: BuddyState) -> NSImage {
        if let made = glyphs[state] { return made }
        let side: CGFloat = 20
        let renderer = ImageRenderer(
            // A little headroom, so raised leaves aren't cut off.
            content: Seedling(state: state, t: 0, style: .glyph)
                .scaleEffect(side / size * 0.92)
                .frame(width: side, height: side))
        renderer.scale = 2
        let image =
            renderer.cgImage.map { NSImage(cgImage: $0, size: NSSize(width: side, height: side)) }
            ?? NSImage(size: NSSize(width: side, height: side))
        image.isTemplate = true
        image.accessibilityDescription = "Groot"
        glyphs[state] = image
        return image
    }

    @MainActor private static var glyphs: [BuddyState: NSImage] = [:]
}

private struct Smile: Shape {
    let frown: Bool

    func path(in rect: CGRect) -> Path {
        var path = Path()
        let low = frown ? rect.minY : rect.maxY
        let high = frown ? rect.maxY : rect.minY
        path.move(to: CGPoint(x: rect.minX, y: high))
        path.addQuadCurve(to: CGPoint(x: rect.maxX, y: high), control: CGPoint(x: rect.midX, y: low + (low - high)))
        return path
    }
}
