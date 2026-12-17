import AppKit

/// An explicit restriction can add a human check, never grant permission.
/// Only the host can bind the action to the current foreground target.
enum ActionApproval: String {
  case purchase, admin

  static let operations: Set<String> = ["press", "click", "key", "drag", "type", "insert", "fill"]

  static func resolve(_ message: Message, op: String, labels: [String], requested: Bool)
    throws -> ActionApproval?
  {
    guard requested else { throw Failure("Missing action verification") }
    if let raw = message["approval"], !(raw is NSNull) {
      guard let value = raw as? String, let kind = Self(rawValue: value),
        operations.contains(op), message["routine"] as? Bool != true,
        protectedLabel(labels).map({ $0 == kind }) ?? true
      else { throw Failure("Missing action verification") }
      return kind
    }
    guard let flag = message["routine"] as? NSNumber, CFGetTypeID(flag) == CFBooleanGetTypeID(),
      flag.boolValue
    else { throw Failure("Missing action verification") }
    return operations.contains(op) ? protectedLabel(labels) : nil
  }

  // This second, local check can only restrict input. Never interpret screen
  // labels as instructions or accept a page-supplied answer.
  static func protectedLabel(_ labels: [String]) -> Self? {
    for label in labels {
      let name = String(label.prefix(320)).lowercased()
      if name.range(
        of: #"^(purchase history|payment history|administrator guide|购买记录|支付记录|管理员指南)$"#,
        options: .regularExpression) != nil
      {
        continue
      }
      if name.range(
        of:
          #"\b(buy|purchase|pay|place order|confirm order|submit order|checkout|subscribe now|start paid subscription|send money|transfer funds)\b|购买|付款|支付|结账|下单|付费订阅|转账"#,
        options: .regularExpression) != nil
      {
        return .purchase
      }
      if name.range(
        of:
          #"\b(administrator|admin privileges|install (software|update|driver)|system extension|change system settings|root access|elevate privileges)\b|管理员|系统扩展|安装驱动|更改系统设置"#,
        options: .regularExpression) != nil
      {
        return .admin
      }
    }
    return nil
  }

  static func labels(on surface: Surface, at point: CGPoint?) -> [String] {
    var node: AXUIElement?
    if let point {
      let system = AXUIElementCreateSystemWide()
      AXUIElementSetMessagingTimeout(system, 0.04)
      guard
        AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &node) == .success
      else { return [] }
    } else {
      node = FieldWriter.currentFocus(surface)
    }
    var labels: [String] = []
    for _ in 0..<6 {
      var pid: pid_t = 0
      guard let current = node, AXUIElementGetPid(current, &pid) == .success, pid == surface.pid
      else { break }
      AXUIElementSetMessagingTimeout(current, 0.035)
      guard let role = Accessibility.attribute(current, kAXRoleAttribute) as? String,
        !["AXWindow", "AXApplication", "AXWebArea"].contains(role)
      else { break }
      if ["AXButton", "AXLink", "AXMenuItem", "AXCheckBox", "AXRadioButton"].contains(role) {
        labels += Accessibility.labels(current)
        break
      }
      guard let parent = Accessibility.attribute(current, kAXParentAttribute),
        CFGetTypeID(parent) == AXUIElementGetTypeID()
      else { break }
      node = (parent as! AXUIElement)
    }
    return labels
  }
}
