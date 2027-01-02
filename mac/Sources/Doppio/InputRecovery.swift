import AppKit
import Carbon

/// Only a matched refusal with delivery .none can start another review.
enum InputDelivery: String {
  case none, started, unknown
}

enum ForegroundCause: String {
  case retired, background, owner, unreadable, mismatch, nonunique, conflict
}

enum InputReason: String {
  case repaint, held, obscured, foreground, background, target, permission, expired, interrupted

  init?(_ failure: String) {
    switch failure {
    case "View changed before dispatch", "Review image changed": self = .repaint
    case "Input held": self = .held
    case "Obscured or protected point", "Drag target obscured", "Control obscured": self = .obscured
    case "Review foreground changed", "Foreground required": self = .foreground
    case "Background control unavailable": self = .background
    case "View changed", "Window changed", "Review window changed",
      "Control is no longer unique or visible":
      self = .target
    case "Review authority changed", "Review protected input", "Review permission changed":
      self = .permission
    case "Review expired": self = .expired
    case "Control activation unconfirmed", "Typing interrupted", "Field focus interrupted",
      "Field focus changed. Check for partial input.", "Field changed. Check for partial input.":
      self = .interrupted
    default: return nil
    }
  }
}

/// Semantic paths still require an independent live AX lookup before delivery.
enum InputEvidence {
  static func accepts(
    _ original: Snapshot, current: Snapshot?, resolved: Bool
  ) -> Bool {
    guard let current, original.surface == current.surface, original.foreground, current.foreground,
      current.seq >= original.seq
    else { return false }
    return resolved || original.digest == current.digest
  }

  static var held: Bool {
    NSEvent.pressedMouseButtons != 0
      || !CGEventSource.flagsState(.combinedSessionState)
        .intersection([.maskCommand, .maskControl, .maskAlternate, .maskShift]).isEmpty
  }
}

/// No characters, event stream or window contents are stored.
struct SharedActivity {
  private var lastCompeting: TimeInterval?

  mutating func note(at now: TimeInterval) { lastCompeting = now }

  func quiet(at now: TimeInterval, held: Bool) -> Bool {
    !held && lastCompeting.map { now - $0 >= 0.5 } != false
  }

  static func elsewhere(
    target: Surface, front: Surface, recipient: pid_t?, point: CGPoint?,
    windows: @autoclosure () -> [Surface]
  ) -> Bool {
    if let recipient, recipient > 0 {
      guard recipient != target.pid else { return false }
      if let point {
        // The recipient can change before the workspace sends its activation notification.
        return windows().contains { $0.pid == recipient && $0.bounds.contains(point) }
      }
      return recipient == front.pid || windows().contains { $0.pid == recipient }
    }
    guard let point else { return front.pid != target.pid }
    guard !target.bounds.contains(point),
      let destination = windows().first(where: { $0.bounds.contains(point) })
    else { return false }
    return destination.pid != target.pid
  }
}
