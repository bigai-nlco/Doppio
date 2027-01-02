import AppKit
import XCTest

@testable import Doppio

@MainActor private final class PointerActivity: ActivityMonitoring {
  var input: ((NSEvent, Bool) -> Void)?
  var available: Bool { input != nil }
  func start(_ input: @escaping (NSEvent, Bool) -> Void) { self.input = input }
  func stop() { input = nil }
}

final class AgentPointerTests: XCTestCase {
  private let target = Surface(
    app: "dev.fixture", pid: 119, id: 37, bounds: CGRect(x: -200, y: 45, width: 401, height: 301))
  private let point = CGPoint(x: -40, y: 206)

  @MainActor func testSecureInputIsRecheckedForEveryPost() {
    let blocked = AgentPointer(secureInput: { true }, send: { _, _ in XCTFail("protected input") })
    XCTAssertThrowsError(
      try blocked.perform(.click, at: point, on: target, valid: { true }, ownsPoint: { true }))
    var secure = false
    var posted = 0
    let changed = AgentPointer(
      secureInput: { secure },
      send: { _, _ in
        posted += 1
        secure = true
      })
    XCTAssertThrowsError(
      try changed.perform(.click, at: point, on: target, valid: { true }, ownsPoint: { true }))
    XCTAssertEqual(posted, 1)
  }

  @MainActor func testReleaseAfterLossOfAuthorityBetweenClicks() throws {
    var posted = [CGEventType]()
    let pointer = AgentPointer(
      secureInput: { posted.contains(.leftMouseDown) },
      send: { event, _ in posted.append(event.type) })
    XCTAssertThrowsError(
      try pointer.perform(.doubleClick, at: point, on: target, valid: { true }, ownsPoint: { true })
    )
    XCTAssertEqual(posted, [.mouseMoved, .leftMouseDown, .leftMouseUp])
  }

  @MainActor func testSeparatePointerAndExactRecipientForEveryGesture() throws {
    var events = [CGEvent]()
    var recipients = [pid_t]()
    let pointer = AgentPointer(
      secureInput: { false },
      send: { event, pid in
        events.append(event)
        recipients.append(pid)
      })
    var changes = [PointerFeedback?]()
    pointer.draw = { changes.append($0) }
    for (gesture, types): (AgentPointer.Gesture, [CGEventType]) in [
      (.hover, [.mouseMoved]),
      (.click, [.mouseMoved, .leftMouseDown, .leftMouseUp]),
      (.rightClick, [.mouseMoved, .rightMouseDown, .rightMouseUp]),
      (.optionClick, [.mouseMoved, .leftMouseDown, .leftMouseUp]),
      (.doubleClick, [.mouseMoved, .leftMouseDown, .leftMouseUp, .leftMouseDown, .leftMouseUp]),
      (.scroll(-7), [.scrollWheel]), (.scroll(2), [.scrollWheel]),
    ] {
      events.removeAll()
      let x = CGPoint(x: point.x + CGFloat(changes.count) * 4, y: point.y)
      let before = pointer.last?.point
      _ = try pointer.perform(gesture, at: x, on: target, valid: { true }) { true }
      XCTAssertEqual(events.map(\.type), types)
      XCTAssertEqual(pointer.last?.origin, before ?? x)
      XCTAssertEqual(pointer.last?.gesture, gesture)
      XCTAssertEqual(pointer.last?.point, x)
      for event in events {
        XCTAssertEqual(event.location, x)
        XCTAssertTrue(Input.isOwn(event))
        let appEvent = try XCTUnwrap(NSEvent(cgEvent: event))
        XCTAssertEqual(appEvent.windowNumber, Int(target.id))
        if case .scroll(let lines) = gesture {
          XCTAssertEqual(appEvent.scrollingDeltaY, CGFloat(lines))
        } else {
          XCTAssertEqual(
            event.getIntegerValueField(.mouseEventWindowUnderMousePointer), Int64(target.id))
          XCTAssertEqual(
            event.getIntegerValueField(.mouseEventWindowUnderMousePointerThatCanHandleThisEvent),
            Int64(target.id))
        }
        if gesture == .rightClick && event.type != .mouseMoved {
          XCTAssertEqual(appEvent.buttonNumber, 1)
        }
        XCTAssertEqual(
          event.flags.contains(.maskAlternate), gesture == .optionClick && event.type != .mouseMoved
        )
      }
    }
    XCTAssertEqual(Set(recipients), [target.pid])
    XCTAssertEqual(changes.count, 7)
    pointer.observe(target)
    XCTAssertNotNil(pointer.last)
    pointer.observe(
      Surface(app: target.app, pid: target.pid, id: target.id + 1, bounds: target.bounds))
    XCTAssertNil(pointer.last)
    XCTAssertNil(changes[7])
  }

