import AppKit
import Carbon

enum Input {
  static let tag: Int64 = 0x444f_5050_494f
  static let keys: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12,
    "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
    "5": 23,
    "plus": 24, "9": 25, "7": 26, "minus": 27, "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35,
    "enter": 36, "l": 37, "j": 38, "k": 40, "backslash": 42, "comma": 43, "slash": 44, "n": 45,
    "m": 46,
    "period": 47,
    "tab": 48, "space": 49, "backspace": 51, "escape": 53, "home": 115, "delete": 117, "end": 119,
    "pageup": CGKeyCode(kVK_PageUp), "pagedown": CGKeyCode(kVK_PageDown),
    "left": 123, "right": 124, "down": 125, "up": 126,
  ]

  static func flags(_ names: [String]) -> CGEventFlags {
    var f: CGEventFlags = []
    if names.contains("cmd") { f.insert(.maskCommand) }
    if names.contains("ctrl") { f.insert(.maskControl) }
    if names.contains("alt") { f.insert(.maskAlternate) }
    if names.contains("shift") { f.insert(.maskShift) }
    return f
  }

  static func post(_ event: CGEvent?, _ target: Surface) throws -> UInt64 {
    guard !target.isDesktop, let event else { throw Failure("Input unavailable") }
    event.setIntegerValueField(.eventSourceUserData, value: tag)
    event.postToPid(target.pid)
    return HostClock.nowNS
  }

  static func key(_ name: String, _ mods: [String], _ target: Surface) throws -> UInt64 {
    guard let code = keys[name], mods.isEmpty || !["pageup", "pagedown"].contains(name) else {
      throw Failure("Unsupported key")
    }
    func send(down: Bool) throws -> UInt64 {
      let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down)
      event?.flags = flags(mods)
      return try post(event, target)
    }
    _ = try send(down: true)
    return try send(down: false)
  }

  @MainActor static func text(_ text: String, _ target: Surface, valid: () -> Bool) async throws
    -> UInt64
  {
    var rest = text[...]
    var postedAtNS: UInt64?
    while !rest.isEmpty {
      guard valid(), !IsSecureEventInputEnabled(), Surface.front() == target else {
        throw Failure("Typing interrupted")
      }
      let next = rest.prefix(8)
      let units = Array(next.utf16)
      guard units.count < 64 else { throw Failure("Unsupported text cluster") }
      for down in [true, false] {
        let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: down)
        event?.flags = []
        event?.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units)
        postedAtNS = try post(event, target)
      }
      rest = rest.dropFirst(next.count)
      if !rest.isEmpty { try await Task.sleep(for: .milliseconds(9)) }
    }
    guard let postedAtNS else { throw Failure("Empty text") }
    return postedAtNS
  }

  static func hitTest(_ point: CGPoint, _ target: Surface, requireWindow: Bool = false) -> Bool {
    var element: AXUIElement?
    let result = AXUIElementCopyElementAtPosition(
      AXUIElementCreateSystemWide(), Float(point.x),
      Float(point.y), &element)
    var pid: pid_t = 0
    guard result == .success, let element, AXUIElementGetPid(element, &pid) == .success,
      pid == target.pid
    else { return false }
    if requireWindow {
      let app = AXUIElementCreateApplication(target.pid)
      AXUIElementSetMessagingTimeout(app, 0.05)
      AXUIElementSetMessagingTimeout(element, 0.05)
      guard let owner = Accessibility.attribute(element, kAXWindowAttribute),
        let focused = Accessibility.attribute(app, kAXFocusedWindowAttribute),
        CFEqual(owner, focused)
      else { return false }
    }
    var subrole: CFTypeRef?
    AXUIElementCopyAttributeValue(element, kAXSubroleAttribute as CFString, &subrole)
    return (subrole as? String) != "AXSecureTextField"
  }

  static func pointer(_ data: Message, _ target: Surface) throws -> UInt64 {
    guard let start = target.point(data), hitTest(start, target) else {
      throw Failure("Obscured or protected point")
    }
    let button = data["button"] as? String
    let right = button == "right"
    let option = button == "option" || data["op"] as? String == "photo"
    let mouse: CGMouseButton = right ? .right : .left
    let end = (data["end"] as? Message).flatMap { target.point($0) } ?? start
    guard end == start || hitTest(end, target) else { throw Failure("Drag target obscured") }
    if let lines = data["lines"] as? Int {
      let event = CGEvent(
        scrollWheelEvent2Source: nil, units: .line, wheelCount: 1,
        wheel1: Int32(lines), wheel2: 0, wheel3: 0)
      // Scroll wheels are routed by the window server at the hit point.
      // A PID-directed event can go to the key view without scrolling it.
      guard let event, !target.isDesktop, !Task.isCancelled,
        hitTest(start, target, requireWindow: true), !IsSecureEventInputEnabled(),
        Surface.front() == target
      else { throw Failure("Scroll target changed") }
      event.location = start
      event.flags = []
      event.setIntegerValueField(.eventSourceUserData, value: tag)
      event.post(tap: .cgSessionEventTap)
      return HostClock.nowNS
    }
    func click(_ count: Int) throws -> UInt64 {
      func mouseEvent(_ kind: CGEventType, _ p: CGPoint) throws -> UInt64 {
        let e = CGEvent(
          mouseEventSource: nil, mouseType: kind, mouseCursorPosition: p, mouseButton: mouse)
        e?.flags = option ? .maskAlternate : []
        e?.setIntegerValueField(.mouseEventClickState, value: Int64(count))
        return try post(e, target)
      }
      _ = try mouseEvent(right ? .rightMouseDown : .leftMouseDown, start)
      if end != start {
        do { _ = try mouseEvent(.leftMouseDragged, end) } catch {
          _ = try? mouseEvent(.leftMouseUp, start)
          throw error
        }
      }
      return try mouseEvent(right ? .rightMouseUp : .leftMouseUp, end)
    }
    let first = try click(1)
    return button == "double" ? try click(2) : first
  }
}

struct Failure: Error {
  let message: String
  init(_ message: String) { self.message = message }
}
