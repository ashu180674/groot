// The Mac's displays, and waiting for the screen to answer a step.
//
// Displays are numbered the same way every time: the main display is 1, the
// others follow left to right, then top to bottom. Every point here is in the
// global space CGEvent and the window list use: top-left origin, Y down.
//
// Instead of sleeping a fixed time after a step, the helper compares small gray
// thumbnails of the task's display: it waits until the screen changes and then
// holds still, and gives up early when nothing changes at all.

import AppKit
import ScreenCaptureKit

/// One active display, as Groot numbers them.
struct Display: Equatable {
    let id: CGDirectDisplayID
    /// 1-based: 1 is the main display.
    let number: Int
    let bounds: CGRect
    let name: String

    /// Every active display: main first, then left to right, top to bottom.
    @MainActor static func all() -> [Display] {
        var count: UInt32 = 0
        var ids = [CGDirectDisplayID](repeating: 0, count: 16)
        guard CGGetActiveDisplayList(16, &ids, &count) == .success else { return [] }
        let main = CGMainDisplayID()
        let names = Dictionary(
            NSScreen.screens.compactMap { screen in
                (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber).map {
                    (CGDirectDisplayID($0.uint32Value), screen.localizedName)
                }
            }, uniquingKeysWith: { first, _ in first })
        let sorted = ids.prefix(Int(count)).sorted { a, b in
            if (a == main) != (b == main) { return a == main }
            let (left, right) = (CGDisplayBounds(a), CGDisplayBounds(b))
            return (left.minX, left.minY) < (right.minX, right.minY)
        }
        return sorted.enumerated().map { index, id in
            Display(id: id, number: index + 1, bounds: CGDisplayBounds(id), name: names[id] ?? "Display \(index + 1)")
        }
    }

    /// The display holding most of `area`, or nil when it is on none.
    static func most(of area: CGRect, in displays: [Display]) -> Display? {
        let covered = displays.map { display -> (Display, Double) in
            let overlap = display.bounds.intersection(area)
            return (display, overlap.isNull ? 0 : overlap.width * overlap.height)
        }
        guard let best = covered.max(by: { $0.1 < $1.1 }), best.1 > 0 else { return nil }
        return best.0
    }

    /// Where a window of `size` goes to sit in the middle of this display's
    /// usable area (below the menu bar, beside the Dock), shrunk to fit.
    @MainActor func placement(for size: CGSize) -> CGRect {
        let usable = visibleBounds()
        let fitted = CGSize(width: min(size.width, usable.width), height: min(size.height, usable.height))
        return CGRect(
            x: usable.midX - fitted.width / 2, y: usable.midY - fitted.height / 2,
            width: fitted.width, height: fitted.height)
    }

    /// The display less the menu bar and the Dock, in global (top-left) points.
    @MainActor private func visibleBounds() -> CGRect {
        guard
            let screen = NSScreen.screens.first(where: {
                ($0.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value == id
            }), let primary = NSScreen.screens.first
        else { return bounds }
        // AppKit measures up from the primary display's bottom edge.
        let visible = screen.visibleFrame
        return CGRect(
            x: visible.minX, y: primary.frame.maxY - visible.maxY, width: visible.width, height: visible.height)
    }
}

/// How long a step waits for the screen to answer it.
struct Patience: Equatable {
    /// Nothing has changed by now: the step had no visible effect.
    let react: Duration
    /// After a change, the screen must hold still this long.
    let quiet: Duration
    /// Never wait longer than this, even while the screen keeps moving.
    let limit: Duration
    /// Once the step has visibly done something, wait at most this much more
    /// for stillness: a playing video or a spinner never holds still, and
    /// the next screenshot shows what the step did all the same.
    let afterChange: Duration

    /// A click, a key, typing, a scroll or a drag.
    static let input = Patience(
        react: .milliseconds(800), quiet: .milliseconds(200), limit: .milliseconds(1500),
        afterChange: .milliseconds(500))
    /// Opening an app or a site, which can take a while to draw.
    static let opening = Patience(
        react: .seconds(3), quiet: .milliseconds(500), limit: .seconds(4), afterChange: .milliseconds(1500))

