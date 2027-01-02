import AppKit
import ScreenCaptureKit

/// Never use a display exclusion list here. A newly opened window or alert
/// might reach the encoder before the next foreground poll.
enum DesktopShare {
  static let wallpaper = Int(CGWindowLevelForKey(.desktopWindow))
  static let icons = Int(CGWindowLevelForKey(.desktopIconWindow))

  static func includes(
    _ scope: Surface, bundle: String, pid: pid_t, layer: Int, frame: CGRect, display: CGRect
  ) -> Bool {
    guard scope.isDesktop, !scope.windowless, pid > 0, !frame.isEmpty, frame.intersects(display),
      (wallpaper...icons).contains(layer)
    else { return false }
    if bundle == scope.app { return pid == scope.pid }
    return ["com.apple.wallpaper.agent", "com.apple.dock", "com.apple.WindowManager"]
      .contains(bundle)
  }

  static func filter(
    _ content: SCShareableContent, for scope: Surface, displayID: CGDirectDisplayID
  ) -> (
    filter: SCContentFilter, bounds: CGRect
  )? {
    guard scope.isDesktop, !scope.windowless,
      let main = content.displays.first(where: { $0.displayID == displayID }),
      !main.frame.isEmpty
    else { return nil }
    let windows = content.windows.filter { window in
      guard window.isOnScreen, let owner = window.owningApplication else { return false }
      return includes(
        scope, bundle: owner.bundleIdentifier, pid: owner.processID, layer: window.windowLayer,
        frame: window.frame, display: main.frame)
    }
    guard !windows.isEmpty else { return nil }
    return (SCContentFilter(display: main, including: windows), main.frame)
  }
}
