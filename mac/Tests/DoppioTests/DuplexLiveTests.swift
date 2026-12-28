import AppKit
import XCTest

@testable import Doppio

/// Signed service, actual speech clients, local detector and muted audio hardware.
/// No microphone, global events or personal window is connected to this session.
final class DuplexLiveTests: XCTestCase {
  @MainActor func testSpeechOverlap() async throws {
    let dir = try XCTUnwrapOrSkip(ProcessInfo.processInfo.environment["DOPPIO_DUPLEX_CLIPS"])
    let clips = try (0...5).map { try Data(contentsOf: URL(fileURLWithPath: dir + "/\($0)")) }
    let audio = MutedOutput()
    let defaults = UserDefaults(suiteName: UUID().uuidString)!
    let model = Companion(
      defaults: defaults,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: audio)
    model.keepFocus = true
    model.voice = true
    model.routineActions = false
    let now = { ProcessInfo.processInfo.systemUptime }
    var pending = Data()
    var ended: Double?
    var audible: [Double] = []
    var pcm: [Double] = []
    var committed: [Double] = []
    var idle = 0
    var replies = 0
    var errors = 0
    var serial = 0
    var finished = 0
    var paused = 0
    var resumed = 0
    var interruptions: [Double] = []
    audio.heard = { audible.append($0) }
    audio.suspended = {
      if $0 {
        paused += 1
        interruptions.append(now())
      } else {
        resumed += 1
      }
    }
    model.connect()
    defer { model.quit() }
    let receive = model.bridge.onMessage
    model.bridge.onMessage = { message in
      switch message["event"] as? String {
      case "pcm": pcm.append(now())
      case "pcm_end": finished += 1
      case "utterance": committed.append(now())
      case "idle": idle += 1
      case "reply": replies += 1
      case "invalidate":
        serial += 1
        interruptions.append(now())
      case "question", "error", "fatal", "mic_error", "action", "target_window":
        errors += 1
        if ["action", "target_window"].contains(message["event"] as? String ?? "") { return }
      default: break
      }
      receive(message)
    }
    func wait(_ limit: Double = 24, _ condition: () -> Bool) async throws {
      let deadline = now() + limit
      while !condition() {
        guard now() < deadline else { throw Failure("Timed out in the duplex test") }
        try await Task.sleep(for: .milliseconds(10))
      }
    }
    try await wait(55) { model.ready }
    model.start(microphone: true, closePreferences: false)
    try await wait { model.active && model.listening && idle > 0 }
    let feeding = Task { @MainActor in
      let origin = now()
      var tick = 0
      while !Task.isCancelled {
        let count = min(640, pending.count)
        audio.feed?(Data(pending.prefix(count)) + Data(count: 640 - count))
        pending.removeFirst(count)
        if count > 0 && pending.isEmpty { ended = now() }
        tick += 1
        try await Task.sleep(for: .seconds(max(0, origin + Double(tick) * 0.02 - now())))
      }
    }
    defer { feeding.cancel() }
    try await Task.sleep(for: .milliseconds(500))
    func ms(_ instant: Double?, _ start: Double) -> Int {
      instant.map { Int(($0 - start) * 1000) } ?? -1
    }
    func speak(_ i: Int) async throws -> Double {
      ended = nil
      pending = clips[i]
      try await wait { ended != nil }
      return try XCTUnwrap(ended)
    }
    var late = 0
    for i in [0, 1, 2, 3, 5, 4] {
      let initialIdle = idle
      let initialPCM = pcm.count
      let initialAudible = audible.count
      let initialEnd = finished
      let initialCommits = committed.count
      if i == 0 || i == 5 {
        let end = try await speak(i)
        try await wait {
          idle > initialIdle && (finished > initialEnd || errors > 0) && !audio.playbackPending
        }
        let first = ms(audible.dropFirst(initialAudible).first, end)
        if !(0...2000).contains(first) { late += 1 }
        print(
          "DUPLEX input", i, first, ms(committed.dropFirst(initialCommits).first, end),
          ms(pcm.dropFirst(initialPCM).first, end), errors)
      } else {
        let start = now()
        model.draft = "请用中文连贯地介绍四季的变化，大约八十个字。"
        model.submit()
        try await wait {
          pcm.count >= initialPCM + 4 && audible.count > initialAudible && audio.playbackPending
        }
        try await Task.sleep(for: .milliseconds(350))
        let first = ms(audible.dropFirst(initialAudible).first, start)
        if !(0...2000).contains(first) { late += 1 }
        let began = now()
        let stopCount = interruptions.count
        let prior = serial
        let priorPCM = pcm.count
        let pauseCount = paused
        let resumeCount = resumed
        let priorIdle = idle
        let end = try await speak(i)
        try await wait {
          idle > priorIdle || committed.count > initialCommits || finished > initialEnd
        }
        try await wait(35) {
          !model.busy && !audio.playbackPending && (finished > initialEnd || serial != prior)
        }
        try await Task.sleep(for: .milliseconds(200))
        let kept = serial == prior && finished > initialEnd && pcm.count > priorPCM
        let handoff = committed.count > initialCommits && serial != prior
        let firstAfter = ms(audible.first(where: { $0 >= end }), end)
        if i == 3 && !(0...2000).contains(firstAfter) { late += 1 }
        let stop = ms(interruptions.dropFirst(stopCount).first, began)
        XCTAssertTrue((0...2000).contains(stop), "No timely playback pause for overlap \(i)")
        if i == 1 || i == 2 {
          XCTAssertTrue(kept && !handoff, "Lost the original turn during overlap \(i)")
          XCTAssertEqual(paused - pauseCount, 1)
          XCTAssertEqual(resumed - resumeCount, 1)
          XCTAssertTrue((0...2000).contains(firstAfter), "No timely resumption for overlap \(i)")
        } else {
          XCTAssertTrue(handoff && !kept, "Did not retire the previous turn for overlap \(i)")
          XCTAssertEqual(resumed, resumeCount)
        }
        print(
          "DUPLEX overlap", i, first, stop, firstAfter, kept, handoff, paused - pauseCount,
          resumed - resumeCount, errors)
      }
      fflush(stdout)
      if i == 4 { break }
      model.cancelTask()
      try await Task.sleep(for: .milliseconds(350))
    }
    print("DUPLEX summary", late, errors, replies)
    XCTAssertEqual(errors, 0)
    XCTAssertEqual(late, 0)
  }
}
private func XCTUnwrapOrSkip(_ value: String?) throws -> String {
  guard let value else { throw XCTSkip("Requires generated speech and the signed native runner") }
  return value
}
