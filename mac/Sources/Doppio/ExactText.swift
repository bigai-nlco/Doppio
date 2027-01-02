import AppKit
import Carbon

/// The controller can name a literal and a desired state, never a document offset.
struct ExactText {
  struct Style: Equatable {
    enum Kind: String {
      case underline, bold, italic
      var key: String {
        switch self {
        case .underline: return "u"
        case .bold: return "b"
        case .italic: return "i"
        }
      }
    }
    let kind: Kind
    let enabled: Bool

    init(_ data: Message) throws {
      guard data.count == 3, data["op"] as? String == "style_text",
        let name = data["style"] as? String, let kind = Kind(rawValue: name),
        let flag = data["enabled"] as? NSNumber, CFGetTypeID(flag) == CFBooleanGetTypeID()
      else { throw Failure("Style state unavailable") }
      self.kind = kind
      enabled = flag.boolValue
    }

    /// AppKit omits AXUnderline on plain runs. Require independent rich text
    /// evidence for that default. A bare string alone never proves "off".
    private func plainUnderline(_ data: Data?, matching text: String) -> Bool {
      guard let data, (1...16384).contains(data.count),
        let source = String(data: data, encoding: .ascii), source.hasPrefix(#"{\rtf1"#),
        source.range(
          of: #"(?i)\\(?:object|field|pict|bin|file|attachment|html|nextgraphic|ul)"#,
          options: .regularExpression) == nil,
        let rich = NSAttributedString(rtf: data, documentAttributes: nil),
        // AppKit may compose combining marks when serializing RTF. Only
        // the secondary plain-style witness can use canonical equality.
        // The attributed AX range must already match the exact span bytes.
        rich.string == text
      else { return false }
      var offset = 0
      while offset < rich.length {
        var run = NSRange()
        let attrs = rich.attributes(at: offset, effectiveRange: &run)
        guard run.length > 0, attrs[.font] is NSFont, attrs[.link] == nil,
          attrs[.attachment] == nil, attrs[.underlineStyle] == nil
        else { return false }
        offset = NSMaxRange(run)
      }
      return true
    }

    private func interactive(_ attrs: [NSAttributedString.Key: Any]) -> Bool {
      attrs[.link] != nil || attrs[.attachment] != nil
        || attrs[.init(kAXLinkTextAttribute.takeUnretainedValue() as String)] != nil
        || attrs[.init(kAXAttachmentTextAttribute.takeUnretainedValue() as String)] != nil
    }

    /// A missing property on a single run can use an independent witness.
    /// Mixed, malformed or interactive runs must never fall back to a toggle.
    func missing(in text: NSAttributedString) -> Bool {
      guard text.length > 0 else { return false }
      var run = NSRange()
      let attrs = text.attributes(at: 0, effectiveRange: &run)
      guard run.length == text.length, !interactive(attrs) else { return false }
      switch kind {
      case .underline:
        return attrs[.init(kAXUnderlineTextAttribute.takeUnretainedValue() as String)] == nil
          && attrs[.underlineStyle] == nil
      case .bold, .italic:
        return attrs[.font] == nil
          && attrs[.init(kAXFontTextAttribute.takeUnretainedValue() as String)] == nil
      }
    }

    func readback(
      _ span: FieldRevision.Span, text: NSAttributedString?,
      richText: () -> Data?, indicator: Bool?
    ) -> Bool? {
      if let text {
        guard span.matches(text.string) else { return nil }
        if let native = state(text, richText: richText) {
          guard indicator == nil || indicator == native else { return nil }
          return native
        }
        guard missing(in: text) else { return nil }
      }
      guard let indicator, richText() == nil else { return nil }
      return indicator
    }

    /// Only missing evidence is eligible for a later sample. Use at most
    /// one lazy RTF read so two different revisions cannot form one sample.
    func preflight(
      _ span: FieldRevision.Span, text: NSAttributedString?, richText: () -> Data?
    ) throws -> Bool? {
      lazy var rich = richText()
      if let value = readback(span, text: text, richText: { rich }, indicator: nil) {
        return value
      }
      guard text.map({ span.matches($0.string) && missing(in: $0) }) ?? true,
        rich == nil
      else { throw Failure("Style state unavailable") }
      return nil
    }

    func state(_ text: NSAttributedString, richText: () -> Data? = { nil }) -> Bool? {
      var offset = 0
      var verifiedPlain = false
      var prior: Bool?
      while offset < text.length {
        var run = NSRange()
        let attrs = text.attributes(at: offset, effectiveRange: &run)
        guard run.length > 0, !interactive(attrs)
        else { return nil }
        let value: Bool
        switch kind {
        case .underline:
          let ax = attrs[.init(kAXUnderlineTextAttribute.takeUnretainedValue() as String)]
          if let attribute = ax ?? attrs[.underlineStyle] {
            guard let number = attribute as? NSNumber,
              [0.0, 1.0, 2.0, 9.0].contains(number.doubleValue)
            else { return nil }
            value = number.intValue != 0
            if ax != nil, let other = attrs[.underlineStyle] {
              guard let flag = other as? NSNumber,
                [0.0, 1.0, 2.0, 9.0].contains(flag.doubleValue), flag.boolValue == value
              else { return nil }
            }
          } else {
            guard
              let font = attrs[.init(kAXFontTextAttribute.takeUnretainedValue() as String)]
                as? [String: Any],
              font[kAXFontNameKey.takeUnretainedValue() as String] is String,
              font[kAXFontSizeKey.takeUnretainedValue() as String] is NSNumber,
              verifiedPlain || plainUnderline(richText(), matching: text.string)
            else { return nil }
            verifiedPlain = true
            value = false
          }
        case .bold, .italic:
          let ax =
            attrs[.init(kAXFontTextAttribute.takeUnretainedValue() as String)] as? [String: Any]
          let name = ax?[kAXFontNameKey.takeUnretainedValue() as String] as? String
          guard let font = attrs[.font] as? NSFont ?? name.flatMap({ NSFont(name: $0, size: 12) })
          else { return nil }
          value = font.fontDescriptor.symbolicTraits.contains(kind == .bold ? .bold : .italic)
        }
        if let prior, prior != value { return nil }
        prior = value
        offset = NSMaxRange(run)
      }
      return prior
    }
  }

