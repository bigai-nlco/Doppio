import Foundation

/// Capabilities vary across Accessibility providers. Keep all text local,
/// prefer a range read, and never request an unbounded editor value.
enum EditorText {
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
