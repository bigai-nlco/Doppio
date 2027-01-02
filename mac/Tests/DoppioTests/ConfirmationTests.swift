import AppKit
import XCTest

@testable import Doppio

final class ConfirmationTests: XCTestCase {
  private let window = Surface(
    app: Chrome.bundle, pid: 1, id: 42, bounds: CGRect(x: 0, y: 0, width: 700, height: 500))

  func testOnlyPurchasesAndSystemAdministrationAskForApproval() throws {
    for op in [
      "send", "send_visible", "round", "revise", "compose", "clock", "press",
      "select_text", "style_text", "key", "drag", "click", "track",
    ] {
      XCTAssertNil(
        try ActionApproval.resolve(
          ["routine": true], op: op,
          labels: ["Replace contents", "Discard progress", "Send", "删除", "Change account profile"],
          requested: true))
      XCTAssertThrowsError(try ActionApproval.resolve([:], op: op, labels: [], requested: true))
      XCTAssertThrowsError(
        try ActionApproval.resolve(["routine": true], op: op, labels: [], requested: false))
    }
    for kind in [ActionApproval.purchase, .admin] {
      XCTAssertEqual(
        try ActionApproval.resolve(
          ["approval": kind.rawValue], op: "key",
          labels: [], requested: true), kind)
      XCTAssertThrowsError(
        try ActionApproval.resolve(
          ["approval": kind.rawValue, "routine": true],
          op: "press", labels: [], requested: true))
      XCTAssertThrowsError(
        try ActionApproval.resolve(
          ["approval": kind.rawValue],
          op: "send", labels: [], requested: true))
    }
    for label in ["Buy now", "确认支付", "Place order"] {
      XCTAssertEqual(
        try ActionApproval.resolve(
          ["routine": true], op: "press",
          labels: [label], requested: true), .purchase)
    }
    for label in ["Install driver", "需要管理员权限", "Run as administrator"] {
      XCTAssertEqual(
        try ActionApproval.resolve(
          ["routine": true], op: "click",
          labels: [label], requested: true), .admin)
    }
    XCTAssertThrowsError(
      try ActionApproval.resolve(
        ["approval": "admin"], op: "press",
        labels: ["Pay now"], requested: true))
    XCTAssertNil(ActionApproval.protectedLabel(["Purchase history", "Administrator guide"]))
    XCTAssertThrowsError(
      try ActionApproval.resolve(
        ["routine": 1], op: "press",
        labels: [], requested: true))
  }

  func testConfirmationsNameTheCurrentEffect() {
    for effect in [ActionApproval.purchase, .admin] {
      for chinese in [true, false] {
        let q = Confirmation(effect, chinese: chinese)
        XCTAssertEqual(q.answer(q.question), .redirect)
        XCTAssertEqual(q.answer(q.actionLabel), .proceed)
        XCTAssertEqual(q.spokenAnswer(q.question), .clarify)
        for yes in ["Yes", "好。", "Ok!", "确认"] { XCTAssertEqual(q.answer(yes), .clarify) }
        for no in ["No", "取消。", "Stop!", "不要"] { XCTAssertEqual(q.answer(no), .cancel) }
        for other in ["", "change it first", "Send this email", "Approve purchase?", "确认购买但是先修改"] {
          XCTAssertEqual(q.answer(other), .redirect)
        }
      }
    }
    XCTAssertEqual(Confirmation(.admin, chinese: false).answer("Approve purchase"), .redirect)
    XCTAssertEqual(Confirmation(.purchase, chinese: true).answer("确认系统更改"), .redirect)
  }

  func testOnlyProtectedControlsGetLocalDetailsAndNoLabelsAreSpoken() {
    let title = "Pay 25 for order XYZ"
    let op: Message = ["op": "press", "id": "opaque"]
    let preview = Confirmation.details(op, target: window, binding: title)
    XCTAssertTrue(preview.contains(title))
    XCTAssertFalse(preview.contains("opaque"))
    for chinese in [true, false] {
      let question = Confirmation(.purchase, chinese: chinese)
      XCTAssertFalse(question.question.contains(title))
      XCTAssertEqual(question.answer(title), .redirect)
    }
    for action in ["send", "send_visible", "revise", "compose", "round"] {
      XCTAssertEqual(Confirmation.details(["op": action], target: window, binding: "private"), "")
    }
  }

