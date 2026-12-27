// Speech to text, on this Mac.

import AVFoundation
import Speech

/// Collects the finalized text of one recognizer's results. `heard`, when
/// given, is called (off the main thread) whenever words come in, final or not.
func finalText<Results: AsyncSequence & Sendable>(
    _ results: Results, heard: (@Sendable (String) -> Void)?,
    _ text: @escaping @Sendable (Results.Element) -> AttributedString
) -> Task<String, Error> where Results.Element: SpeechModuleResult {
    Task {
        var parts: [String] = []
        for try await result in results {
            let words = String(text(result).characters)
            if let heard, !words.trimmingCharacters(in: .whitespaces).isEmpty { heard((parts + [words]).joined(separator: " ")) }
            if result.isFinal { parts.append(words) }
        }
        return parts.joined(separator: " ").trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

/// English (India) and most languages use SpeechTranscriber; languages it does
/// not cover, such as Hindi, fall back to DictationTranscriber, and `dictation`
/// asks for that one whatever the language. With `heard`,
/// the recognizer also reports words as they are spoken (a conversation
/// session needs them to notice a pause); a hold of the hotkey doesn't.
func recognizer(
    for locale: Locale, dictation: Bool, heard: (@Sendable (String) -> Void)? = nil
) async throws -> (any SpeechModule, (Task<String, Error>)) {
    if !dictation, let supported = await SpeechTranscriber.supportedLocale(equivalentTo: locale) {
        let module = SpeechTranscriber(
            locale: supported, preset: heard == nil ? .transcription : .progressiveTranscription)
        return (module, finalText(module.results, heard: heard) { $0.text })
    }
    if let supported = await DictationTranscriber.supportedLocale(equivalentTo: locale) {
        // Also without `heard`: `.shortDictation` never marks its text as final.
        let module = DictationTranscriber(locale: supported, preset: .progressiveShortDictation)
        return (module, finalText(module.results, heard: heard) { $0.text })
    }
    throw HelperError("speech recognition does not support \(locale.identifier) on this Mac")
}

/// Downloads the on-device model for a language the first time it is used.
func installAssets(for module: any SpeechModule) async throws {
    do {
        if let request = try await AssetInventory.assetInstallationRequest(supporting: [module]) {
            try await request.downloadAndInstall()
        }
    } catch {
        throw HelperError(
            "the speech model for this language is not on this Mac. Add the language under "
                + "System Settings, Keyboard, Dictation, Languages, then try again.")
    }
}

/// The shared voice runtime sends mono 16 kHz signed PCM and consumes JSON lines.
/// This mode never opens the microphone or starts the menu bar app.
func speechLine(_ key: String, _ text: String) {
    guard var line = try? JSONEncoder().encode([key: text]) else { return }
    line.append(10)
    FileHandle.standardOutput.write(line)
}

/// English short dictation reports names earlier than general transcription.
/// Use it only for the wake utterance, falling back to the configured recognizer
/// when the Mac cannot provide that model.
func listen(locale: Locale, wake: Bool, dictation: Bool) async throws {
    let heard: @Sendable (String) -> Void = { speechLine("partial", $0) }
    if wake, let english = await DictationTranscriber.supportedLocale(equivalentTo: Locale(identifier: "en-US")) {
        let module = DictationTranscriber(locale: english, preset: .progressiveShortDictation)
        if (try? await installAssets(for: module)) != nil {
            let context = AnalysisContext()
            context.contextualStrings[.general] = ["Groot", "Hey Groot"]
            let analyzer = SpeechAnalyzer(modules: [module])
            if (try? await analyzer.setContext(context)) != nil {
                let text = finalText(module.results, heard: heard) { $0.text }
                try await listen(module: module, analyzer: analyzer, text: text)
                return
            }
        }
    }
    let (module, text) = try await recognizer(for: locale, dictation: dictation, heard: heard)
    try await installAssets(for: module)
    try await listen(module: module, analyzer: SpeechAnalyzer(modules: [module]), text: text)
}

private func listen(module: any SpeechModule, analyzer: SpeechAnalyzer, text: Task<String, Error>) async throws {
    guard let source = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000,
                                    channels: 1, interleaved: false),
          let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [module]),
          let converter = AVAudioConverter(from: source, to: format)
    else { throw HelperError("Cannot convert PCM for speech recognition.") }
    let (stream, input) = AsyncStream<AnalyzerInput>.makeStream()
    try await analyzer.start(inputSequence: stream)
    var received = false
    var bytes = Data()
    while let chunk = try FileHandle.standardInput.read(upToCount: 3200), !chunk.isEmpty {
        bytes.append(chunk)
        let samples = AVAudioFrameCount(bytes.count / 2)
        guard samples > 0 else { continue }
        let capacity = AVAudioFrameCount(ceil(Double(samples) * format.sampleRate / source.sampleRate)) + 1
        guard let raw = AVAudioPCMBuffer(pcmFormat: source, frameCapacity: samples),
              let pointer = raw.int16ChannelData?[0],
              let converted = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity)
        else { throw HelperError("Cannot allocate a speech buffer.") }
        raw.frameLength = samples
        let length = Int(samples) * 2
        bytes.prefix(length).copyBytes(to: UnsafeMutableRawBufferPointer(start: pointer, count: length))
        bytes.removeFirst(length)
        let packet = AnalyzerInput(buffer: raw)
        var consumed = false
        var error: NSError?
        converter.convert(to: converted, error: &error) { _, status in
            if consumed {
                status.pointee = .noDataNow
                return nil
            }
            consumed = true
            status.pointee = .haveData
            return packet.buffer
        }
        if let error { throw error }
        if converted.frameLength > 0 {
            input.yield(AnalyzerInput(buffer: converted))
            received = true
        }
    }
    input.finish()
    guard received else {
        await analyzer.cancelAndFinishNow()
        speechLine("text", "")
        return
    }
    try await analyzer.finalizeAndFinishThroughEndOfInput()
    speechLine("text", try await text.value)
}

/// `Groot --transcribe <file> [locale] [--dictation]`: checks recognition without a microphone.
func transcribe(file: String, locale: Locale, dictation: Bool) async throws -> String {
    let (module, text) = try await recognizer(for: locale, dictation: dictation)
    try await installAssets(for: module)
    let analyzer = SpeechAnalyzer(modules: [module])
    if let end = try await analyzer.analyzeSequence(from: AVAudioFile(forReading: URL(fileURLWithPath: file))) {
        try await analyzer.finalizeAndFinish(through: end)
    } else {
        await analyzer.cancelAndFinishNow()
    }
    return try await text.value
}
