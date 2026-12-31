import AppKit
import Carbon

/// A navigation observation has no input authority. An animation may advance
/// the capture while AX is reading. Retain only document-bound navigation IDs
/// when both ends of the scan agree on the foreground document and URL.
struct ControlScan {
  /// Prioritize a paint of an active editor over a heartbeat. Keep the
  /// regular scan interval on constantly animating windows. This hint only
  /// schedules discovery and cannot carry an ID or authorize any input.
  struct Schedule {
    private var lastRead: TimeInterval = -.infinity
    private var lastPaint: TimeInterval = -.infinity
    var editor: Surface?

    mutating func start(_ snapshot: Snapshot, changed: Bool) -> Bool {
      let now = snapshot.time
      let editing = changed && snapshot.foreground && editor == snapshot.surface
      guard now - lastRead > 0.3 || (editing && now - lastPaint > 0.3) else { return false }
      lastRead = now
      if changed { lastPaint = now }
      return true
    }
  }

  let items: [Message]
  let page: URL?
  var incomplete = false
  var staticSheet = false
  var documentFocus: String?
  // Only locally classified navigation buttons can survive a repaint of
  // a registered inbox. A label supplied by the service is never sufficient.
  var inboxNavigation: Set<String> = []

  // Read-only hints expire on a repaint. The project stays on this Mac.
  var timeline: PremiereWorkspace? = nil
  var drawing = false
  var caret: FieldWriter.Caret?
  var tabOrigin: String?
  // Local lookup hints only. Never encode coordinates in the control message.
  var fieldPoints: [String: CGPoint] = [:]

  var editing: Bool {
    !incomplete && (tabOrigin != nil || caret != nil) && timeline == nil && !drawing
  }

  func interruptedEditor(from start: Snapshot, through end: Snapshot) -> Bool {
    editing && start.foreground && end.foreground && start.surface == end.surface
      && start.seq < end.seq && start.digest != end.digest
      && (0...0.5).contains(end.time - start.time)
  }

  private static func origin(_ controls: [Control], on target: Surface) -> String? {
    guard controls.contains(where: { $0.role.hasSuffix("Field") }),
      !controls.contains(where: { $0.dialog != nil }),
      let focused = FieldWriter.currentFocus(target)
    else { return nil }
    let matches = controls.filter { CFEqual($0.element, focused) }
    guard matches.count == 1, FieldWriter.tabOrigin(matches[0], on: target) else { return nil }
    return matches[0].id
  }

