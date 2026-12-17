import AppKit
import XCTest

@testable import Doppio

final class EditorShortcutTests: XCTestCase {
  func testLayoutExceptionRequiresNativeLocalProject() {
    let app = "com.adobe.PremierePro.27"
    XCTAssertTrue(EditorShortcut.nativeProject("/tmp/example.prproj *", app: app))
    XCTAssertFalse(EditorShortcut.nativeProject("/tmp/example.prproj", app: Chrome.bundle))
    XCTAssertFalse(EditorShortcut.nativeProject("/tmp/example.prproj.exe", app: app))
    XCTAssertFalse(EditorShortcut.nativeProject("https://example.org/a.prproj", app: app))
    XCTAssertFalse(EditorShortcut.nativeProject("Export", app: app))
  }
  func testScopedEditorKeys() {
    let artwork = "com.adobe.illustrator"
    let timeline = "com.adobe.PremierePro.27"
    func permits(_ app: String, _ key: String, _ modifiers: [String] = []) -> Bool {
      EditorShortcut.supports(["op": "key", "key": key, "modifiers": modifiers], in: app)
    }
    XCTAssertTrue(permits(artwork, "x", ["shift"]))
    XCTAssertTrue(permits(artwork, "y", ["cmd"]))
    XCTAssertTrue(permits(timeline, "x"))
    XCTAssertTrue(permits(timeline, "d"))
    XCTAssertFalse(permits(timeline, "delete", ["shift"]))
    let ripple: Message = ["op": "key", "key": "delete", "modifiers": ["shift"]]
    XCTAssertTrue(EditorShortcut.ripple(ripple, in: timeline))
    XCTAssertFalse(EditorShortcut.ripple(ripple, in: artwork))
    XCTAssertFalse(EditorShortcut.ripple(ripple, in: Chrome.bundle))
    XCTAssertFalse(
      EditorShortcut.ripple(ripple.merging(["extra": true]) { _, y in y }, in: timeline))
    XCTAssertTrue(permits(timeline, "k", ["shift", "cmd"]))
    XCTAssertTrue(permits("com.adobe.PremierePro", "i"))
    XCTAssertFalse(permits(timeline, "x", ["shift"]))
    XCTAssertFalse(permits(artwork, "k", ["cmd"]))
    XCTAssertFalse(permits(timeline, "k", ["cmd", "cmd"]))
    XCTAssertFalse(permits("com.adobe.PremierePro.27.other", "x"))
    XCTAssertFalse(permits(Chrome.bundle, "k", ["cmd", "shift"]))
    for app in [artwork, timeline] {
      for key in ["s", "e", "q", "x", "enter", "delete", "v"] {
        XCTAssertFalse(permits(app, key, ["cmd"]))
      }
      XCTAssertFalse(
        EditorShortcut.supports(["op": "type", "key": "x", "modifiers": ["shift"]], in: app))
    }
  }

  func testPremiereFocusAndProjectBinding() throws {
    let path = try XCTUnwrap(PremiereWorkspace.projectURL("/tmp/Project one.prproj *"))
    XCTAssertEqual(path, PremiereWorkspace.projectURL("file:///tmp/Project%20one.prproj"))
    XCTAssertNil(PremiereWorkspace.projectURL("file://remote/project.prproj"))
    XCTAssertTrue(PremiereWorkspace.allowsFocus("AXApplication", secure: false, editing: false))
    XCTAssertFalse(PremiereWorkspace.allowsFocus(nil, secure: false, editing: false))
    XCTAssertTrue(PremiereWorkspace.allowsFocus(nil, secure: false, editing: false, panel: true))
    for role in ["AXTextField", "AXTextArea", "AXComboBox", "AXMenuItem", "AXSheet"] {
      XCTAssertFalse(
        PremiereWorkspace.allowsFocus(role, secure: false, editing: false, panel: true))
    }
    XCTAssertFalse(PremiereWorkspace.allowsFocus("AXUnknown", secure: false, editing: true))
    XCTAssertFalse(PremiereWorkspace.allowsFocus(nil, secure: true, editing: false))
    for role in ["AXTextField", "AXTextArea", "AXButton", "AXMenu", "AXComboBox"] {
      XCTAssertFalse(PremiereWorkspace.allowsFocus(role, secure: false, editing: false))
    }
    func editor(_ id: UInt32 = 12, project: URL? = nil, linked: Bool = true) -> PremiereWorkspace {
      let surface = Surface(app: "com.adobe.PremierePro.27", pid: 100, id: id, bounds: .zero)
      return PremiereWorkspace(surface: surface, project: project ?? path, linkedSelection: linked)
    }
    let selected = editor()
    XCTAssertTrue(selected.canRipple(after: selected, verified: true))
    XCTAssertFalse(selected.canRipple(after: selected, verified: false))
    XCTAssertFalse(selected.canRipple(after: nil, verified: true))
    XCTAssertFalse(editor(13).canRipple(after: selected, verified: true))
    XCTAssertFalse(
      editor(project: URL(fileURLWithPath: "/tmp/other.prproj"))
        .canRipple(after: selected, verified: true))
    XCTAssertFalse(editor(linked: false).canRipple(after: selected, verified: true))
  }

