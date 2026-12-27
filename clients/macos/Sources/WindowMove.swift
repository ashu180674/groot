/// Only restore full screen on the same window that was taken out of it.
@MainActor enum WindowMove {
    static func perform(
        fullScreen: Bool, setFullScreen: (Bool) async throws -> Void, move: () async throws -> Void
    ) async throws {
        guard fullScreen else { return try await move() }
        do {
            try await setFullScreen(false)
            try await move()
        } catch {
            // An exit can time out after the app accepted it. Setting true is
            // idempotent and the helper checks for Esc before acting again.
            try? await setFullScreen(true)
            throw error
        }
        try await setFullScreen(true)
    }
}

extension WindowMove {
    static func selfTest() async -> Bool {
        // Arrange
        enum Failure: Error { case refused }
        func run(fullScreen: Bool, failAt: String? = nil) async -> [String] {
            var steps: [String] = []
            func record(_ step: String) throws {
                steps.append(step)
                if step == failAt { throw Failure.refused }
            }
            do {
                try await perform(fullScreen: fullScreen) { enabled in
                    try record(enabled ? "restore" : "exit")
                } move: {
                    try record("move")
                }
            } catch {
                steps.append("failed")
            }
            return steps
        }

        // Act
        let normal = await run(fullScreen: false)
        let full = await run(fullScreen: true)
        let refused = await run(fullScreen: true, failAt: "exit")
        let failed = await run(fullScreen: true, failAt: "move")
        let unrestored = await run(fullScreen: true, failAt: "restore")

        // Assert
        let checks = [
            ("ordinary window", normal == ["move"]),
            ("full screen", full == ["exit", "move", "restore"]),
            ("failed exit prevents move", refused == ["exit", "restore", "failed"]),
            ("failed move restores full screen", failed == ["exit", "move", "restore", "failed"]),
            ("failed restoration reported", unrestored == ["exit", "move", "restore", "failed"]),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") move: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}
