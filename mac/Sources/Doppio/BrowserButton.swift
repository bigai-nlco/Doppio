import AppKit
import Carbon

/// Foreground web controls may depend on the browser's pointer event sequence.
/// Resolve its point locally, once. Never try a second activation after posting.
@MainActor enum BrowserButton {
  static func click(
    _ item: Control, on surface: Surface, valid: () -> Bool
  ) throws -> UInt64 {
    let field = ["AXEmptyField", "AXInsertField", "AXFocusTarget"].contains(item.role)
    guard surface.app == Chrome.bundle,
      field
        || ((item.role == "AXButton" || BrowserChoice.selectors.contains(item.role))
          && !item.title.isEmpty),
      !Chrome.isSend(item.title), surface.bounds.contains(item.point),
      let page = Accessibility.webAncestor(item.element, pid: surface.pid)
    else { throw Failure("View changed") }
    return try click(at: item.point, valid: valid) {
      if field {
        guard let match = BrowserFields.at(item.point, on: surface),
          CFEqual(match.element, item.element), match.title == item.title
        else { return false }
      }
      guard let current = Accessibility.document(surface), CFEqual(current, page),
        let hit = Chrome.webTarget(item.point, on: surface), !hit.send,
        Accessibility.attribute(current, kAXURLAttribute) as? URL == hit.page,
        Accessibility.attribute(item.element, kAXEnabledAttribute) as? Bool != false,
        Accessibility.ownsPoint(item, on: surface, passiveChildrenOnly: !field)
      else { return false }
      return true
    }
  }

  static func click(
    _ link: BrowserLink, on surface: Surface, valid: () -> Bool
  ) throws -> UInt64 {
    try click(at: link.point, valid: valid) { link.verified(on: surface) }
  }

  static func openItem(_ item: ItemOpen, on surface: Surface, valid: () -> Bool) throws -> UInt64 {
    try click(at: item.point, selectWord: true, valid: valid) { item.matches(surface) }
  }

  static func selectWord(
    _ hit: DoubleClick, on surface: Surface, valid: () -> Bool
  ) throws -> UInt64 {
    try click(at: hit.point, selectWord: true, valid: valid) { hit.matches(surface) }
  }

  private static func click(
    at point: CGPoint, selectWord: Bool = false, valid: () -> Bool, ownsPoint: () -> Bool
  ) throws -> UInt64 {
    let events = try makeEvents(at: point, selectWord: selectWord)
    try Task.checkCancellation()
    guard !IsSecureEventInputEnabled(), valid() else {
      throw Failure("View changed before dispatch")
    }
    guard !InputEvidence.held else { throw Failure("Input held") }
    guard ownsPoint() else { throw Failure("Control obscured") }
    return try deliver(
      events,
      permitted: {
        guard !InputEvidence.held, !IsSecureEventInputEnabled(), valid()
        else { return false }
        return true
      },
      post: { $0.post(tap: .cgSessionEventTap) })
  }

  static func makeEvents(at point: CGPoint, selectWord: Bool = false) throws -> [CGEvent] {
    var types: [CGEventType] = [.mouseMoved, .leftMouseDown, .leftMouseUp]
    if selectWord { types += [.leftMouseDown, .leftMouseUp] }
    return try types.enumerated().map { index, type in
      guard
        let event = CGEvent(
          mouseEventSource: nil, mouseType: type, mouseCursorPosition: point, mouseButton: .left)
      else { throw Failure("Input unavailable") }
      event.flags = []
      event.setIntegerValueField(.eventSourceUserData, value: Input.tag)
      event.setIntegerValueField(.mouseEventClickState, value: index == 0 ? 0 : index <= 2 ? 1 : 2)
      return event
    }
  }

  static func deliver(
    _ events: [CGEvent], permitted: () -> Bool, post: (CGEvent) -> Void
  ) throws -> UInt64 {
    guard !Task.isCancelled, permitted() else { throw Failure("View changed before dispatch") }
    // No await between the final hit test and release. Both halves are already
    // allocated, so a cancellation cannot strand the mouse in its down state.
    events.forEach(post)
    return HostClock.nowNS
  }
}
