import AppKit

/// The native writer requires an active takeover monitor. No keystrokes
/// leave this process. Offscreen tests supply a device-free implementation.
@MainActor protocol ActivityMonitoring: AnyObject {
  var available: Bool { get }
  func start(_ input: @escaping (NSEvent, Bool) -> Void)
  func stop()
}

@MainActor final class ActivityMonitor: ActivityMonitoring {
  private var global: Any?
  private var local: Any?
  var available: Bool { global != nil }

  func start(_ input: @escaping (NSEvent, Bool) -> Void) {
    guard !available else { return }
    let events: NSEvent.EventTypeMask = [
      .keyDown, .leftMouseDown, .rightMouseDown, .otherMouseDown,
      .scrollWheel, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged,
    ]
    global = NSEvent.addGlobalMonitorForEvents(matching: events) { input($0, false) }
    if local == nil {
      local = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
        input(event, true)
        return event
      }
    }
  }

  func stop() {
    if let global { NSEvent.removeMonitor(global) }
    if let local { NSEvent.removeMonitor(local) }
    global = nil
    local = nil
  }
}
