import AppKit

/// Disposable target for the opt-in AX test. Never linked into Doppio.
final class Fixture: NSObject {
  private(set) var windows: [NSWindow] = []

  @objc func advance(_ sender: NSButton) {
    sender.title = "Updated"
    guard let name = ProcessInfo.processInfo.environment["DOPPIO_AX_RENDER"],
      let token = UUID(uuidString: name),
      let panel = sender.window?.contentView
    else { return }
    // The fixture publishes its own synthetic drawing only. A private, one-use
    // board keeps pixels off disk and never accesses the general pasteboard.
    panel.displayIfNeeded()
    guard let image = panel.bitmapImageRepForCachingDisplay(in: panel.bounds) else { return }
    panel.cacheDisplay(in: panel.bounds, to: image)
    let board = NSPasteboard(name: .init("org.doppio.tests." + token.uuidString))
    board.clearContents()
    if let data = image.representation(using: .jpeg, properties: [:]) {
      board.setData(data, forType: .init("public.jpeg"))
    }
  }

  func show(_ count: Int, title: String) {
    let window = NSWindow(
      contentRect: NSRect(x: 50, y: 80, width: 620, height: 340),
      styleMask: [.titled, .closable], backing: .buffered, defer: false)
    // cacheDisplay omits the translucent dark-mode backing on some systems.
    // Give this offscreen render an opaque, high-contrast appearance.
    window.appearance = NSAppearance(named: .aqua)
    window.isReleasedWhenClosed = false
    window.title = title
    let group = window.contentView!
    group.setAccessibilityElement(true)
    group.setAccessibilityRole(.group)
    group.setAccessibilityIdentifier("fixture")
    for i in 0..<count {
      let rect = NSRect(x: 12 + 150 * (i % 4), y: 300 - 35 * (i / 4), width: 135, height: 30)
      let view: NSView
      if count == 4 && i == 1 {
        let text = NSTextField(frame: rect)
        text.placeholderString = "主题"
        view = text
      } else if count == 4 && i == 2 {
        let secure = NSSecureTextField(frame: rect)
        secure.placeholderString = "Excluded"
        view = secure
      } else {
        let button = NSButton(
          title: i == 32 ? "Item 0" : "Item \(i)", target: self,
          action: #selector(advance(_:)))
        button.bezelStyle = .rounded
        button.isEnabled = count != 4 || i != 3
        button.frame = rect
        view = button
      }
      group.addSubview(view)
    }
    windows.append(window)
    if count == 4 && ProcessInfo.processInfo.environment["DOPPIO_AX_RENDER"] != nil {
      window.makeKeyAndOrderFront(nil)
    } else {
      window.orderBack(nil)
    }
  }
}

let app = NSApplication.shared
app.setActivationPolicy(
  ProcessInfo.processInfo.environment["DOPPIO_AX_RENDER"] == nil ? .accessory : .regular)
let fixture = Fixture()
fixture.show(32, title: "Full")
fixture.show(33, title: "Overflow")
fixture.show(4, title: "Fields")
DispatchQueue.main.asyncAfter(deadline: .now() + 90) { app.terminate(nil) }
if ProcessInfo.processInfo.environment["DOPPIO_AX_RENDER"] != nil {
  DispatchQueue.main.async {
    app.activate()
    fixture.windows.last?.makeKeyAndOrderFront(nil)
  }
}
app.run()
