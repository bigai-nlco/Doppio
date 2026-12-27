import AppKit
import XCTest
import os

@testable import Doppio

/// Each wait advances local time without depending on runner scheduling.
/// A late wake can be reproduced at an exact deadline.
private struct EditorTestClock: Clock {
  private let time = OSAllocatedUnfairLock(initialState: ContinuousClock.now)
  let wakeDelay: Duration
  let minimumResolution = Duration.nanoseconds(1)
  var now: ContinuousClock.Instant { time.withLock { $0 } }

  init(wakeDelay: Duration = .zero) {
    self.wakeDelay = wakeDelay
  }

  func sleep(until deadline: ContinuousClock.Instant, tolerance: Duration?) async throws {
    try Task.checkCancellation()
    time.withLock { $0 = max($0, deadline.advanced(by: wakeDelay)) }
  }
}

/// A disposable rich-text document. No windows, event posting or pasteboard.
private final class LocalDocument: RangeEditor {
  let content = NSMutableAttributedString(string: "🌙 Orbit draft", attributes: [.underlineStyle: 0])
  private var range: NSRange? = NSRange(location: 0, length: 0)
  var lag = 0
  var selection: NSRange? {
    get {
      if lag > 0 && range?.length != 0 {
        lag -= 1
        return nil
      }
      return range
    }
    set { range = newValue }
  }
  var selections = 0
  var selectionOffset = 0
  var focused = true
  var acknowledge = true
  var postedReadbacks: [Bool?] = []
  var posts = 0
  func current(_ span: FieldRevision.Span) -> Bool {
    focused && span.matches((content.string as NSString).substring(with: span.range))
  }
  func read(_ style: ExactText.Style, span: FieldRevision.Span) -> Bool? {
    if posts > 0, !postedReadbacks.isEmpty { return postedReadbacks.removeFirst() }
    return style.state(content.attributedSubstring(from: span.range))
  }
  func select(_ span: FieldRevision.Span, valid: () -> Bool) throws -> UInt64 {
    guard valid() else { throw Failure("Revoked") }
    selections += 1
    selection = NSRange(location: span.range.location + selectionOffset, length: span.range.length)
    return 12
  }
  func post(_ style: ExactText.Style) throws -> UInt64 {
    posts += 1
    if acknowledge, let selection {
      content.addAttribute(.underlineStyle, value: style.enabled ? 1 : 0, range: selection)
    }
    return 34
  }
}

/// Exercise the production selection and style state machine on an actual
/// AppKit document without injecting system-wide key or pointer events.
@MainActor private final class TextViewDocument: @preconcurrency RangeEditor {
  let view = NSTextView(frame: NSRect(x: 0, y: 0, width: 720, height: 155))
  var selections = 0
  var posts = 0
  var selection: NSRange? { view.accessibilitySelectedTextRange() }
  func current(_ span: FieldRevision.Span) -> Bool {
    guard let text = view.accessibilityAttributedString(for: span.range) else { return false }
    return span.matches(text.string)
  }
  func read(_ style: ExactText.Style, span: FieldRevision.Span) -> Bool? {
    guard let text = view.accessibilityAttributedString(for: span.range) else { return nil }
    return style.readback(
      span, text: text, richText: { self.view.accessibilityRTF(for: span.range) }, indicator: nil)
  }
  func select(_ span: FieldRevision.Span, valid: () -> Bool) throws -> UInt64 {
    guard valid() else { throw Failure("Revoked") }
    selections += 1
    view.setAccessibilitySelectedTextRange(span.range)
    return HostClock.nowNS
  }
  func post(_ style: ExactText.Style) throws -> UInt64 {
    posts += 1
    view.underline(nil)
    return HostClock.nowNS
  }
}

final class ExactTextTests: XCTestCase {
  private let clock = EditorTestClock()
  let styleData: Message = ["op": "style_text", "style": "underline", "enabled": true]
  let span = FieldRevision.Span(start: 3, text: "Orbit")!

  func testShortEditorWithoutVisibleRangeNeedsWholeDocumentGeometryAndOwner() throws {
    let field = CGRect(x: 14, y: 22, width: 230, height: 120)
    let window = CGRect(x: 0, y: 0, width: 250, height: 128)
    let line = CGRect(x: 20, y: 26, width: 170, height: 20)
    func inferred(_ count: Int?, _ box: CGRect?, owned: Bool = true) -> NSRange? {
      EditorText.boundedRange(
        total: count, field: field, window: window,
        bounds: { range in
          XCTAssertEqual(range, NSRange(location: 0, length: 8))
          return box
        }, owns: { _ in owned })
    }
    XCTAssertEqual(inferred(8, line), NSRange(location: 0, length: 8))
    XCTAssertNil(inferred(8, line, owned: false))
    XCTAssertNil(inferred(8, line.offsetBy(dx: -10, dy: 0)))
    XCTAssertNil(inferred(8, line.offsetBy(dx: 0, dy: 92)))
    XCTAssertNil(inferred(8, .zero))
    XCTAssertNil(inferred(8, nil))
    for size in [nil, 0, 2001, Int.max] { XCTAssertNil(inferred(size, line)) }
  }

  func testBoundedRangeSourcesNeverReadHiddenValuesOrSplitGraphemes() throws {
    let value = "🌙 Orbit e\u{301}"
    let whole = NSRange(location: 0, length: value.utf16.count)
    var reads = 0
    func read(_ range: NSRange, visible: NSRange?, total: Int? = nil) -> String? {
      EditorText.read(
        range, total: total ?? whole.length, visible: visible,
        plain: { nil }, attributed: { nil },
        value: {
          reads += 1
          return value
        })
    }
    XCTAssertEqual(read(span.range, visible: whole), "Orbit")
    XCTAssertNil(read(span.range, visible: span.range))
    XCTAssertNil(read(span.range, visible: nil))
    XCTAssertNil(read(span.range, visible: whole, total: 2001))
    XCTAssertNil(read(NSRange(location: Int.max, length: 2), visible: whole))
    XCTAssertEqual(reads, 1)
    XCTAssertNil(read(NSRange(location: 0, length: 1), visible: whole))
    XCTAssertNil(read(NSRange(location: 9, length: 1), visible: whole))
    XCTAssertNil(read(span.range, visible: NSRange(location: 0, length: 23), total: 23))
    XCTAssertEqual(
      EditorText.read(
        span.range, total: nil, visible: nil,
        plain: { nil }, attributed: { NSAttributedString(string: "Orbit") },
        value: {
          XCTFail()
          return nil
        }), "Orbit")
    XCTAssertNil(
      EditorText.read(
        span.range, total: 100, visible: nil,
        plain: { "stale!" },
        attributed: {
          XCTFail()
          return nil
        },
        value: {
          XCTFail()
          return nil
        }))
  }

