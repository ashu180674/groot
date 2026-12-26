// Global hotkeys through Carbon: no Accessibility permission, and no key is
// seen except the ones registered here.

import AppKit
import Carbon.HIToolbox

final class Hotkeys {
    enum Key: UInt32, CaseIterable {
        case talk = 1, type, talkScreen, todos, buddy, escape, session, board
    }

    private var refs: [Key: EventHotKeyRef] = [:]
    private let onPress: (Key) -> Void
    private let onRelease: (Key) -> Void
    /// The combination each key got, for the menu ("unavailable" if none).
    private(set) var labels: [Key: String] = [:]
    /// The same combination as a menu item's key equivalent.
    private(set) var shortcuts: [Key: (key: String, modifiers: NSEvent.ModifierFlags)] = [:]

    init(onPress: @escaping (Key) -> Void, onRelease: @escaping (Key) -> Void) {
        self.onPress = onPress
        self.onRelease = onRelease
        var events = [
            EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
            EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased)),
        ]
        InstallEventHandler(
            GetApplicationEventTarget(),
            { _, event, context in
                guard let event, let context else { return OSStatus(eventNotHandledErr) }
                var id = EventHotKeyID()
                GetEventParameter(
                    event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                    MemoryLayout<EventHotKeyID>.size, nil, &id)
                let hotkeys = Unmanaged<Hotkeys>.fromOpaque(context).takeUnretainedValue()
                guard let key = Key(rawValue: id.id) else { return OSStatus(eventNotHandledErr) }
                if GetEventKind(event) == UInt32(kEventHotKeyPressed) {
                    hotkeys.onPress(key)
                } else {
                    hotkeys.onRelease(key)
                }
                return noErr
            }, events.count, &events, Unmanaged.passUnretained(self).toOpaque(), nil)

        // Each falls back to adding ⌃ when another app already owns it.
        claim(.talk, keyCode: kVK_ANSI_Slash, character: "/", modifiers: optionKey, label: "⌥/")
        claim(.session, keyCode: kVK_ANSI_Slash, character: "/", modifiers: optionKey | shiftKey, label: "⌥⇧/")
        claim(.talkScreen, keyCode: kVK_ANSI_S, character: "s", modifiers: optionKey | shiftKey, label: "⌥⇧S")
        claim(.type, keyCode: kVK_Space, character: " ", modifiers: optionKey | shiftKey, label: "⌥⇧Space")
        claim(.todos, keyCode: kVK_ANSI_T, character: "t", modifiers: optionKey | shiftKey, label: "⌥⇧T")
        claim(.board, keyCode: kVK_ANSI_W, character: "w", modifiers: optionKey | shiftKey, label: "⌥⇧W")
        claim(.buddy, keyCode: kVK_ANSI_B, character: "b", modifiers: optionKey | shiftKey, label: "⌥⇧B")
    }

    func label(_ key: Key) -> String { labels[key] ?? "unavailable" }

    /// Esc is claimed only while Groot is answering, so other apps keep it.
    func setEscape(_ on: Bool) {
        if on, refs[.escape] == nil {
            _ = register(.escape, keyCode: kVK_Escape, modifiers: 0)
        } else if !on, let ref = refs.removeValue(forKey: .escape) {
            UnregisterEventHotKey(ref)
        }
    }

    private func claim(_ key: Key, keyCode: Int, character: String, modifiers: Int, label: String) {
        if register(key, keyCode: keyCode, modifiers: modifiers) {
            labels[key] = label
            shortcuts[key] = (character, Self.flags(modifiers))
        } else if register(key, keyCode: keyCode, modifiers: modifiers | controlKey) {
            labels[key] = "⌃" + label
            shortcuts[key] = (character, Self.flags(modifiers | controlKey))
        }
    }

    private static func flags(_ modifiers: Int) -> NSEvent.ModifierFlags {
        var flags: NSEvent.ModifierFlags = []
        if modifiers & optionKey != 0 { flags.insert(.option) }
        if modifiers & shiftKey != 0 { flags.insert(.shift) }
        if modifiers & controlKey != 0 { flags.insert(.control) }
        return flags
    }

    private func register(_ key: Key, keyCode: Int, modifiers: Int) -> Bool {
        var ref: EventHotKeyRef?
        let id = EventHotKeyID(signature: OSType(0x4752_4F54), id: key.rawValue)  // "GROT"
        let status = RegisterEventHotKey(
            UInt32(keyCode), UInt32(modifiers), id, GetApplicationEventTarget(), 0, &ref)
        guard status == noErr, let ref else { return false }
        refs[key] = ref
        return true
    }
}
