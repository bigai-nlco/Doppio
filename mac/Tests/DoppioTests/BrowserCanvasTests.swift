import AppKit
import XCTest

@testable import Doppio

/// All hit tests and event sinks are local. No desktop, AX or browser access.
final class BrowserCanvasTests: XCTestCase {
  private let window = Surface(
    app: Chrome.bundle, pid: 101, id: 7, bounds: CGRect(x: -900, y: 25, width: 801, height: 501))
  private let editor = URL(string: "https://excalidraw.com/")!
  private let other = URL(string: "https://example.org/drawing")!
  private let action: Message = [
    "op": "drag", "x": 0.3, "y": 0.4, "end": ["x": 0.7, "y": 0.6],
  ]
  private let shortcut: Message = ["op": "key", "key": "r", "modifiers": [String]()]
  private typealias Gesture = BrowserCanvas.Gesture

  func testLabelIsBoundToOneLiteralAndAPresetColor() throws {
    let data: Message = ["op": "canvas_text", "x": 0.5, "y": 0.25, "text": "夜空", "color": "blue"]
    let label = try XCTUnwrap(CanvasText(data, on: window))
    XCTAssertEqual(label.swatch, "#1971c2")
    XCTAssertEqual(label.point, CGPoint(x: -500, y: 150))
    XCTAssertNil(Gesture(data, on: window))
    let native = Surface(app: "org.example", pid: 101, id: 7, bounds: window.bounds)
    XCTAssertNil(CanvasText(data, on: native))
    for change: Message in [
      ["op": "key"], ["text": "  "], ["text": "a\nb"], ["x": true], ["y": -1.0],
      ["color": "#ff0000"], ["color": "cyan"], ["x": Double.infinity], ["key": "t"],
      ["text": String(repeating: "a", count: 121)],
    ] {
      XCTAssertNil(CanvasText(data.merging(change) { _, new in new }, on: window))
    }
  }

  func testStrokePickerBindsNamedColorAndReadbackToDistinctRoles() throws {
    let data: Message = [
      "op": "canvas_text", "text": "River", "color": "green", "x": 0.4, "y": 0.6,
    ]
    let label = try XCTUnwrap(CanvasText(data, on: window))
    XCTAssertTrue(
      label.matches(.stroke, role: "AXPopUpButton", labels: ["Stroke", "Show stroke color picker"]))
    XCTAssertFalse(label.matches(.stroke, role: "AXPopUpButton", labels: ["Background"]))
    XCTAssertTrue(
      label.matches(.option, role: "AXButton", labels: ["Green — z", "Green #2f9e44 — z"]))
    XCTAssertFalse(label.matches(.option, role: "AXButton", labels: ["Green #e03131 — z"]))
    XCTAssertFalse(label.matches(.option, role: "AXLink", labels: ["Green #2f9e44 — z"]))
    XCTAssertFalse(label.matches(.option, role: "AXButton", labels: ["#2f9e44"]))
    XCTAssertTrue(label.matches(.value, role: "AXTextField", labels: ["Stroke", "Color"]))
    XCTAssertFalse(label.matches(.value, role: "AXTextArea", labels: ["Stroke", "Color"]))
  }

  func testLabelNeverReplacesOrTypesInAnUnrelatedEditor() {
    func accepts(
      _ role: String = "AXTextArea", secure: Bool = false, length: Int? = 0,
      caret: Int? = 0, x: CGFloat = 25
    ) -> Bool {
      CanvasText.acceptsEditor(
        role: role, secure: secure,
        bounds: CGRect(x: x, y: 12, width: 1, height: 20), at: CGPoint(x: 25, y: 25),
        length: length, caret: caret)
    }
    XCTAssertTrue(accepts())
    XCTAssertFalse(accepts("AXTextField"))
    XCTAssertFalse(accepts(secure: true))
    XCTAssertFalse(accepts(length: 1))
    XCTAssertFalse(accepts(length: nil))
    XCTAssertFalse(accepts(caret: nil))
    XCTAssertFalse(accepts(caret: 2))
    XCTAssertFalse(accepts(x: 200))
  }

  func testOnlyRecognizedUnmodifiedToolKeysOnThePrivateDrawingService() throws {
    for key in ["r", "d", "o", "a", "l", "p"] {
      let gesture = try XCTUnwrap(Gesture(["op": "key", "key": key, "modifiers": []], on: window))
      XCTAssertTrue(gesture.permits(editor))
      XCTAssertFalse(gesture.permits(other))
    }
    for key in ["", "R", "x", "s", "t", "z", "backspace", "delete", "tab", "enter"] {
      XCTAssertNil(Gesture(["op": "key", "key": key, "modifiers": []], on: window))
    }
    XCTAssertNil(Gesture(["op": "key", "key": "r", "modifiers": ["cmd"]], on: window))
    XCTAssertNil(Gesture(["op": "key", "key": "r"], on: window))
    XCTAssertNil(Gesture(["op": "key", "key": "r", "modifiers": [], "text": "A"], on: window))
  }

