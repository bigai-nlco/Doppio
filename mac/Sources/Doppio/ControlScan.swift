import AppKit
import Carbon

/// A navigation observation has no input authority. An animation may advance
/// the capture while AX is reading. Retain only document-bound navigation IDs
/// when both ends of the scan agree on the foreground document and URL.
struct ControlScan {
  let items: [Message]
  let page: URL?
  var incomplete = false
  // Only locally classified navigation buttons can survive a repaint of
  // a registered inbox. A label supplied by the service is never sufficient.
  var inboxNavigation: Set<String> = []

  // Read-only hints expire on a repaint. The project stays on this Mac.
  var timeline: PremiereWorkspace? = nil
  var drawing = false
  var caret: FieldWriter.Caret?

  static func read(_ snap: Snapshot, image: Data? = nil) -> Self {
    let target = snap.surface
    let invalidation = Self(items: [], page: nil, incomplete: true)
    guard snap.foreground else {
      guard case .complete(let buttons) = BackgroundControls.scan(target) else {
        return invalidation
      }
      return Self(items: buttons.map(\.json), page: nil)
    }
    guard target.app == Chrome.bundle else {
      guard case .complete(let controls) = Accessibility.scan(target) else { return invalidation }
      var result = Self(items: controls.map(\.json), page: nil)
      if !result.items.contains(where: { $0["modal"] as? Bool == true }),
        !IsSecureEventInputEnabled(), !Task.isCancelled
      {
        if PremiereWorkspace.accepts(target.app), let image {
          result.timeline = try? PremiereWorkspace.inspect(target, image: image)
        } else {
          result.drawing = EditorShortcut.workspace(target)
        }
      }
      return result
    }
    guard let root = Accessibility.document(target) else { return invalidation }
    let url = Accessibility.attribute(root, kAXURLAttribute) as? URL
    guard case .complete(let controls) = Accessibility.scan(target, documentRoot: root) else {
      return invalidation
    }
    var navigation = Set<String>()
    if let url, Chrome.isMailbox(url), !Chrome.hasEditor(url), Chrome.safeLink(url) {
      for item in controls where item.role == "AXButton" {
        guard BrowserChoice.navigation(role: item.role, labels: [item.title], page: url),
          let verified = try? BrowserChoice.named(item, on: target),
          verified.control.id == item.id
        else { continue }
        navigation.insert(item.id)
      }
    }
    let caret = controls.lazy.filter { $0.role == "AXInsertField" }
      .compactMap { FieldWriter.Caret.read($0, on: target) }.first
    guard let after = Accessibility.document(target), CFEqual(root, after),
      Accessibility.attribute(after, kAXURLAttribute) as? URL == url,
      !IsSecureEventInputEnabled(), Surface.front() == target
    else { return invalidation }
    return Self(items: controls.map(\.json), page: url, inboxNavigation: navigation, caret: caret)
  }

  func message(epoch: Int, from start: Snapshot, through end: Snapshot) -> Message? {
    guard start.surface == end.surface, start.foreground == end.foreground, start.seq <= end.seq
    else { return nil }
    if start.digest == end.digest {
      return ClientMessage.controls(
        epoch: epoch, window: start.surface.identity, seq: end.seq, items: items, page: page,
        incomplete: incomplete,
        shortcutScope: start.foreground && start.seq <= end.seq
          ? (timeline != nil ? "timeline" : drawing ? "drawing" : nil) : nil)
    }
    guard !incomplete, !items.contains(where: { $0["modal"] as? Bool == true }),
      (0...0.5).contains(end.time - start.time)
    else { return nil }
    // A short native scan can expose named targets across an unrelated paint.
    // They still require a separate live lookup at the point of dispatch.
    if !start.foreground || start.surface.app != Chrome.bundle {
      let names = items.filter { item in
        guard let role = item["role"] as? String, item["id"] is String,
          item["enabled"] as? Bool != false
        else { return false }
        return role == "AXButton" || (start.foreground && role == "AXEmptyField")
      }
      guard !names.isEmpty else { return nil }
      return ClientMessage.controls(
        epoch: epoch, window: end.surface.identity, seq: end.seq, items: names)
    }
    // Never carry a browser field, coordinate or link destination across a repaint.
    guard let page, Chrome.safeLink(page) else { return nil }
    if Chrome.isMailbox(page) {
      if Chrome.hasEditor(page) {
        // A blinking caret can change the pixels during the scan. Only
        // report the observed route, with no IDs that could authorize input.
        guard inboxNavigation.isEmpty else { return nil }
        return ClientMessage.controls(
          epoch: epoch, window: end.surface.identity, seq: end.seq, items: [], page: page)
      }
      guard !inboxNavigation.isEmpty else { return nil }
      let buttons = items.filter {
        guard $0["role"] as? String == "AXButton", let id = $0["id"] as? String,
          inboxNavigation.contains(id), let label = $0["label"] as? String
        else { return false }
        return BrowserChoice.navigation(role: "AXButton", labels: [label], page: page)
      }
      guard !buttons.isEmpty else { return nil }
      return ClientMessage.controls(
        epoch: epoch, window: end.surface.identity, seq: end.seq, items: buttons, page: page)
    }
    guard Chrome.service(page) == nil else { return nil }
    let navigation = items.filter {
      guard let role = $0["role"] as? String else { return false }
      return role == "AXSearchResult" || role == "AXButton"
    }
    guard !navigation.isEmpty else { return nil }
    return ClientMessage.controls(
      epoch: epoch, window: end.surface.identity, seq: end.seq, items: navigation)
  }
}
