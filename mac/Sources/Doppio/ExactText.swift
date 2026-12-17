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
        rich.string.utf8.elementsEqual(text.utf8)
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

    func state(_ text: NSAttributedString, richText: () -> Data? = { nil }) -> Bool? {
      var offset = 0
      var verifiedPlain = false
      var prior: Bool?
      while offset < text.length {
        var run = NSRange()
        let attrs = text.attributes(at: offset, effectiveRange: &run)
        guard run.length > 0, attrs[.link] == nil, attrs[.attachment] == nil,
          attrs[.init(kAXLinkTextAttribute.takeUnretainedValue() as String)] == nil,
          attrs[.init(kAXAttachmentTextAttribute.takeUnretainedValue() as String)] == nil
        else { return nil }
        let value: Bool
        switch kind {
        case .underline:
          if let attribute = attrs[.init(kAXUnderlineTextAttribute.takeUnretainedValue() as String)]
            ?? attrs[.underlineStyle]
          {
            guard let number = attribute as? NSNumber,
              [0.0, 1.0, 2.0, 9.0].contains(number.doubleValue)
            else { return nil }
            value = number.intValue != 0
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

  static func literal(_ data: Message, request: String) throws -> String {
    guard data.count == 3, data["op"] as? String == "select_text",
      data["then"] is NSNull || data["then"] is Message,
      let text = data["text"] as? String, (1...120).contains(text.unicodeScalars.count),
      text.trimmingCharacters(in: .whitespacesAndNewlines) == text,
      text.rangeOfCharacter(from: .controlCharacters.union(.newlines)) == nil,
      request.range(of: text, options: .literal) != nil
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
  let editor: FocusedEditor
  let expires: TimeInterval
  var styling = false
  var initialStyle: Bool?

  static func bind(_ data: Message, request: String, on surface: Surface, image: Data?) async throws
    -> Self
  {
    let literal = try literal(data, request: request)
    let intended = try (data["then"] as? Message).map(Style.init)
    let editor = try FocusedEditor(surface)
    guard let selection = editor.selection else { throw Failure("Text selection unavailable") }
    let range: NSRange
    if selection.length > 0 {
      // A user-selected occurrence can disambiguate repeated words. Never
      // replace or extend a different selection, even if the literal is nearby.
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
    try editor.verify(span)
    return Self(
      span: span, intended: intended, initial: selection, editor: editor,
      expires: ProcessInfo.processInfo.systemUptime + 45)
  }

  func style(_ data: Message, on surface: Surface) throws -> Self {
    let desired = try Style(data)
    guard !styling, desired == intended, surface == editor.surface, editor.current(span),
      editor.selection == span.range, let state = editor.read(desired, span: span)
    else { throw Failure("Style state unavailable") }
    var copy = self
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
    initial: NSRange, style: Style?, prior: Bool?, valid: () -> Bool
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
    for _ in 0..<8 {
      guard !Task.isCancelled, valid(), editor.current(span),
        let selected = editor.selection, selected == initial || selected == span.range
      else { break }
      if selected == span.range {
        if let style {
          if editor.read(style, span: span) == style.enabled,
            editor.selection == span.range, valid()
          {
            return ("Style verified.", posted)
          }
        } else if valid() {
          return ("Exact selection verified.", posted)
        }
      }
      try await Task.sleep(for: .milliseconds(20))
    }
    throw Failure("Text effect unconfirmed")
  }
}

protocol RangeEditor {
  var selection: NSRange? { get }
  func current(_ span: FieldRevision.Span) -> Bool
  func read(_ style: ExactText.Style, span: FieldRevision.Span) -> Bool?
  @MainActor func select(_ span: FieldRevision.Span, valid: () -> Bool) throws -> UInt64
  @MainActor func post(_ style: ExactText.Style) throws -> UInt64
}

/// Local binding to the focused, non-protected editor and its document.
struct FocusedEditor: RangeEditor {
  let surface: Surface
  private let node: AXUIElement
  private let owner: AXUIElement
  private let document: String?
  private let label: String

  init(_ surface: Surface) throws {
    guard !surface.isDesktop, !IsSecureEventInputEnabled(),
      let node = FieldWriter.currentFocus(surface),
      let target = RoutineInput.inspect(surface, at: nil, expecting: node),
      target.editable, target.role == "AXTextArea", !Chrome.isSend(target.label)
    else { throw Failure("Text focus unavailable") }
    self.surface = surface
    self.node = node
    label = target.label
    if surface.app == Chrome.bundle {
      guard let page = Accessibility.document(surface),
        let ancestor = Accessibility.webAncestor(node, pid: surface.pid), CFEqual(page, ancestor),
        let url = Accessibility.attribute(page, kAXURLAttribute) as? URL, Chrome.safeLink(url)
      else { throw Failure("Text focus unavailable") }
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
      else { throw Failure("Text focus unavailable") }
      owner = window as! AXUIElement
      document = Accessibility.attribute(owner, kAXDocumentAttribute) as? String
    }
  }

  var focused: Bool {
    !IsSecureEventInputEnabled() && FieldWriter.ownsFocus(node, target: surface)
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

  private var writable: Bool? {
    var flag = DarwinBoolean(false)
    guard
      AXUIElementIsAttributeSettable(node, kAXSelectedTextRangeAttribute as CFString, &flag)
        == .success
    else { return nil }
    return flag.boolValue
  }

  func verify(_ span: FieldRevision.Span) throws {
    guard let live = try? FocusedEditor(surface), CFEqual(live.node, node),
      CFEqual(live.owner, owner),
      live.document == document, live.label == label, focused
    else { throw Failure("Text focus unavailable") }
    let selected = selection
    let total = count
    let visible = visibleRange(total: total)
    guard total.map({ NSMaxRange(span.range) <= $0 }) ?? true,
      EditorText.matches(
        span, read: text(span.range, total: total, visible: visible),
        selected: selected,
        selectedText: selected == span.range
          ? Accessibility.attribute(node, kAXSelectedTextAttribute) as? String : nil)
    else { throw Failure("Text readback unavailable") }
    let box = bounds(span.range)
    guard let field = BrowserFields.bounds(of: node),
      EditorText.visible(
        span.range, in: visible, glyph: box, field: field, window: surface.bounds,
        direct: selected == span.range || writable == true,
        owns: { point in
          (try? DoubleClick.resolve(point, on: surface))?.belongs(to: node) == true
        })
    else { throw Failure("Text bounds unavailable") }
    guard focused else { throw Failure("Text focus unavailable") }
  }

  func current(_ span: FieldRevision.Span) -> Bool { (try? verify(span)) != nil }

  func read(_ style: ExactText.Style, span: FieldRevision.Span) -> Bool? {
    guard
      let text = parameter(kAXAttributedStringForRangeParameterizedAttribute, range: span.range)
        as? NSAttributedString,
      span.matches(text.string)
    else { return nil }
    return style.state(text) {
      parameter(kAXRTFForRangeParameterizedAttribute, range: span.range) as? Data
    }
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
    guard let value = AXValueCreate(.cfRange, &range), FieldWriter.ownsFocus(node, target: surface),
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
    guard neutral, FieldWriter.ownsFocus(node, target: surface) else {
      throw Failure("Style state unavailable")
    }
    do { return try Input.key(style.kind.key, ["cmd"], surface) } catch {
      throw Failure("Text effect unconfirmed")
    }
  }
}
