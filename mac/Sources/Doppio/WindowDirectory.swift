import AppKit
import Carbon
import CryptoKit
import OSLog

/// Window titles, document paths, coordinates and native handles stay on the Mac.
/// A key names one exact surface in this process. It never grants input authority.
enum WindowDirectory {
  private static let secret = SymmetricKey(size: .bits256)
  private static var permitted: Bool {
    !IsSecureEventInputEnabled() && DesktopAccess.current().complete
  }

  static func key(_ surface: Surface) -> String {
    HMAC<SHA256>.authenticationCode(for: Data(surface.identity.utf8), using: secret)
      .prefix(8).map { String(format: "%02x", $0) }.joined()
  }

  // Only the exact key above can resolve a surface. A move or resize preserves
  // this conversational reference, never point, capture or input authority.
  static func reference(_ surface: Surface) -> String {
    let identity = "window/\(surface.pid)/\(surface.id)/\(surface.app)"
    return HMAC<SHA256>.authenticationCode(for: Data(identity.utf8), using: secret)
      .prefix(8).map { String(format: "%02x", $0) }.joined()
  }

  static func applicationName(_ surface: Surface) -> String {
    guard let owner = NSRunningApplication(processIdentifier: surface.pid),
      owner.bundleIdentifier == surface.app, !owner.isTerminated
    else { return "Application" }
    return displayName(owner.localizedName)
  }

  static func displayName(_ name: String?) -> String {
    let safe = (name ?? "").unicodeScalars.prefix(64).filter {
      !CharacterSet.controlCharacters.contains($0) && !CharacterSet.newlines.contains($0)
    }
    let result = String(String.UnicodeScalarView(safe)).trimmingCharacters(in: .whitespaces)
    return result.isEmpty ? "Application" : result
  }

