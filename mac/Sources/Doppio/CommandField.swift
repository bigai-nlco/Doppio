import AppKit
import Combine
import SwiftUI

/// The task app stays frontmost. Only an explicit click in the command field
/// requests keyboard focus for the nonactivating panel.
final class CommandTextField: NSTextField {
  private var keyChanges: AnyCancellable?
  override var needsPanelToBecomeKey: Bool { true }
  override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
  override var mouseDownCanMoveWindow: Bool { false }

  override func mouseDown(with event: NSEvent) {
    guard let window else { return }
    window.makeKeyAndOrderFront(nil)
    if currentEditor() == nil { window.makeFirstResponder(self) }
    super.mouseDown(with: event)
    updateFocus()
  }

  override func viewDidMoveToWindow() {
    super.viewDidMoveToWindow()
    keyChanges = nil
    if let window {
      let center = NotificationCenter.default
      keyChanges = center.publisher(for: NSWindow.didBecomeKeyNotification, object: window)
        .merge(with: center.publisher(for: NSWindow.didResignKeyNotification, object: window))
        .sink { [weak self] _ in self?.updateFocus() }
    }
    updateFocus()
  }

  override func textDidEndEditing(_ notification: Notification) {
    super.textDidEndEditing(notification)
    focusRingType = .none
  }

  /// An AX focused flag alone doesn't tell the user where keystrokes go.
  private func updateFocus() {
    let focused =
      window?.isKeyWindow == true && currentEditor() != nil
      && window?.firstResponder === currentEditor()
    let desired: NSFocusRingType = focused ? .exterior : .none
    if focusRingType != desired { focusRingType = desired }
  }

  override var intrinsicContentSize: NSSize {
    NSSize(width: NSView.noIntrinsicMetric, height: super.intrinsicContentSize.height)
  }

  func display(_ value: String) {
    // Levels, receipts and other SwiftUI updates can arrive during selection,
    // dictation or a multi-keystroke input method. Never restart the editor.
    let editor = currentEditor() as? NSTextView
    guard editor?.hasMarkedText() != true, (editor?.string ?? stringValue) != value else { return }
    stringValue = value
    if let editor, editor.string != value {
      editor.string = value
      editor.setSelectedRange(NSRange(location: value.utf16.count, length: 0))
    }
  }
}

struct CommandField: NSViewRepresentable {
  @Binding var text: String
  let prompt: String
  let label: String
  let keepFocus: Bool
  let submit: () -> Void

  func makeCoordinator() -> Coordinator { Coordinator(self) }

  func makeNSView(context: Context) -> CommandTextField {
    let field = CommandTextField()
    field.isBordered = false
    field.drawsBackground = false
    field.isEditable = true
    field.isSelectable = true
    field.usesSingleLineMode = true
    field.cell?.isScrollable = true
    field.focusRingType = .none
    field.font = .systemFont(ofSize: 14)
    field.textColor = .white
    field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    field.delegate = context.coordinator
    return field
  }

  func updateNSView(_ field: CommandTextField, context: Context) {
    context.coordinator.input = self
    field.setAccessibilityLabel(label)
    if field.placeholderString != prompt {
      field.placeholderAttributedString = NSAttributedString(
        string: prompt, attributes: [.foregroundColor: NSColor.white.withAlphaComponent(0.96)])
    }
    field.display(text)
  }

  @MainActor final class Coordinator: NSObject, NSTextFieldDelegate {
    var input: CommandField
    init(_ input: CommandField) { self.input = input }

    func controlTextDidBeginEditing(_ note: Notification) {
      let field = note.object as? CommandTextField
      (field?.currentEditor() as? NSTextView)?.insertionPointColor = .white
    }

    func controlTextDidChange(_ note: Notification) {
      guard let field = note.object as? CommandTextField else { return }
      input.text = field.currentEditor()?.string ?? field.stringValue
    }

    func control(
      _ control: NSControl, textView: NSTextView, doCommandBy selector: Selector
    ) -> Bool {
      guard selector == #selector(NSResponder.insertNewline(_:)), !textView.hasMarkedText()
      else { return false }
      input.text = textView.string
      input.submit()
      (control as? CommandTextField)?.display(input.text)
      if !input.keepFocus && input.text.isEmpty && control.window?.isKeyWindow == true {
        control.window?.makeFirstResponder(nil)
        // Giving up the field editor alone can leave a nonactivating panel
        // key, even though the task application is frontmost.
        control.window?.resignKey()
      }
      return true
    }
  }
}
