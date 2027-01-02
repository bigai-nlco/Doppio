import AppKit

/// A small click-through panel above the task window. Its coordinates come
/// exclusively from the native writer. Animation never generates input.
@MainActor final class PointerOverlay {
  private let panel = NSPanel(
    contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
    backing: .buffered, defer: false)
  private let glyph = PointerGlyph()
  private var animation: Task<Void, Never>?

  init() {
    panel.isFloatingPanel = true
    // A mouse-down can raise another floating panel above its peers. Keep
    // feedback one level above them, below menus and system UI.
    panel.level = NSWindow.Level(rawValue: NSWindow.Level.floating.rawValue + 1)
    panel.isOpaque = false
    panel.backgroundColor = .clear
    panel.hasShadow = false
    panel.hidesOnDeactivate = false
    panel.ignoresMouseEvents = true
    // Capture includes only the task window. Full-display sharing can still show this cursor.
    panel.collectionBehavior = [
      .canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle,
    ]
    panel.contentView = glyph
    panel.setAccessibilityElement(false)
    glyph.setAccessibilityElement(false)
  }

  func present(_ sample: PointerFeedback?, chinese: Bool) {
    animation?.cancel()
    guard let sample, let frame = sample.surface.cocoa else {
      panel.orderOut(nil)
      animation = nil
      return
    }
    let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    let distance = hypot(sample.point.x - sample.origin.x, sample.point.y - sample.origin.y)
    let glide = reduce || sample.gesture == .drag ? 0 : min(0.115, distance / 2200)
    let start = ProcessInfo.processInfo.systemUptime
    func paint(_ elapsed: Double) {
      let t = glide == 0 ? 1 : 1 - pow(1 - min(1, elapsed / glide), 3)
      let point = CGPoint(
        x: sample.origin.x + t * (sample.point.x - sample.origin.x),
        y: sample.origin.y + t * (sample.point.y - sample.origin.y))
      let x = frame.minX + point.x - sample.surface.bounds.minX
      let y = frame.maxY - (point.y - sample.surface.bounds.minY)
      let rect = CGRect(x: x - 150, y: y - 70, width: 300, height: 140).integral.intersection(frame)
      panel.setFrame(rect, display: false)
      glyph.tip = CGPoint(x: x - rect.minX, y: rect.maxY - y)
      glyph.offset = CGPoint(x: sample.origin.x - point.x, y: sample.origin.y - point.y)
      glyph.gesture = sample.gesture
      glyph.chinese = chinese
      glyph.phase = reduce ? 0.4 : min(1, max(0, (elapsed - glide) / 0.45))
      glyph.needsDisplay = true
    }
    panel.alphaValue = 1
    paint(0)
    if !panel.isVisible { panel.orderFrontRegardless() }
    animation = Task { @MainActor [weak self] in
      guard let self else { return }
      let hold = sample.gesture == .hover ? 3.2 : 1.55
      while !Task.isCancelled {
        let elapsed = ProcessInfo.processInfo.systemUptime - start
        if elapsed >= hold + 0.16 { break }
        if !reduce && elapsed < glide + 0.48 {
          paint(elapsed)
        } else if elapsed < hold {
          try? await Task.sleep(for: .seconds(hold - elapsed))
          continue
        } else {
          self.panel.alphaValue = max(0, 1 - (elapsed - hold) / 0.16)
        }
        try? await Task.sleep(for: .milliseconds(16))
      }
      if !Task.isCancelled { self.panel.orderOut(nil) }
    }
  }
}

@MainActor final class PointerGlyph: NSView {
  override var isFlipped: Bool { true }
  var tip = CGPoint.zero
  var offset = CGPoint.zero
  var gesture = PointerFeedback.Gesture.hover
  var phase: CGFloat = 0
  var chinese = false