  func testRoutineEditorScopeAndSameFieldChecks() throws {
    let selected = CFRange(location: 2, length: 3)
    let caret = CFRange(location: 0, length: 0)
    func gesture(_ name: String, _ mods: [String]) -> BrowserText.Gesture? {
      BrowserText.Gesture(["op": "key", "key": name, "modifiers": mods], on: window)
    }
    for key in ["b", "u", "i"] {
      let g = try XCTUnwrap(gesture(key, ["cmd"]))
      XCTAssertTrue(g.accepts(role: "AXTextArea", selection: selected))
      XCTAssertFalse(g.accepts(role: "AXTextField", selection: selected))
      XCTAssertFalse(g.accepts(role: "AXTextArea", selection: caret))
      XCTAssertFalse(g.accepts(role: "AXTextArea", selection: nil))
      XCTAssertNil(gesture(key, ["cmd", "shift"]))
    }
    for key in ["a", "x", "v", "enter", "delete", "t", "w"] { XCTAssertNil(gesture(key, ["cmd"])) }
    XCTAssertNotNil(gesture("left", ["shift", "alt"]))
    XCTAssertNil(gesture("up", ["ctrl", "cmd"]))
    let drag = try XCTUnwrap(
      BrowserText.Gesture(
        ["op": "drag", "x": 0.2, "y": 0.3, "end": ["x": 0.3, "y": 0.3]], on: window))
    XCTAssertFalse(drag.accepts(role: "AXTextArea", selection: selected))
    XCTAssertFalse(drag.accepts(role: "AXLink", selection: caret))
    XCTAssertTrue(drag.accepts(role: "AXTextArea", selection: caret))
    XCTAssertTrue(FieldWriter.insets(.null).isEmpty)
    XCTAssertEqual(
      FieldWriter.insets(CGRect(x: 0, y: 0, width: 100, height: 30)),
      [CGPoint(x: 20, y: 15), CGPoint(x: 80, y: 15)])
  }

  func testDoubleClickRunsOnlyOnTextInTheRoutineScope() throws {
    let word: Message = ["op": "click", "button": "double", "x": 0.3, "y": 0.3]
    XCTAssertEqual(DoubleClick.point(word, on: window), window.point(word))
    XCTAssertNil(
      try ActionApproval.resolve(
        ["routine": true], op: "click",
        labels: ["Select text"], requested: true))
    for extra: Message in [
      ["x": NSNumber(value: true)], ["y": 1.01], ["x": Double.nan], ["button": "left"],
      ["op": "drag"], ["end": ["x": 0.4, "y": 0.4]], ["modifiers": ["cmd"]],
    ] {
      XCTAssertNil(DoubleClick.point(word.merging(extra) { _, new in new }, on: window))
    }
    for app in [Chrome.bundle, "com.apple.TextEdit"] {
      for role in ["AXTextField", "AXTextArea"] {
        var target = RoutineInput.Target(role: role, label: "Editor", editable: true)
        XCTAssertTrue(RoutineInput.allows(word, app: app, target: target))
        target.label = "Password"
        XCTAssertFalse(RoutineInput.allows(word, app: app, target: target))
      }
      for role in [
        "AXButton", "AXLink", "AXTab", "AXRow", "AXComboBox", "AXMenuItem", "AXCheckBox",
      ] {
        XCTAssertFalse(DoubleClick.passive(role))
        XCTAssertFalse(
          RoutineInput.allows(word, app: app, target: .init(role: role, label: "Edit")))
      }
      XCTAssertFalse(RoutineInput.allows(word, app: app))
    }
    var text = RoutineInput.Target(role: "AXStaticText", label: "")
    XCTAssertFalse(RoutineInput.allows(word, app: Chrome.bundle, target: text))
    text.passiveText = true
    XCTAssertTrue(RoutineInput.allows(word, app: Chrome.bundle, target: text))
    XCTAssertFalse(RoutineInput.allows(word, app: "com.apple.PhotoBooth", target: text))
  }

