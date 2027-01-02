import AppKit
import Carbon

/// Bounded plain text entry into individually named fields. Never read or
/// assign a whole AXValue, press Return or use the clipboard.
enum FieldWriter {
  /// Only focused insertion fields with a collapsed selection can survive
  /// a repaint. The offsets never leave the Mac.
  struct Caret: Equatable {
    let id: String
    let offset: Int
    let length: Int

    static func read(_ field: Control, on target: Surface) -> Self? {
      guard field.role == "AXInsertField", field.dialog == nil || field.panelField,
        focused(field.element, target: target),
        let offset = RoutineInput.insertionPoint(field.element),
        let length = Accessibility.attribute(field.element, kAXNumberOfCharactersAttribute) as? Int,
        offset >= 0, offset <= length
      else { return nil }
      return Self(id: field.id, offset: offset, length: length)
    }
  }

  /// AX providers can explicitly report an inactive popup. Reject
  /// unfamiliar representations instead of treating them as absent.
  private static func inactive(_ value: AnyObject?) -> Bool {
    guard let value else { return true }
    if CFGetTypeID(value) == CFBooleanGetTypeID() { return (value as? Bool) == false }
    return (value as? String)?.lowercased() == "false"
  }

  /// An insertion editor alone is not a traversal hint. For a nonempty
  /// web text area require a leaf, excluding nested editable content.
  static func navigationField(
    role: String, attributes: [String: AnyObject], browser: Bool, leaf: () -> Bool
  ) -> Bool {
    guard attributes[kAXFocusedAttribute] as? Bool == true,
      attributes[kAXSubroleAttribute] == nil,
      inactive(attributes[kAXExpandedAttribute]),
      inactive(attributes["AXHasPopup"]),
      inactive(attributes["AXPopupValue"]),
      attributes["AXAutocomplete"] == nil,
      attributes["AXMarkedTextRange"] == nil,
      attributes["AXSelectedChildren"].map({ ($0 as? NSArray)?.count == 0 }) ?? true
    else { return false }
    switch attributes[kAXRoleAttribute] as? String {
    case "AXTextField": return role == "AXEmptyField" || role == "AXFocusedField"
    case "AXTextArea":
      return browser && role == "AXInsertField"
        && (attributes[kAXNumberOfCharactersAttribute] as? Int ?? 0) > 0 && leaf()
    default: return false
    }
  }

  /// Batch the attributes into one AX request at discovery and at dispatch.
  static func tabOrigin(_ field: Control, on target: Surface) -> Bool {
    let node = field.element
    let keys = [
      kAXFocusedAttribute, kAXRoleAttribute, kAXSubroleAttribute, kAXExpandedAttribute,
      "AXHasPopup", "AXPopupValue", "AXAutocomplete", "AXMarkedTextRange",
      "AXSelectedChildren", kAXNumberOfCharactersAttribute,
    ]
    let reader = AXReader.native(
      pid: target.pid, deadline: ProcessInfo.processInfo.systemUptime + 0.05)
    guard !Task.isCancelled, !IsSecureEventInputEnabled(), field.dialog == nil,
      field.enabled != false, !RoutineInput.sensitive(field.title),
      let attributes = try? reader.attributes(node, keys),
      navigationField(
        role: field.role, attributes: attributes, browser: target.app == Chrome.bundle,
        leaf: {
          var count = 0
          let status = AXUIElementGetAttributeValueCount(
            node, kAXChildrenAttribute as CFString, &count)
          return AXReader.confirmedLeaf(status, count: count)
        }),
      focused(node, target: target), Accessibility.ownsPoint(field, on: target)
    else { return false }
    if target.app == Chrome.bundle {
      guard let document = Accessibility.document(target),
        let page = Accessibility.attribute(document, kAXURLAttribute) as? URL,
        Chrome.safeLink(page), field.role != "AXInsertField" || !Chrome.hasEditor(page),
        let owner = Accessibility.webAncestor(node, pid: target.pid), CFEqual(document, owner)
      else { return false }
    }
    return !Task.isCancelled && Surface.front() == target
  }

