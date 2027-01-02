import AppKit
import Carbon

enum Input {
  // Only our own process and this launch can claim a synthetic input.
  static let tag = Int64.random(in: 1...Int64.max)
  static func isOwn(_ event: CGEvent?) -> Bool {
    guard let event else { return false }
    return event.getIntegerValueField(.eventSourceUserData) == tag
      && event.getIntegerValueField(.eventSourceUnixProcessID) == Int64(getpid())
  }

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

  static func hitTest(_ point: CGPoint, _ target: Surface) -> Bool {
    guard target.id != kCGNullWindowID, target.bounds.contains(point) else { return false }
    let root = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(root, 0.05)
    var element: AXUIElement?
    let result = AXUIElementCopyElementAtPosition(
      root, Float(point.x),
      Float(point.y), &element)
    var pid: pid_t = 0
    guard result == .success, let element, AXUIElementGetPid(element, &pid) == .success,
      pid == target.pid
    else { return false }
    AXUIElementSetMessagingTimeout(element, 0.05)
    if let window = Accessibility.attribute(element, kAXWindowAttribute) {
      guard CFGetTypeID(window) == AXUIElementGetTypeID(),
        let bounds = BrowserFields.bounds(of: window as! AXUIElement),
        WindowDirectory.matches(bounds, target.bounds)
      else { return false }
    }
    var subrole: CFTypeRef?
    AXUIElementCopyAttributeValue(element, kAXSubroleAttribute as CFString, &subrole)
    return (subrole as? String) != "AXSecureTextField"
  }

}

struct Failure: Error {
  let message: String
  let foregroundCause: ForegroundCause?
  init(_ message: String, foregroundCause: ForegroundCause? = nil) {
    self.message = message
    self.foregroundCause = foregroundCause
  }
}
