import Foundation

/// A reply and a native action can arrive in either order on the same turn.
struct TurnTiming {
  private var actionStart: TimeInterval?
  private var audioStart: TimeInterval?

  init(from start: TimeInterval? = nil) {
    actionStart = start
    audioStart = start
  }

  mutating func firstAction() -> TimeInterval? {
    defer { actionStart = nil }
    return actionStart
  }

  mutating func firstAudio() -> TimeInterval? {
    defer { audioStart = nil }
    return audioStart
  }
}