    /// For the step that ends a task: over as soon as the screen has changed.
    /// One that changes nothing is still given as long to do something.
    var untilChange: Patience {
        Patience(react: react, quiet: .zero, limit: limit, afterChange: .zero)
    }
}

/// Watches the screen from just before a step until it has answered.
@MainActor
struct ScreenWatch {
    /// Each pixel is one of these on a side, roughly, in screen points.
    private static let thumbnailWidth = 320
    /// A thumbnail pixel this much brighter or darker counts as changed.
    private static let pixelThreshold = 12
    /// This many changed pixels count as a change: one is noise.
    private static let changedPixels = 2

    private let content: SCShareableContent
    private let hidden: [SCRunningApplication]
    private var before: [CGDirectDisplayID: [UInt8]] = [:]

    /// A thumbnail of each display in `displays` as it is before the step.
    static func start(_ displays: [CGDirectDisplayID], hidden: (SCRunningApplication) -> Bool) async throws
        -> ScreenWatch
    {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        var watch = ScreenWatch(content: content, hidden: content.applications.filter(hidden))
        for id in displays {
            watch.before[id] = try await watch.thumbnail(id)
        }
        return watch
    }

    /// Waits until the display `display()` names (asked again on every look, as
    /// a newly opened app picks its own) has changed and held still. False when
    /// nothing changed within `patience.react`. `check` throws to stop at once.
    func settle(on display: () -> CGDirectDisplayID?, patience: Patience, check: () throws -> Void) async throws
        -> Bool
    {
        let clock = ContinuousClock()
        let start = clock.now
        var last: [UInt8]?
        var changedAt: ContinuousClock.Instant?
        var firstChange: ContinuousClock.Instant?
        while clock.now - start < patience.limit {
            try await Task.sleep(for: .milliseconds(40))
            try check()
            if let firstChange, clock.now - firstChange >= patience.afterChange { return true }
            guard let id = display() ?? before.keys.first, let now = try? await thumbnail(id) else { break }
            if let movedAt = changedAt {
                if let last, Self.differs(last, now) {
                    changedAt = clock.now
                } else if clock.now - movedAt >= patience.quiet {
                    return true
                }
            } else if before[id].map({ Self.differs($0, now) }) ?? true {
                changedAt = clock.now
                firstChange = clock.now
            } else if clock.now - start >= patience.react {
                return false
            }
            last = now
        }
        return changedAt != nil
    }

    /// A small gray picture of a display, without Groot's or off-limits windows.
    private func thumbnail(_ id: CGDirectDisplayID) async throws -> [UInt8] {
        guard let display = content.displays.first(where: { $0.displayID == id }) else {
            throw HelperError("That display is gone.")
        }
        let width = Self.thumbnailWidth
        let height = max(1, width * display.height / max(1, display.width))
        let config = SCStreamConfiguration()
        config.width = width
        config.height = height
        config.showsCursor = false
        let filter = SCContentFilter(display: display, excludingApplications: hidden, exceptingWindows: [])
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
        var pixels = [UInt8](repeating: 0, count: width * height)
        let drawn = pixels.withUnsafeMutableBytes { buffer -> Bool in
            guard
                let context = CGContext(
                    data: buffer.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width,
                    space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue)
            else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        guard drawn else { throw HelperError("Groot couldn't read the screen.") }
        return pixels
    }

    /// Whether enough pixels moved to call it a change: a checkbox ticking
    /// counts, a single noisy pixel does not.
    static func differs(_ a: [UInt8], _ b: [UInt8]) -> Bool {
        guard a.count == b.count else { return true }
        var changed = 0
        for index in a.indices where abs(Int(a[index]) - Int(b[index])) > pixelThreshold {
            changed += 1
            if changed >= changedPixels { return true }
        }
        return false
    }
}