  /// A referenced readback only authorizes naming a selection. It never
  /// supplies instructions, formatting, or a replacement.
  struct Readback {
    let window: String
    let text: String
    let expires: TimeInterval

    func resolve(window: String, now: TimeInterval) -> String? {
      self.window == window && now < expires ? text : nil
    }
  }

  static func literal(_ data: Message, request: String, readback: String? = nil) throws -> String {
    guard data.count == 3, data["op"] as? String == "select_text",
      data["then"] is NSNull || data["then"] is Message,
      let text = data["text"] as? String, (1...120).contains(text.unicodeScalars.count),
      text.trimmingCharacters(in: .whitespacesAndNewlines) == text,
      text.rangeOfCharacter(from: .controlCharacters.union(.newlines)) == nil,
      !request.isEmpty,
      request.range(of: text, options: .literal) != nil
        || (data["then"] is NSNull && readback?.utf8.elementsEqual(text.utf8) == true)
    else { throw Failure("Text request unavailable") }
    return text
  }

  /// Search only the visible AX range. Check composition boundaries and do not
  /// interpret a word embedded in another word as a unique match.
  static func unique(_ literal: String, visible: String, start: Int, total: Int) throws -> NSRange {
    let count = visible.utf16.count
    guard !literal.isEmpty, (1...2000).contains(count), start >= 0, total >= count,
      start <= total - count
    else { throw Failure("Exact text unavailable") }
    func word(_ char: Character?) -> Bool {
      guard let char else { return false }
      // Scripts without whitespace boundaries can be selected by exact phrase.
      return char == "_" || char.isNumber
        || (char.isLetter
          && String(char).range(
            of: #"\p{Han}|\p{Hiragana}|\p{Katakana}|\p{Thai}"#, options: .regularExpression) == nil)
    }
    var match: NSRange?
    var cursor = visible.startIndex
    while cursor < visible.endIndex,
      let range = visible.range(of: literal, options: .literal, range: cursor..<visible.endIndex)
    {
      cursor = visible.index(after: range.lowerBound)
      guard visible.indices.contains(range.lowerBound),
        range.upperBound == visible.endIndex || visible.indices.contains(range.upperBound)
      else { continue }
      let before =
        range.lowerBound == visible.startIndex
        ? start > 0 : word(visible[visible.index(before: range.lowerBound)])
      let after =
        range.upperBound == visible.endIndex
        ? start + count < total : word(visible[range.upperBound])
      guard !(before && word(literal.first)), !(after && word(literal.last)),
        visible[range].utf8.elementsEqual(literal.utf8)
      else { continue }
      guard match == nil else { throw Failure("Text occurs more than once") }
      let local = NSRange(range, in: visible)
      match = NSRange(location: start + local.location, length: local.length)
    }
    guard let match else { throw Failure("Exact text unavailable") }
    return match
  }

  let span: FieldRevision.Span
  let intended: Style?
  let initial: NSRange
  private(set) var editor: FocusedEditor
  let expires: TimeInterval
  var styling = false
  var initialStyle: Bool?

  static func canRetarget(_ data: Message, request: String, literal: String) -> Bool {
    data["then"] is NSNull && request.range(of: literal, options: .literal) != nil
  }

  static func bind(
    _ data: Message, request: String, on surface: Surface, image: Data?, readback: String? = nil,
    uncover: @MainActor ([CGPoint]) -> Void = { _ in }
  ) async throws
    -> Self
  {
    let literal = try literal(data, request: request, readback: readback)
    let intended = try (data["then"] as? Message).map(Style.init)
    let editor = try await FocusedEditor.bind(surface)
    guard let selection = editor.selection else { throw Failure("Text selection unavailable") }
    let range: NSRange
    // Preserve an exact current occurrence. Only a newly named, selection-only
    // request may move away from an existing selection. A style must stay bound.
    let newSelection = selection.length > 0 && canRetarget(data, request: request, literal: literal)
    if selection.length > 0
      && (!newSelection || editor.matchesSelection(selection, literal: literal))
    {
      guard selection.length == literal.utf16.count else {
        throw Failure("Text selection unavailable")
      }
      range = selection
    } else {
      range = try await editor.locate(literal, image: image)
    }
    guard let span = FieldRevision.Span(start: range.location, text: literal),
      editor.selection == selection
    else { throw Failure("Text selection unavailable") }
    if let point = editor.glyphCenter(range) {
      await uncover([point])
    }
    try await editor.awaitLayout(span, selected: selection)
    return Self(
      span: span, intended: intended, initial: selection, editor: editor,
      expires: ProcessInfo.processInfo.systemUptime + 45)
  }

  struct FollowUp {
    let selection: ExactText
    let turn: Int
    let focus: String
    let generation: Int

    static func permits(
      after prior: Int, turn: Int, expected: String, focus: String,
      expires: TimeInterval, now: TimeInterval, sameGeneration: Bool = false
    ) -> Bool {
      turn > 0 && (turn - 1 == prior || (turn == prior && sameGeneration))
        && focus == expected && now < expires
    }

    func bind(
      _ data: Message, on surface: Surface, turn: Int, focus: String, now: TimeInterval,
      generation: Int
    )
      async throws -> ExactText
    {
      guard
        Self.permits(
          after: self.turn, turn: turn, expected: self.focus, focus: focus,
          expires: selection.expires, now: now, sameGeneration: self.generation == generation),
        selection.intended == nil, !selection.styling
      else { throw Failure("Exact text unavailable") }
      let bound = ExactText(
        span: selection.span, intended: try Style(data),
        initial: selection.span.range, editor: selection.editor,
        expires: selection.expires)
      return try await bound.style(data, on: surface)
    }
  }

  func style(_ data: Message, on surface: Surface) async throws -> Self {
    let desired = try Style(data)
    guard !styling, desired == intended, surface == editor.surface,
      editor.selection == span.range
    else { throw Failure("Text selection unavailable") }
    try await editor.awaitLayout(span, selected: span.range)
    var copy = self
    let state = try await copy.editor.prepare(desired, span: span)
    copy.styling = true
    copy.initialStyle = state
    return copy
  }

  @MainActor func perform(valid: () -> Bool) async throws -> (String, UInt64?) {
    try await Self.apply(
      editor, span: span, initial: styling ? span.range : initial,
      style: styling ? intended : nil, prior: initialStyle
    ) {
      valid() && ProcessInfo.processInfo.systemUptime < expires
    }
  }

  /// Exactly one possible mutation. Poll only readbacks, including on AX lag.
  @MainActor static func apply(
    _ editor: some RangeEditor, span: FieldRevision.Span,
    initial: NSRange, style: Style?, prior: Bool?,
    clock: some Clock<Duration> = ContinuousClock(), valid: () -> Bool
  ) async throws -> (String, UInt64?) {
    guard !Task.isCancelled, valid(), editor.current(span), editor.selection == initial, valid()
    else { throw Failure("Exact text unavailable") }
    let posted: UInt64?
    if let style {
      guard initial == span.range, let prior, editor.read(style, span: span) == prior,
        editor.current(span), editor.selection == span.range, valid()
      else { throw Failure("Style state unavailable") }
      if prior == style.enabled { return ("Style already set.", nil) }
      posted = try editor.post(style)
    } else {
      posted = initial == span.range ? nil : try editor.select(span, valid: valid)
    }
    let deadline = clock.now.advanced(by: .milliseconds(320))
    // A gap breaks consecutive confirmation without erasing a prior match.
    var sawRequestedStyle = false
    var previousMatched = false
    for attempt in 0..<12 {
      if attempt > 0 { try await clock.sleep(for: .milliseconds(20)) }
      guard !Task.isCancelled, valid(), clock.now < deadline else { break }
      // Missing geometry can lag the selection or style. A thrown ownership,
      // text or visibility conflict is terminal, even on a later repaint.
      guard let ready = try? editor.checkLayout(span), valid(), clock.now < deadline else { break }
      // Some editors briefly omit AXSelectedTextRange while repainting.
      // Poll only with intact ownership and exact bytes. A conflicting
      // selection is terminal, even if the expected range later returns.
      guard let selected = editor.selection else {
        previousMatched = false
        continue
      }
      guard selected == initial || selected == span.range else { break }
      guard ready else {
        previousMatched = false
        continue
      }
      if selected == span.range {
        if let style {
          // A transient toolbar or attributed-range value can revert on the
          // next paint. Require two independent reads without reposting a key.
          guard let state = editor.read(style, span: span) else {
            previousMatched = false
            continue
          }
          guard editor.selection == span.range, valid(), !Task.isCancelled,
            clock.now < deadline
          else { break }
          guard state == style.enabled else {
            if sawRequestedStyle { break }
            continue
          }
          if previousMatched { return ("Style verified.", posted) }
          sawRequestedStyle = true
          previousMatched = true
        } else if valid() {
          return ("Exact selection verified.", posted)
        }
      }
    }
    throw Failure("Text effect unconfirmed")
  }
}

protocol RangeEditor {
  var selection: NSRange? { get }
  func checkLayout(_ span: FieldRevision.Span) throws -> Bool
  func read(_ style: ExactText.Style, span: FieldRevision.Span) -> Bool?
  @MainActor func select(_ span: FieldRevision.Span, valid: () -> Bool) throws -> UInt64
  @MainActor func post(_ style: ExactText.Style) throws -> UInt64
}

extension RangeEditor {
  func current(_ span: FieldRevision.Span) -> Bool { (try? checkLayout(span)) == true }
}

/// An AX handoff can briefly expose the owning container before its field
/// reports active. Only this specific case can wait, before any input.
enum EditorFocus {
  case ready, inactive, frontChanged, editorChanged, otherControl, foreign

  enum SystemOwner {
    case editor, document, window, companion, unrelated, foreign
  }

  var failure: Failure? {
    switch self {
    case .ready: return nil
    case .inactive: return Failure("Text editor inactive")
    case .frontChanged: return Failure("Text foreground changed")
    case .editorChanged: return Failure("Text focus changed")
    case .otherControl: return Failure("Text focus other control")
    case .foreign: return Failure("Text focus other application")
    }
  }

  static func resolve(_ owner: SystemOwner, front: Bool, sameField: Bool, active: Bool) -> Self {
    guard front else { return .frontChanged }
    guard sameField else { return .editorChanged }
    switch owner {
    case .editor: return .ready
    case .document, .window, .companion: return active ? .ready : .inactive
    case .unrelated: return .otherControl
    case .foreign: return .foreign
    }
  }

  static func awaitHandoff(
    clock: some Clock<Duration> = ContinuousClock(), _ sample: () throws -> Self
  ) async throws {
    let deadline = clock.now.advanced(by: .milliseconds(120))
    for attempt in 0...4 {
      try Task.checkCancellation()
      let result = try sample()
      try Task.checkCancellation()
      guard let failure = result.failure else {
        if attempt > 0 && clock.now >= deadline { throw Failure("Text editor inactive") }
        return
      }
      guard result == .inactive, attempt < 4, clock.now < deadline else { throw failure }
      try await clock.sleep(for: .milliseconds(20))
    }
  }
}

/// Local binding to the focused, non-protected editor and its document.
struct FocusedEditor: RangeEditor {
  let surface: Surface
  private let node: AXUIElement
  private let owner: AXUIElement
  private let document: String?
  private let label: String
  private var toggle: StyleToggle?

  private static func applicationFocus(_ surface: Surface) -> AXUIElement? {
    guard let focus = FieldWriter.currentFocus(surface) else { return nil }
    return DoubleClick.textOwner(
      focus, pid: surface.pid, until: ProcessInfo.processInfo.systemUptime + 0.15)
  }

  /// A system-wide window is only a witness when the field and the app
  /// independently name that exact standard window on the captured surface.
  private func ownsWindow(_ focus: AXUIElement) -> Bool {
    guard Accessibility.attribute(focus, kAXRoleAttribute) as? String == "AXWindow",
      Accessibility.attribute(focus, kAXSubroleAttribute) as? String == "AXStandardWindow",
      Accessibility.attribute(focus, kAXModalAttribute) as? Bool == false,
      let window = Accessibility.attribute(node, kAXWindowAttribute), CFEqual(window, focus),
      BrowserFields.bounds(of: focus) == surface.bounds
    else { return false }
    let app = AXUIElementCreateApplication(surface.pid)
    AXUIElementSetMessagingTimeout(app, 0.05)
    guard let current = Accessibility.attribute(app, kAXFocusedWindowAttribute) else {
      return false
    }
    return CFEqual(current, focus)
  }

  private func systemOwner() throws -> EditorFocus.SystemOwner {
    try Task.checkCancellation()
    guard !IsSecureEventInputEnabled() else { throw Failure("Text editor unavailable") }
    let system = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(system, 0.05)
    guard let value = Accessibility.attribute(system, kAXFocusedUIElementAttribute),
      CFGetTypeID(value) == AXUIElementGetTypeID()
    else { throw Failure("Text focus unavailable") }
    let focus = value as! AXUIElement
    var pid: pid_t = 0
    guard AXUIElementGetPid(focus, &pid) == .success,
      Accessibility.attribute(focus, kAXSubroleAttribute) as? String != "AXSecureTextField"
    else { throw Failure("Text editor unavailable") }
    if pid == ProcessInfo.processInfo.processIdentifier { return .companion }
    guard pid == surface.pid else { return .foreign }
    if CFEqual(focus, node) { return .editor }
    if surface.app == Chrome.bundle && CFEqual(focus, owner) { return .document }
    if ownsWindow(focus) { return .window }
    guard
      let field = DoubleClick.textOwner(
        focus, pid: surface.pid, until: ProcessInfo.processInfo.systemUptime + 0.15
      ), CFEqual(field, node)
    else { return .unrelated }
    return .editor
  }

  private func checkFocus() throws -> EditorFocus {
    let source = try systemOwner()
    let active =
      source != .editor && Accessibility.attribute(node, kAXFocusedAttribute) as? Bool == true
    return EditorFocus.resolve(
      source, front: Surface.front() == surface, sameField: focused, active: active)
  }

  static func bind(_ surface: Surface) async throws -> Self {
    let editor = try Self(surface)
    try await EditorFocus.awaitHandoff(editor.checkFocus)
    return editor
  }

  private init(_ surface: Surface) throws {
    guard !surface.isDesktop, !IsSecureEventInputEnabled(),
      let node = Self.applicationFocus(surface)
    else { throw Failure("Text focus unavailable") }
    let labels = Accessibility.labels(node)
    guard Accessibility.attribute(node, kAXRoleAttribute) as? String == "AXTextArea",
      DoubleClick.permitsEditor(
        role: "AXTextArea", subrole: Accessibility.attribute(node, kAXSubroleAttribute) as? String,
        enabled: Accessibility.attribute(node, kAXEnabledAttribute) as? Bool, labels: labels)
    else { throw Failure("Text editor unavailable") }
    self.surface = surface
    self.node = node
    label = labels.first ?? ""
    if surface.app == Chrome.bundle {
      guard let page = Accessibility.document(surface),
        let ancestor = Accessibility.webAncestor(node, pid: surface.pid), CFEqual(page, ancestor),
        let url = Accessibility.attribute(page, kAXURLAttribute) as? URL, Chrome.safeLink(url)
      else { throw Failure("Text ownership changed") }
      owner = page
      document = url.absoluteString
    } else {
      let app = AXUIElementCreateApplication(surface.pid)
      AXUIElementSetMessagingTimeout(app, 0.04)
      guard surface.app != "com.apple.Safari",
        Accessibility.webAncestor(node, pid: surface.pid) == nil,
        let window = Accessibility.attribute(node, kAXWindowAttribute),
        CFGetTypeID(window) == AXUIElementGetTypeID(),
        let front = Accessibility.attribute(app, kAXFocusedWindowAttribute), CFEqual(window, front)
      else { throw Failure("Text ownership changed") }
      owner = window as! AXUIElement
      document = Accessibility.attribute(owner, kAXDocumentAttribute) as? String
    }
  }

  var focused: Bool {
    !IsSecureEventInputEnabled() && Self.applicationFocus(surface).map { CFEqual($0, node) } == true
  }

  /// A focused text area is independent of sibling toolbar enumeration.
  /// This hint never identifies a fillable field or establishes uniqueness.
  static func nativeFocus(on target: Surface, matching field: AXUIElement? = nil) -> String? {
    guard target.app != Chrome.bundle, !Task.isCancelled, DesktopAccess.canControl(target.app),
      let editor = try? Self(target), field.map({ CFEqual($0, editor.node) }) ?? true,
      (try? editor.checkFocus()) == .ready,
      Accessibility.attribute(editor.owner, kAXSubroleAttribute) as? String == "AXStandardWindow",
      Accessibility.attribute(editor.owner, kAXModalAttribute) as? Bool != true,
      editor.selection != nil, let bounds = BrowserFields.bounds(of: editor.node),
      bounds.intersects(target.bounds),
      !Task.isCancelled
    else { return nil }
    return editor.identity
  }

  var identity: String {
    Accessibility.controlID(
      surface, role: "focused-document", title: document ?? "", center: .zero, url: nil,
      pageURL: nil,
      root: CFHash(owner), element: CFHash(node))
  }

  func ownsViewport(_ point: CGPoint) -> Bool {
    guard let bounds = BrowserFields.bounds(of: node), bounds.contains(point),
      let hit = try? DoubleClick.resolve(point, on: surface)
    else { return false }
    return hit.belongs(to: node)
  }

  @MainActor func insertLiteral(_ literal: String, valid: () -> Bool) async throws -> (
    String, UInt64?
  ) {
    guard acceptsInsertion, let start = selection, start.length == 0,
      let span = FieldRevision.Span(start: start.location, text: literal)
    else { throw Failure("Field focus interrupted") }
    let posted = try await Input.text(literal, surface) {
      valid() && self.acceptsInsertion
    }
    let _: Void = try await EditorText.awaitEvidence("Text effect unconfirmed") {
      guard valid(), self.acceptsInsertion else { throw Failure("Text effect unconfirmed") }
      let total = self.count
      let observed = self.text(span.range, total: total, visible: self.visibleRange(total: total))
      return span.confirmed(caret: self.selection?.location, observed: observed) ? () : nil
    }
    return ("Insertion verified.", posted)
  }

  /// Process-directed typing can outlive a panel focus handoff. Require the
  /// same foreground editor, document and collapsed selection for every chunk.
  var acceptsInsertion: Bool {
    guard surface.app != Chrome.bundle, selection?.length == 0,
      (try? checkFocus()) == .ready,
      let window = Accessibility.attribute(node, kAXWindowAttribute), CFEqual(window, owner),
      Accessibility.attribute(owner, kAXDocumentAttribute) as? String == document,
      Accessibility.attribute(node, kAXEnabledAttribute) as? Bool != false,
      Accessibility.attribute(node, kAXSubroleAttribute) as? String != "AXSecureTextField",
      !Accessibility.labels(node).contains(where: RoutineInput.sensitive)
    else { return false }
    return true
  }

  var selection: NSRange? {
    RoutineInput.selectedRange(node).map { NSRange(location: $0.location, length: $0.length) }
  }

  private var count: Int? {
    Accessibility.attribute(node, kAXNumberOfCharactersAttribute) as? Int
  }

  private func visibleRange(total: Int?) -> NSRange? {
    var range = CFRange()
    var result: CFTypeRef?
    let status = AXUIElementCopyAttributeValue(
      node, kAXVisibleCharacterRangeAttribute as CFString, &result)
    if status == .attributeUnsupported || status == .noValue {
      return EditorText.boundedRange(
        total: total, field: BrowserFields.bounds(of: node), window: surface.bounds,
        bounds: bounds,
        owns: { point in
          (try? DoubleClick.resolve(point, on: surface))?.belongs(to: node) == true
        })
    }
    guard status == .success, let value = result,
      CFGetTypeID(value) == AXValueGetTypeID(),
      AXValueGetValue(value as! AXValue, .cfRange, &range), range.location >= 0,
      range.length > 0, range.location < Int.max - range.length
    else { return nil }
    return NSRange(location: range.location, length: range.length)
  }

  private func text(_ range: NSRange, total: Int?, visible: NSRange?) -> String? {
    EditorText.read(
      range, total: total, visible: visible,
      plain: { parameter(kAXStringForRangeParameterizedAttribute, range: range) as? String },
      attributed: {
        parameter(kAXAttributedStringForRangeParameterizedAttribute, range: range)
          as? NSAttributedString
      },
      value: { Accessibility.attribute(node, kAXValueAttribute) as? String })
  }

  func matchesSelection(_ range: NSRange, literal: String) -> Bool {
    guard focused, range.length == literal.utf16.count, selection == range else { return false }
    let total = count
    return text(range, total: total, visible: visibleRange(total: total))?.utf8.elementsEqual(
      literal.utf8) == true
  }

  func locate(_ literal: String, image: Data?) async throws -> NSRange {
    guard focused else { throw Failure("Text focus unavailable") }
    let total = count
    let visible = visibleRange(total: total)
    if let range = visible, range.length <= 2000,
      let text = text(range, total: total, visible: visible)
    {
      // If AX omits the total, an apparent end of a word at the last
      // visible character is not an independently verified boundary.
      return try ExactText.unique(
        literal, visible: text, start: range.location,
        total: total ?? (NSMaxRange(range) + 1))
    }
    guard let total, total > 0 else { throw Failure("Text range unavailable") }
    guard let image, let bounds = BrowserFields.bounds(of: node), focused else {
      throw Failure("Text bounds unavailable")
    }
    var p = try await VisibleText.nominate(
      literal, field: bounds, window: surface.bounds, image: image)
    var result: CFTypeRef?
    var glyph = CFRange()
    guard !Task.isCancelled, focused, let hit = try? DoubleClick.resolve(p, on: surface),
      hit.belongs(to: node), let position = AXValueCreate(.cgPoint, &p),
      AXUIElementCopyParameterizedAttributeValue(
        node, kAXRangeForPositionParameterizedAttribute as CFString,
        position, &result) == .success, let value = result,
      CFGetTypeID(value) == AXValueGetTypeID(),
      AXValueGetValue(value as! AXValue, .cfRange, &glyph),
      (0..<total).contains(glyph.location), (1...16).contains(glyph.length)
    else { throw Failure("Text bounds unavailable") }
    // A local OCR hit can only nominate an AX neighborhood. Check the literal
    // and both boundaries independently, then require the same glyph inside it.
    let units = literal.utf16.count
    let start = max(0, glyph.location - units)
    let end = glyph.location + min(units + 1, total - glyph.location)
    let neighborhood = NSRange(location: start, length: end - start)
    guard let text = text(neighborhood, total: total, visible: visible) else {
      throw Failure("Text readback unavailable")
    }
    let match = try ExactText.unique(literal, visible: text, start: start, total: total)
    guard NSLocationInRange(glyph.location, match) else {
      throw Failure("Text readback unavailable")
    }
    return match
  }

  private func parameter(_ name: String, range: NSRange) -> CFTypeRef? {
    var r = CFRange(location: range.location, length: range.length)
    var result: CFTypeRef?
    guard let value = AXValueCreate(.cfRange, &r),
      AXUIElementCopyParameterizedAttributeValue(node, name as CFString, value, &result) == .success
    else { return nil }
    return result
  }

  private func bounds(_ range: NSRange) -> CGRect? {
    var box = CGRect.zero
    guard let value = parameter(kAXBoundsForRangeParameterizedAttribute, range: range),
      CFGetTypeID(value) == AXValueGetTypeID(), AXValueGetValue(value as! AXValue, .cgRect, &box)
    else { return nil }
    return box
  }

  func glyphCenter(_ range: NSRange) -> CGPoint? {
    guard let box = bounds(range), !box.isEmpty, surface.bounds.contains(box) else { return nil }
    return CGPoint(x: box.midX, y: box.midY)
  }

  private var writable: Bool? {
    var flag = DarwinBoolean(false)
    guard
      AXUIElementIsAttributeSettable(node, kAXSelectedTextRangeAttribute as CFString, &flag)
        == .success
    else { return nil }
    return flag.boolValue
  }

  func awaitLayout(_ span: FieldRevision.Span, selected: NSRange) async throws {
    let _: Void = try await EditorText.awaitEvidence("Text bounds unavailable") {
      guard selection == selected else { throw Failure("Text selection unavailable") }
      let ready = try checkLayout(span)
      guard selection == selected else { throw Failure("Text selection unavailable") }
      return ready ? () : nil
    }
  }

  func verify(_ span: FieldRevision.Span) throws {
    guard try checkLayout(span) else { throw Failure("Text bounds unavailable") }
  }

  func checkLayout(_ span: FieldRevision.Span) throws -> Bool {
    let live = try FocusedEditor(surface)
    if let failure = try live.checkFocus().failure { throw failure }
    guard CFEqual(live.node, node),
      CFEqual(live.owner, owner),
      live.document == document, live.label == label, focused
    else { throw Failure("Text ownership changed") }
    let selected = selection
    let total = count
    let visible = visibleRange(total: total)
    let literal = text(span.range, total: total, visible: visible)
    guard total.map({ NSMaxRange(span.range) <= $0 }) ?? true,
      EditorText.matches(
        span, read: literal,
        selected: selected,
        selectedText: selected == span.range
          ? Accessibility.attribute(node, kAXSelectedTextAttribute) as? String : nil)
    else { throw Failure("Text readback unavailable") }
    let ready = try EditorText.layoutReady(
      span.range, text: literal, visible: visible, glyph: bounds(span.range),
      field: BrowserFields.bounds(of: node), window: surface.bounds,
      direct: selected == span.range || writable == true, bounds: bounds,
      owns: { (try? DoubleClick.resolve($0, on: surface))?.belongs(to: node) == true })
    guard focused else { throw Failure("Text focus unavailable") }
    return ready
  }

  mutating func prepare(_ style: ExactText.Style, span: FieldRevision.Span) async throws -> Bool {
    if let state = try nativeStyle(style, span: span) { return state }
    guard let indicator = try await StyleToggle.find(style.kind, on: surface, editor: node) else {
      // A selection can reach AX before its attributed range. If the toolbar
      // is absent, wait only for an independent native value. No blind toggle.
      return try await EditorText.awaitEvidence("Style state unavailable") {
        try verify(span)
        guard selection == span.range else { throw Failure("Text selection unavailable") }
        return try nativeStyle(style, span: span)
      }
    }
    toggle = indicator
    // The toolbar can lag the selection. Require two consistent readings
    // and carry that exact state to dispatch. No input is posted here.
    var prior: Bool?
    for attempt in 0..<3 {
      if attempt > 0 { try await Task.sleep(for: .milliseconds(45)) }
      try Task.checkCancellation()
      try verify(span)
      guard selection == span.range else { throw Failure("Text selection unavailable") }
      guard let state = read(style, span: span) else { throw Failure("Style state unavailable") }
      if state == prior { return state }
      prior = state
    }
    throw Failure("Style indicator changed")
  }

  /// Absence can be transient. A mismatched literal, conflicting rich text,
  /// interactive run or mixed style is terminal even during a repaint.
  private func nativeStyle(_ style: ExactText.Style, span: FieldRevision.Span) throws -> Bool? {
    let text =
      parameter(kAXAttributedStringForRangeParameterizedAttribute, range: span.range)
      as? NSAttributedString
    return try style.preflight(span, text: text) {
      parameter(kAXRTFForRangeParameterizedAttribute, range: span.range) as? Data
    }
  }

  func read(_ style: ExactText.Style, span: FieldRevision.Span) -> Bool? {
    let text =
      parameter(kAXAttributedStringForRangeParameterizedAttribute, range: span.range)
      as? NSAttributedString
    var indicator: Bool?
    if let toggle {
      guard toggle.kind == style.kind, selection == span.range,
        StyleToggle.singleRun(span.range, in: node, on: surface, glyph: bounds(span.range)),
        let value = toggle.read(on: surface, owner: owner)
      else { return nil }
      indicator = value
    }
    return style.readback(
      span, text: text,
      richText: {
        parameter(kAXRTFForRangeParameterizedAttribute, range: span.range) as? Data
      }, indicator: indicator)
  }

  private var neutral: Bool {
    !IsSecureEventInputEnabled() && NSEvent.pressedMouseButtons == 0
      && CGEventSource.flagsState(.combinedSessionState)
        .intersection([.maskCommand, .maskControl, .maskAlternate, .maskShift]).isEmpty
  }

  @MainActor func select(_ span: FieldRevision.Span, valid: () -> Bool) throws -> UInt64 {
    guard let writable, neutral, valid() else { throw Failure("Text selection unavailable") }
    if !writable {
      guard let box = bounds(span.range), !box.isEmpty, surface.bounds.contains(box),
        BrowserFields.bounds(of: node)?.contains(box) == true,
        let hit = try? DoubleClick.resolve(CGPoint(x: box.midX, y: box.midY), on: surface),
        hit.belongs(to: node)
      else { throw Failure("Text bounds unavailable") }
      return try BrowserButton.selectWord(hit, on: surface, valid: valid)
    }
    var range = CFRange(location: span.range.location, length: span.range.length)
    guard let value = AXValueCreate(.cfRange, &range), focused,
      valid(), neutral
    else { throw Failure("Exact text unavailable") }
    // An AX setter may repaint synchronously. Fence at call entry, then
    // require both success and exact native selection readback before release.
    let issued = HostClock.nowNS
    guard
      AXUIElementSetAttributeValue(node, kAXSelectedTextRangeAttribute as CFString, value)
        == .success
    else { throw Failure("Text effect unconfirmed") }
    return issued
  }

  @MainActor func post(_ style: ExactText.Style) throws -> UInt64 {
    guard neutral, focused else {
      throw Failure("Style state unavailable")
    }
    do { return try Input.key(style.kind.key, ["cmd"], surface) } catch {
      throw Failure("Text effect unconfirmed")
    }
  }
}
