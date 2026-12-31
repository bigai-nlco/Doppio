import AppKit

/// A PID-directed mouse event can arrive without a window. Activate the
/// freshly resolved foreground button itself, including buttons in sheets.
@MainActor enum NativeButton {
  static func press(
    _ item: Control, on target: Surface, valid: () -> Bool, starting: () -> Void
  ) throws -> UInt64 {
    guard target.app != Chrome.bundle, item.role == "AXButton", item.windowAction == nil
    else { throw Failure("View changed") }
    return try pressOnce(
      actions: {
        var names: CFArray?
        guard AXUIElementCopyActionNames(item.element, &names) == .success else { return nil }
        return names as? [String]
      },
      ownsPoint: { Accessibility.ownsPoint(item, on: target, passiveChildrenOnly: true) },
      enabled: { Accessibility.attribute(item.element, kAXEnabledAttribute) as? Bool },
      valid: valid, held: { InputEvidence.held },
      perform: {
        starting()
        return item.pressOnce(foregroundButton: true)
      })
  }

  static func pressOnce(
    actions: () -> [String]?, ownsPoint: () -> Bool, enabled: () -> Bool?,
    valid: () -> Bool, held: () -> Bool, perform: () -> Bool
  ) throws -> UInt64 {
    try Task.checkCancellation()
    guard actions()?.contains(kAXPressAction) == true, ownsPoint(), enabled() == true, valid()
    else { throw Failure("View changed") }
    guard !held() else { throw Failure("Input held") }
    try Task.checkCancellation()
    let start = HostClock.nowNS
    // A timeout can follow delivery. Never follow an AX attempt with a click.
    guard perform() else { throw Failure("Control activation unconfirmed") }
    return start
  }
}
