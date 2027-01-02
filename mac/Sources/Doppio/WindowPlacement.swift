import AppKit
import Carbon

/// The window manager is the only writer. No model-defined coordinates or keys.
enum WindowPlacement {
  static func side(_ data: Message) -> String? {
    guard data.count == 2, data["op"] as? String == "place_window",
      let value = data["side"] as? String,
      ["left", "right"].contains(value)
    else { return nil }
    return value
  }

  static func desired(_ side: String, area: CGRect) -> CGRect? {
    guard ["left", "right"].contains(side), area.width >= 640, area.height >= 240 else {
      return nil
    }
    let width = floor(area.width / 2)
    return CGRect(
      x: side == "left" ? area.minX : area.maxX - width, y: area.minY, width: width,
      height: area.height)
  }

  /// Growing to the full height at the old origin can be clamped by the
  /// window manager. Shrink first, place the smaller frame, then expand.
  static func path(from start: CGRect, to goal: CGRect) -> [CGRect] {
    let fit = CGSize(width: min(start.width, goal.width), height: min(start.height, goal.height))
    var previous = start
    var stages = [CGRect]()
    for frame in [
      CGRect(origin: start.origin, size: fit), CGRect(origin: goal.origin, size: fit), goal,
    ] {
      if frame != previous { stages.append(frame) }
      previous = frame
    }
    return stages
  }

  @MainActor static func run(
    _ side: String, on original: Surface, valid: () -> Bool, started: () -> Void
  ) async throws {
    guard valid(), !original.isDesktop, !IsSecureEventInputEnabled(), Surface.front() == original,
      WindowDirectory.focused(original) == true,
      let display = WindowLayout.primaryDisplay(original.bounds, WindowDirectory.displays()),
      let screen = NSScreen.screens.first(where: { s in
        guard let id = s.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber
        else { return false }
        return CGDisplayBounds(id.uint32Value) == display
      }),
      let window = WindowDirectory.axWindow(original),
      Accessibility.attribute(window, kAXSubroleAttribute) as? String == kAXStandardWindowSubrole,
      Accessibility.attribute(window, "AXFullScreen") as? Bool != true,
      Accessibility.attribute(window, kAXModalAttribute) as? Bool != true
    else { throw Failure("Window unavailable") }
    let visible = screen.visibleFrame
    let area = CGRect(
      x: visible.minX, y: CGDisplayBounds(CGMainDisplayID()).maxY - visible.maxY,
      width: visible.width, height: visible.height)
    guard let goal = desired(side, area: area) else { throw Failure("Window unavailable") }
    func check() throws -> Surface {
      try Task.checkCancellation()
      guard valid(), !IsSecureEventInputEnabled(), DesktopAccess.current().complete,
        let current = Surface.front(), current.app == original.app, current.pid == original.pid,
        current.id == original.id,
        WindowDirectory.focused(current) == true,
        let bounds = WindowDirectory.bounds(window, pid: current.pid),
        WindowDirectory.matches(bounds, current.bounds),
        screen.visibleFrame == visible
      else { throw Failure("Review authority changed") }
      return current
    }
    let position = kAXPositionAttribute as CFString
    let dimensions = kAXSizeAttribute as CFString
    var writable = DarwinBoolean(false)
    guard AXUIElementIsAttributeSettable(window, position, &writable) == .success,
      writable.boolValue,
      AXUIElementIsAttributeSettable(window, dimensions, &writable) == .success,
      writable.boolValue, try check() == original
    else { throw Failure("Window unavailable") }
    if WindowDirectory.matches(original.bounds, goal) { return }
    var previous = original.bounds
    let deadline = ProcessInfo.processInfo.systemUptime + 1.65
    for stage in path(from: original.bounds, to: goal) {
      let resize = previous.size != stage.size
      var size = stage.size
      var point = stage.origin
      guard let value = resize ? AXValueCreate(.cgSize, &size) : AXValueCreate(.cgPoint, &point),
        WindowDirectory.matches(try check().bounds, previous),
        ProcessInfo.processInfo.systemUptime < deadline
      else { throw Failure("Window unavailable") }
      started()
      guard AXUIElementSetAttributeValue(window, resize ? dimensions : position, value) == .success
      else {
        throw Failure(resize ? "Window resize unconfirmed" : "Window move unconfirmed")
      }
      // Poll readback only. A slow or uncertain AX write is never reissued.
      let limit = min(deadline, ProcessInfo.processInfo.systemUptime + 0.48)
      while true {
        try await Task.sleep(for: .milliseconds(30))
        let current = try check()
        if WindowDirectory.matches(current.bounds, stage) { break }
        guard ProcessInfo.processInfo.systemUptime < limit else {
          throw Failure(resize ? "Window size mismatch" : "Window position mismatch")
        }
      }
      previous = stage
    }
    guard WindowDirectory.matches(try check().bounds, goal) else {
      throw Failure("Window placement unconfirmed")
    }
  }
}