  func testSelectionUsesEditorAuthorityAndRejectsProtectedOrDisabledOwners() {
    XCTAssertTrue(DoubleClick.passive("AXStaticText"))
    XCTAssertTrue(DoubleClick.passive("AXInlineTextBox"))
    XCTAssertFalse(DoubleClick.passive("AXLink"))
    XCTAssertFalse(DoubleClick.passive("AXMenuButton"))
    XCTAssertTrue(DoubleClick.acceptsChild("AXUnknown", hasAction: false))
    XCTAssertFalse(DoubleClick.acceptsChild("AXUnknown", hasAction: true))
    XCTAssertFalse(DoubleClick.acceptsChild("AXButton", hasAction: false))
    for role in ["AXTextArea", "AXTextField"] {
      XCTAssertTrue(DoubleClick.permitsEditor(role: role, subrole: nil, enabled: true, labels: []))
      XCTAssertFalse(
        DoubleClick.permitsEditor(role: role, subrole: nil, enabled: false, labels: []))
      XCTAssertFalse(
        DoubleClick.permitsEditor(
          role: role, subrole: "AXSecureTextField", enabled: true, labels: []))
      for label in ["Send", "Password", "Sign in", "发送", "Verification code"] {
        XCTAssertFalse(
          DoubleClick.permitsEditor(role: role, subrole: nil, enabled: true, labels: [label]))
      }
    }
    XCTAssertFalse(
      DoubleClick.permitsEditor(role: "AXButton", subrole: nil, enabled: true, labels: []))
  }

  func testOnlyCompanionCanBorrowFocusFromTheSameChromeEditor() {
    XCTAssertTrue(RoutineInput.panelHandoff(owner: 31, panel: 31, sameField: true, front: true))
    XCTAssertFalse(RoutineInput.panelHandoff(owner: 32, panel: 31, sameField: true, front: true))
    XCTAssertFalse(RoutineInput.panelHandoff(owner: 31, panel: 31, sameField: false, front: true))
    XCTAssertFalse(RoutineInput.panelHandoff(owner: 31, panel: 31, sameField: true, front: false))
    XCTAssertFalse(RoutineInput.panelHandoff(owner: 0, panel: 0, sameField: true, front: true))
  }

  @MainActor func testWordSelectionNeverPostsAfterRevocation() throws {
    let events = try AgentPointer.events(for: .doubleClick, at: CGPoint(x: 20, y: 20), on: window)
    XCTAssertEqual(events.map { $0.getIntegerValueField(.mouseEventClickState) }, [0, 1, 1, 2, 2])
    XCTAssertThrowsError(
      try AgentPointer.deliver(events, permitted: { false }, post: { _ in XCTFail() }))
  }

  @MainActor func testSpeechNeedsMatchingOnsetAndCommittedAnswerInCurrentTurn() {
    let model = Companion(
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: IsolatedAudio())
    model.active = true
    model.mic = true
    model.receive(["event": "invalidate", "epoch": 0, "turn": 2])
    model.receive(["event": "listening", "epoch": 0, "turn": 2])
    let frame = Snapshot(surface: window, digest: Data(), time: 0, seq: 1)
    model.presentConfirmation(
      Review(
        id: "current", action: ["op": "press"], frame: frame,
        expires: ProcessInfo.processInfo.systemUptime + 20, preview: "test", binding: "local",
        approval: .purchase))
    let onset: Message = ["event": "confirmation_onset", "epoch": 0, "turn": 2, "id": "current"]
    let final: Message = [
      "event": "confirmation_text", "epoch": 0, "turn": 2, "id": "current", "text": "yes",
    ]
    model.receive(final)
    XCTAssertEqual(model.status, "Listening")
    model.receive(onset)
    XCTAssertFalse(model.canApproveReview)
    model.respond(to: model.review!.token, approve: true)
    XCTAssertEqual(model.status, "Listening")
    model.receive(["event": "partial", "epoch": 0, "turn": 2, "text": "yes"])
    model.receive(["event": "reply", "epoch": 0, "turn": 2, "text": "yes"])
    for change: Message in [["id": "other"], ["epoch": 1], ["turn": 1]] {
      model.receive(final.merging(change) { _, new in new })
    }
    XCTAssertEqual(model.status, "Listening")
    model.receive(final)
    XCTAssertTrue(model.status.contains("name the action"))
    XCTAssertTrue(model.recentUtterances.isEmpty)
    XCTAssertTrue(model.review != nil)
    model.receive(onset)
    model.receive(final.merging(["text": "取消"]) { _, new in new })
    XCTAssertEqual(model.status, "Listening")
    model.presentConfirmation(nil)
  }