  func testDirectSelectionRequiresVisibleRangeOrAnOwnedGlyph() {
    let field = CGRect(x: 10, y: 20, width: 300, height: 100)
    let window = CGRect(x: 0, y: 0, width: 400, height: 300)
    let visible = NSRange(location: 0, length: 14)
    func permitted(
      _ range: NSRange?, _ box: CGRect? = nil, writable: Bool = true,
      selected: Bool = false, owned: Bool = true
    ) -> Bool {
      EditorText.visible(
        span.range, in: range, glyph: box, field: field, window: window,
        direct: writable || selected, owns: { _ in owned })
    }
    XCTAssertTrue(permitted(visible))
    XCTAssertTrue(permitted(visible, writable: false, selected: true))
    XCTAssertFalse(permitted(visible, writable: false))
    XCTAssertFalse(permitted(visible, owned: false))
    XCTAssertFalse(permitted(nil))
    XCTAssertFalse(permitted(NSRange(location: 4, length: 9)))
    XCTAssertFalse(permitted(visible, CGRect(x: -40, y: 0, width: 22, height: 18)))
    XCTAssertTrue(permitted(nil, CGRect(x: 18, y: 26, width: 22, height: 18), writable: false))
  }

  func testFragmentProofChecksBothHalvesAtGraphemeBoundaries() {
    let text = "🌙e\u{301}世界"
    let range = NSRange(location: 9, length: text.utf16.count)
    let field = CGRect(x: 0, y: 0, width: 180, height: 60)
    let first = CGRect(x: 80, y: 0, width: 40, height: 20)
    let second = CGRect(x: 10, y: 30, width: 40, height: 20)
    func verify(_ last: CGRect?, owner: Bool = true) -> Bool {
      EditorText.visibleFragments(
        range, text: text, field: field, window: field,
        bounds: { part in
          if part.location == 9 {
            XCTAssertEqual(part.length, 4)
            return first
          }
          XCTAssertEqual(part, NSRange(location: 13, length: 2))
          return last
        }, owns: { first.contains($0) || owner })
    }
    XCTAssertTrue(verify(second))
    XCTAssertFalse(verify(nil))
    XCTAssertFalse(verify(second, owner: false))
    XCTAssertFalse(verify(second.offsetBy(dx: -20, dy: 0)))
    XCTAssertFalse(verify(.zero))
  }

  func testPreselectionMustHaveExactRangeBytesAndNoConflictingEvidence() {
    XCTAssertTrue(EditorText.matches(span, read: nil, selected: span.range, selectedText: "Orbit"))
    XCTAssertFalse(EditorText.matches(span, read: nil, selected: spanZero, selectedText: "Orbit"))
    XCTAssertFalse(
      EditorText.matches(span, read: "orbit", selected: span.range, selectedText: "Orbit"))
    XCTAssertFalse(
      EditorText.matches(span, read: "Orbit", selected: span.range, selectedText: "Orbits"))
    XCTAssertFalse(EditorText.matches(span, read: nil, selected: span.range, selectedText: nil))
  }

  func testLocalTextCropPreservesScaleOrientationAndNegativeDisplayOrigin() throws {
    let window = CGRect(x: -800, y: 50, width: 800, height: 600)
    let crop = try XCTUnwrap(
      VisibleText.Crop(
        field: CGRect(x: -700, y: 150, width: 400, height: 200),
        window: window, width: 1200, height: 900))
    XCTAssertEqual(crop.pixels, CGRect(x: 150, y: 150, width: 600, height: 300))
    XCTAssertEqual(
      crop.center(CGRect(x: 0.2, y: 0.7, width: 0.1, height: 0.1)), CGPoint(x: -600, y: 200))
    XCTAssertNil(crop.center(CGRect(x: -0.1, y: 0, width: 0.5, height: 0.5)))
    XCTAssertNil(VisibleText.Crop(field: window, window: window, width: 4096, height: 2048))
  }

  func testBoundedVisibleMatchUsesUTF16AndExactWords() throws {
    let text = "🌙 Orbiting Orbit."
    XCTAssertEqual(
      try ExactText.unique("Orbit", visible: text, start: 5, total: 30),
      NSRange(location: 17, length: 5))
    XCTAssertEqual(try ExactText.unique("月光", visible: "看月光。", start: 0, total: 4).location, 1)
    XCTAssertEqual(try ExactText.unique("हवा", visible: "हवा!", start: 0, total: 4).length, 3)
    for visible in [
      "Orbit Orbit", "Orbits", "orbit", "βOrbit", "Orbit_2", "Only",
      String(repeating: " ", count: 2001) + "Orbit",
    ] {
      XCTAssertThrowsError(
        try ExactText.unique("Orbit", visible: visible, start: 0, total: visible.utf16.count))
    }
    XCTAssertThrowsError(try ExactText.unique("Orbit", visible: "Orbit", start: 4, total: 9))
    XCTAssertThrowsError(try ExactText.unique("é", visible: "e\u{301}", start: 0, total: 2))
    XCTAssertThrowsError(try ExactText.unique("👩", visible: "👩‍💻", start: 0, total: 5))
    XCTAssertThrowsError(try ExactText.unique("\u{301}", visible: "e\u{301}", start: 0, total: 2))
    XCTAssertThrowsError(
      try ExactText.unique("Orbit", visible: "Orbit", start: Int.max, total: Int.max))
  }

