import AppKit
import Carbon
import CryptoKit

/// Window titles, document paths, coordinates and native handles stay on the Mac.
/// A key names one exact surface in this process. It never grants input authority.
enum WindowIssue: String, Error {
  case origin = "origin_stale"
  case layout = "layout_changed"
  case candidate = "candidate_changed"
  case geometry = "geometry_ambiguous"
  case accessibility = "ax_unavailable"
  case raise = "raise_unconfirmed"
  case activation = "activation_failed"
  case foreground = "foreground_mismatch"
  case focus = "focus_mismatch"
}

enum WindowDirectory {
  private static let secret = SymmetricKey(size: .bits256)
  private static var permitted: Bool {
    !IsSecureEventInputEnabled() && DesktopAccess.current().complete
  }

  /// Correlate observations locally across a resize. Never use this as a lease.
  static func logicalKey(_ surface: Surface) -> String {
    let identity = "\(surface.app):\(surface.pid):\(surface.id)"
    return HMAC<SHA256>.authenticationCode(for: Data(identity.utf8), using: secret)
      .prefix(8).map { String(format: "%02x", $0) }.joined()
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

  static func displays() -> [CGRect] {
    var ids = [CGDirectDisplayID](repeating: 0, count: 32)
    var count: UInt32 = 0
    guard CGGetActiveDisplayList(UInt32(ids.count), &ids, &count) == .success,
      count < ids.count
    else { return [] }
    return ids.prefix(Int(count)).map { CGDisplayBounds($0) }
  }

  enum Focus: String {
    case matched, unavailable, unreadable, mismatch, nonunique

    var verified: Bool? {
      switch self {
      case .matched: return true
      case .unavailable: return nil
      default: return false
      }
    }
  }

  private static func readFocus(_ pid: pid_t) -> (CGRect?, Focus) {
    let app = AXUIElementCreateApplication(pid)
    guard AXUIElementSetMessagingTimeout(app, 0.03) == .success,
      let value = Accessibility.attribute(app, kAXFocusedWindowAttribute),
      CFGetTypeID(value) == AXUIElementGetTypeID()
    else { return (nil, .unavailable) }
    guard let rect = bounds(value as! AXUIElement, pid: pid) else { return (nil, .unreadable) }
    return (rect, .matched)
  }

  /// An app can put a completion panel ahead of its focused document. Use AX
  /// only to select a unique window of the active owner, never a different app.
  static func foreground(_ candidates: [Surface], focusedBounds: CGRect?) -> Surface? {
    guard let first = candidates.first, let focusedBounds else { return candidates.first }
    let matching = candidates.filter {
      $0.pid == first.pid && $0.app == first.app && matches(focusedBounds, $0.bounds)
    }
    return matching.count == 1 ? matching[0] : first
  }

  static func foreground(_ candidates: [Surface]) -> Surface? {
    guard candidates.count > 1, let owner = candidates.first else { return candidates.first }
    return foreground(candidates, focusedBounds: readFocus(owner.pid).0)
  }

  static func focusEvidence(_ surface: Surface) -> Focus {
    guard !surface.isDesktop else { return .unavailable }
    let (bounds, status) = readFocus(surface.pid)
    guard let bounds else { return status }
    guard matches(bounds, surface.bounds) else { return .mismatch }
    return uniqueGeometry(surface, in: rows()) ? .matched : .nonunique
  }

  static func focused(_ surface: Surface) -> Bool? {
    focusEvidence(surface).verified
  }

  /// The source must still belong to the active permitted application. A
  /// launch does not type into the AX focused window or transfer its lease.
  static func ownsLaunchSource(_ source: Surface, pid: pid_t?, app: String?, windows: [Surface])
    -> Bool
  {
    if source.windowless {
      guard windows == [source], source.pid == (pid ?? 0) else { return false }
      if pid == nil { return app == nil }
      return pid == ProcessInfo.processInfo.processIdentifier
        || app.map(Surface.permitsApplication) == true
    }
    guard source.pid == pid, source.app == app, Surface.permitsApplication(source.app)
    else { return false }
    return windows.filter { $0.pid == source.pid && $0.id == source.id } == [source]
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

  static func bounds(_ window: AXUIElement, pid: pid_t) -> CGRect? {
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

  // An owner activation cannot select between windows. Count every normal
  // window including hidden ones, not just the bounded on-screen directory.
  static func soleWindow(_ target: Surface, previous: pid_t, in inventory: [Message]) -> Bool {
    guard target.pid != previous, !target.isDesktop, target.id != kCGNullWindowID else {
      return false
    }
    let owned = inventory.filter { row in
      row[kCGWindowOwnerPID as String] as? pid_t == target.pid
        && (row[kCGWindowLayer as String] as? Int ?? 0) == 0
    }
    return owned.count == 1 && owned[0][kCGWindowIsOnscreen as String] as? Bool == true
      && uniqueGeometry(target, in: owned)
  }

  /// Raise exactly one window, then verify the observed foreground. Cancellation
  /// or a change of ownership never authorizes a second activation attempt.
  enum Stage: String {
    case received, resolved, axLookup, raising, activating, foreground, selected
  }

  @MainActor static func raise(
    _ target: Surface, stage: (Stage) -> Void = { _ in }, valid: () -> Bool
  ) async throws {
    func check() throws {
      try Task.checkCancellation()
      guard valid() else { throw Failure("Window changed") }
      guard resolve(key(target)) == target else { throw WindowIssue.candidate }
    }
    try check()
    guard let previous = Surface.front() else { throw WindowIssue.origin }
    if previous == target { return }
    stage(.axLookup)
    let window = await Task.detached(priority: .userInitiated) { axWindow(target) }.value
    try check()
    guard uniqueGeometry(target, in: rows()) else { throw WindowIssue.geometry }
    guard let owner = NSRunningApplication(processIdentifier: target.pid),
      owner.bundleIdentifier == target.app, !owner.isTerminated
    else { throw WindowIssue.candidate }
    if let window {
      guard let frame = bounds(window, pid: target.pid), matches(frame, target.bounds),
        uniqueGeometry(target, in: rows()), Surface.front() == previous, valid(), permitted,
        !Task.isCancelled
      else { throw WindowIssue.accessibility }
      stage(.raising)
      guard AXUIElementPerformAction(window, kAXRaiseAction as CFString) == .success else {
        throw WindowIssue.raise
      }
      try check()
      if Surface.front() == target { return }
    } else {
      // This path is reachable only before attempting AXRaise. No action or
      // focus grant follows from activation itself. Capture still rebinds.
      guard owner.activationPolicy == .regular, !owner.isHidden,
        let all = CGWindowListCopyWindowInfo(
          [.optionAll, .excludeDesktopElements], kCGNullWindowID) as? [Message],
        soleWindow(target, previous: previous.pid, in: all), resolve(key(target)) == target
      else { throw WindowIssue.accessibility }
    }
    if previous.pid != target.pid {
      guard Surface.front() == previous, valid(), permitted, !Task.isCancelled else {
        throw WindowIssue.activation
      }
      stage(.activating)
      guard owner.activate(options: []) else { throw WindowIssue.activation }
    }
    let deadline = ProcessInfo.processInfo.systemUptime + 0.65
    while ProcessInfo.processInfo.systemUptime < deadline {
      try await Task.sleep(for: .milliseconds(24))
      try check()
      let front = Surface.front()
      if front == target { return }
      guard front == previous else { break }
    }
    throw WindowIssue.foreground
  }
}