  static func navigationOrigin(_ action: Message) throws -> String? {
    guard action["origin"] != nil else { return nil }
    guard action["key"] as? String == "tab", let mods = action["modifiers"] as? [String],
      mods.isEmpty || mods == ["shift"], let id = action["origin"] as? String,
      id.utf8.count == 16, id.allSatisfy({ $0.isASCII && $0.isHexDigit && !$0.isUppercase })
    else { throw Failure("Invalid navigation binding") }
    return id
  }

  /// A caret can blink during AX discovery. Wait only before the first host
  /// effect, and only for the exact original image on the same surface.
  @MainActor static func awaitReview(
    _ reviewed: Snapshot, current: () -> Snapshot?, valid: () -> Bool,
    timeout: Duration = .milliseconds(750)
  ) async throws {
    do {
      try await ReviewedScene.wait(
        for: reviewed, compareImage: true, current: current, timeout: timeout
      ) {
        guard valid() else { throw Failure("View changed before dispatch") }
      }
    } catch let failure as Failure where failure.message == "Review foreground changed" {
      throw Failure("Foreground required")
    }
  }

  /// Some editable comboboxes move focus to a suggestion after the last
  /// keystroke. A scoped, exact readback can end a single fill, never
  /// authorize another field, a selection, a replacement or a submission.
  @MainActor static func completedFill(
    _ entry: Entry, in field: Control, target: Surface, valid: () -> Bool
  ) -> Bool {
    let node = field.element
    guard !entry.insertion, field.role == "AXEmptyField", entry.id == field.id,
      target.app == Chrome.bundle, valid(), !Task.isCancelled, !IsSecureEventInputEnabled(),
      Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField",
      let page = Accessibility.document(target),
      let ancestor = Accessibility.webAncestor(node, pid: target.pid), CFEqual(ancestor, page),
      let url = Accessibility.attribute(page, kAXURLAttribute) as? URL, Chrome.safeLink(url),
      let count = Accessibility.attribute(node, kAXNumberOfCharactersAttribute) as? Int,
      count == entry.text.utf16.count,
      let text = FieldRevision.read(NSRange(location: 0, length: count), from: node)
    else { return false }
    return text.utf16.elementsEqual(entry.text.utf16) && valid() && !Task.isCancelled
  }

  struct Entry: Equatable {
    let id: String
    let text: String
    var insertion = false
    var requiredRole: String { insertion ? "AXInsertField" : "AXEmptyField" }
  }

  static func parse(_ action: Message) throws -> [Entry] {
    if action["op"] as? String == "insert" {
      guard action.count == 3, let id = action["id"] as? String,
        let text = action["text"] as? String
      else { throw Failure("Invalid insertion") }
      return [try parseEntry(["id": id, "text": text], insertion: true)]
    }
    guard action.count == 2, action["op"] as? String == "fill",
      let entries = action["fields"] as? [Message], (1...4).contains(entries.count)
    else { throw Failure("Invalid fields") }
    var ids = Set<String>()
    return try entries.map { entry in
      let value = try parseEntry(entry, insertion: false)
      guard ids.insert(value.id).inserted else { throw Failure("Duplicate field") }
      return value
    }
  }

