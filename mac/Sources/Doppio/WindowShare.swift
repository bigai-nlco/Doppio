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

  enum Activation: Equatable {
    case pending
    case launched(pid_t)
  }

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
    waiting: Bool = false, background: Bool = false, stillAvailable: Bool = true,
    activation: Activation? = nil
  ) -> Self {
    if protected { return .pause }
    if let activation {
      guard waiting else { return .pause }
      guard case .launched(let pid) = activation, pid > 0, front?.pid == pid else { return .wait }
    }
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

  var relations: [String]?
  var focused: Bool?
  var focusEvidence: WindowDirectory.Focus?
  // Kept off the pipe and out of model inputs. key remains bound to exact bounds.
  var logical: String?
  var reference: String?

  var message: Message {
    var result: Message = ["key": key, "name": name, "front": front]
    if let reference { result["reference"] = reference }
    if let relations { result["relations"] = relations }
    if let focused { result["focused"] = focused }
    if let focusEvidence { result["focus_evidence"] = focusEvidence.rawValue }
    return result
  }

  static func describe(_ windows: [Surface], front: Surface) -> [WindowCandidate] {
    let layout = WindowLayout(windows, front: front, displays: WindowDirectory.displays())
    let focus = WindowDirectory.focusEvidence(front)
    return windows.map {
      WindowCandidate(
        key: WindowDirectory.key($0), name: WindowDirectory.applicationName($0),
        front: $0 == front, relations: layout.relations($0),
        focused: $0 == front ? focus.verified : nil, focusEvidence: $0 == front ? focus : nil,
        logical: WindowDirectory.logicalKey($0), reference: WindowDirectory.reference($0))
    }
  }
}

/// Only publish coarse references. A position describes the visible, clipped
/// window on the foreground display, never the order of WindowServer rows.
struct WindowLayout {
  let windows: [Surface]
  let display: CGRect?
  let displays: [CGRect]

  init(_ windows: [Surface], front: Surface, displays: [CGRect]) {
    self.windows = windows
    self.displays = displays
    self.display = windows.contains(front) ? Self.primaryDisplay(front.bounds, displays) : nil
  }

  static func primaryDisplay(_ rect: CGRect, _ displays: [CGRect]) -> CGRect? {
    let visible = displays.compactMap { screen -> (CGRect, CGFloat)? in
      let clip = rect.intersection(screen)
      return clip.isEmpty ? nil : (screen, clip.width * clip.height)
    }
    guard let largest = visible.max(by: { $0.1 < $1.1 }),
      visible.filter({ $0.1 == largest.1 }).count == 1
    else { return nil }
    return largest.0
  }

  // Compute the union of occluders. Summing rectangles double-counts stacked panels.
  func visibleFraction(_ item: Surface, on display: CGRect) -> CGFloat {
    let rect = item.bounds.intersection(display)
    guard !rect.isEmpty, let i = windows.firstIndex(of: item) else { return 0 }
    let covers = windows.prefix(i).map { $0.bounds.intersection(rect) }.filter { !$0.isEmpty }
    let xs = Set(covers.flatMap { [$0.minX, $0.maxX] } + [rect.minX, rect.maxX]).sorted()
    var area: CGFloat = 0
    for (x, y) in zip(xs, xs.dropFirst()) {
      var bottom = rect.minY
      for cover in covers.filter({ $0.minX <= x && $0.maxX >= y }).sorted(by: { $0.minY < $1.minY })
      {
        area += (y - x) * max(0, cover.maxY - max(bottom, cover.minY))
        bottom = max(bottom, cover.maxY)
      }
    }
    return max(0, 1 - area / (rect.width * rect.height))
  }

  func relations(_ target: Surface) -> [String] {
    // Sixteen entries may mean the directory was truncated. Do not invent
    // a leftmost window if another candidate may be missing or on another display.
    guard let display, windows.count < 16, windows.contains(target)
    else { return [] }
    let group = windows.filter { $0.app == target.app }
    guard
      group.allSatisfy({ item in
        Self.primaryDisplay(item.bounds, displays) == display
      })
    else { return [] }
    let rect = target.bounds.intersection(display)
    guard rect.width >= 80, rect.height >= 60, visibleFraction(target, on: display) >= 0.35 else {
      return []
    }
    let others = group.filter { $0 != target && visibleFraction($0, on: display) >= 0.35 }.map {
      $0.bounds.intersection(display)
    }
    // Allow divider rounding and a slim overlap, without assigning a centered window.
    let dx = min(0.04 * display.width, 0.1 * rect.width)
    let dy = min(0.04 * display.height, 0.1 * rect.height)
    var result = [String]()
    if others.allSatisfy({ rect.maxX <= $0.minX + dx }) {
      if others.isEmpty
        ? rect.maxX <= display.midX + dx
        : rect.midX < display.midX && others.allSatisfy({ $0.midX > display.midX })
      {
        result.append("left")
      }
      if !others.isEmpty { result.append("leftmost") }
    }
    if others.allSatisfy({ rect.minX >= $0.maxX - dx }) {
      if others.isEmpty
        ? rect.minX >= display.midX - dx
        : rect.midX > display.midX && others.allSatisfy({ $0.midX < display.midX })
      {
        result.append("right")
      }
      if !others.isEmpty { result.append("rightmost") }
    }
    if others.allSatisfy({ rect.maxY <= $0.minY + dy }) {
      if others.isEmpty
        ? rect.maxY <= display.midY + dy
        : rect.midY < display.midY && others.allSatisfy({ $0.midY > display.midY })
      {
        result.append("above")
      }
      if !others.isEmpty { result.append("topmost") }
    }
    if others.allSatisfy({ rect.minY >= $0.maxY - dy }) {
      if others.isEmpty
        ? rect.minY >= display.midY - dy
        : rect.midY > display.midY && others.allSatisfy({ $0.midY < display.midY })
      {
        result.append("below")
      }
      if !others.isEmpty { result.append("bottommost") }
    }
    return result
  }
}
