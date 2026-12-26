// Window-scoped input for computer steps. Nothing here posts to the system event stream.
import AppKit
import SwiftUI

struct ControlWindow: Equatable {
    let pid: pid_t
    let id: CGWindowID
    /// 0 for an app's windows; higher for its open menus and pop-ups.
    let layer: Int
    let frame: CGRect

    /// Front to back on the current desktop, including off-limits windows so
    /// they block hits underneath.
    @MainActor static func visible() -> [ControlWindow] {
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
            as? [[String: Any]] ?? []
        return listed(
            windows, front: [NSWorkspace.shared.frontmostApplication?.processIdentifier, statusApp].compactMap { $0 },
            own: getpid())
    }

    /// The app whose status icon Groot opened last: its menu or panel shows
    /// without the app coming to the front.
    @MainActor static var statusApp: pid_t?

    /// Apps' windows, and the menus and pop-ups open in the app in front.
    /// Groot's own windows are left out: they let clicks through and are
    /// never in a screenshot. So are invisible ones: an app in full screen keeps
    /// one over its toolbar, which would take the clicks meant for what is under
    /// it. The menu bar, its status icons and the Dock are not windows Groot clicks.
    static func listed(_ windows: [[String: Any]], front: [pid_t], own: pid_t) -> [ControlWindow] {
        windows.compactMap { info in
            guard let layer = info[kCGWindowLayer as String] as? Int,
                let pid = info[kCGWindowOwnerPID as String] as? pid_t, pid > 0, pid != own,
                layer == 0 || (layer > 0 && front.contains(pid) && layer != Int(CGWindowLevelForKey(.dockWindow))),
                isSeen(info),
                let id = info[kCGWindowNumber as String] as? CGWindowID, id != kCGNullWindowID,
                let bounds = info[kCGWindowBounds as String] as? NSDictionary,
                let frame = CGRect(dictionaryRepresentation: bounds),
                layer != Int(CGWindowLevelForKey(.statusWindow)) || frame.height > iconHeight
            else { return nil }
            return ControlWindow(pid: pid, id: id, layer: layer, frame: frame)
        }
    }

    /// Status icons are windows as tall as the menu bar; what they open is taller.
    private static let iconHeight = 50.0

