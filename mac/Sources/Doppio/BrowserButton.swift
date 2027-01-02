import AppKit

/// Foreground web controls may depend on the browser's pointer event sequence.
/// Resolve its point locally, once. Never try a second activation after posting.
extension AgentPointer {
  func click(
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
    return try perform(.click, at: item.point, on: surface, valid: valid) {
      if field {
        let target =
          item.role == "AXFocusTarget"
          ? BrowserFields.at(item.point, on: surface)
          : BrowserFields.named(at: item.point, on: surface)
        guard BrowserFields.matches(item, hit: target) else { return false }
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

  func click(
    _ link: BrowserLink, on surface: Surface, valid: () -> Bool
  ) throws -> UInt64 {
    var refusal: LinkRefusal?
    do {
      return try perform(.click, at: link.point, on: surface, valid: valid) {
        refusal = link.failure(on: surface)
        return refusal == nil
      }
    } catch {
      if let refusal { throw refusal }
      throw error
    }
  }

  func openItem(_ item: ItemOpen, on surface: Surface, valid: () -> Bool) throws -> UInt64 {
    try perform(.doubleClick, at: item.point, on: surface, valid: valid) { item.matches(surface) }
  }

  func selectWord(
    _ hit: DoubleClick, on surface: Surface, valid: () -> Bool
  ) throws -> UInt64 {
    try perform(.doubleClick, at: hit.point, on: surface, valid: valid) { hit.matches(surface) }
  }
}
