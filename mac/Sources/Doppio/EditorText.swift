import Foundation

/// Capabilities vary across Accessibility providers. Keep all text local,
/// prefer a range read, and never request an unbounded editor value.
enum EditorText {
  /// Poll a missing preflight observation only. A conflict is an error and
  /// cannot be rescued by a later matching sample. Never post input here.
  static func awaitEvidence<T>(
    _ failure: String, clock: some Clock<Duration> = ContinuousClock(), sample: () throws -> T?
  ) async throws -> T {
    let deadline = clock.now.advanced(by: .milliseconds(150))
    for attempt in 0..<4 {
      if attempt > 0 {
        try await clock.sleep(for: .milliseconds(30))
        guard clock.now < deadline else { break }
      }
      try Task.checkCancellation()
      let result = try sample()
      try Task.checkCancellation()
      if let result, attempt == 0 || clock.now < deadline { return result }
    }
    throw Failure(failure)
  }

  /// Some editors implement AXBoundsForRange but omit AXVisibleCharacterRange.
  /// Accept a bounded document only when all glyphs fit the editor and window.
  /// A missing or clipped box cannot justify reading the whole value.
  static func boundedRange(
    total: Int?, field: CGRect?, window: CGRect,
    bounds: (NSRange) -> CGRect?, owns: (CGPoint) -> Bool
  ) -> NSRange? {
    guard let total, (1...2000).contains(total), let field, !field.isEmpty else { return nil }
    let all = NSRange(location: 0, length: total)
    guard let box = bounds(all), !box.isEmpty, field.contains(box), window.contains(box),
      owns(CGPoint(x: box.midX, y: box.midY))
    else { return nil }
    return all
  }

  static func read(
    _ range: NSRange, total: Int?, visible: NSRange?,
    plain: () -> String?, attributed: () -> NSAttributedString?, value: () -> String?
  ) -> String? {
    guard range.location >= 0, (1...2000).contains(range.length),
      range.location < Int.max - range.length,
      total.map({ NSMaxRange(range) <= $0 }) ?? true
    else { return nil }
    if let text = plain() ?? attributed()?.string {
      return text.utf16.count == range.length ? text : nil
    }
    // Some rich editors only offer AXValue. Read it only when AX proves
    // in advance that the entire small value is in the visible range.
    guard let total, (1...2000).contains(total),
      visible == NSRange(location: 0, length: total),
      let text = value(), text.utf16.count == total, let indices = Range(range, in: text),
      NSRange(indices, in: text) == range, text.indices.contains(indices.lowerBound),
      indices.upperBound == text.endIndex || text.indices.contains(indices.upperBound)
    else { return nil }
    return String(text[indices])
  }

  static func matches(
    _ span: FieldRevision.Span, read: String?, selected: NSRange?,
    selectedText: String?
  ) -> Bool {
    if let read, !span.matches(read) { return false }
    if selected == span.range, let selectedText { return span.matches(selectedText) }
    return read != nil
  }

  /// A missing rectangle may arrive on the next layout pass. A known
  /// clipped range, wrong owner or displaced glyph is a terminal conflict.
  static func layoutReady(
    _ range: NSRange, text: String?, visible: NSRange?, glyph: CGRect?, field: CGRect?,
    window: CGRect, direct: Bool, bounds: (NSRange) -> CGRect?, owns: (CGPoint) -> Bool
  ) throws -> Bool {
    if let visible, NSIntersectionRange(visible, range) != range {
      throw Failure("Text bounds unavailable")
    }
    if let glyph, !glyph.isEmpty, !window.contains(glyph) {
      throw Failure("Text bounds unavailable")
    }
    guard let field else { return false }
    guard !field.isEmpty else { throw Failure("Text bounds unavailable") }
    if Self.visible(
      range, in: visible, glyph: glyph, field: field, window: window, direct: direct, owns: owns)
    {
      return true
    }
    guard glyph?.isEmpty != false else { throw Failure("Text bounds unavailable") }
    // Pointer selection requires a real glyph. A field hit or a pair of
    // fragments is never sufficient for coordinates.
    guard direct else { return false }
    guard visible == nil else { throw Failure("Text bounds unavailable") }
    guard let text, text.count > 1 else { return false }
    var missing = false
    let fragments = visibleFragments(
      range, text: text, field: field, window: window,
      bounds: { part in
        let rect = bounds(part)
        missing = rect == nil
        return rect
      }, owns: owns)
    if missing { return false }
    guard fragments else { throw Failure("Text bounds unavailable") }
    return true
  }

  /// Some layout engines omit the bounding box of a wrapped range. For
  /// direct AX selection only, require independent proof for both halves.
  /// These points never become pointer coordinates.
  static func visibleFragments(
    _ range: NSRange, text: String, field: CGRect, window: CGRect,
    bounds: (NSRange) -> CGRect?, owns: (CGPoint) -> Bool
  ) -> Bool {
    guard range.location >= 0, (2...240).contains(range.length),
      range.location <= Int.max - range.length, text.utf16.count == range.length, text.count > 1
    else { return false }
    let split = text.index(text.startIndex, offsetBy: text.count / 2)
    let first = text[..<split].utf16.count
    let parts = [
      NSRange(location: range.location, length: first),
      NSRange(location: range.location + first, length: range.length - first),
    ]
    return parts.allSatisfy { part in
      guard let box = bounds(part), !box.isEmpty, field.contains(box), window.contains(box)
      else { return false }
      return owns(CGPoint(x: box.midX, y: box.midY))
    }
  }

  /// An editor hit proves ownership only. Never use the field center to
  /// synthesize input. A pointer operation always needs real glyph bounds.
  static func visible(
    _ range: NSRange, in visible: NSRange?, glyph: CGRect?, field: CGRect,
    window: CGRect, direct: Bool, owns: (CGPoint) -> Bool
  ) -> Bool {
    if let visible, NSIntersectionRange(visible, range) != range { return false }
    if let glyph, !glyph.isEmpty {
      return field.contains(glyph) && window.contains(glyph)
        && owns(CGPoint(x: glyph.midX, y: glyph.midY))
    }
    guard direct, visible != nil, !field.isEmpty, window.contains(field) else { return false }
    return owns(CGPoint(x: field.midX, y: field.midY))
  }
}
