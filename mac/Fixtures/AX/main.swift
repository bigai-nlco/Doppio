import AppKit

/// Disposable target for the opt-in AX test. Never linked into Doppio.
final class Fixture: NSObject {
  private var windows: [NSWindow] = []

  @objc func advance(_ sender: NSButton) {
    sender.title = "Updated"
  }

  func show(_ count: Int, title: String) {
    let window = NSWindow(
      contentRect: NSRect(x: 50, y: 80, width: 620, height: 340),
      styleMask: [.titled], backing: .buffered, defer: false)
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
        button.isEnabled = count != 4 || i != 3
        button.frame = rect
        view = button
      }
      group.addSubview(view)
    }
    windows.append(window)
    window.orderBack(nil)
  }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let fixture = Fixture()
fixture.show(32, title: "Full")
fixture.show(33, title: "Overflow")
fixture.show(4, title: "Fields")
DispatchQueue.main.asyncAfter(deadline: .now() + 90) { app.terminate(nil) }
app.run()