  @MainActor func testNoEffectOnChangedWindowObstructionOrMissingSurface() throws {
    let pointer = AgentPointer(secureInput: { false }, send: { _, _ in XCTFail("Unbound event") })
    pointer.draw = { _ in XCTFail("Unsent feedback") }
    var calls = 0
    XCTAssertThrowsError(
      try pointer.perform(
        .click, at: point, on: target,
        valid: {
          calls += 1
          return calls == 1
        }
      ) { true })
    XCTAssertEqual(calls, 2)
    XCTAssertThrowsError(
      try pointer.perform(.hover, at: point, on: target, valid: { true }) { false })
    XCTAssertThrowsError(
      try pointer.perform(.click, at: CGPoint(x: 400, y: 500), on: target, valid: { true }) { true }
    )
    let desk = Surface(app: "doppio.desktop", pid: 0, id: 0, bounds: .zero)
    XCTAssertThrowsError(try pointer.perform(.click, at: point, on: desk, valid: { true }) { true })
    XCTAssertNil(pointer.last)
  }

  @MainActor func testMalformedGesturesCannotClickOrBypassDoubleClickResolution() throws {
    let pointer = AgentPointer(
      secureInput: { false }, send: { _, _ in XCTFail("Unexpected input") })
    for action: Message in [
      ["op": "hover", "button": "left"], ["op": "hover", "lines": 2],
      ["op": "click", "button": "double"],
      ["op": "click", "button": "unknown"], ["op": "drag"], ["op": "scroll", "lines": 0],
      ["op": "scroll", "lines": true], ["op": "scroll", "lines": Int.max], ["op": "move"],
    ] {
      var data = action
      data["x"] = 0.5
      data["y"] = 0.6
      XCTAssertNil(AgentPointer.gesture(data))
      XCTAssertThrowsError(try pointer.perform(data, on: target, valid: { true }))
    }
    for x: Any in [true, -0.01, Double.infinity, Double.nan, 1.01] {
      XCTAssertNil(AgentPointer.point(["x": x, "y": 0.5], on: target))
    }
  }

  @MainActor func testCancellationDuringDragReleasesOnceAndClearsFeedback() async throws {
    var events = [CGEvent]()
    let pointer = AgentPointer(dragInputAvailable: { true }) { event, _ in
      events.append(event)
      if event.type == .leftMouseDragged { withUnsafeCurrentTask { $0?.cancel() } }
    }
    let path = try XCTUnwrap(
      AgentPointer.path(
        [
          "op": "drag", "x": 0.1, "y": 0.2, "end": ["x": 0.7, "y": 0.8],
        ], on: target))
    let task = Task { @MainActor in
      do {
        _ = try await pointer.drag(path, on: target, valid: { true }) { _ in true }
        XCTFail("Cancelled drag completed")
      } catch { XCTAssertTrue(Task.isCancelled) }
    }
    await task.value
    XCTAssertFalse(pointer.dragging)
    XCTAssertEqual(
      events.map(\.type), [.mouseMoved, .leftMouseDown, .leftMouseDragged, .leftMouseUp])
    XCTAssertEqual(events.last?.location, path[1])
    pointer.reset()
    XCTAssertNil(pointer.last)
  }

  @MainActor func testPhysicalButtonOrModifierStopsDragAtItsLastApprovedPoint() async throws {
    var events = [CGEvent]()
    let pointer = AgentPointer(dragInputAvailable: { events.count < 4 }) { event, _ in
      events.append(event)
    }
    let path = try XCTUnwrap(
      AgentPointer.path(
        [
          "op": "drag", "x": 0.2, "y": 0.3, "end": ["x": 0.9, "y": 0.7],
        ], on: target))
    do {
      _ = try await pointer.drag(path, on: target, valid: { true }) { _ in true }
      XCTFail("Continued during user input")
    } catch { XCTAssertEqual((error as? Failure)?.message, "Drag interrupted") }
    XCTAssertEqual(
      events.map(\.type),
      [.mouseMoved, .leftMouseDown, .leftMouseDragged, .leftMouseDragged, .leftMouseUp])
    XCTAssertEqual(events.last?.location, path[2])
    XCTAssertFalse(pointer.dragging)
  }

  @MainActor func testOnlyOurLaunchAndProcessAreExemptFromTakeover() throws {
    let activity = PointerActivity()
    let model = Companion(capture: IsolatedCapture(), activity: activity, audio: IsolatedAudio())
    model.monitor()
    model.active = true
    model.busy = true
    let own = try AgentPointer.events(for: .click, at: point, on: target)[1]
    XCTAssertTrue(Input.isOwn(own))
    activity.input?(try XCTUnwrap(NSEvent(cgEvent: own)), false)
    XCTAssertTrue(model.busy)
    let move = try XCTUnwrap(
      CGEvent(
        mouseEventSource: nil, mouseType: .mouseMoved,
        mouseCursorPosition: point, mouseButton: .left))
    XCTAssertFalse(Input.isOwn(move))
    activity.input?(try XCTUnwrap(NSEvent(cgEvent: move)), false)
    XCTAssertTrue(model.busy)
    let human = try XCTUnwrap(
      CGEvent(
        mouseEventSource: nil, mouseType: .leftMouseDown,
        mouseCursorPosition: point, mouseButton: .left))
    XCTAssertFalse(Input.isOwn(human))
    activity.input?(try XCTUnwrap(NSEvent(cgEvent: human)), false)
    XCTAssertFalse(model.busy)
    let foreign = try XCTUnwrap(own.copy())
    foreign.setIntegerValueField(.eventSourceUnixProcessID, value: Int64(getpid()) + 1)
    XCTAssertFalse(Input.isOwn(foreign))
    XCTAssertFalse(Input.isOwn(nil))
  }
}
