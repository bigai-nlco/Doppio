import AppKit
import Carbon

/// A single edge in a form. Nothing about a field, its value or its AX identity goes over the pipe.
struct FieldContinuation {
  enum Next: String {
    case type, tab

    func accepts(_ action: Message) -> Bool {
      switch self {
      case .type:
        return action["op"] as? String == "type" && action.count == 2
          && action["text"] is String
      case .tab:
        return action.count == 3 && action["op"] as? String == "key"
          && action["key"] as? String == "tab"
          && action["modifiers"] as? [String] == [] && action["origin"] == nil
      }
    }
  }

  struct Binding {
    let receipt: String
    let turn: Int
    let target: Surface
    let expires: TimeInterval
    let next: Next

    func accepts(_ msg: Message, on surface: Surface, now: TimeInterval) -> Bool {
      guard now < expires, target == surface, msg["turn"] as? Int == turn,
        msg["continue_from"] as? String == receipt, msg["id"] as? String != receipt,
        msg["routine"] as? Bool == true, msg["approval"] == nil, msg["document_focus"] == nil,
        let action = msg["action"] as? Message
      else { return false }
      return next.accepts(action)
    }
  }

  struct Field {
    let element: AXUIElement
    let document: AXUIElement
    let caret: Int
    let length: Int

    /// Only a plain AXTextField in this window, outside a dialog or completion popup.
    static func focused(on target: Surface) -> Self? {
      guard !Task.isCancelled, !IsSecureEventInputEnabled(), !InputEvidence.held,
        let node = FieldWriter.currentFocus(target),
        Accessibility.attribute(node, kAXRoleAttribute) as? String == "AXTextField",
        let bounds = BrowserFields.bounds(of: node),
        let caret = RoutineInput.insertionPoint(node),
        let length = Accessibility.attribute(node, kAXNumberOfCharactersAttribute) as? Int,
        caret >= 0, caret <= length
      else { return nil }
      let root: AXUIElement
      if target.app == Chrome.bundle {
        guard let page = Accessibility.webAncestor(node, pid: target.pid) else { return nil }
        root = page
      } else {
        guard target.app != "com.apple.Safari",
          let window = Accessibility.attribute(node, kAXWindowAttribute),
          CFGetTypeID(window) == AXUIElementGetTypeID()
        else { return nil }
        root = window as! AXUIElement
      }
      let field = Control(
        id: "", role: "AXFocusedField", title: "",
        point: CGPoint(x: bounds.midX, y: bounds.midY), element: node)
      let reader = AXReader.native(
        pid: target.pid, deadline: ProcessInfo.processInfo.systemUptime + 0.06)
      do {
        guard try reader.fieldPanel(node, root: root) == nil,
          FieldWriter.tabOrigin(field, on: target)
        else { return nil }
      } catch { return nil }
      return Self(element: node, document: root, caret: caret, length: length)
    }

    func same(as other: Self) -> Bool {
      CFEqual(document, other.document) && CFEqual(element, other.element)
        && caret == other.caret && length == other.length
    }

    func following(_ action: Message, after: Self) -> Next? {
      guard CFEqual(document, after.document) else {
        return nil
      }
      if Next.tab.accepts(action), !CFEqual(element, after.element),
        after.caret == 0, after.length == 0
      {
        return .type
      }
      if Next.type.accepts(action), let text = action["text"] as? String,
        CFEqual(element, after.element),
        FieldWriter.confirmed(
          length: after.length, caret: after.caret, priorLength: length,
          priorCaret: caret, units: text.utf16.count)
      {
        return .tab
      }
      return nil
    }
  }

  /// Wait only for the AX mutation caused by this event. A miss requests observation.
  @MainActor static func confirm(
    _ action: Message, on target: Surface, origin: Field?,
    valid: () -> Bool
  ) async throws -> (Field, Next)? {
    let point = action["button"] as? String == "left" ? target.point(action) : nil
    guard origin != nil || point != nil else { return nil }
    let end = ContinuousClock.now.advanced(by: .milliseconds(80))
    repeat {
      guard valid() else { return nil }
      if let field = Field.focused(on: target) {
        if let origin, let next = origin.following(action, after: field) {
          return (field, next)
        }
        if let point,
          Accessibility.ownsPoint(
            Control(
              id: "", role: "AXFocusedField",
              title: "", point: point, element: field.element), on: target)
        {
          return (field, .type)
        }
      }
      if ContinuousClock.now >= end { break }
      try await Task.sleep(for: .milliseconds(8))
    } while ContinuousClock.now < end
    return nil
  }

  let binding: Binding
  let field: Field
}