  private static func parseEntry(_ entry: Message, insertion: Bool) throws -> Entry {
    guard entry.count == 2, let id = entry["id"] as? String,
      id.range(of: #"^[0-9a-f]{16}$"#, options: .regularExpression) != nil,
      let text = entry["text"] as? String, (1...1000).contains(text.unicodeScalars.count),
      text.rangeOfCharacter(from: .controlCharacters) == nil,
      text.rangeOfCharacter(from: .newlines) == nil
    else { throw Failure("Invalid field input") }
    return Entry(id: id, text: text, insertion: insertion)
  }

  static func role(
    native: String, empty: Bool, focused: Bool, browser: Bool, safePage: Bool,
    comboCaret: Int? = nil
  ) -> String? {
    if native == "AXComboBox", browser, safePage, empty, comboCaret == 0 {
      return "AXEmptyField"
    }
    if ["AXTextField", "AXTextArea"].contains(native), !browser || safePage {
      if empty { return "AXEmptyField" }
      // A browser rich editor can expose a placeholder line or no length.
      // Insertion is distinct from declaring it empty or replacing its value.
      if browser && native == "AXTextArea" { return "AXInsertField" }
    }
    return focused ? "AXFocusedField" : nil
  }

  static func empty(_ node: AXUIElement) -> Bool {
    guard let number = Accessibility.attribute(node, kAXNumberOfCharactersAttribute) as? Int,
      number == 0,
      Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField"
    else { return false }
    return true
  }

  /// Spend the input deadline on the requested IDs. Keep field identity,
  /// document, URL and hit-test checks identical across discovery paths.
  /// All probes are read-only and precede the first focus or text event.
  private static func discover(_ entries: [Entry], on target: Surface, points: [String: CGPoint])
    -> [Control]
  {
    guard target.app == Chrome.bundle else { return Accessibility.visible(target) }
    guard Surface.front() == target, let root = Accessibility.document(target),
      let page = Accessibility.attribute(root, kAXURLAttribute) as? URL, Chrome.safeLink(page)
    else { return [] }
    let requested = Set(entries.map(\.id))
    if entries.count == 1, let point = points[entries[0].id] {
      let fields = Accessibility.scan(
        target, documentRoot: root, discovery: .nearbyFields, fieldPoint: point
      ).controls
      guard !Task.isCancelled, !IsSecureEventInputEnabled(), Surface.front() == target,
        let current = Accessibility.document(target), CFEqual(current, root),
        Accessibility.attribute(current, kAXURLAttribute) as? URL == page
      else { return [] }
      if fields.count == 1, fields[0].id == entries[0].id { return fields }
    }
    let modes: [Accessibility.Discovery] =
      entries.count == 1
      ? [.focusedField, .nearbyFields, .all] : [.nearbyFields, .all]
    for mode in modes {
      let fields = Accessibility.visible(target, documentRoot: root, discovery: mode)
      guard !Task.isCancelled, !IsSecureEventInputEnabled(), Surface.front() == target,
        let current = Accessibility.document(target), CFEqual(current, root),
        Accessibility.attribute(current, kAXURLAttribute) as? URL == page
      else { return [] }
      if requested.isSubset(of: fields.map(\.id)) { return fields }
    }
    return []
  }

  @MainActor static func resolve(
    _ entries: [Entry], in target: Surface, points: [String: CGPoint] = [:],
    uncover: ([CGPoint]) -> Void = { _ in }
  ) async throws -> [Control] {
    let fields = await Task.detached { discover(entries, on: target, points: points) }.value
    try Task.checkCancellation()
    let requested = Set(entries.map(\.id))
    uncover(fields.filter { requested.contains($0.id) }.map(\.point))
    return try entries.map { entry in
      let matches = fields.filter { $0.id == entry.id && $0.role == entry.requiredRole }
      guard matches.count == 1, let match = matches.first,
        !RoutineInput.sensitive(match.title), target.app != "com.apple.PhotoBooth"
      else { throw Failure("Field changed or unavailable") }
      guard match.dialog == nil || match.panelField else { throw Failure("Field is blocked") }
      func candidate(_ point: CGPoint) -> Control {
        Control(
          id: match.id, role: match.role, title: match.title,
          point: point, element: match.element, dialog: match.dialog, enabled: match.enabled,
          panelField: match.panelField)
      }
      let point = verifiedPoint(
        match.point, bounds: BrowserFields.bounds(of: match.element)?.intersection(target.bounds)
      ) { point in
        if target.app == Chrome.bundle,
          !BrowserFields.matches(candidate(point), hit: BrowserFields.named(at: point, on: target))
        {
          return false
        }
        guard Accessibility.ownsPoint(candidate(point), on: target),
          let hit = RoutineInput.inspect(target, at: point), hit.editable,
          hit.label == match.title,
          !entry.insertion || (target.app == Chrome.bundle && hit.role == "AXTextArea")
        else { return false }
        return true
      }
      guard let point else { throw Failure("Field changed or unavailable") }
      return candidate(point)
    }
  }

  /// A panel or suggestion may cover the center of a native or web field.
  /// Only probe inside the original field and verify ownership at every point.
  static func verifiedPoint(
    _ center: CGPoint, bounds: @autoclosure () -> CGRect?, matches: (CGPoint) -> Bool
  ) -> CGPoint? {
    if matches(center) { return center }
    guard let rect = bounds(), rect.contains(center) else { return nil }
    return insets(rect).first(where: matches)
  }

  static func insets(_ rect: CGRect) -> [CGPoint] {
    guard !rect.isEmpty, rect.width >= 40, rect.height >= 8 else { return [] }
    return [0.2, 0.8].map { CGPoint(x: rect.minX + $0 * rect.width, y: rect.midY) }
  }

  static func currentFocus(_ target: Surface) -> AXUIElement? {
    let app = AXUIElementCreateApplication(target.pid)
    AXUIElementSetMessagingTimeout(app, 0.05)
    guard let focused = Accessibility.attribute(app, kAXFocusedUIElementAttribute),
      CFGetTypeID(focused) == AXUIElementGetTypeID()
    else { return nil }
    return (focused as! AXUIElement)
  }

  static func ownsFocus(_ node: AXUIElement, target: Surface) -> Bool {
    guard let focus = currentFocus(target) else { return false }
    return CFEqual(focus, node)
  }

  static func focused(_ node: AXUIElement, target: Surface) -> Bool {
    guard ownsFocus(node, target: target),
      let item = RoutineInput.inspect(target, at: nil, expecting: node), item.editable,
      item.emptySelection
    else { return false }
    return true
  }

  /// In an empty native field all click positions mean the same caret.
  /// Keep ordinary pointer semantics for text, selection, popups and browser chrome.
  static func clickTarget(at point: CGPoint, on target: Surface) -> Control? {
    if target.app == Chrome.bundle { return BrowserFields.at(point, on: target) }
    guard target.app != "com.apple.Safari", !IsSecureEventInputEnabled(),
      let item = RoutineInput.inspect(target, at: point), item.role == "AXTextField",
      item.editable, !RoutineInput.sensitive(item.label)
    else { return nil }
    let app = AXUIElementCreateApplication(target.pid)
    AXUIElementSetMessagingTimeout(app, 0.05)
    var hit: AXUIElement?
    guard AXUIElementCopyElementAtPosition(app, Float(point.x), Float(point.y), &hit) == .success,
      let hit, let node = BrowserFields.field(hit, pid: target.pid),
      Accessibility.attribute(node, kAXRoleAttribute) as? String == "AXTextField",
      Accessibility.attribute(node, kAXSubroleAttribute) == nil,
      Accessibility.attribute(node, kAXEnabledAttribute) as? Bool == true, empty(node),
      let owner = Accessibility.attribute(node, kAXWindowAttribute),
      let front = Accessibility.attribute(app, kAXFocusedWindowAttribute), CFEqual(owner, front)
    else { return nil }
    let field = Control(
      id: "", role: "AXFocusTarget", title: item.label, point: point, element: node)
    return Accessibility.ownsPoint(field, on: target) ? field : nil
  }

  @MainActor static func focus(
    _ field: Control, target: Surface, pointer: AgentPointer, valid: () -> Bool, didPost: () -> Void = {}
  ) async throws -> UInt64? {
    let node = field.element
    guard !Task.isCancelled, valid(), !IsSecureEventInputEnabled() else {
      throw Failure("Field focus interrupted")
    }
    if ownsFocus(node, target: target), field.role != "AXFocusTarget" {
      guard focused(node, target: target) else { throw Failure("Check the text selection") }
      return nil
    }
    let posted: UInt64?
    if target.app == Chrome.bundle {
      posted = try pointer.click(field, on: target, valid: valid)
      didPost()
    } else {
      guard
        AXUIElementSetAttributeValue(node, kAXFocusedAttribute as CFString, kCFBooleanTrue)
          == .success
      else { throw Failure("Cannot focus the requested field") }
      posted = HostClock.nowNS
      didPost()
    }
    for _ in 0..<20 {
      try await Task.sleep(for: .milliseconds(15))
      guard valid(), !IsSecureEventInputEnabled() else { throw Failure("Window changed") }
      if focused(node, target: target) { return posted }
    }
    throw Failure("Cannot focus the requested field")
  }

  static func samePanel(_ field: Control, on target: Surface) -> Bool {
    guard let dialog = field.dialog else { return !field.panelField }
    guard field.panelField, target.app == Chrome.bundle, let root = Accessibility.document(target),
      let url = Accessibility.attribute(root, kAXURLAttribute) as? URL, Chrome.safeLink(url)
    else { return false }
    let reader = AXReader.native(
      pid: target.pid, deadline: ProcessInfo.processInfo.systemUptime + 0.12)
    return (try? reader.fieldPanel(field.element, root: root)) == dialog
  }

  static func confirmed(
    length: Int?, caret: Int?, priorLength: Int?, priorCaret: Int, units: Int
  ) -> Bool {
    guard units > 0, priorCaret >= 0, let caret, caret >= units, caret - units == priorCaret
    else { return false }
    guard let priorLength else { return true }
    guard let length, length >= units else { return false }
    return length - units == priorLength
  }

  @MainActor static func insert(
    _ entries: [Entry], fields: [Control], target: Surface, pointer: AgentPointer,
    expectedCaret: Caret? = nil,
    starting: () -> Void = {},
    completed: (Int) -> Void = { _ in },
    valid: () -> Bool
  ) async throws -> (info: String, proof: FieldRevision.Proof?) {
    guard fields.count == entries.count else { throw Failure("Missing field") }
    for (index, pair) in zip(entries, fields).enumerated() {
      let (entry, field) = pair
      let node = field.element
      guard valid(), !IsSecureEventInputEnabled(), entry.id == field.id,
        field.role == entry.requiredRole, samePanel(field, on: target),
        target.app != Chrome.bundle
          || BrowserFields.matches(field, hit: BrowserFields.named(at: field.point, on: target)),
        Accessibility.ownsPoint(field, on: target),
        expectedCaret == nil || Caret.read(field, on: target) == expectedCaret,
        entry.insertion || empty(node)
      else { throw Failure("Field changed. Check for partial input.") }
      starting()
      _ = try await focus(field, target: target, pointer: pointer, valid: valid)
      let length = Accessibility.attribute(node, kAXNumberOfCharactersAttribute) as? Int
      guard valid(), samePanel(field, on: target), focused(node, target: target),
        entry.insertion || empty(node),
        let caret = RoutineInput.insertionPoint(node),
        expectedCaret == nil || expectedCaret?.offset == caret && expectedCaret?.length == length
      else {
        throw Failure("Field focus changed. Check for partial input.")
      }
      _ = try await Input.text(entry.text, target) { valid() && focused(node, target: target) }
      let span = entry.insertion ? FieldRevision.Span(start: caret, text: entry.text) : nil
      var checked = false
      var nextRead = 0
      for attempt in 0..<20 {
        try await Task.sleep(for: .milliseconds(20))
        guard valid(), !Task.isCancelled, !IsSecureEventInputEnabled() else {
          throw Failure("Typing interrupted")
        }
        if entries.count == 1, !entry.insertion, caret == 0, attempt == 0 || attempt == 4,
          completedFill(entry, in: field, target: target, valid: valid)
        {
          return ("Verified filled text. Nothing submitted.", nil)
        }
        guard focused(node, target: target) else {
          if entries.count == 1, !entry.insertion, caret == 0, attempt < 4 { continue }
          throw Failure("Typing interrupted")
        }
        let position = RoutineInput.insertionPoint(node)
        // Some web editors count an empty line until the first character is typed.
        // Exact content at the original caret is stronger than the length delta.
        if entries.count == 1, let span, position == NSMaxRange(span.range), attempt >= nextRead {
          if let proof = FieldRevision.verifyInsertion(
            span, field: field, target: target, valid: valid)
          {
            if ChromeRevisionEditor(proof: proof).supported {
              return ("Verified inserted range. Nothing submitted.", proof)
            }
            return ("Verified inserted text. Nothing submitted.", nil)
          }
          nextRead = nextRead == 0 ? attempt + 2 : 19
        }
        if confirmed(
          length: Accessibility.attribute(node, kAXNumberOfCharactersAttribute) as? Int,
          caret: position, priorLength: length,
          priorCaret: caret, units: entry.text.utf16.count)
        {
          checked = true
          break
        }
      }
      guard checked else { throw Failure("Field length unconfirmed. Inspect before continuing.") }
      if index + 1 < entries.count { completed(index + 1) }
    }
    return (
      "Inserted plain text in \(entries.count) fields. Caret movement checked. Nothing submitted.",
      nil
    )
  }
}