  private static func rows() -> [Message] {
    CGWindowListCopyWindowInfo(
      [.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [Message] ?? []
  }

  /// WindowServer includes obscured windows, in front-to-back order. Do not
  /// consult AX for every running app just to advertise potential destinations.
  static func list() -> [Surface] {
    guard permitted else { return [] }
    return candidates(rows()) { item, pid in
      guard let owner = NSRunningApplication(processIdentifier: pid),
        owner.activationPolicy == .regular, !owner.isTerminated, !owner.isHidden
      else { return nil }
      return Surface.window(item, ownedBy: owner)
    }
  }

  static func candidates(
    _ rows: [Message], surface: (Message, pid_t) -> Surface?
  ) -> [Surface] {
    var results = [Surface]()
    var seen = Set<CGWindowID>()
    for row in rows {
      guard row[kCGWindowLayer as String] as? Int == 0,
        row[kCGWindowIsOnscreen as String] as? Bool != false,
        let alpha = row[kCGWindowAlpha as String] as? Double, alpha > 0,
        let sharing = row[kCGWindowSharingState as String] as? Int, sharing == 1 || sharing == 2,
        let pid = row[kCGWindowOwnerPID as String] as? pid_t, pid > 0,
        pid != ProcessInfo.processInfo.processIdentifier,
        let item = surface(row, pid), item.pid == pid, item.id != kCGNullWindowID,
        Surface.permitsApplication(item.app),
        seen.insert(item.id).inserted
      else { continue }
      results.append(item)
    }
    return results
  }

  static func resolve(_ id: String) -> Surface? {
    guard id.utf8.count == 16 else { return nil }
    return resolve(id, in: list())
  }

  static func resolve(_ id: String, in windows: [Surface]) -> Surface? {
    let matches = windows.filter { key($0) == id }
    return matches.count == 1 ? matches[0] : nil
  }

  /// AX positions and Quartz bounds use desktop points. Reject coincident
  /// windows even if only one appeared in the model-facing list.
  static func matches(_ a: CGRect, _ b: CGRect) -> Bool {
    abs(a.minX - b.minX) <= 1 && abs(a.minY - b.minY) <= 1
      && abs(a.maxX - b.maxX) <= 1 && abs(a.maxY - b.maxY) <= 1
  }

  static func uniqueGeometry(_ target: Surface, in rows: [Message]) -> Bool {
    var found = false
    for row in rows {
      guard row[kCGWindowOwnerPID as String] as? pid_t == target.pid,
        row[kCGWindowLayer as String] as? Int == 0
      else { continue }
      guard let rect = row[kCGWindowBounds as String] as? [String: Double],
        let bounds = CGRect(dictionaryRepresentation: rect as CFDictionary)
      else { return false }
      guard matches(bounds, target.bounds) else { continue }
      // AX rounding may vary by a point. Two WindowServer observations use
      // the same coordinate system and must agree exactly.
      guard !found, bounds == target.bounds,
        row[kCGWindowNumber as String] as? CGWindowID == target.id
      else { return false }
      found = true
    }
    return found
  }

  private static func bounds(_ window: AXUIElement, pid: pid_t) -> CGRect? {
    var owner: pid_t = 0
    var values: CFArray?
    let attributes = [kAXPositionAttribute, kAXSizeAttribute] as CFArray
    guard AXUIElementGetPid(window, &owner) == .success, owner == pid,
      AXUIElementSetMessagingTimeout(window, 0.05) == .success,
      AXUIElementCopyMultipleAttributeValues(window, attributes, [], &values) == .success,
      let pair = values as? [AnyObject], pair.count == 2,
      CFGetTypeID(pair[0]) == AXValueGetTypeID(), CFGetTypeID(pair[1]) == AXValueGetTypeID()
    else { return nil }
    var origin = CGPoint.zero
    var size = CGSize.zero
    guard AXValueGetValue(pair[0] as! AXValue, .cgPoint, &origin),
      AXValueGetValue(pair[1] as! AXValue, .cgSize, &size), size.width > 0, size.height > 0
    else { return nil }
    return CGRect(origin: origin, size: size)
  }

  /// An AXSheet must be an actual child of this exact window before the press.
  /// App name, z-order, and being the only other window are never sufficient.
  struct SheetOwner {
    static let log = Logger(subsystem: "dev.doppio.companion", category: "SheetReturn")
    // The closing animation may resize the departing sheet. This can
    // only start revocation. A different window cannot stand in for it.
    func canRetire(change: Surface) -> Bool {
      change == parent
        || (change.app == sheet.app && change.pid == sheet.pid && change.id == sheet.id)
    }

    func destination(change: Surface, front: Surface?) -> Surface? {
      guard change == parent, front == parent else { return nil }
      return parent
    }

    let sheet: Surface
    let parent: Surface
    let element: AXUIElement

    static func candidate(sheet: Surface, bounds: CGRect, windows: [Surface]) -> Surface? {
      let matches = windows.filter {
        $0.pid == sheet.pid && $0.app == sheet.app && $0.id != sheet.id
          && WindowDirectory.matches(bounds, $0.bounds)
      }
      guard matches.count == 1, windows.contains(sheet) else { return nil }
      return matches.first
    }

    func returned(on change: Surface) -> Bool {
      guard permitted, destination(change: change, front: Surface.front()) != nil else {
        Self.log.notice("Sheet return lacked a matching foreground")
        return false
      }
      let app = AXUIElementCreateApplication(parent.pid)
      guard AXUIElementSetMessagingTimeout(app, 0.05) == .success,
        let focused = Accessibility.attribute(app, kAXFocusedWindowAttribute),
        CFGetTypeID(focused) == AXUIElementGetTypeID(), CFEqual(focused, element)
      else {
        Self.log.notice("Sheet return lacked matching AX focus")
        return false
      }
      let inventory = rows()
      guard let bounds = WindowDirectory.bounds(element, pid: parent.pid),
        WindowDirectory.matches(bounds, parent.bounds),
        uniqueGeometry(parent, in: inventory),
        !inventory.contains(where: { $0[kCGWindowNumber as String] as? CGWindowID == sheet.id })
      else {
        Self.log.notice("Parent geometry or sheet retirement unverified")
        return false
      }
      return Surface.front() == parent && permitted
    }
  }

  static func sheetOwner(_ item: Control, on sheet: Surface) -> SheetOwner? {
    guard let dialog = item.dialog, item.role == "AXButton", permitted else { return nil }
    let deadline = ProcessInfo.processInfo.systemUptime + 0.12
    var node = item.element
    for _ in 0..<24 {
      guard !Task.isCancelled, ProcessInfo.processInfo.systemUptime < deadline,
        AXUIElementSetMessagingTimeout(node, 0.04) == .success,
        let ancestor = Accessibility.attribute(node, kAXParentAttribute),
        CFGetTypeID(ancestor) == AXUIElementGetTypeID()
      else { return nil }
      let parent = ancestor as! AXUIElement
      if CFHash(node) == dialog {
        guard Accessibility.attribute(node, kAXRoleAttribute) as? String == kAXSheetRole,
          let frame = bounds(node, pid: sheet.pid), matches(frame, sheet.bounds),
          let owner = bounds(parent, pid: sheet.pid),
          Accessibility.attribute(parent, kAXRoleAttribute) as? String == kAXWindowRole,
          Accessibility.attribute(parent, kAXSubroleAttribute) as? String
            == kAXStandardWindowSubrole,
          let target = SheetOwner.candidate(sheet: sheet, bounds: owner, windows: list())
        else {
          SheetOwner.log.notice("No unambiguous AX sheet parent")
          return nil
        }
        let inventory = rows()
        guard uniqueGeometry(sheet, in: inventory), uniqueGeometry(target, in: inventory),
          ProcessInfo.processInfo.systemUptime < deadline
        else {
          SheetOwner.log.notice("Parent inventory expired or ambiguous")
          return nil
        }
        return SheetOwner(sheet: sheet, parent: target, element: parent)
      }
      node = parent
    }
    return nil
  }

  /// Only a complete, unique AX lookup can authorize work behind another
  /// window. Neither the focused window nor the first window is a substitute.
  static func axWindow(_ target: Surface) -> AXUIElement? {
    guard DesktopAccess.canControl(target.app), resolve(key(target)) == target else { return nil }
    let app = AXUIElementCreateApplication(target.pid)
    var children: CFArray?
    guard AXUIElementSetMessagingTimeout(app, 0.05) == .success,
      AXUIElementCopyAttributeValues(app, kAXWindowsAttribute as CFString, 0, 65, &children)
        == .success,
      let windows = children as? [AXUIElement], windows.count <= 64
    else { return nil }
    let deadline = ProcessInfo.processInfo.systemUptime + 0.25
    var match: AXUIElement?
    for window in windows {
      guard !Task.isCancelled, ProcessInfo.processInfo.systemUptime < deadline,
        let frame = bounds(window, pid: target.pid)
      else { return nil }
      if matches(frame, target.bounds) {
        guard match == nil else { return nil }
        match = window
      }
    }
    guard let match, Accessibility.attribute(match, kAXRoleAttribute) as? String == kAXWindowRole,
      let subrole = Accessibility.attribute(match, kAXSubroleAttribute) as? String,
      [kAXStandardWindowSubrole, kAXDialogSubrole].contains(subrole),
      Accessibility.attribute(match, kAXMinimizedAttribute) as? Bool != true,
      permitted, uniqueGeometry(target, in: rows())
    else { return nil }
    return match
  }

  /// Raise exactly one window, then verify the observed foreground. Cancellation
  /// or a change of ownership never authorizes a second activation attempt.
  @MainActor static func raise(_ target: Surface, valid: () -> Bool) async throws {
    func check() throws {
      try Task.checkCancellation()
      guard valid(), DesktopAccess.canControl(target.app), resolve(key(target)) == target else {
        throw Failure("Window changed")
      }
    }
    try check()
    guard let previous = Surface.front() else { throw Failure("Foreground unavailable") }
    if previous == target { return }
    let window = await Task.detached(priority: .userInitiated) { axWindow(target) }.value
    try check()
    guard let window, let owner = NSRunningApplication(processIdentifier: target.pid),
      owner.bundleIdentifier == target.app, !owner.isTerminated,
      let frame = bounds(window, pid: target.pid), matches(frame, target.bounds),
      uniqueGeometry(target, in: rows()),
      Surface.front() == previous, valid(), permitted, !Task.isCancelled
    else { throw Failure("Window unavailable or ambiguous") }
    guard AXUIElementPerformAction(window, kAXRaiseAction as CFString) == .success else {
      throw Failure("Window raise unconfirmed")
    }
    try check()
    if Surface.front() == target { return }
    if previous.pid != target.pid {
      guard Surface.front() == previous, valid(), permitted, !Task.isCancelled,
        owner.activate(options: [])
      else { throw Failure("Window activation unconfirmed") }
    }
    let deadline = ProcessInfo.processInfo.systemUptime + 0.65
    while ProcessInfo.processInfo.systemUptime < deadline {
      try await Task.sleep(for: .milliseconds(24))
      try check()
      let front = Surface.front()
      if front == target { return }
      guard front == previous else { break }
    }
    throw Failure("Requested window did not reach the foreground")
  }
}