    /// Whether a listed window shows anything at all.
    static func isSeen(_ info: [String: Any]) -> Bool {
        ((info[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1) > 0.01
    }

    /// Where `point` from the screenshot is now: the same spot in the window
    /// the screenshot showed there, wherever that window has moved since.
    /// Nil if it closed, changed size or something now covers that spot.
    static func locate(_ point: CGPoint, captured: [ControlWindow], current: [ControlWindow])
        -> (window: ControlWindow, point: CGPoint)?
    {
        guard let seen = captured.first(where: { $0.frame.contains(point) }),
            let now = current.first(where: { $0.id == seen.id }), now.frame.size == seen.frame.size
        else { return nil }
        let moved = CGPoint(
            x: point.x + now.frame.minX - seen.frame.minX, y: point.y + now.frame.minY - seen.frame.minY)
        guard current.first(where: { $0.frame.contains(moved) }) == now else { return nil }
        return (now, moved)
    }

    func mouse(_ type: NSEvent.EventType, at point: CGPoint, clicks: Int = 1, flags: CGEventFlags = []) throws -> CGEvent {
        let local = CGPoint(x: point.x - frame.minX, y: frame.maxY - point.y)
        guard let event = NSEvent.mouseEvent(
            with: type, location: local, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
            windowNumber: Int(id), context: nil, eventNumber: 0, clickCount: clicks,
            pressure: [.leftMouseUp, .rightMouseUp, .otherMouseUp, .mouseMoved].contains(type) ? 0 : 1
        )?.cgEvent else { throw HelperError("Groot couldn't create a pointer event.") }
        if [.rightMouseDown, .rightMouseUp, .rightMouseDragged].contains(type) {
            event.setIntegerValueField(.mouseEventButtonNumber, value: 1)
        } else if [.otherMouseDown, .otherMouseUp, .otherMouseDragged].contains(type) {
            event.setIntegerValueField(.mouseEventButtonNumber, value: 2)
        }
        event.flags = flags
        return try route(event, at: point)
    }

    func wheel(
        at point: CGPoint, vertical: Int32, horizontal: Int32, flags: CGEventFlags = []
    ) throws -> CGEvent {
        guard let wheel = CGEvent(
            scrollWheelEvent2Source: nil, units: .line, wheelCount: 2, wheel1: vertical, wheel2: horizontal, wheel3: 0
        ) else { throw HelperError("Groot couldn't create a scroll event.") }
        // Quartz ignores the mouse window fields on wheel events. Start with
        // a window-numbered AppKit event and copy the system's line deltas.
        let event = try mouse(.mouseMoved, at: point)
        event.type = .scrollWheel
        let fields: [CGEventField] = [
            .scrollWheelEventDeltaAxis1, .scrollWheelEventDeltaAxis2,
            .scrollWheelEventFixedPtDeltaAxis1, .scrollWheelEventFixedPtDeltaAxis2,
            .scrollWheelEventPointDeltaAxis1, .scrollWheelEventPointDeltaAxis2,
        ]
        for field in fields { event.setIntegerValueField(field, value: wheel.getIntegerValueField(field)) }
        // Held modifiers count: shift scrolls sideways, command zooms some apps.
        event.flags = flags
        return event
    }

    private func route(_ event: CGEvent, at point: CGPoint) throws -> CGEvent {
        event.location = point
        event.setIntegerValueField(.eventTargetUnixProcessID, value: Int64(pid))
        event.setIntegerValueField(.mouseEventWindowUnderMousePointer, value: Int64(id))
        event.setIntegerValueField(.mouseEventWindowUnderMousePointerThatCanHandleThisEvent, value: Int64(id))
        // After the screen location, which resets it.
        try WindowLocation.set(event, CGPoint(x: point.x - frame.minX, y: point.y - frame.minY))
        return event
    }

    func post(_ event: CGEvent) {
        event.postToPid(pid)
    }
}

/// The point within the window that an event posted straight to an app
/// carries. AppKit takes a click's position in the window from it, not from
/// the screen location, and no public call sets it for another app's window:
/// unset, every click lands on the window's top-left corner.
enum WindowLocation {
    private typealias Setter = @convention(c) (CGEvent, CGPoint) -> Void
    private typealias Getter = @convention(c) (CGEvent) -> CGPoint
    private static let library = UnsafeMutableRawPointer(bitPattern: -2)  // RTLD_DEFAULT
    private static let setter = dlsym(library, "CGEventSetWindowLocation").map { unsafeBitCast($0, to: Setter.self) }
    private static let getter = dlsym(library, "CGEventGetWindowLocation").map { unsafeBitCast($0, to: Getter.self) }

    /// `point` is from the window's top-left corner, in screen points.
    static func set(_ event: CGEvent, _ point: CGPoint) throws {
        guard let setter else { throw HelperError("This version of macOS doesn't let Groot click inside a window.") }
        setter(event, point)
    }

    static func get(_ event: CGEvent) -> CGPoint? {
        getter.map { $0(event) }
    }
}

/// A marker for the user, excluded from control screenshots like the buddy.
/// With "Always show Groot's pointer" on (Settings → General), it is on screen
/// whenever the buddy is, and glides in a straight line to each target before
/// the step acts there; otherwise it shows only during a step, at its target.
@MainActor
final class ControlPointer {
    /// The setting's key, kept on this Mac.
    static let alwaysVisibleKey = "pointerAlwaysVisible"
    /// How fast it glides, in screen points a second, and the shortest and
    /// longest a glide takes: far targets don't make the user wait long.
    nonisolated static let speed = 2400.0
    nonisolated static let shortest = 0.12, longest = 0.35
    nonisolated static let frameRate = 60.0
    nonisolated static let size = CGSize(width: 32, height: 32)
    /// The space between it and the buddy it starts beside.
    nonisolated static let gap = 6.0

    static var alwaysVisible: Bool { UserDefaults.standard.bool(forKey: alwaysVisibleKey) }

    private var visible = false
    /// Where the buddy appeared, while it is on screen. The pointer starts beside
    /// it each time, and goes wherever the steps take it from there.
    var buddy: BuddyPlace? {
        didSet {
            if let buddy, oldValue == nil { position = Self.beside(buddy, displays: Display.all().map(\.bounds)) }
            follow()
        }
    }
    /// Whether it was to stay on screen between steps when last looked at.
    private var resident = false
    /// Where it is, or last was, in screen points from the top-left of the main display.
    private var position: CGPoint?
    private var tip: CGPoint?
    private lazy var panel: NSPanel = {
        let panel = NSPanel(
            contentRect: NSRect(origin: .zero, size: Self.size),
            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        return panel
    }()

    /// Turn the arrow inward near a display edge so the tip can reach the
    /// last pixel without the rest of the arrow disappearing off screen.
    nonisolated static func tip(at point: CGPoint, in bounds: CGRect) -> CGPoint {
        CGPoint(
            x: point.x + size.width - 3 > bounds.maxX ? size.width - 3 : 3,
            y: point.y + size.height - 3 > bounds.maxY ? size.height - 3 : 3)
    }

    private static func arrow(tip: CGPoint) -> NSView {
        NSHostingView(rootView: ZStack(alignment: .topLeading) {
            Path { path in
                path.move(to: CGPoint(x: 3, y: 3))
                path.addLine(to: CGPoint(x: 12, y: 27))
                path.addLine(to: CGPoint(x: 16, y: 16))
                path.addLine(to: CGPoint(x: 27, y: 12))
                path.closeSubpath()
            }
            .fill(Palette.Seedling.leafLight)
            .stroke(Palette.Seedling.ink, style: StrokeStyle(lineWidth: 2, lineJoin: .round))
        }.frame(width: size.width, height: size.height)
            .scaleEffect(x: tip.x == 3 ? 1 : -1, y: tip.y == 3 ? 1 : -1)
            .shadow(color: .black.opacity(0.25), radius: 1, y: 1))
    }

    /// Follows the setting from now on, and the displays it may be on.
    func start() {
        let center = NotificationCenter.default
        for change in [UserDefaults.didChangeNotification, NSApplication.didChangeScreenParametersNotification] {
            center.addObserver(forName: change, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.follow() }
            }
        }
        follow()
    }

    /// Whether it stays on screen between steps: with the setting on, while the buddy shows.
    nonisolated static func stays(setting: Bool, buddyShown: Bool) -> Bool { setting && buddyShown }

    var stays: Bool { Self.stays(setting: Self.alwaysVisible, buddyShown: buddy != nil) }

    /// Shows or hides it as the setting and the buddy say. Any change to the app's settings
    /// calls this, so it does nothing when nothing about the pointer changed.
    private func follow() {
        defer { resident = stays }
        if stays, let buddy {
            let displays = Display.all().map(\.bounds)
            let place = Self.resting(position, buddy: buddy, displays: displays)
            guard !visible || place != position else { return }
            show(at: place)
        } else if resident {
            dismiss()
        }
    }

    /// Where it waits: where it last acted, or beside the buddy when the display
    /// it was on is gone.
    nonisolated static func resting(_ last: CGPoint?, buddy: BuddyPlace, displays: [CGRect]) -> CGPoint {
        if let last, displays.contains(where: { $0.contains(last) }) { return last }
        return beside(buddy, displays: displays)
    }

    /// The spot beside the buddy: level with it on the side its bubble doesn't
    /// open to, else just above it, which the bubble never covers either, else
    /// wherever there is room on a display.
    nonisolated static func beside(_ buddy: BuddyPlace, displays: [CGRect]) -> CGPoint {
        let frame = buddy.frame
        let level = frame.minY + max(0, min(frame.height, Seedling.size) - size.height) / 2
        let left = CGPoint(x: frame.minX - gap - size.width, y: level)
        let right = CGPoint(x: frame.maxX + gap, y: level)
        let below = CGPoint(x: frame.minX, y: frame.maxY + gap)
        let above = CGPoint(x: buddy.flipped ? frame.maxX - size.width : frame.minX, y: frame.minY - gap - size.height)
        let spots = buddy.flipped ? [right, above, left, below] : [left, above, right, below]
        let fitting = spots.first { spot in displays.contains { $0.contains(CGRect(origin: spot, size: size)) } }
        return fitting ?? CGPoint(x: frame.midX, y: frame.midY)
    }

    func show(at point: CGPoint) {
        var display = CGMainDisplayID()
        var count: UInt32 = 0
        CGGetDisplaysWithPoint(point, 1, &display, &count)
        let offset = Self.tip(at: point, in: CGDisplayBounds(display))
        if tip != offset {
            panel.contentView = Self.arrow(tip: offset)
            tip = offset
        }
        panel.setFrameTopLeftPoint(
            CGPoint(x: point.x - offset.x, y: CGDisplayBounds(CGMainDisplayID()).height - point.y + offset.y))
        position = point
        if !visible {
            panel.orderFrontRegardless()
            visible = true
        }
    }

    /// Before a step acts at `point`: with the setting on, glides there from
    /// where it last was; else appears there.
    /// Cancelling the task stops the glide part way.
    func travel(to point: CGPoint) async throws {
        guard Self.alwaysVisible else { return show(at: point) }
        let start = position ?? point
        for frame in Self.path(from: start, to: point) {
            show(at: frame)
            if frame != point { try await Task.sleep(for: .seconds(1 / Self.frameRate)) }
        }
    }

    /// The end of a step or a task: it goes, unless it stays with the buddy.
    func hide() {
        guard !stays else { return }
        dismiss()
    }

    private func dismiss() {
        guard visible else { return }
        visible = false
        panel.orderOut(nil)
    }

    /// The points of a glide from `start` to `end`, one per frame, on the
    /// straight line between them, easing in and out, and ending on `end`.
    nonisolated static func path(from start: CGPoint, to end: CGPoint) -> [CGPoint] {
        let distance = hypot(end.x - start.x, end.y - start.y)
        guard distance >= 1 else { return [end] }
        let duration = min(longest, max(shortest, distance / speed))
        let frames = max(2, Int((duration * frameRate).rounded()))
        return (1...frames).map { frame in
            let t = Double(frame) / Double(frames)
            let eased = t * t * (3 - 2 * t)
            return frame == frames
                ? end : CGPoint(x: start.x + (end.x - start.x) * eased, y: start.y + (end.y - start.y) * eased)
        }
    }
}

/// Part of Groot --self-test. Build the actual events without posting input.
enum ControlInputTests {
    static func run() -> Bool {
        // Arrange
        let frame = CGRect(x: 100, y: 200, width: 400, height: 300)
        let window = ControlWindow(pid: 42, id: 71, layer: 0, frame: frame)
        let other = ControlWindow(pid: 42, id: 72, layer: 0, frame: frame)
        let moved = ControlWindow(pid: 42, id: 71, layer: 0, frame: frame.offsetBy(dx: 10, dy: -20))
        let resized = ControlWindow(pid: 42, id: 71, layer: 0, frame: CGRect(x: 100, y: 200, width: 500, height: 300))
        let point = CGPoint(x: 120, y: 225)
        let listing: [[String: Any]] = [
            info(pid: 7, id: 1, layer: 25, frame: frame),  // Groot's own pointer
            info(pid: 42, id: 2, layer: 101, frame: frame),  // a menu open in the app in front
            info(pid: 9, id: 3, layer: 20, frame: frame),  // the Dock
            // Full screen: an invisible strip of the same app, above its window.
            info(pid: 42, id: 5, layer: 0, frame: CGRect(x: 100, y: 200, width: 400, height: 68), alpha: 0),
            info(pid: 42, id: 71, layer: 0, frame: frame),
            info(pid: 7, id: 4, layer: 0, frame: frame),  // Groot's own panel
            info(pid: 8, id: 6, layer: 25, frame: frame),  // the panel a status icon opened
            info(pid: 8, id: 8, layer: 25, frame: CGRect(x: 100, y: 0, width: 38, height: 39)),  // the icon
        ]

        // Act
        let stable = ControlWindow.locate(point, captured: [window], current: [window])
        let covered = ControlWindow.locate(point, captured: [window], current: [other, window])
        let missing = ControlWindow.locate(point, captured: [], current: [window])
        let closed = ControlWindow.locate(point, captured: [window], current: [other])
        let followed = ControlWindow.locate(point, captured: [window], current: [moved])
        let stretched = ControlWindow.locate(point, captured: [window], current: [resized])
        let listed = ControlWindow.listed(listing, front: [42], own: 7)
        let withStatus = ControlWindow.listed(listing, front: [42, 8], own: 7)
        let underStrip = ControlWindow.locate(point, captured: listed.filter { $0.layer == 0 }, current: [window])
        let click = try? window.mouse(.leftMouseDown, at: point, clicks: 2)
        let drag = try? window.mouse(.rightMouseDragged, at: point, flags: .maskShift)
        let scroll = try? window.wheel(at: point, vertical: -5, horizontal: 0)
        let middle = try? window.mouse(.otherMouseDown, at: point)
        let from = CGPoint(x: 100, y: 100), to = CGPoint(x: 700, y: 400)
        let glide = ControlPointer.path(from: from, to: to)
        let far = ControlPointer.path(from: .zero, to: CGPoint(x: 5000, y: 0))
        let near = ControlPointer.path(from: from, to: CGPoint(x: 101, y: 100))
        let still = ControlPointer.path(from: from, to: from)
        let screens = [CGRect(x: 0, y: 0, width: 1000, height: 800), CGRect(x: 1000, y: 0, width: 1000, height: 800)]
        let bottom = ControlPointer.tip(at: CGPoint(x: 500, y: 799), in: screens[0])
        let corner = ControlPointer.tip(at: CGPoint(x: 1999, y: 799), in: screens[1])
        let place = { (x: Double, flipped: Bool) in
            BuddyPlace(frame: CGRect(x: x, y: 300, width: Seedling.size, height: Seedling.size), flipped: flipped)
        }
        let buddy = place(500, false), atLeft = place(30, false), onSecond = place(1500, false)
        let atRight = place(970 - Seedling.size, true)
        let started = ControlPointer.beside(buddy, displays: screens)
        let startedRight = ControlPointer.beside(atRight, displays: [screens[0]])
        let startedLeft = ControlPointer.beside(atLeft, displays: screens)
        let inCorner = BuddyPlace(
            frame: CGRect(x: 970 - Seedling.size, y: 30, width: Seedling.size, height: Seedling.size), flipped: true)
        let startedCorner = ControlPointer.beside(inCorner, displays: [screens[0]])
        let startedSecond = ControlPointer.beside(onSecond, displays: screens)
        // Next to the buddy, never over it.
        let touches = { (point: CGPoint, buddy: BuddyPlace) in
            let own = CGRect(origin: point, size: ControlPointer.size)
            return !own.intersects(buddy.frame)
                && own.insetBy(dx: -ControlPointer.gap - 1, dy: -ControlPointer.gap - 1).intersects(buddy.frame)
        }
        let buttons = [10.0, 30, 50].map { CGRect(x: $0, y: 10, width: 14, height: 14) }

        // Assert
        let checks = [
            ("stable destination", stable?.window == window && stable?.point == point),
            ("covered by another window of the same app", covered == nil),
            ("no window in screenshot", missing == nil),
            ("window closed after capture", closed == nil),
            ("moved window keeps the spot", followed?.window == moved && followed?.point == CGPoint(x: 130, y: 205)),
            ("resized window refused", stretched == nil),
            ("lists the front app's menus and windows only", listed.map(\.id) == [2, 71]),
            ("and what a status icon opened, never the icon", withStatus.map(\.id) == [2, 71, 6]),
            ("an invisible strip takes no clicks", underStrip?.window == window),
            ("right button", drag?.getIntegerValueField(.mouseEventButtonNumber) == 1),
            ("middle button", middle?.getIntegerValueField(.mouseEventButtonNumber) == 2),
            ("double click", click?.getIntegerValueField(.mouseEventClickState) == 2),
            ("drag modifiers", drag?.flags.contains(.maskShift) == true),
            ("wheel delta", scroll?.getIntegerValueField(.scrollWheelEventDeltaAxis1) == -5),
            ("the pointer glides to the target and ends on it", glide.last == to && glide.count > 2),
            ("in a straight line", glide.allSatisfy { abs(($0.y - from.y) * 600 - ($0.x - from.x) * 300) < 0.5 }),
            ("always moving forward", zip(glide, glide.dropFirst()).allSatisfy { $0.x <= $1.x && $0.y <= $1.y }),
            ("a far glide takes no longer than the longest",
                Double(far.count) <= (ControlPointer.longest * ControlPointer.frameRate).rounded()),
            ("a short glide still shows", near.count >= 2 && near.last == CGPoint(x: 101, y: 100)),
            ("no glide when already there", still == [from]),
            ("the arrow points down at the bottom edge", bottom == CGPoint(x: 3, y: 29)),
            ("the arrow stays visible at a second display's corner", corner == CGPoint(x: 29, y: 29)),
            ("the pointer stays while the buddy shows", ControlPointer.stays(setting: true, buddyShown: true)),
            ("not when only the menu bar icon does", !ControlPointer.stays(setting: true, buddyShown: false)),
            ("nor with its setting off", !ControlPointer.stays(setting: false, buddyShown: true)),
            ("the pointer rests where it last acted", ControlPointer.resting(to, buddy: buddy, displays: screens) == to),
            ("on a second display too",
             ControlPointer.resting(CGPoint(x: 1500, y: 50), buddy: buddy, displays: screens) == CGPoint(x: 1500, y: 50)),
            ("beside the buddy when its display is gone",
             ControlPointer.resting(CGPoint(x: 1500, y: 50), buddy: buddy, displays: [screens[0]]) == started),
            ("it starts right beside the buddy", touches(started, buddy) && started.x < buddy.frame.minX),
            ("just above it at the right edge", touches(startedRight, atRight) && startedRight.y < atRight.frame.minY),
            ("and at the left edge", touches(startedLeft, atLeft) && startedLeft.y < atLeft.frame.minY),
            ("beside it in a corner, with no room above", touches(startedCorner, inCorner) && startedCorner.x < inCorner.frame.minX),
            ("on the display the buddy is on", touches(startedSecond, onSecond) && screens[1].contains(startedSecond)),
            ("a click on the close button", WindowButtons.index(at: CGPoint(x: 16, y: 16), in: buttons) == 0),
            ("a click between two takes the nearer", WindowButtons.index(at: CGPoint(x: 28, y: 16), in: buttons) == 1),
            ("a click just off the close button", WindowButtons.index(at: CGPoint(x: 8, y: 16), in: buttons) == 0),
            ("a click beside the buttons is not one", WindowButtons.index(at: CGPoint(x: 80, y: 16), in: buttons) == nil),
            ("nor below them", WindowButtons.index(at: CGPoint(x: 16, y: 30), in: buttons) == nil),
            ("window routing", [click, drag, scroll].allSatisfy { event in
                guard let event else { return false }
                return event.location == point && NSEvent(cgEvent: event)?.windowNumber == 71
                    && event.getIntegerValueField(.eventTargetUnixProcessID) == 42
            }),
            ("point within the window", [click, drag, scroll].allSatisfy { event in
                guard let event else { return false }
                return WindowLocation.get(event) == CGPoint(x: 20, y: 25)
            }),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") input: \(name)") }
        return checks.allSatisfy { $0.1 }
    }

    private static func info(
        pid: pid_t, id: CGWindowID, layer: Int, frame: CGRect, alpha: Double = 1
    ) -> [String: Any] {
        [
            kCGWindowOwnerPID as String: pid, kCGWindowNumber as String: id, kCGWindowLayer as String: layer,
            kCGWindowAlpha as String: alpha,
            kCGWindowBounds as String: frame.dictionaryRepresentation,
        ]
    }
}