  @MainActor func testOnlyTheLiveReviewCanReleaseTheKeyboardAndProceed() {
    let model = Companion(
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: IsolatedAudio())
    model.active = true
    var releases = 0
    model.releaseCommandFocus = {
      releases += 1
      return releases > 1
    }
    func makeReview(_ lifetime: Double) -> Review {
      Review(
        id: "same", action: ["op": "press"],
        frame: Snapshot(
          surface: window, digest: Data([1]), time: 0, seq: 1),
        expires: ProcessInfo.processInfo.systemUptime + lifetime, preview: "local", binding: "",
        approval: .purchase)
    }
    let expired = makeReview(-1)
    model.presentConfirmation(expired)
    model.respond(to: expired.token, approve: true)
    let first = makeReview(20)
    model.presentConfirmation(first)
    model.draft = "Approve purchase"
    let next = makeReview(20)
    model.presentConfirmation(next)
    model.respond(to: first.token, approve: true)
    model.respond(to: next.token, approve: true)
    model.submit()
    XCTAssertTrue(model.status.contains("expired"))
    XCTAssertEqual(releases, 0)
    model.respond(to: next.token, approve: true)
    XCTAssertNotEqual(model.status, "Thinking…")
    XCTAssertEqual(releases, 1)
    model.draft = "Approve purchase"
    model.submit()
    XCTAssertEqual(releases, 2)
    XCTAssertEqual(model.status, "Thinking…")
  }

  @MainActor func testReviewedShortcutWaitsForExactPixelsAndAbortsOnLostAuthority() async throws {
    let frame = Snapshot(surface: window, digest: Data([1]), time: 0, seq: 5)
    let change = Snapshot(surface: window, digest: Data([2]), time: 1, seq: 6)
    let restored = Snapshot(surface: window, digest: Data([1]), time: 2, seq: 7)
    let review = Review(
      id: "test", action: ["op": "key"], frame: frame, expires: 30,
      preview: "local", binding: "", approval: .purchase)
    var polls = 0
    try await review.revalidate(
      current: {
        polls += 1
        return polls == 1 ? change : restored
      }, now: { 10 }, check: {})
    XCTAssertEqual(polls, 2)
    var hidden = restored
    hidden.foreground = false
    let other = Surface(app: window.app, pid: window.pid, id: 43, bounds: window.bounds)
    for (actual, expected) in [
      (hidden, "Review foreground changed"),
      (Snapshot(surface: other, digest: frame.digest, time: 2, seq: 8), "Review window changed"),
      (Snapshot(surface: window, digest: frame.digest, time: 2, seq: 4), "Review window changed"),
      (change, "Review image changed"),
    ] {
      do {
        try await review.revalidate(current: { actual }, now: { 10 }, check: {}, timeout: .zero)
        XCTFail("Changed review passed")
      } catch let failure as Failure { XCTAssertEqual(failure.message, expected) }
    }
    for cause in ["Review expired", "Review protected input", "Review permission changed"] {
      var attempts = 0
      do {
        try await review.revalidate(
          current: { attempts == 1 ? change : restored },
          now: { attempts == 1 && cause == "Review expired" ? 30 : 10 },
          check: {
            attempts += 1
            if attempts > 1 { throw Failure(cause) }
          })
        XCTFail("Lost authority passed")
      } catch let failure as Failure { XCTAssertEqual(failure.message, cause) }
    }
  }

  @MainActor func testExpiredTypedAnswerCannotBecomeANewCommand() {
    let model = Companion(
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: IsolatedAudio())
    model.active = true
    let frame = Snapshot(surface: window, digest: Data(), time: 0, seq: 1)
    model.presentConfirmation(
      Review(
        id: "one", action: ["op": "press"], frame: frame, expires: 100, preview: "test",
        binding: "local", approval: .purchase))
    model.draft = "Approve purchase"
    model.presentConfirmation(nil)
    model.submit()
    XCTAssertTrue(model.status.contains("expired"))
    XCTAssertEqual(model.draft, "")
    XCTAssertFalse(model.busy)
  }
}
