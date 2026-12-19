import CoreGraphics

/// SwiftUI can update the hosting view's width before the resize callback.
/// Keep the chosen screen anchor independent of intermediate panel frames.
enum BarAnchor: CaseIterable {
  case left, center, right

  static func avoiding(_ points: [CGPoint], bar: CGRect, in display: CGRect) -> Self? {
    guard points.contains(where: bar.contains) else { return nil }
    return allCases.first { anchor in
      var moved = bar
      moved.origin.x = anchor.left(in: display, width: bar.width)
      return !points.contains(where: moved.contains)
    }
  }

  func left(in display: CGRect, width: CGFloat) -> CGFloat {
    let space = max(0, display.width - width)
    switch self {
    case .left: return display.minX
    case .center: return display.minX + space / 2
    case .right: return display.minX + space
    }
  }

  static func nearest(to frame: CGRect, in display: CGRect) -> Self {
    func distance(_ anchor: Self) -> CGFloat {
      abs(anchor.left(in: display, width: frame.width) - frame.minX)
    }
    return allCases.min { distance($0) < distance($1) } ?? .center
  }
}
