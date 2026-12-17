import AppKit

/// Premiere exposes a document as a custom layout, sometimes inside an untitled
/// AXWindow. Read this locally. Do not put titles, paths or clip names on the wire.
struct PremiereWorkspace: Equatable {
  let surface: Surface
  let project: URL
  let linkedSelection: Bool

  enum Refusal: Error {
    case foreground
    case root, modal, project, focus, textEntry, sequence, timeout, panel, image
  }

  static func accepts(_ bundle: String) -> Bool {
    ["com.adobe.PremierePro", "com.adobe.PremierePro.27"].contains(bundle)
  }

  static func projectURL(_ name: String?) -> URL? {
    guard var text = name?.trimmingCharacters(in: .whitespacesAndNewlines) else { return nil }
    if text.hasSuffix("*") {
      text.removeLast()
      text = text.trimmingCharacters(in: .whitespaces)
    }
    if text.hasPrefix("file:///"), let url = URL(string: text) { text = url.path }
    guard text.hasPrefix("/"), !text.hasPrefix("//"), text.lowercased().hasSuffix(".prproj"),
      !text.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains)
    else { return nil }
    return URL(fileURLWithPath: text).standardizedFileURL
  }

  static func allowsFocus(_ role: String?, secure: Bool, editing: Bool, panel: Bool = false) -> Bool
  {
    guard !secure, !editing else { return false }
    // A missing focused child or a proxy is meaningful only after confirming
    // the project and the live sequence controls below.
    guard let role else { return panel }
    if panel {
      // A toolkit proxy may report an opaque, nonstandard role. Never use
      // that as evidence of focus, or override an actual field or menu.
      return ![
        "AXTextField", "AXTextArea", "AXComboBox", "AXSecureTextField",
        "AXMenuItem", "AXMenu", "AXDialog", "AXSheet",
      ].contains(role)
    }
    return [
      "AXApplication", "AXUnknown", "AXToolbar", "AXLayoutItem", "AXList", "AXOutline",
      "AXTable", "AXRow", "AXCell", "AXStaticText",
    ].contains(role)
      || EditorShortcut.canvas(role: "AXLayoutArea", subrole: nil, modal: false, focus: role)
  }

  /// The global focused element can be a detached input proxy owned by
  /// Premiere, even when no editable control is active. Reconcile it against
  /// the current project's own controls, never another application's view.
  static func detachedProxy(
    panel: Bool, member: Bool, visible: Bool, attached: Bool,
    secure: Bool, modal: Bool
  ) -> Bool {
    panel && !secure && !modal && !member && (!visible || !attached)
  }

  /// A project can have extra accessibility roots for hidden panels. Only
  /// the named project and its attached children own the foreground pixels.
  /// The WindowServer list is front-to-back, including non-key popovers.
  static func obscured(_ surface: Surface, rows: [Message]) -> Bool {
    for row in rows {
      if row[kCGWindowNumber as String] as? CGWindowID == surface.id { return false }
      guard row[kCGWindowOwnerPID as String] as? pid_t == surface.pid,
        (row[kCGWindowAlpha as String] as? Double ?? 1) > 0,
        let rect = row[kCGWindowBounds as String] as? [String: Double],
        let box = CGRect(dictionaryRepresentation: rect as CFDictionary),
        box.width >= 48, box.height >= 40, box.intersects(surface.bounds)
      else { continue }
      return true
    }
    return true
  }

  static func inspect(
    _ surface: Surface, image: Data?, focusingTimeline: Bool = false
  ) throws
    -> Self
  {
    guard accepts(surface.app), !surface.isDesktop, surface.bounds.width >= 600,
      surface.bounds.height >= 400, Surface.front() == surface
    else { throw Refusal.foreground }
    guard let image else { throw Refusal.image }
    let panel = PremierePanel.timeline(image)
    guard panel || focusingTimeline else { throw Refusal.panel }
    let app = AXUIElementCreateApplication(surface.pid)
    AXUIElementSetMessagingTimeout(app, 0.08)
    let deadline = ProcessInfo.processInfo.systemUptime + 0.85
    func check(_ node: AXUIElement) throws {
      guard ProcessInfo.processInfo.systemUptime < deadline else { throw Refusal.timeout }
      var pid: pid_t = 0
      guard AXUIElementGetPid(node, &pid) == .success, pid == surface.pid else {
        throw Refusal.root
      }
      AXUIElementSetMessagingTimeout(node, 0.055)
    }
    func attr(_ node: AXUIElement, _ name: String) -> CFTypeRef? {
      Accessibility.attribute(node, name)
    }
    func text(_ node: AXUIElement, _ name: String) -> String? { attr(node, name) as? String }
    func children(_ node: AXUIElement) -> [AXUIElement] {
      attr(node, kAXChildrenAttribute) as? [AXUIElement] ?? []
    }
    func title(_ node: AXUIElement) -> URL? {
      for key in [
        kAXDocumentAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
        kAXValueAttribute, kAXIdentifierAttribute,
      ] {
        if let url = projectURL(text(node, key)) { return url }
      }
      return nil
    }
    var roots = (attr(app, kAXWindowsAttribute) as? [AXUIElement]) ?? []
    for node in children(app) where !roots.contains(where: { CFEqual(node, $0) }) {
      roots.append(node)
    }
    for key in [kAXFocusedWindowAttribute, kAXMainWindowAttribute] {
      if let value = attr(app, key), CFGetTypeID(value) == AXUIElementGetTypeID() {
        let node = value as! AXUIElement
        if !roots.contains(where: { CFEqual(node, $0) }) { roots.insert(node, at: 0) }
      }
    }
    guard !roots.isEmpty, roots.count <= 32 else { throw Refusal.root }
    // Match the actual WindowServer window. WindowDirectory is a bounded list
    // for model-facing discovery and may exclude a valid foreground surface.
    guard let owner = NSRunningApplication(processIdentifier: surface.pid),
      owner.bundleIdentifier == surface.app,
      let rows = CGWindowListCopyWindowInfo(
        [.optionOnScreenOnly, .excludeDesktopElements],
        kCGNullWindowID) as? [Message],
      let row = rows.first(where: { $0[kCGWindowNumber as String] as? CGWindowID == surface.id }),
      rows.compactMap({ Surface.window($0, ownedBy: owner) }).filter({
        $0.bounds.width >= 600 && $0.bounds.height >= 400
      }) == [surface]
    else { throw Refusal.foreground }
    guard let path = projectURL(row[kCGWindowName as String] as? String) else {
      throw Refusal.project
    }
    guard !obscured(surface, rows: rows) else { throw Refusal.modal }
    var matches = [(AXUIElement, [AXUIElement])]()
    // Premiere exposes an AXLayoutArea for the document plus auxiliary
    // window roots. A modal flag on a different root cannot establish that
    // the named, frontmost document has a sheet. Verify actual attachment.
    for node in roots {
      try check(node)
      let role = text(node, kAXRoleAttribute) ?? ""
      if ["AXMenuBar", "AXMenu", "AXDockItem"].contains(role) { continue }
      let document = title(node)
      let direct = children(node)
      let match = document == path
      let layout = ["AXLayoutArea", "AXWindow"].contains(role) && document == nil
      if match || layout {
        if direct.count >= 8 { matches.append((node, direct)) }
      }
      if direct.count < 8 {
        for child in direct {
          try check(child)
          if title(child) == path {
            let inner = children(child)
            if inner.count >= 8 { matches.append((child, inner)) }
          }
        }
      }
    }
    guard let (document, controls) = matches.max(by: { $0.1.count < $1.1.count }),
      controls.count <= 700
    else { throw Refusal.project }
    guard (attr(document, "AXSheets") as? [AXUIElement] ?? []).isEmpty else { throw Refusal.modal }
    func editingReadout(_ node: AXUIElement) -> Bool {
      children(node).contains {
        ["AXTextField", "AXTextArea"].contains(text($0, kAXRoleAttribute) ?? "")
      }
    }
    func checkFocus() throws {
      guard let node = FieldWriter.currentFocus(surface) else { return }
      try check(node)
      let role = text(node, kAXRoleAttribute) ?? ""
      let active = attr(node, kAXFocusedAttribute) as? Bool
      let secure =
        text(node, kAXSubroleAttribute) == "AXSecureTextField" || role == "AXSecureTextField"
      let visible =
        BrowserFields.bounds(of: node).map {
          $0.width > 1 && $0.height > 1 && $0.intersects(surface.bounds)
        } ?? false
      let member = controls.contains(where: { CFEqual($0, node) })
      let readout =
        member && role == "AXTextField" && text(node, kAXDescriptionAttribute) == "UI_HotText"
      var cursor = node
      var attached = false
      for _ in 0..<12 {
        guard let parent = attr(cursor, kAXParentAttribute),
          CFGetTypeID(parent) == AXUIElementGetTypeID()
        else { break }
        cursor = parent as! AXUIElement
        try check(cursor)
        if CFEqual(cursor, app) { break }
        if CFEqual(cursor, document) || controls.contains(where: { CFEqual(cursor, $0) }) {
          attached = true
          break
        }
      }
      let modal =
        (member || attached)
        && (["AXSheet", "AXDialog"].contains(role)
          || ["AXDialog", "AXSystemDialog"].contains(text(node, kAXSubroleAttribute) ?? ""))
      let proxy = detachedProxy(
        panel: panel, member: member, visible: visible,
        attached: attached, secure: secure, modal: modal)
      guard !secure && !modal else { throw Refusal.focus }
      if CFEqual(node, document) || proxy { return }
      if readout && panel && !editingReadout(node) { return }
      guard
        allowsFocus(
          role, secure: secure,
          editing: role == "AXUnknown" && active == true && (member || attached)
            && attr(node, kAXSelectedTextRangeAttribute) != nil
            && attr(node, kAXNumberOfCharactersAttribute) != nil, panel: panel)
      else { throw Refusal.focus }
    }
    var times = 0
    var tools = false
    var tracks = false
    var linked = false
    var clip = false
    var video = false
    var audio = false
    var entry = false
    var timelineButtons = Set<String>()
    // A timecode readout is itself AXTextField even when idle. In edit mode
    // the Adobe toolkit inserts a second text field underneath that readout.
    let names = [
      kAXRoleAttribute, kAXDescriptionAttribute, kAXTitleAttribute,
      kAXIdentifierAttribute, kAXFocusedAttribute,
    ]
    for control in controls {
      try check(control)
      var raw: CFArray?
      let values: [AnyObject]
      if AXUIElementCopyMultipleAttributeValues(control, names as CFArray, [], &raw) == .success,
        let result = raw as? [AnyObject], result.count == names.count
      {
        values = result
      } else {
        values = names.map { attr(control, $0) ?? NSNull() }
      }
      guard let role = values[0] as? String else { continue }
      if ["AXSheet", "AXDialog", "AXMenu", "AXWindow"].contains(role) { throw Refusal.modal }
      var labels = values[1...3].compactMap { $0 as? String }
      if labels.contains("UI_HotText") { times += 1 }
      if ["AXTextField", "AXTextArea", "AXComboBox"].contains(role) {
        if labels.contains("UI_HotText") {
          if editingReadout(control) { entry = true }
        } else if values[4] as? Bool == true {
          entry = true
        }
      }
      if ["AXLayoutArea", "AXStaticText"].contains(role),
        let value = text(control, kAXValueAttribute)
      {
        labels.append(value)
      }
      if labels.isEmpty && role == "AXButton", let help = text(control, kAXHelpAttribute) {
        labels.append(help)
      }
      timelineButtons.formUnion(
        labels.filter {
          [
            "Linked Selection", "Snap in Timeline (S)",
            "Timeline Display Settings", "Toggle Track Lock", "Toggle Track Output",
            "Toggle Sync Lock", "Mute Track",
          ].contains($0)
        })
      tools = tools || labels.contains("Timeline Display Settings")
      tracks = tracks || labels.contains("Toggle Track Lock")
      linked = linked || labels.contains(where: { $0.hasPrefix("S_AudioVideoCol_") })
      clip = clip || (role == "AXButton" && labels.contains("Clip"))
      video = video || labels.contains("Video")
      audio = audio || labels.contains("Audio")
    }
    try checkFocus()
    guard !entry else { throw Refusal.textEntry }
    guard times >= 2, tools && tracks || timelineButtons.count >= 3 else { throw Refusal.sequence }
    guard Surface.front() == surface else { throw Refusal.foreground }
    return Self(
      surface: surface, project: path, linkedSelection: clip && (linked || (audio && video)))
  }

  /// A change of file inside the same application window cancels a pending trim.
  func canRipple(after review: PremiereWorkspace?, verified: Bool) -> Bool {
    verified && linkedSelection && self == review
  }
}