  func testNoMailSharingCredentialsOrUnknownRoutes() throws {
    let tool = try XCTUnwrap(Gesture(shortcut, on: window))
    let drag = try XCTUnwrap(Gesture(action, on: window))
    XCTAssertTrue(drag.permits(other))
    XCTAssertTrue(drag.permits(editor))
    for entry in [
      "https://mail.google.com/mail/", "https://excalidraw.com/#room=abc",
      "https://excalidraw.com/?session=1", "https://excalidraw.com/room/3",
      "https://example.org/shared/a", "https://example.org/%72oom/42",
      "https://collab.example.org/canvas", "https://example.org/draw#invite",
      "https://user@excalidraw.com/", "http://excalidraw.com/", "file:///private/example",
    ] {
      let url = try XCTUnwrap(URL(string: entry))
      XCTAssertFalse(tool.permits(url), entry)
      XCTAssertFalse(drag.permits(url), entry)
    }
  }

  func testRequiresStructuralCanvasEvidenceAndRejectsPlainImages() {
    func recognized(
      _ role: String, subrole: String? = nil, description: String? = nil,
      classes: [String] = [], page: URL? = nil
    ) -> Bool {
      BrowserCanvas.isCanvas(
        role: role, subrole: subrole, description: description, classes: classes,
        page: page ?? editor)
    }
    XCTAssertTrue(recognized("AXCanvas"))
    XCTAssertTrue(recognized("AXImage", subrole: "AXCanvas", page: other))
    XCTAssertTrue(recognized("AXGroup", description: "Drawing canvas"))
    XCTAssertTrue(recognized("AXImage", classes: ["drawing__canvas", "interactive"]))
    XCTAssertFalse(recognized("AXImage", classes: ["drawing__canvas", "interactive"], page: other))
    XCTAssertFalse(recognized("AXImage", classes: ["drawing__canvas"]))
    XCTAssertFalse(recognized("AXImage", description: "image"))
    XCTAssertFalse(recognized("AXGroup"))
    XCTAssertFalse(recognized("AXLink", description: "canvas"))
    XCTAssertFalse(recognized("AXButton", subrole: "AXCanvas"))
  }

  func testModalEditableAndForeignControlsCannotOwnAPath() {
    func safe(
      _ role: String, subrole: String? = nil, enabled: Bool = true, modal: Bool = false,
      editable: Bool = false
    ) -> Bool {
      BrowserCanvas.inert(
        role: role, subrole: subrole, enabled: enabled, modal: modal, editable: editable)
    }
    XCTAssertTrue(safe("AXWebArea"))
    XCTAssertTrue(safe("AXGroup"))
    XCTAssertFalse(safe("AXGroup", subrole: "AXApplicationDialog"))
    XCTAssertFalse(safe("AXGroup", modal: true))
    XCTAssertFalse(safe("AXGroup", editable: true))
    XCTAssertFalse(safe("AXImage", enabled: false))
    for role in [
      "AXButton", "AXToolbar", "AXSheet", "AXLink", "AXTextField", "AXTextArea", "AXComboBox",
    ] {
      XCTAssertFalse(safe(role))
    }
  }

  func testEveryPointIncludingCenterAndBothEndsMustBelongToTheSameElement() throws {
    let gesture = try XCTUnwrap(Gesture(action, on: window))
    guard case .drag(let path) = gesture else { return XCTFail("Expected a path") }
    XCTAssertEqual(path.first, CGPoint(x: -660, y: 225))
    XCTAssertEqual(path.last, CGPoint(x: -340, y: 325))
    XCTAssertEqual(path[path.count / 2], CGPoint(x: -500, y: 275))
    let canvas = CGRect(x: -792, y: 140, width: 620, height: 350)
    let center = CGPoint(x: canvas.midX, y: canvas.midY)
    for excluded in [center] + path {
      XCTAssertFalse(gesture.ownsPath(in: canvas, window: window.bounds) { $0 != excluded })
    }
    XCTAssertTrue(gesture.ownsPath(in: canvas, window: window.bounds) { _ in true })
    XCTAssertFalse(
      gesture.ownsPath(in: canvas.offsetBy(dx: 200, dy: 0), window: window.bounds) { _ in true })
    XCTAssertFalse(gesture.ownsPath(in: .zero, window: window.bounds) { _ in true })
    for (a, b) in zip(path, path.dropFirst()) {
      XCTAssertLessThanOrEqual(hypot(b.x - a.x, b.y - a.y), 20.00001)
    }
  }

