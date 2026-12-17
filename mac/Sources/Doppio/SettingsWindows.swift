import AppKit
import SwiftUI

@MainActor enum SettingsWindows {
  static func dashboard(model: Companion, tab: SettingsTab = .general) -> NSPanel {
    // Keep the user's task window frontmost while inspecting preferences.
    let window = NSPanel(
      contentRect: NSRect(x: 0, y: 0, width: 764, height: 612),
      styleMask: [.titled, .closable, .resizable, .nonactivatingPanel, .fullSizeContentView],
      backing: .buffered, defer: false)
    window.title = "Doppio Settings"
    window.titleVisibility = .hidden
    window.titlebarAppearsTransparent = true
    window.hidesOnDeactivate = false
    window.isReleasedWhenClosed = false
    window.contentView = NSHostingView(rootView: SettingsDashboard(model: model, selected: tab))
    return window
  }

  static func permissions(model: Companion) -> NSWindow {
    let content = NSHostingView(
      rootView:
        PermissionsView(model: model, setup: true)
        .padding(24).frame(width: 508).fixedSize(horizontal: false, vertical: true)
        .background(Color(nsColor: .windowBackgroundColor)))
    let window = NSWindow(
      contentRect: NSRect(origin: .zero, size: content.fittingSize),
      styleMask: [.titled], backing: .buffered, defer: false)
    window.title = "Doppio Permissions"
    window.titleVisibility = .hidden
    window.titlebarAppearsTransparent = true
    window.isReleasedWhenClosed = false
    window.contentView = content
    return window
  }
}
