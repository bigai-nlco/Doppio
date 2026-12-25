import AppKit

enum AXScanFailure: Error {
  case childLimit, nodeLimit, controlLimit, deadline, cancelled
  case readFailed, wrongOwner, unavailable, ambiguousDialog
}

/// Only a finished walk can supply IDs. A failed walk is distinct from an
/// empty one, including when a previously visited button appeared unique.
enum AXScan {
  case complete([Control])
  case incomplete(AXScanFailure)

  var controls: [Control] {
    if case .complete(let controls) = self { return controls }
    return []
  }

  var failure: AXScanFailure? {
    if case .incomplete(let reason) = self { return reason }
    return nil
  }
}

struct AXReader {
  let deadline: TimeInterval
  var now: () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }
  let attributes: (AXUIElement, [String]) throws -> [String: AnyObject]
  let children: (AXUIElement, Int) throws -> [AXUIElement]

  static func native(pid: pid_t, deadline: TimeInterval) -> Self {
    func prepare(_ node: AXUIElement) throws {
      if Task.isCancelled { throw AXScanFailure.cancelled }
      var actual: pid_t = 0
      guard AXUIElementGetPid(node, &actual) == .success, actual == pid else {
        throw AXScanFailure.wrongOwner
      }
      let remaining = deadline - ProcessInfo.processInfo.systemUptime
      guard remaining > 0 else { throw AXScanFailure.deadline }
      guard AXUIElementSetMessagingTimeout(node, Float(min(0.03, remaining))) == .success else {
        throw AXScanFailure.readFailed
      }
    }
    return Self(
      deadline: deadline,
      attributes: { node, keys in
        try prepare(node)
        var raw: CFArray?
        guard AXUIElementCopyMultipleAttributeValues(node, keys as CFArray, [], &raw) == .success,
          let values = raw as? [AnyObject]
        else { throw AXScanFailure.readFailed }
        return try decode(keys, values)
      },
      children: { node, count in
        try prepare(node)
        var raw: CFArray?
        let status = AXUIElementCopyAttributeValues(
          node, kAXChildrenAttribute as CFString, 0, count, &raw)
        if status == .attributeUnsupported || status == .noValue { return [] }
        guard status == .success, let items = raw as? [AnyObject],
          items.allSatisfy({ CFGetTypeID($0) == AXUIElementGetTypeID() })
        else { throw AXScanFailure.readFailed }
        return items.map { $0 as! AXUIElement }
      })
  }

  // Without stopOnError, AX returns one slot per key. Optional attributes
  // vary across providers. A failed IPC must never look like an absent hint.
  static func decode(_ keys: [String], _ values: [AnyObject]) throws -> [String: AnyObject] {
    guard keys.count == values.count else { throw AXScanFailure.readFailed }
    var result = [String: AnyObject]()
    for (key, value) in zip(keys, values) {
      if value is NSNull { continue }
      if CFGetTypeID(value) == AXValueGetTypeID(), AXValueGetType(value as! AXValue) == .axError {
        var error = AXError.failure
        guard AXValueGetValue(value as! AXValue, .axError, &error),
          error == .attributeUnsupported || error == .noValue
        else { throw AXScanFailure.readFailed }
        continue
      }
      // A malformed secondary label or state must not disappear in a
      // conditional cast and accidentally make a sensitive element eligible.
      switch key {
      case kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
        kAXPlaceholderValueAttribute, kAXHelpAttribute:
        guard value is String else { throw AXScanFailure.readFailed }
      case kAXEnabledAttribute, kAXHiddenAttribute, kAXModalAttribute, kAXFocusedAttribute:
        guard CFGetTypeID(value) == CFBooleanGetTypeID() else { throw AXScanFailure.readFailed }
      case kAXNumberOfCharactersAttribute:
        guard CFGetTypeID(value) == CFNumberGetTypeID(), let length = value as? Int, length >= 0
        else { throw AXScanFailure.readFailed }
      case kAXURLAttribute:
        guard value is URL else { throw AXScanFailure.readFailed }
      default: break
      }
      result[key] = value
    }
    return result
  }

  static func bounds(_ attrs: [String: AnyObject]) throws -> CGRect {
    var p = CGPoint.zero
    var s = CGSize.zero
    guard let pos = attrs[kAXPositionAttribute], let size = attrs[kAXSizeAttribute],
      CFGetTypeID(pos) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID(),
      AXValueGetValue(pos as! AXValue, .cgPoint, &p),
      AXValueGetValue(size as! AXValue, .cgSize, &s),
      p.x.isFinite, p.y.isFinite, s.width.isFinite, s.height.isFinite
    else { throw AXScanFailure.readFailed }
    return CGRect(origin: p, size: s)
  }

  private func check() throws {
    if Task.isCancelled { throw AXScanFailure.cancelled }
    guard now() < deadline else { throw AXScanFailure.deadline }
  }

  enum Step {
    case skip, descend
    case control(Control)
  }

  /// The roots define the query. Focused-field queries never claim coverage
  /// of a web page. Only full walks can establish a set of visible buttons.
  func walk(
    _ roots: [AXUIElement], in target: Surface, limit: Int,
    visit: (AXUIElement, String, CFHashCode?) throws -> Step
  ) -> AXScan {
    var queue: [(node: AXUIElement, dialog: CFHashCode?)] = roots.map { ($0, nil) }
    var index = 0
    var found = [Control]()
    var dialogs = Set<CFHashCode>()
    do {
      while index < queue.count {
        try check()
        guard found.count < limit else { throw AXScanFailure.controlLimit }
        guard index < 360 else { throw AXScanFailure.nodeLimit }
        let (node, ancestor) = queue[index]
        index += 1
        let attrs = try attributes(
          node,
          [
            kAXRoleAttribute, kAXSubroleAttribute, kAXHiddenAttribute, kAXModalAttribute,
          ])
        try check()
        guard let role = attrs[kAXRoleAttribute] as? String, !role.isEmpty else {
          throw AXScanFailure.readFailed
        }
        let subrole = attrs[kAXSubroleAttribute] as? String
        if role == "AXSecureTextField" || subrole == "AXSecureTextField"
          || attrs[kAXHiddenAttribute] as? Bool == true
        {
          continue
        }
        var owner = ancestor
        if Accessibility.isDialog(
          role, subrole: subrole, modal: attrs[kAXModalAttribute] as? Bool == true)
        {
          let rect = try Self.bounds(attributes(node, [kAXPositionAttribute, kAXSizeAttribute]))
          try check()
          guard rect.intersects(target.bounds) else { continue }
          owner = CFHash(node)
          dialogs.insert(CFHash(node))
          guard dialogs.count == 1 else { throw AXScanFailure.ambiguousDialog }
        }
        switch try visit(node, role, owner) {
        case .skip: continue
        case .control(let control):
          found.append(control)
        case .descend:
          try check()
          let nodes = try children(node, 33)
          try check()
          guard nodes.count <= 32 else { throw AXScanFailure.childLimit }
          guard queue.count + nodes.count <= 360 else { throw AXScanFailure.nodeLimit }
          queue.append(contentsOf: nodes.map { ($0, owner) })
        }
      }
      try check()
      let scoped = Accessibility.scoped(found, dialogs: dialogs)
      // An empty modal cannot be represented as a list of modal controls.
      guard dialogs.isEmpty || !scoped.isEmpty else { throw AXScanFailure.ambiguousDialog }
      return .complete(scoped)
    } catch let reason as AXScanFailure {
      return .incomplete(reason)
    } catch {
      return .incomplete(.readFailed)
    }
  }
}
