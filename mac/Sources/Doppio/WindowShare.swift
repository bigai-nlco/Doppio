import AppKit

/// macOS can put its own notification over the first ScreenCaptureKit stream.
/// This process is never a sharing destination, even when it owns a normal window.
enum SystemAlert {
  static let bundleID = "com.apple.usernotificationcenter"

  private static func owns(_ app: NSRunningApplication?) -> Bool {
    guard let app, !app.isTerminated, app.bundleIdentifier?.lowercased() == bundleID,
      app.bundleURL?.path.hasPrefix("/System/Library/") == true
    else { return false }
    return true
  }

  static var frontmost: Bool { owns(NSWorkspace.shared.frontmostApplication) }

  /// A known recipient wins over the current hit, which may already have changed.
  static func receivedInput(
    target: pid_t, recipient: pid_t?, hit: @autoclosure () -> pid_t?,
    notification: (pid_t) -> Bool = { owns(NSRunningApplication(processIdentifier: $0)) }
  ) -> Bool {
    let owner = recipient.flatMap { $0 > 0 ? $0 : nil } ?? hit()
    guard let owner, owner > 0, owner != target else { return false }
    return notification(owner)
  }

  /// Global events sometimes omit the recipient PID. Inspect ownership only.
  static func inputOwner(at point: CGPoint?) -> pid_t? {
    guard let point else { return NSWorkspace.shared.frontmostApplication?.processIdentifier }
    let root = AXUIElementCreateSystemWide()
    var hit: AXUIElement?
    var owner: pid_t = 0
    guard AXUIElementSetMessagingTimeout(root, 0.04) == .success,
      AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &hit) == .success,
      let hit, AXUIElementGetPid(hit, &owner) == .success
    else { return nil }
    return owner
  }
}

/// Only the original session start can wait for a notification. A switch,
/// permission loss or timeout must never pass a queued draft to another window.
struct InitialCapture {
  enum Route { case normal, wait, resume, pause }
  let target: Surface
  private var deadline: TimeInterval?
  var waiting: Bool { deadline != nil }

  init(target: Surface) { self.target = target }

  mutating func route(front: Surface?, alert: Bool, protected: Bool, now: TimeInterval) -> Route {
    if protected { return .pause }
    if let deadline, now >= deadline { return .pause }
    if alert {
      if deadline == nil { deadline = now + 45 }
      return .wait
    }
    guard waiting else { return .normal }
    guard front == target else { return .pause }
    deadline = nil
    return .resume
  }
}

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

  var reference: String?

  var message: Message {
    var value: Message = ["key": key, "name": name, "front": front]
    if let reference { value["reference"] = reference }
    return value
  }

  static func describe(_ windows: [Surface], front: Surface) -> [WindowCandidate] {
    windows.prefix(16).map {
      WindowCandidate(
        key: WindowDirectory.key($0), name: WindowDirectory.applicationName($0),
        front: $0 == front, reference: WindowDirectory.reference($0))
    }
  }
}