  private func row(_ id: Int, _ status: TaskRow.Status, parent: Int? = nil) -> TaskRow {
    TaskRow(
      id: id, title: "Screen label", status: status, steps: 0, proposals: 0, receipt: .none,
      parent: parent, bookmark: nil, handoff: false, resumable: status == .paused, progress: [])
  }

  func testAnswerAndDetailContinueOnlyTheIdentifiedLiveTask() throws {
    let active = [row(1, .running)]
    let waiting = [row(1, .waiting)]
    let selection: Message = ["op": "select_text", "text": "Heading", "then": NSNull()]
    for previous in [waiting, active] {
      for answer in ["Left", "/detail Left"] {
        var requests = TaskRequests()
        requests.update(active, previous: [], turn: 1, submitted: "Underline Heading")
        requests.update(previous, previous: active, turn: 2, submitted: nil)
        for id: Int? in [nil, 2] {
          var invalid = requests
          invalid.update(active, previous: previous, turn: 3, submitted: answer, resumedID: id)
          XCTAssertThrowsError(
            try ExactText.literal(selection, request: invalid.resolve(answer, turn: 3)))
        }
        requests.update(active, previous: previous, turn: 3, submitted: answer, resumedID: 1)
        requests.update(active, previous: active, turn: 3, submitted: answer)
        let bound = requests.resolve(answer, turn: 3)
        XCTAssertEqual(try ExactText.literal(selection, request: bound), "Heading")
        XCTAssertNotEqual(requests.resolve("Right", turn: 3), bound)
        XCTAssertNotEqual(requests.resolve(answer, turn: 4), bound)
      }
    }
  }