  /// Project a completed web walk onto whole control groups. Never pick
  /// the first N matches or mix a partial group into a uniqueness check.
  /// The wire accepts at most 50 items and the host retains the full scan.
  static func webItems(_ controls: [Control]) -> [Control]? {
    if controls.contains(where: { $0.panelField }) {
      // A modeless editor has its own scope. No buttons, background
      // content or focus-traversal authority accompany its field names.
      let fields = controls.filter { $0.panelField }
      guard let owner = fields.first?.dialog, controls.allSatisfy({ $0.dialog == owner }),
        fields.count <= 50, fields.allSatisfy({ $0.role.hasSuffix("Field") })
      else { return nil }
      return fields
    }
    guard controls.count > 50 else { return controls }
    guard !controls.contains(where: { $0.dialog != nil }) else { return nil }
    let fields = controls.filter { $0.role.hasSuffix("Field") }
    guard fields.count <= 50 else { return nil }
    var result = fields
    for role in ["AXButton", "AXSearchResult", "AXLink"] {
      let group = controls.filter { $0.role == role }
      if group.count + result.count <= 50 {
        result += group
      } else if role == "AXLink" {
        // A large site footer can make the whole link group overflow.
        // Preserve same-document query alternatives, including every
        // duplicate label, or expose none of the group. Never slice by rank.
        func name(_ control: Control) -> String {
          control.title.folding(
            options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive], locale: nil
          )
          .trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let labels = Set(group.filter(\.sameListing).map(name))
        let peers = group.filter { labels.contains(name($0)) }
        if peers.count + result.count <= 50 { result += peers }
      }
    }
    return result.isEmpty ? nil : result
  }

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
      let scan = Accessibility.scan(target)
      if case .staticSheet = scan {
        guard Surface.front() == target, !IsSecureEventInputEnabled(), !Task.isCancelled else {
          return invalidation
        }
        return Self(items: [], page: nil, staticSheet: true)
      }
      guard case .complete(let controls) = scan else {
        var result = invalidation
        result.documentFocus = FocusedEditor.nativeFocus(on: target)
        return result
      }
      var result = Self(items: controls.map(\.json), page: nil)
      if !result.items.contains(where: { $0["modal"] as? Bool == true }),
        !IsSecureEventInputEnabled(), !Task.isCancelled
      {
        result.tabOrigin = origin(controls, on: target)
        if PremiereWorkspace.accepts(target.app), let image {
          result.timeline = try? PremiereWorkspace.inspect(target, image: image)
        } else {
          result.drawing = EditorShortcut.workspace(target)
        }
        let fields = controls.filter { $0.role.hasSuffix("Field") }
        if !result.drawing, result.timeline == nil, fields.count == 1,
          fields[0].role == "AXFocusedField", fields[0].enabled != false
        {
          result.documentFocus = FocusedEditor.nativeFocus(on: target, matching: fields[0].element)
        }
      }
      return result
    }
    guard let root = Accessibility.document(target) else { return invalidation }
    let url = Accessibility.attribute(root, kAXURLAttribute) as? URL
    guard case .complete(let controls) = Accessibility.scan(target, documentRoot: root) else {
      return invalidation
    }
    guard let items = webItems(controls) else { return invalidation }
    var navigation = Set<String>()
    if let url, Chrome.isMailbox(url), !Chrome.hasEditor(url), Chrome.safeLink(url) {
      for item in items where item.role == "AXButton" {
        guard BrowserChoice.navigation(role: item.role, labels: [item.title], page: url),
          let verified = try? BrowserChoice.named(item, on: target),
          verified.control.id == item.id
        else { continue }
        navigation.insert(item.id)
      }
    }
    let caret = controls.lazy.filter { $0.role == "AXInsertField" }
      .compactMap { FieldWriter.Caret.read($0, on: target) }.first
    let navigationOrigin = origin(controls, on: target)
    guard let after = Accessibility.document(target), CFEqual(root, after),
      Accessibility.attribute(after, kAXURLAttribute) as? URL == url,
      !IsSecureEventInputEnabled(), Surface.front() == target
    else { return invalidation }
    return Self(
      items: items.map(\.json), page: url, inboxNavigation: navigation, caret: caret,
      tabOrigin: navigationOrigin,
      fieldPoints: Dictionary(
        uniqueKeysWithValues: items.compactMap { item in
          guard item.dialog == nil || item.panelField,
            ["AXEmptyField", "AXInsertField"].contains(item.role)
          else {
            return nil
          }
          return (item.id, item.point)
        }))
  }

  func message(epoch: Int, from start: Snapshot, through end: Snapshot) -> Message? {
    guard start.surface == end.surface, start.foreground == end.foreground, start.seq <= end.seq
    else { return nil }
    if staticSheet {
      guard start.foreground, start.digest == end.digest, !incomplete, items.isEmpty else {
        return nil
      }
      return ClientMessage.controls(
        epoch: epoch, window: start.surface.identity, seq: end.seq, items: [], staticSheet: true)
    }
    if start.digest == end.digest {
      var items = self.items
      if start.foreground, !incomplete, timeline == nil, !drawing, let tabOrigin,
        !items.contains(where: { $0["modal"] as? Bool == true }),
        let index = items.firstIndex(where: { $0["id"] as? String == tabOrigin })
      {
        items[index]["tab_origin"] = true
      }
      return ClientMessage.controls(
        epoch: epoch, window: start.surface.identity, seq: end.seq, items: items, page: page,
        incomplete: incomplete, documentFocus: start.foreground ? documentFocus : nil,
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
