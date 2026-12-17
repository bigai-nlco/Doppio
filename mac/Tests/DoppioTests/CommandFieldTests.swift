import AppKit
import SwiftUI
import XCTest

@testable import Doppio

final class CommandFieldTests: XCTestCase {
  @MainActor func testPanelHandoffRefusesMarkedTextAndEndsCommittedEditing() {
    _ = NSApplication.shared
    let panel = SessionPanel(
      contentRect: NSRect(x: 0, y: 0, width: 240, height: 56),
      styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    let editor = NSTextView(frame: panel.frame)
    panel.contentView = editor
    XCTAssertTrue(panel.makeFirstResponder(editor))
    editor.setMarkedText(
      "ni", selectedRange: NSRange(location: 2, length: 0),
      replacementRange: NSRange(location: NSNotFound, length: 0))
    XCTAssertFalse(panel.releaseCommandFocus())
    XCTAssertTrue(editor.hasMarkedText())
    XCTAssertTrue(panel.firstResponder === editor)
    editor.unmarkText()
    XCTAssertTrue(panel.releaseCommandFocus())
    XCTAssertFalse(panel.firstResponder === editor)
    XCTAssertFalse(panel.isVisible)
  }

  @MainActor func testClickRequestsPanelKeysAndDoesNotDragWindow() {
    _ = NSApplication.shared
    let field = CommandTextField()
    XCTAssertTrue(field.needsPanelToBecomeKey)
    XCTAssertTrue(field.acceptsFirstMouse(for: nil))
    XCTAssertFalse(field.mouseDownCanMoveWindow)
  }

  @MainActor func testOnlyCommittedReturnSubmitsTheCurrentEditor() {
    _ = NSApplication.shared
    var draft = ""
    var count = 0
    let input = CommandField(
      text: Binding(get: { draft }, set: { draft = $0 }), prompt: "", label: "",
      keepFocus: false,
      submit: {
        count += 1
        XCTAssertEqual(draft, "你好")
        draft = ""
      })
    let handler = input.makeCoordinator()
    let field = CommandTextField()
    let editor = NSTextView()
    let enter = #selector(NSResponder.insertNewline(_:))
    editor.setMarkedText(
      "ni", selectedRange: NSRange(location: 2, length: 0),
      replacementRange: NSRange(location: NSNotFound, length: 0))
    XCTAssertTrue(editor.hasMarkedText())
    XCTAssertFalse(handler.control(field, textView: editor, doCommandBy: enter))
    editor.unmarkText()
    editor.string = "你好"
    XCTAssertFalse(
      handler.control(field, textView: editor, doCommandBy: #selector(NSResponder.moveLeft(_:))))
    XCTAssertEqual(count, 0)
    XCTAssertTrue(handler.control(field, textView: editor, doCommandBy: enter))
    XCTAssertEqual(count, 1)
    XCTAssertTrue(draft.isEmpty)
  }

  /// This opt-in check uses the production bar in a separate panel. No bridge,
  /// capture, global input observer or recording. Never print the typed text.
  @MainActor func testPhysicalKeyboard() throws {
    try XCTSkipUnless(ProcessInfo.processInfo.environment["DOPPIO_KEYBOARD_TEST"] == "1")
    _ = NSApplication.shared
    let suite = UUID().uuidString
    let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let model = Companion(
      defaults: defaults,
      readDesktopAccess: {
        DesktopAccess(accessibility: true, screenRecording: true)
      }, capture: IsolatedCapture(), activity: IsolatedActivity(), audio: IsolatedAudio())
    model.status = "Keyboard check · Type a few letters and press Return"
    let app = App(model: model)
    let panel = app.panel
    panel.backgroundColor = .clear
    panel.isOpaque = false
    panel.hidesOnDeactivate = false
    panel.isFloatingPanel = true
    panel.level = .statusBar
    panel.becomesKeyOnlyIfNeeded = true
    panel.isMovableByWindowBackground = true
    panel.contentView = NSHostingView(rootView: Bar(model: model, resize: { _ in }))
    panel.setContentSize(try XCTUnwrap(panel.contentView?.fittingSize))
    panel.center()
    panel.orderFrontRegardless()
    defer { panel.orderOut(nil) }
    let deadline = ContinuousClock.now.advanced(by: .seconds(120))
    while !model.waitingForStart && ContinuousClock.now < deadline {
      if let event = NSApp.nextEvent(
        matching: .any, until: Date(timeIntervalSinceNow: 0.03),
        inMode: .default, dequeue: true)
      {
        NSApp.sendEvent(event)
      }
      NSApp.updateWindows()
    }
    XCTAssertTrue(model.waitingForStart && !model.draft.isEmpty)
    XCTAssertFalse(model.active || model.mic)
  }
}