  func testPriorLiteralRequiresReviewedRunningTaskAndMatchingTurn() throws {
    var requests = TaskRequests()
    let active = [row(1, .running)]
    let paused = [row(1, .paused)]
    let revise = "/revise Make it bold instead"
    requests.update(active, previous: [], turn: 1, submitted: "Underline Summary")
    requests.update(paused, previous: active, turn: 2, submitted: nil)
    requests.update(paused, previous: paused, turn: 3, submitted: revise, revised: 1)
    XCTAssertEqual(requests.resolve(revise, turn: 3, literalTask: 1, literal: "Summary"), "")
    requests.update(active, previous: paused, turn: 3, submitted: revise)
    XCTAssertEqual(
      requests.resolve(revise, turn: 3, literalTask: 1, literal: "Summary"), "Underline Summary")
    XCTAssertEqual(requests.resolve(revise, turn: 4, literalTask: 1, literal: "Summary"), "")
    XCTAssertEqual(requests.resolve(revise, turn: 3, literalTask: 2, literal: "Summary"), "")
    XCTAssertEqual(requests.resolve("Other", turn: 3, literalTask: 1, literal: "Summary"), "")
    XCTAssertEqual(requests.resolve(revise, turn: 3, literalTask: 1, literal: "Screen label"), "")
    requests.suspend()
    XCTAssertEqual(requests.resolve(revise, turn: 3, literalTask: 1, literal: "Summary"), "")
    requests.update(paused, previous: [], turn: 4, submitted: nil)
    requests.update(active, previous: paused, turn: 5, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 5), "Make it bold instead")
    XCTAssertEqual(
      requests.resolve("/resume 1", turn: 5, literalTask: 1, literal: "Summary"), "Underline Summary")
    requests.update([], previous: active, turn: 6, submitted: nil)
    requests.update(paused, previous: [], turn: 7, submitted: nil)
    requests.update(active, previous: paused, turn: 8, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 8, literalTask: 1, literal: "Summary"), "")
  }

  func testSessionPauseRetainsQueuedTextButRevokesTurnAndRouting() {
    var requests = TaskRequests()
    let paused = [row(1, .paused)]
    let active = [row(1, .running)]
    requests.update(paused, previous: [], turn: 1, submitted: "/queue Underline Orbit")
    requests.suspend()
    requests.update(paused, previous: [], turn: 2, submitted: nil)
    var byID = requests
    byID.update(active, previous: paused, turn: 3, submitted: "/resume 1")
    XCTAssertEqual(byID.resolve("/resume 1", turn: 3), "Underline Orbit")
    byID.suspend()
    XCTAssertEqual(byID.resolve("/resume 1", turn: 3), "")
    requests.update(active, previous: paused, turn: 3, submitted: "/next")
    XCTAssertEqual(requests.resolve("/next", turn: 3), "Underline Orbit")
    requests = TaskRequests()
    requests.update([], previous: [], turn: 4, submitted: "Underline Orbit")
    requests.suspend()
    requests.update(paused, previous: [], turn: 5, submitted: "/pause")
    requests.update(active, previous: paused, turn: 6, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 6), "")
  }

  func testAutomaticReturnRestoresTheParentAndCannotBorrowTheChildLiteral() throws {
    let parent = [row(1, .running)]
    let paused = [row(1, .paused)]
    let child = [row(2, .running, parent: 1)] + paused
    let returned = [row(2, .finished, parent: 1)] + parent
    let command = "/new Say hello"
    var requests = TaskRequests()
    requests.update(parent, previous: [], turn: 1, submitted: "Underline Orbit")
    requests.update(paused, previous: parent, turn: 2, submitted: command)
    requests.update(child, previous: paused, turn: 2, submitted: command)
    var unrelated = requests
    requests.update(returned, previous: child, turn: 2, submitted: command, resumedID: 1)
    requests.update(returned, previous: returned, turn: 2, submitted: command)
    let bound = requests.resolve(command, turn: 2)
    XCTAssertEqual(bound, "Underline Orbit")
    let data: Message = ["op": "select_text", "text": "Orbit", "then": styleData]
    XCTAssertEqual(try ExactText.literal(data, request: bound), "Orbit")
    XCTAssertNotEqual(requests.resolve(command, turn: 3), bound)
    unrelated.update(parent, previous: child, turn: 2, submitted: command, resumedID: 1)
    XCTAssertNotEqual(unrelated.resolve(command, turn: 2), bound)
  }

  func testPauseOrInsertionDuringRoutingRetainsOnlyTheOriginalInstruction() throws {
    let original = String(repeating: "Details ", count: 12) + "Underline Orbit"
    let paused = [row(1, .paused)]
    let active = [row(1, .running)]
    for command in ["/pause", "/new Underline Sun"] {
      var requests = TaskRequests()
      requests.update([], previous: [], turn: 1, submitted: original)
      requests.update(paused, previous: [], turn: 2, submitted: command)
      if command.hasPrefix("/new") {
        let child = [row(2, .running)] + paused
        requests.update(child, previous: paused, turn: 2, submitted: command)
        let both = [row(2, .paused)] + paused
        requests.update(both, previous: child, turn: 3, submitted: "/pause")
        requests.update(child, previous: both, turn: 4, submitted: "/resume 2")
        XCTAssertEqual(requests.resolve("/resume 2", turn: 4), "Underline Sun")
      }
      requests.update(paused, previous: paused, turn: 5, submitted: nil)
      requests.update(active, previous: paused, turn: 6, submitted: "/resume 1")
      let bound = requests.resolve("/resume 1", turn: 6)
      XCTAssertEqual(bound, original)
      let data: Message = ["op": "select_text", "text": "Orbit", "then": styleData]
      XCTAssertEqual(try ExactText.literal(data, request: bound), "Orbit")
    }
  }

  func testPendingInstructionExpiresOnIdleSkippedTurnOrAmbiguousAdmission() {
    let paused = [row(1, .paused)]
    let cases = [(2, true, paused), (3, false, paused), (2, false, paused + [row(2, .paused)])]
    for (turn, idle, rows) in cases {
      var requests = TaskRequests()
      requests.update([], previous: [], turn: 1, submitted: "Underline Orbit")
      if idle { requests.update([], previous: [], turn: 1, submitted: nil) }
      requests.update(rows, previous: [], turn: turn, submitted: "/pause")
      requests.update([row(1, .running)], previous: rows, turn: 4, submitted: "/resume 1")
      XCTAssertEqual(requests.resolve("/resume 1", turn: 4), "")
    }
  }

  func testQueueBindsTheSelectedTaskAcrossIdleAndRepeatedSnapshots() throws {
    var requests = TaskRequests()
    let first = [row(1, .paused)]
    let both = [row(2, .paused)] + first
    let running = [row(2, .running)] + first
    let original = String(repeating: "Details ", count: 12) + "Underline Orbit"
    requests.update(first, previous: [], turn: 1, submitted: "/queue Underline Sun")
    requests.update(first, previous: first, turn: 2, submitted: "/queue " + original)
    requests.update(both, previous: first, turn: 2, submitted: "/queue " + original)
    requests.update(both, previous: both, turn: 2, submitted: nil)
    requests.update(both, previous: both, turn: 3, submitted: "/priority 2 high")
    requests.update(running, previous: both, turn: 4, submitted: "/next")
    requests.update(running, previous: running, turn: 4, submitted: "/next")
    let bound = requests.resolve("/next", turn: 4)
    XCTAssertEqual(bound, original)
    let data: Message = ["op": "select_text", "text": "Orbit", "then": styleData]
    XCTAssertEqual(try ExactText.literal(data, request: bound), "Orbit")
    for text in ["Sun", "Screen label"] {
      XCTAssertThrowsError(
        try ExactText.literal(data.merging(["text": text]) { _, new in new }, request: bound))
    }
    XCTAssertEqual(requests.resolve("/next 2", turn: 4), "")
    XCTAssertEqual(requests.resolve("/resume 2", turn: 4), "")
    XCTAssertEqual(requests.resolve("/next", turn: 5), "")
    let remaining = [row(2, .finished)] + first
    requests.update(remaining, previous: running, turn: 4, submitted: nil)
    requests.update([row(1, .running)], previous: remaining, turn: 5, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 5), "Underline Sun")
    XCTAssertEqual(requests.resolve("/next", turn: 5), "")
  }

  func testNextCannotBorrowAnUnqueuedCancelledOrAmbiguousInstruction() {
    let paused = [row(1, .paused)]
    let running = [row(1, .running)]
    var requests = TaskRequests()
    requests.update(running, previous: [], turn: 1, submitted: "Underline Orbit")
    requests.update(paused, previous: running, turn: 2, submitted: "/pause")
    requests.update(paused, previous: paused, turn: 3, submitted: "/queue Other")
    requests.update(running, previous: paused, turn: 4, submitted: "/next")
    XCTAssertEqual(requests.resolve("/next", turn: 4), "")

    requests = TaskRequests()
    requests.update(paused, previous: [], turn: 1, submitted: "/queue Underline Orbit")
    requests.update([row(1, .cancelled)], previous: paused, turn: 2, submitted: "/cancel 1")
    requests.update(running, previous: paused, turn: 3, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 3), "")

    requests = TaskRequests()
    let both = paused + [row(2, .paused)]
    requests.update(both, previous: [], turn: 1, submitted: "/queue Underline Orbit")
    requests.update(running, previous: both, turn: 2, submitted: "/next")
    XCTAssertEqual(requests.resolve("/next", turn: 2), "")
  }

  func testResumeUsesOnlyTheMatchingLiveTaskAndCurrentTurnForExactText() throws {
    var requests = TaskRequests()
    let active = [row(1, .running)]
    let paused = [row(1, .paused)]
    let original = String(repeating: "Details ", count: 12) + "Underline Orbit"
    requests.update(active, previous: [], turn: 1, submitted: original)
    requests.update(paused, previous: active, turn: 2, submitted: nil)
    requests.update(active, previous: paused, turn: 3, submitted: "/resume 1")
    let data: Message = ["op": "select_text", "text": "Orbit", "then": styleData]
    let bound = requests.resolve("/resume 1", turn: 3)
    XCTAssertEqual(try ExactText.literal(data, request: bound), "Orbit")
    XCTAssertThrowsError(
      try ExactText.literal(data.merging(["text": "Screen label"]) { _, new in new }, request: bound))
    XCTAssertEqual(requests.resolve("/resume 2", turn: 3), "")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 4), "")
    XCTAssertEqual(requests.resolve("New request", turn: 3), "New request")
    var aside = requests
    aside.advanceAside(from: 3, to: 4)
    aside.update(active, previous: active, turn: 4, submitted: "/resume 1")
    XCTAssertEqual(aside.resolve("/resume 1", turn: 4), original)
    XCTAssertEqual(aside.resolve("/resume 2", turn: 4), "")
    XCTAssertEqual(aside.resolve("/resume 1", turn: 3), "")
    aside.advanceAside(from: 4, to: 6)
    XCTAssertEqual(aside.resolve("/resume 1", turn: 6), "")
    requests.update([row(2, .running)], previous: paused, turn: 4, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 4), "")
    requests.update(active, previous: paused, turn: 5, submitted: "/resume 1")
    XCTAssertEqual(requests.resolve("/resume 1", turn: 5), "")
  }

  func testSelectionCannotNameScreenOnlyTextOrSupplyOffsets() throws {
    let data: Message = ["op": "select_text", "text": "Orbit", "then": styleData]
    XCTAssertEqual(try ExactText.literal(data, request: "Underline Orbit"), "Orbit")
    XCTAssertThrowsError(try ExactText.literal(data, request: "Underline a name"))
    XCTAssertThrowsError(
      try ExactText.literal(data.merging(["offset": 2]) { _, new in new }, request: "Orbit"))
    XCTAssertThrowsError(
      try ExactText.Style(["op": "style_text", "enabled": 1, "style": "underline"]))
    XCTAssertFalse(DoubleClick.acceptsChild("AXStaticText", hasAction: true))
  }

  func testUnknownMixedOrInteractiveStyleCannotToggle() throws {
    let style = try ExactText.Style(styleData)
    let rich = NSMutableAttributedString(string: "Orbit")
    XCTAssertNil(style.state(rich))
    rich.addAttribute(.underlineStyle, value: 1, range: spanZero)
    XCTAssertEqual(style.state(rich), true)
    rich.addAttribute(.underlineStyle, value: 0, range: NSRange(location: 2, length: 2))
    XCTAssertNil(style.state(rich))
    rich.addAttribute(.underlineStyle, value: 0, range: spanZero)
    XCTAssertEqual(style.state(rich), false)
    rich.addAttribute(.link, value: "example", range: spanZero)
    XCTAssertNil(style.state(rich))
  }

  private var spanZero: NSRange { NSRange(location: 0, length: 5) }

  func testFocusNeedsAnUninterruptedForegroundEditorOrItsVerifiedContainer() {
    func resolve(_ owner: EditorFocus.SystemOwner, active: Bool = true, front: Bool = true)
      -> EditorFocus
    {
      EditorFocus.resolve(owner, front: front, sameField: true, active: active)
    }
    XCTAssertEqual(resolve(.editor), .ready)
    XCTAssertEqual(resolve(.editor, front: false), .frontChanged)
    for source in [EditorFocus.SystemOwner.document, .window, .companion] {
      XCTAssertEqual(resolve(source), .ready)
      XCTAssertEqual(resolve(source, active: false), .inactive)
      XCTAssertEqual(resolve(source, front: false), .frontChanged)
      XCTAssertEqual(
        EditorFocus.resolve(source, front: true, sameField: false, active: true), .editorChanged)
    }
    XCTAssertEqual(resolve(.unrelated), .otherControl)
    XCTAssertEqual(resolve(.foreign), .foreign)
    for role in ["AXLink", "AXButton", "AXTextField", "AXWebArea", "AXSecureTextField"] {
      XCTAssertFalse(DoubleClick.acceptsChild(role, hasAction: false))
    }
    XCTAssertTrue(DoubleClick.acceptsChild("AXStaticText", hasAction: false))
  }

  func testFocusHandoffKeepsTheOriginalFieldAndStopsAtConflictingEvidence() async throws {
    var samples: [EditorFocus] = [.inactive, .ready]
    try await EditorFocus.awaitHandoff(clock: clock) { samples.removeFirst() }
    XCTAssertTrue(samples.isEmpty)
    for conflict in [EditorFocus.editorChanged, .foreign, .otherControl, .frontChanged] {
      samples = [.inactive, conflict, .ready]
      do {
        try await EditorFocus.awaitHandoff(clock: clock) { samples.removeFirst() }
        XCTFail("A later match cannot rescue a different target")
      } catch let failure as Failure {
        XCTAssertEqual(failure.message, conflict.failure?.message)
      }
      XCTAssertEqual(samples, [.ready])
    }
  }

  func testFocusHandoffIsBoundedAndCancellable() async {
    var polls = 0
    do {
      try await EditorFocus.awaitHandoff(clock: clock) {
        polls += 1
        return .inactive
      }
      XCTFail("Unconfirmed focus")
    } catch {
      XCTAssertEqual((error as? Failure)?.message, "Text editor inactive")
      XCTAssertEqual(polls, 5)
    }
    let task = Task {
      try await EditorFocus.awaitHandoff { .inactive }
    }
    task.cancel()
    do {
      try await task.value
      XCTFail("Cancelled focus wait succeeded")
    } catch {
      XCTAssertTrue(error is CancellationError)
    }
  }

  func testLateFocusCannotConfirmTheEditor() async {
    let delayed = EditorTestClock(wakeDelay: .milliseconds(100))
    var samples: [EditorFocus] = [.inactive, .ready]
    do {
      try await EditorFocus.awaitHandoff(clock: delayed) { samples.removeFirst() }
      XCTFail("Focus at the 120 ms deadline must be rejected")
    } catch {
      XCTAssertEqual((error as? Failure)?.message, "Text editor inactive")
    }
  }

  func testLatePreflightCannotReadAnotherSample() async {
    let delayed = EditorTestClock(wakeDelay: .milliseconds(120))
    var reads = 0
    do {
      let _: Bool = try await EditorText.awaitEvidence("Missing", clock: delayed) {
        reads += 1
        return reads == 1 ? nil : true
      }
      XCTFail("Evidence at the 150 ms deadline must be rejected")
    } catch {
      XCTAssertEqual((error as? Failure)?.message, "Missing")
      XCTAssertEqual(reads, 1)
    }
  }

  func testPreflightWaitsForMissingEvidenceButNeverRetriesAConflict() async throws {
    let style = try ExactText.Style(styleData)
    var samples: [NSAttributedString?] = [
      nil, NSAttributedString(string: "Orbit"),
      NSAttributedString(string: "Orbit", attributes: [.underlineStyle: 0]),
    ]
    let state = try await EditorText.awaitEvidence("Missing", clock: clock) {
      try style.preflight(span, text: samples.removeFirst()) { nil }
    }
    XCTAssertFalse(state)
    XCTAssertTrue(samples.isEmpty)
    var attempts = 0
    do {
      _ = try await EditorText.awaitEvidence("Missing", clock: clock) {
        attempts += 1
        return try style.preflight(span, text: NSAttributedString(string: "Other")) { nil }
      }
      XCTFail("Changed selection was accepted")
    } catch let failure as Failure {
      XCTAssertEqual(failure.message, "Style state unavailable")
    }
    XCTAssertEqual(attempts, 1)
  }

  func testPreflightRejectsMixedInteractiveOrConflictingEvidenceInOneSample() throws {
    let style = try ExactText.Style(styleData)
    let mixed = NSMutableAttributedString(string: "Orbit")
    mixed.addAttribute(.underlineStyle, value: 1, range: NSRange(location: 1, length: 2))
    let linked = NSAttributedString(string: "Orbit", attributes: [.link: "example"])
    for value in [mixed, linked] {
      XCTAssertThrowsError(try style.preflight(span, text: value) { nil })
    }
    let font = [
      kAXFontNameKey.takeUnretainedValue() as String: "Helvetica" as Any,
      kAXFontSizeKey.takeUnretainedValue() as String: 12,
    ]
    let plain = NSAttributedString(
      string: "Orbit",
      attributes: [
        .init(kAXFontTextAttribute.takeUnretainedValue() as String): font
      ])
    var reads = 0
    XCTAssertThrowsError(
      try style.preflight(span, text: plain) {
        reads += 1
        return reads == 1 ? Data([0]) : nil
      })
    XCTAssertEqual(reads, 1)
    let known = NSAttributedString(string: "Orbit", attributes: [.underlineStyle: 1])
    XCTAssertEqual(
      try style.preflight(span, text: known) {
        XCTFail("Explicit native state should not need RTF")
        return nil
      }, true)
  }

  func testLayoutPreflightWaitsForGeometryAndRejectsConflictingOwnership() async throws {
    let window = CGRect(x: 0, y: 0, width: 800, height: 500)
    let field = CGRect(x: 30, y: 20, width: 500, height: 80)
    let glyph = CGRect(x: 90, y: 40, width: 45, height: 18)
    func ready(
      _ box: CGRect?, direct: Bool = false, visible: NSRange? = nil,
      owner: Bool = true, part: CGRect? = nil
    ) throws -> Bool {
      try EditorText.layoutReady(
        span.range, text: "Orbit", visible: visible, glyph: box, field: field,
        window: window, direct: direct, bounds: { _ in part }, owns: { _ in owner })
    }
    var samples: [CGRect?] = [nil, glyph]
    let found = try await EditorText.awaitEvidence("Missing", clock: clock) {
      try ready(samples.removeFirst()) ? true : nil
    }
    XCTAssertTrue(found)
    XCTAssertTrue(samples.isEmpty)
    XCTAssertFalse(try ready(nil, part: glyph))
    XCTAssertFalse(try ready(nil, direct: true))
    XCTAssertTrue(try ready(nil, direct: true, part: glyph))
    XCTAssertThrowsError(try ready(glyph.offsetBy(dx: 0, dy: 120), direct: true, part: glyph))
    XCTAssertThrowsError(try ready(nil, direct: true, visible: NSRange(location: 4, length: 3)))
    XCTAssertThrowsError(try ready(glyph, direct: true, owner: false, part: glyph))
    XCTAssertThrowsError(try ready(nil, direct: true, owner: false, part: glyph))
  }

  func testMissingLayoutWaitIsBoundedAndCancellable() async {
    var reads = 0
    do {
      let _: Bool = try await EditorText.awaitEvidence("Missing", clock: clock) {
        reads += 1
        return nil
      }
      XCTFail("Missing layout succeeded")
    } catch {
      XCTAssertEqual((error as? Failure)?.message, "Missing")
      XCTAssertEqual(reads, 4)
    }
    let task = Task {
      let _: Bool = try await EditorText.awaitEvidence("Missing") { nil }
    }
    task.cancel()
    do {
      try await task.value
      XCTFail("Cancelled layout wait succeeded")
    } catch {
      XCTAssertTrue(error is CancellationError)
    }
  }

  func testToolbarEvidenceNeedsAnExactCommandAndBinaryState() {
    XCTAssertTrue(StyleToggle.advertises(.underline, labels: ["下划线（⌘U）"]))
    XCTAssertTrue(StyleToggle.advertises(.italic, labels: ["Kursiv (⌘+i)"]))
    XCTAssertTrue(StyleToggle.advertises(.bold, labels: ["Meta+B"]))
    for label in ["Underline", "Underline (⌘B)", "⌘⇧U", "⇧⌘U", "Ctrl+U", "Buy (⌘U)", "⌘UX"] {
      XCTAssertFalse(StyleToggle.advertises(.underline, labels: [label]))
    }
    XCTAssertEqual(StyleToggle.binary(0), false)
    XCTAssertEqual(StyleToggle.binary(1), true)
    for value: NSNumber? in [nil, -1, 2, 0.5] {
      XCTAssertNil(StyleToggle.binary(value))
    }
  }

  func testOnlyMissingAttributeOnOneNoninteractiveRunMayConsultTheToolbar() throws {
    let style = try ExactText.Style(styleData)
    let plain = NSMutableAttributedString(string: "Orbit")
    XCTAssertTrue(style.missing(in: plain))
    XCTAssertNil(style.state(plain))
    XCTAssertEqual(style.readback(span, text: plain, richText: { nil }, indicator: false), false)
    XCTAssertEqual(style.readback(span, text: plain, richText: { nil }, indicator: true), true)
    XCTAssertNil(style.readback(span, text: plain, richText: { Data([0]) }, indicator: false))
    for key in [NSAttributedString.Key.link, .attachment, .underlineStyle] {
      let rich = NSMutableAttributedString(string: "Orbit", attributes: [key: 7])
      XCTAssertFalse(style.missing(in: rich))
      XCTAssertNil(style.state(rich))
      XCTAssertNil(style.readback(span, text: rich, richText: { nil }, indicator: true))
    }
    plain.addAttribute(.underlineStyle, value: 1, range: NSRange(location: 2, length: 2))
    XCTAssertFalse(style.missing(in: plain))
    XCTAssertNil(style.state(plain))
    XCTAssertNil(style.readback(span, text: plain, richText: { nil }, indicator: false))
  }

  func testToolbarAndAttributedReadbacksMustAgreeOnTheSelectedLiteral() throws {
    let style = try ExactText.Style(styleData)
    let exact = try XCTUnwrap(FieldRevision.Span(start: 0, text: "cafe\u{301}"))
    let normalized = NSAttributedString(string: "café", attributes: [.underlineStyle: 1])
    XCTAssertNil(style.readback(exact, text: normalized, richText: { nil }, indicator: true))
    let word = NSMutableAttributedString(string: "Orbit", attributes: [.underlineStyle: 1])
    XCTAssertNil(style.readback(span, text: word, richText: { nil }, indicator: false))
    XCTAssertEqual(style.readback(span, text: word, richText: { nil }, indicator: true), true)
    let ax = NSAttributedString.Key(kAXUnderlineTextAttribute.takeUnretainedValue() as String)
    word.addAttribute(ax, value: 0, range: spanZero)
    XCTAssertNil(style.readback(span, text: word, richText: { nil }, indicator: true))
    let other = NSAttributedString(string: "Other")
    XCTAssertNil(style.readback(span, text: other, richText: { nil }, indicator: false))
  }

  @MainActor func testInProcessAppKitEditorReadsPlainAndUnderlinedAccessibilityRuns() throws {
    _ = NSApplication.shared
    let field = NSTextView(frame: NSRect(x: 0, y: 0, width: 720, height: 155))
    field.isRichText = true
    field.string = "🌙 Orbit draft"
    let before = field.string
    let range = try ExactText.unique("Orbit", visible: before, start: 0, total: before.utf16.count)
    field.setAccessibilitySelectedTextRange(range)
    XCTAssertEqual(field.accessibilitySelectedTextRange(), range)
    let style = try ExactText.Style(styleData)
    let plain = try XCTUnwrap(field.accessibilityAttributedString(for: range))
    let plainRTF = try XCTUnwrap(field.accessibilityRTF(for: range))
    XCTAssertEqual(style.state(plain) { plainRTF }, false)
    XCTAssertNil(
      style.state(plain) { field.accessibilityRTF(for: NSRange(location: 9, length: 5)) })
    XCTAssertNil(style.state(plain) { Data(repeating: 0, count: 16385) })
    field.underline(nil)
    let underlined = try XCTUnwrap(field.accessibilityAttributedString(for: range))
    XCTAssertEqual(style.state(underlined), true)
    XCTAssertNil(style.state(plain) { field.accessibilityRTF(for: range) })
    XCTAssertEqual(before, field.string)
    for i in 0..<field.attributedString().length {
      let value =
        field.attributedString().attribute(.underlineStyle, at: i, effectiveRange: nil) as? Int
      XCTAssertEqual(value ?? 0, NSLocationInRange(i, range) ? 1 : 0)
    }
    field.underline(nil)
    let cleared = try XCTUnwrap(field.accessibilityAttributedString(for: range))
    XCTAssertEqual(style.state(cleared) { field.accessibilityRTF(for: range) }, false)
  }

  @MainActor func testAppKitFormattingPreservesBothNeighborsFromCaretOrSelection() async throws {
    _ = NSApplication.shared
    let style = try ExactText.Style(styleData)
    for literal in ["Orbit", "月光", "हवा", "cafe\u{301}"] {
      for preselected in [false, true] {
        do {
          let editor = TextViewDocument()
          let field = editor.view
          field.isRichText = true
          let before = "🌙 " + literal + " draft"
          field.string = before
          let range = try ExactText.unique(
            literal, visible: before, start: 0, total: before.utf16.count)
          let span = try XCTUnwrap(FieldRevision.Span(start: range.location, text: literal))
          let initial = preselected ? range : NSRange(location: 0, length: 0)
          field.setSelectedRange(initial)
          _ = try await ExactText.apply(
            editor, span: span, initial: initial, style: nil, prior: nil, clock: clock
          ) { true }
          XCTAssertEqual(field.selectedRange(), range)
          XCTAssertEqual(editor.selections, preselected ? 0 : 1)
          for prior in [false, true] {
            _ = try await ExactText.apply(
              editor, span: span, initial: range, style: style, prior: prior, clock: clock
            ) { true }
            XCTAssertEqual(field.selectedRange(), range)
            XCTAssertEqual(editor.posts, 1)
            XCTAssertTrue(before.utf8.elementsEqual(field.string.utf8))
            for i in 0..<field.attributedString().length {
              let value =
                field.attributedString().attribute(.underlineStyle, at: i, effectiveRange: nil)
                as? Int
              XCTAssertEqual(value ?? 0, NSLocationInRange(i, range) ? 1 : 0)
            }
          }
        } catch let problem as Failure {
          XCTFail(
            "case \(literal.utf16.count), existing range \(preselected) failed with \(problem.message)"
          )
        }
      }
    }
  }

  @MainActor func testVerifiedRangeOnlyAndDesiredStateIsIdempotent() async throws {
    let editor = LocalDocument()
    let before = editor.content.string
    let style = try ExactText.Style(styleData)
    let selected = try await ExactText.apply(
      editor, span: span, initial: editor.selection!, style: nil, prior: nil, clock: clock
    ) { true }
    XCTAssertEqual(selected.0, "Exact selection verified.")
    XCTAssertEqual(editor.selection, span.range)
    XCTAssertNotNil(selected.1)
    let same = try await ExactText.apply(
      editor, span: span, initial: span.range, style: nil, prior: nil, clock: clock
    ) { true }
    XCTAssertEqual(same.0, "Exact selection verified.")
    XCTAssertNil(same.1)
    for prior in [false, true] {
      let result = try await ExactText.apply(
        editor, span: span, initial: span.range, style: style, prior: prior, clock: clock
      ) { true }
      XCTAssertEqual(result.0, prior ? "Style already set." : "Style verified.")
    }
    XCTAssertEqual(editor.posts, 1)
    XCTAssertEqual(before, editor.content.string)
    for i in 0..<editor.content.length {
      XCTAssertEqual(
        editor.content.attribute(.underlineStyle, at: i, effectiveRange: nil) as? Int,
        NSLocationInRange(i, span.range) ? 1 : 0)
    }
  }

  @MainActor func testLaggingRangeReadbackPollsWithoutAnotherSelection() async throws {
    let editor = LocalDocument()
    editor.lag = 2
    let result = try await ExactText.apply(
      editor, span: span, initial: editor.selection!, style: nil, prior: nil, clock: clock
    ) { true }
    XCTAssertEqual(result.0, "Exact selection verified.")
    XCTAssertEqual(editor.selections, 1)
    XCTAssertEqual(editor.selection, span.range)
    XCTAssertEqual(editor.posts, 0)
  }

  @MainActor func testRevocationDuringDelayedReadbackStopsWithoutRetry() async throws {
    let editor = LocalDocument()
    editor.lag = 2
    do {
      _ = try await ExactText.apply(
        editor, span: span, initial: editor.selection!, style: nil, prior: nil, clock: clock
      ) { editor.lag == 2 }
      XCTFail("Readback after revocation")
    } catch {
      XCTAssertEqual(editor.selections, 1)
      XCTAssertEqual(editor.posts, 0)
    }
  }

  @MainActor func testLateStyleReadbackCannotVerifyOrPostAgain() async throws {
    let delayed = EditorTestClock(wakeDelay: .milliseconds(300))
    let editor = LocalDocument()
    editor.selection = span.range
    let style = try ExactText.Style(styleData)
    do {
      _ = try await ExactText.apply(
        editor, span: span, initial: span.range, style: style, prior: false, clock: delayed
      ) { true }
      XCTFail("A second reading at the 320 ms deadline must not confirm the style")
    } catch let failure as Failure {
      XCTAssertEqual(failure.message, "Text effect unconfirmed")
      XCTAssertEqual(editor.posts, 1)
    }
  }

  @MainActor func testRevertedStyleReadingCannotVerifyOrPostAgain() async throws {
    let editor = LocalDocument()
    editor.selection = span.range
    editor.acknowledge = false
    editor.postedReadbacks = [true, false, true, true]
    let style = try ExactText.Style(styleData)
    do {
      _ = try await ExactText.apply(
        editor, span: span, initial: span.range, style: style, prior: false, clock: clock
      ) { true }
      XCTFail("One transient style value must not prove completion")
    } catch is Failure {
      XCTAssertEqual(editor.posts, 1)
      XCTAssertEqual(editor.postedReadbacks.count, 2)
    }
  }

  @MainActor func testWrongWordLostFocusChangedTextAndUnknownDeliveryNeverRetry() async throws {
    let style = try ExactText.Style(styleData)
    for mode in ["neighbor", "blur", "changed", "revoked", "unknown", "staleStyle"] {
      let editor = LocalDocument()
      editor.selectionOffset = mode == "neighbor" ? 1 : 0
      do {
        _ = try await ExactText.apply(
          editor, span: span, initial: editor.selection!, style: nil, prior: nil, clock: clock
        ) { true }
        editor.focused = mode != "blur"
        if mode == "changed" { editor.content.replaceCharacters(in: span.range, with: "Other") }
        editor.acknowledge = mode != "unknown"
        _ = try await ExactText.apply(
          editor, span: span, initial: span.range, style: style, prior: mode == "staleStyle",
          clock: clock
        ) { mode != "revoked" }
        XCTFail(mode)
      } catch { XCTAssertEqual(editor.posts, mode == "unknown" ? 1 : 0, mode) }
    }
  }

  func testModalControlsAreScopedAndNeverIncludeTheParent() {
    let node = AXUIElementCreateSystemWide()
    let parent = Control(id: "a", role: "AXButton", title: "Next", point: .zero, element: node)
    var child = parent
    child.dialog = 7
    child.enabled = true
    let scoped = Accessibility.scoped([parent, child], dialogs: [7])
    XCTAssertEqual(scoped.count, 1)
    XCTAssertEqual(scoped.first?.json["modal"] as? Bool, true)
    XCTAssertEqual(scoped.first?.json["enabled"] as? Bool, true)
    XCTAssertTrue(Accessibility.scoped([parent, child], dialogs: [7, 8]).isEmpty)
    XCTAssertTrue(Accessibility.isDialog("AXGroup", subrole: "AXApplicationDialog", modal: false))
  }

  func testVerifiedTextDoesNotOpenAConfirmation() throws {
    for op in ["select_text", "style_text"] {
      XCTAssertNil(
        try ActionApproval.resolve(
          ["routine": true], op: op,
          labels: ["Buy now"], requested: true))
      XCTAssertThrowsError(
        try ActionApproval.resolve(
          ["approval": "purchase"], op: op,
          labels: [], requested: true))
    }
  }
}