  func testProxyRequiresIndependentPanelProofAndNoVisibleOwner() {
    func proxy(
      _ panel: Bool = true, member: Bool = false, visible: Bool = false,
      attached: Bool = false, secure: Bool = false, modal: Bool = false
    ) -> Bool {
      PremiereWorkspace.detachedProxy(
        panel: panel, member: member, visible: visible,
        attached: attached, secure: secure, modal: modal)
    }
    XCTAssertTrue(proxy())
    XCTAssertTrue(proxy(attached: true))
    XCTAssertFalse(proxy(false))
    XCTAssertFalse(proxy(member: true))
    XCTAssertFalse(proxy(visible: true, attached: true))
    XCTAssertFalse(proxy(secure: true))
    XCTAssertFalse(proxy(modal: true))
  }

  func testOnlyAnActualCoveringEditorWindowBlocksTheNamedProject() {
    let win = Surface(
      app: "com.adobe.PremierePro.27", pid: 123, id: 42,
      bounds: CGRect(x: 80, y: 60, width: 1024, height: 768))
    let project: Message = [kCGWindowNumber as String: win.id]
    func box(_ alpha: Double, pid: pid_t = 123) -> Message {
      [
        kCGWindowOwnerPID as String: pid, kCGWindowNumber as String: CGWindowID(77),
        kCGWindowBounds as String: ["X": 120.0, "Y": 160.0, "Width": 600.0, "Height": 300.0],
        kCGWindowAlpha as String: alpha,
      ]
    }
    XCTAssertFalse(PremiereWorkspace.obscured(win, rows: [project, box(1)]))
    XCTAssertFalse(PremiereWorkspace.obscured(win, rows: [box(0), project]))
    XCTAssertFalse(PremiereWorkspace.obscured(win, rows: [box(1, pid: 444), project]))
    XCTAssertTrue(PremiereWorkspace.obscured(win, rows: [box(1), project]))
    XCTAssertTrue(PremiereWorkspace.obscured(win, rows: []))
  }

  func testTimelineFocusRequiresPanelBorderAndTrackTargetTogether() {
    let w = 560
    let h = 370
    func sample(_ bounds: CGRect, header: Bool, closed: Bool) -> Bool {
      var bytes = [UInt8](repeating: 25, count: w * h * 4)
      let left = Int(bounds.minX)
      let right = Int(bounds.maxX)
      let top = Int(bounds.minY)
      let bottom = Int(bounds.maxY)
      for y in top...bottom {
        for x in left...right {
          let i = (y * w + x) * 4
          if x == left || y == top || y == bottom || (closed && x == right) {
            bytes[i] = 60
            bytes[i + 1] = 100
            bytes[i + 2] = 175
          } else if header && (left + 18...left + 36).contains(x)
            && (top + 45...top + 76).contains(y)
          {
            bytes[i] = 40
            bytes[i + 1] = 90
            bytes[i + 2] = 200
          }
        }
      }
      return bytes.withUnsafeBufferPointer { PremierePanel.timeline($0, width: w, height: h) }
    }
    for rect in [
      CGRect(x: 2, y: 3, width: 246, height: 108),
      CGRect(x: 191, y: 180, width: 330, height: 188),
    ] {
      XCTAssertTrue(sample(rect, header: true, closed: true))
      XCTAssertFalse(sample(rect, header: true, closed: false))
      XCTAssertFalse(sample(rect, header: false, closed: true))
    }
    XCTAssertFalse(PremierePanel.timeline(Data()))
  }

  func testNoShortcutsInADialogOrFocusedTextField() {
    func allowed(_ focus: String?, modal: Bool = false, kind: String = "AXStandardWindow") -> Bool {
      EditorShortcut.canvas(role: "AXWindow", subrole: kind, modal: modal, focus: focus)
    }
    XCTAssertTrue(allowed("AXWindow"))
    XCTAssertTrue(
      EditorShortcut.canvas(role: "AXLayoutArea", subrole: nil, modal: false, focus: nil))
    XCTAssertFalse(allowed(nil))
    XCTAssertFalse(allowed("AXWindow", modal: true))
    XCTAssertFalse(allowed("AXWindow", kind: "AXDialog"))
    for role in ["AXTextArea", "AXTextField", "AXComboBox", "AXMenuItem", "AXButton"] {
      XCTAssertFalse(allowed(role))
    }
  }
}
