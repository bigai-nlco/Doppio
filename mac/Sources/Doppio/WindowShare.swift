import CoreGraphics

/// A display-bound capture uses only an allowlisted foreground window. Use
/// the same global Quartz rect as Surface.point and the floating overlay.
enum WindowCrop {
  static func source(_ window: CGRect, on display: CGRect) -> CGRect? {
    guard !window.isEmpty, !display.isEmpty, display.contains(window) else { return nil }
    return window.offsetBy(dx: -display.minX, dy: -display.minY)
  }
}

/// Idle sessions follow focus. A background binding keeps the selected window
/// until it closes, becomes foreground or a committed task selects another.
enum WindowFollow: Equatable {
  case keep, replace, wait, pause

  /// Only an uninterrupted WindowServer identity can survive a task transition.
  /// A second window belonging to the same process could be a modal sheet.
  static func taskWindow(current: Surface, front: Surface, directory: [Surface], background: Bool)
    -> Surface?
  {
    guard !current.isDesktop, !front.isDesktop, directory.contains(front) else { return nil }
    let matches = directory.filter {
      $0.app == current.app && $0.pid == current.pid && $0.id == current.id
    }
    guard matches.count == 1, let task = matches.first,
      task != current || (task == front) == background,
      task == front || task.pid != front.pid
    else { return nil }
    return task
  }

  static func route(
    current: Surface?, front: Surface?, protected: Bool = false, expected: String? = nil,
    waiting: Bool = false, background: Bool = false, stillAvailable: Bool = true
  ) -> Self {
    if protected { return .pause }
    if let expected, front?.app != expected || front?.isDesktop == true {
      return waiting ? .wait : .pause
    }
    guard let front else { return .pause }
    if background {
      guard let current, stillAvailable else { return .pause }
      return current == front ? .replace : .keep
    }
    return current == front ? .keep : .replace
  }
}

struct WindowCandidate {
  let key: String
  let name: String
  let front: Bool

  var message: Message { ["key": key, "name": name, "front": front] }

  static func describe(_ windows: [Surface], front: Surface) -> [WindowCandidate] {
    windows.prefix(16).map {
      WindowCandidate(
        key: WindowDirectory.key($0), name: WindowDirectory.applicationName($0),
        front: $0 == front)
    }
  }
}