  private var caption: String {
    switch gesture {
    case .hover: return chinese ? "悬停" : "Hover"
    case .click: return chinese ? "单击" : "Click"
    case .doubleClick: return chinese ? "双击 ×2" : "Double ×2"
    case .optionClick: return chinese ? "⌥ 单击" : "⌥ Click"
    case .rightClick: return chinese ? "右击" : "Right click"
    case .drag: return chinese ? "拖拽" : "Drag"
    case .scroll(let lines):
      return (lines > 0 ? "↑ " : "↓ ") + (chinese ? "滚动" : "Scroll")
    }
  }

  override func draw(_ dirtyRect: NSRect) {
    let blue = NSColor(srgbRed: 0.26, green: 0.27, blue: 0.92, alpha: 1)
    let white = NSColor.white
    let dx: CGFloat = tip.x > bounds.width - 144 && tip.x > bounds.midX ? -1 : 1
    let dy: CGFloat = tip.y > bounds.height - 50 && tip.y > bounds.midY ? -1 : 1
    func local(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
      CGPoint(x: tip.x + dx * x, y: tip.y + dy * y)
    }
    if gesture == .drag {
      let length = max(1, hypot(offset.x, offset.y))
      let trace = NSBezierPath()
      trace.move(to: tip)
      trace.line(
        to: CGPoint(
          x: tip.x + offset.x * min(1, 50 / length),
          y: tip.y + offset.y * min(1, 50 / length)))
      trace.lineWidth = 3
      trace.lineCapStyle = .round
      trace.setLineDash([3, 5], count: 2, phase: 0)
      blue.withAlphaComponent(0.85).setStroke()
      trace.stroke()
    }
    let count = gesture == .doubleClick ? 2 : 1
    for i in 0..<count {
      let r: CGFloat = (gesture == .hover ? 7 : 9 + 10 * phase) + 6 * CGFloat(i)
      let ring = NSBezierPath(
        ovalIn: CGRect(x: tip.x - r, y: tip.y - r, width: 2 * r, height: 2 * r))
      let alpha = gesture == .hover || gesture == .drag ? 0.8 : 1 - 0.82 * phase
      ring.lineWidth = 4
      white.withAlphaComponent(0.7 * alpha).setStroke()
      ring.stroke()
      ring.lineWidth = 2
      blue.withAlphaComponent(alpha).setStroke()
      ring.stroke()
    }
    let arrow = NSBezierPath()
    arrow.move(to: tip)
    for point in [local(6, 23), local(10.5, 14), local(21, 12)] { arrow.line(to: point) }
    arrow.close()
    arrow.lineJoinStyle = .round
    arrow.lineWidth = 3.5
    NSGraphicsContext.saveGraphicsState()
    let shadow = NSShadow()
    shadow.shadowBlurRadius = 4
    shadow.shadowOffset = NSSize(width: 0, height: -1)
    shadow.shadowColor = NSColor.black.withAlphaComponent(0.32)
    shadow.set()
    white.setStroke()
    arrow.stroke()
    blue.setFill()
    arrow.fill()
    let label = NSAttributedString(
      string: "Doppio · " + caption,
      attributes: [
        .font: NSFont.systemFont(ofSize: 11, weight: .semibold), .foregroundColor: white,
      ])
    let size = label.size()
    let w = ceil(size.width) + 18
    let anchor = local(16, 20)
    let rect = CGRect(
      x: max(1, min(bounds.width - w - 1, dx > 0 ? anchor.x : anchor.x - w)),
      y: max(1, min(bounds.height - 24, dy > 0 ? anchor.y : anchor.y - 23)), width: w, height: 23)
    let badge = NSBezierPath(roundedRect: rect, xRadius: 11.5, yRadius: 11.5)
    badge.lineWidth = 2
    badge.stroke()
    badge.fill()
    NSGraphicsContext.restoreGraphicsState()
    label.draw(at: CGPoint(x: rect.midX - size.width / 2, y: rect.midY - size.height / 2))
  }
}