  func testRejectsMalformedDegenerateOrModifiedDrags() {
    var bad = action
    bad["button"] = "right"
    XCTAssertNil(Gesture(bad, on: window))
    for value: Any in [true, "0.5", -1.0, 1.1, Double.nan, Double.infinity] {
      bad = action
      bad["x"] = value
      XCTAssertNil(Gesture(bad, on: window))
    }
    for end: Message in [
      ["x": 0.3, "y": 0.4], ["x": 0.301, "y": 0.4],
      ["x": 0.5, "y": 0.6, "button": "left"], ["x": 0.7, "y": false],
    ] {
      bad = action
      bad["end"] = end
      XCTAssertNil(Gesture(bad, on: window))
    }
    let other = Surface(app: "another.editor", pid: 100, id: 11, bounds: window.bounds)
    XCTAssertNil(Gesture(action, on: other))
  }

  @MainActor func testNoImplicitFallbackFromAnUnverifiedCanvasToReviewedInput() async {
    let review = Review(
      id: "trial", action: action,
      frame: Snapshot(surface: window, digest: Data(), time: 0, seq: 1),
      expires: 10, preview: "", binding: "")
    do {
      _ = try await BrowserCanvas.reviewedDrag(
        review, pointer: AgentPointer(dragInputAvailable: { true }) { _, _ in XCTFail() }
      ) {
        XCTFail("Missing review")
        return false
      }
      XCTFail("Unexpected drag")
    } catch {}
    let automatic = Review(
      id: review.id, action: action, frame: review.frame, expires: 10,
      preview: "Example", binding: "", validation: .scoped)
    do {
      _ = try await BrowserCanvas.reviewedDrag(
        automatic, pointer: AgentPointer(dragInputAvailable: { true }) { _, _ in XCTFail() }
      ) {
        XCTFail("Routine")
        return false
      }
      XCTFail("Unexpected drag")
    } catch {}
  }

  @MainActor func testOneTaggedSessionSequenceWithoutHostPosting() async throws {
    guard case .drag(let path) = Gesture(action, on: window) else {
      return XCTFail("Expected path")
    }
    var events = [CGEvent]()
    let before = HostClock.nowNS
    var verified = [CGPoint]()
    let pointer = AgentPointer(dragInputAvailable: { true }) { event, _ in events.append(event) }
    let posted = try await pointer.drag(
      path, on: window, valid: { true },
      owns: {
        verified.append($0)
        return true
      })
    XCTAssertEqual(verified, [path[0]] + path)
    XCTAssertGreaterThanOrEqual(posted, before)
    XCTAssertEqual(
      events.map(\.type),
      [.mouseMoved, .leftMouseDown] + Array(repeating: .leftMouseDragged, count: path.count - 1)
        + [.leftMouseUp])
    XCTAssertEqual(events.dropFirst().dropLast().map(\.location), path)
    XCTAssertEqual(events.last?.location, path.last)
    XCTAssertTrue(
      events.allSatisfy {
        $0.flags.isEmpty && $0.getIntegerValueField(.eventSourceUserData) == Input.tag
      })
  }

  @MainActor func testRevocationBeforeOrDuringDragNeverMovesPastTheLastValidPoint() async throws {
    guard case .drag(let path) = Gesture(action, on: window) else {
      return XCTFail("Expected path")
    }
    for cutoff in [0, 1, 2, 4] {
      var events = [CGEvent]()
      let pointer = AgentPointer(dragInputAvailable: { true }) { event, _ in events.append(event) }
      do {
        _ = try await pointer.drag(
          path, on: window, valid: { true }, owns: { _ in events.count < cutoff })
        XCTFail("Unexpected drag")
      } catch {}
      XCTAssertFalse(pointer.dragging)
      if cutoff < 2 {
        XCTAssertEqual(events.count, cutoff)
      } else {
        XCTAssertEqual(events.count, cutoff + 1)
        XCTAssertEqual(events.last?.type, .leftMouseUp)
        XCTAssertEqual(events.last?.location, events.dropFirst(cutoff - 1).first?.location)
        XCTAssertEqual(events.filter { $0.type == .leftMouseDown }.count, 1)
      }
    }
  }
}
