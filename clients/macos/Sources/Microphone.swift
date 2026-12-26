// The microphone with Apple's voice processing, for the shared voice runtime.

import AVFoundation
import CoreAudio

/// `Groot --mic [name]`: records the microphone (the default one, or the input
/// device with this name) with voice processing on, which removes whatever
/// this Mac is playing, music from any app and Groot's own voice, and lowers
/// background noise. Other audio keeps its volume (`Ducking`).
/// It stays running for the voice runtime, which sends `start` and `stop`
/// lines on stdin to open and close the microphone: setting up voice
/// processing takes a third of a second, starting it again a sixth. While
/// started it writes mono 16 kHz signed 16-bit PCM to stdout in 100 ms frames.
/// It ends when stdin closes. Never starts the menu bar app.
func recordMicrophone(device name: String?) throws {
    let recorder = try MicrophoneRecorder(device: name)
    while let line = readLine() {
        switch line {
        case "start": try recorder.start()
        case "stop": recorder.stop()
        default: throw HelperError("Unknown microphone command.")
        }
    }
    recorder.stop()
}

private final class MicrophoneRecorder {
    private let engine = AVAudioEngine()
    // Commands come on the main thread, device changes on one of the engine's.
    private let queue = DispatchQueue(label: "local.groot.microphone")
    private var recording = false
    private var pending = Data()

    init(device name: String?) throws {
        let input = engine.inputNode
        if let name {
            guard let unit = input.audioUnit else { throw HelperError("Cannot reach the microphone.") }
            var id = try inputDevice(named: name)
            let status = AudioUnitSetProperty(
                unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                &id, UInt32(MemoryLayout<AudioDeviceID>.size))
            guard status == noErr else { throw HelperError("Cannot use the microphone \(name).") }
        }
        try input.setVoiceProcessingEnabled(true)
        // Advanced ducking lowers other audio each time someone speaks, plain
        // ducking once, at the start, which can be undone. If it can't, the
        // advanced kind at its lowest level is the quietest about it.
        input.voiceProcessingOtherAudioDuckingConfiguration = .init(
            enableAdvancedDucking: ObjCBool(!Ducking.canUndo), duckingLevel: .min)
        try listen()
        NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil
        ) { [weak self] _ in
            // The engine must not be changed from inside its own notification.
            self?.queue.async { self?.deviceChanged() }
        }
    }

    func start() throws {
        try queue.sync {
            recording = true
            try engine.start()
            keepOtherAudioLoud()
        }
    }

    func stop() {
        queue.sync {
            recording = false
            engine.stop()
            pending.removeAll()
        }
    }

    /// The engine stops itself when the microphone or the speakers change:
    /// headphones connect, or an app that starts playing sets another sample
    /// rate. Without this it would stay silent until the next `start`.
    private func deviceChanged() {
        guard !engine.isRunning else { return }
        do {
            engine.inputNode.removeTap(onBus: 0)
            pending.removeAll()
            try listen()
            if recording {
                try engine.start()
                keepOtherAudioLoud()
            }
        } catch {
            FileHandle.standardError.write(Data("\(error)\n".utf8))
            exit(1)  // The runtime starts a fresh one.
        }
    }

    /// Voice processing may lower other audio a moment after it has started,
    /// so this is said again shortly after.
    private func keepOtherAudioLoud() {
        Ducking.undo()
        for delay in [0.2, 1.0] {
            queue.asyncAfter(deadline: .now() + delay) { [weak self] in
                if self?.recording == true { Ducking.undo() }
            }
        }
    }

    private func listen() throws {
        let input = engine.inputNode
        // Voice processing reports several identical channels; the first is enough.
        let captured = input.outputFormat(forBus: 0)
        guard let mono = AVAudioFormat(standardFormatWithSampleRate: captured.sampleRate, channels: 1),
              let pcm = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000,
                                      channels: 1, interleaved: true),
              let converter = AVAudioConverter(from: mono, to: pcm)
        else { throw HelperError("Cannot convert the microphone's audio.") }
        input.installTap(onBus: 0, bufferSize: AVAudioFrameCount(captured.sampleRate / 10),
                         format: captured) { [weak self] buffer, _ in
            guard let samples = buffer.floatChannelData?[0],
                  let first = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: buffer.frameLength),
                  let converted = AVAudioPCMBuffer(
                      pcmFormat: pcm,
                      frameCapacity: AVAudioFrameCount(
                          ceil(Double(buffer.frameLength) * pcm.sampleRate / mono.sampleRate)) + 1)
            else { return }
            first.frameLength = buffer.frameLength
            first.floatChannelData?[0].update(from: samples, count: Int(buffer.frameLength))
            var consumed = false
            var error: NSError?
            converter.convert(to: converted, error: &error) { _, status in
                if consumed {
                    status.pointee = .noDataNow
                    return nil
                }
                consumed = true
                status.pointee = .haveData
                return first
            }
            guard error == nil, let out = converted.int16ChannelData?[0] else { return }
            self?.send(Data(bytes: out, count: Int(converted.frameLength) * 2))
        }
    }

    private func send(_ samples: Data) {
        let frameBytes = 3200
        pending.append(samples)
        while pending.count >= frameBytes {
            do {
                try FileHandle.standardOutput.write(contentsOf: pending.prefix(frameBytes))
            } catch {
                exit(0)  // The runtime has gone.
            }
            pending.removeFirst(frameBytes)
        }
    }
}

/// Voice processing turns down everything else this Mac plays, and its public
/// setting only chooses by how much. CoreAudio exports the call it does this
/// with but leaves it out of the headers; Chromium undoes it the same way. It is
/// looked up by name, so a macOS without it only means quieter music.
private enum Ducking {
    private typealias Duck = @convention(c) (
        AudioDeviceID, Float32, UnsafePointer<AudioTimeStamp>?, Float32
    ) -> OSStatus

    private static let duck: Duck? = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "AudioDeviceDuck")
        .map { unsafeBitCast($0, to: Duck.self) }

    static var canUndo: Bool { duck != nil }

    static func undo() {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultOutputDevice,
            mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var output = AudioDeviceID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        guard AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &output) == noErr
        else { return }
        _ = duck?(output, 1.0, nil, 0.1)
    }
}

/// The input device whose name this is, as Settings lists them.
private func inputDevice(named name: String) throws -> AudioDeviceID {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDevices, mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    let system = AudioObjectID(kAudioObjectSystemObject)
    guard AudioObjectGetPropertyDataSize(system, &address, 0, nil, &size) == noErr else {
        throw HelperError("Cannot list the microphones.")
    }
    var devices = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    guard AudioObjectGetPropertyData(system, &address, 0, nil, &size, &devices) == noErr else {
        throw HelperError("Cannot list the microphones.")
    }
    for device in devices where hasInput(device) && deviceName(device) == name {
        return device
    }
    throw HelperError("No microphone named \(name).")
}

private func hasInput(_ device: AudioDeviceID) -> Bool {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyStreams, mScope: kAudioObjectPropertyScopeInput,
        mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    return AudioObjectGetPropertyDataSize(device, &address, 0, nil, &size) == noErr && size > 0
}

private func deviceName(_ device: AudioDeviceID) -> String? {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioObjectPropertyName, mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var name: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    guard AudioObjectGetPropertyData(device, &address, 0, nil, &size, &name) == noErr,
          let name
    else { return nil }
    return name.takeRetainedValue() as String
}
