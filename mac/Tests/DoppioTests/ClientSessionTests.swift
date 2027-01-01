import XCTest

@testable import Doppio

/// Offline event delivery. Never connect a service, start a sensor or launch an application.
final class ClientSessionTests: XCTestCase {
  func testAudioAndActionAreTimedIndependentlyOncePerTurn() {
    var timing = TurnTiming(from: 12.5)
    XCTAssertEqual(timing.firstAudio(), 12.5)
    XCTAssertNil(timing.firstAudio())
    XCTAssertEqual(timing.firstAction(), 12.5)
    XCTAssertNil(timing.firstAction())
    timing = TurnTiming(from: 18)
    XCTAssertEqual(timing.firstAction(), 18)
    XCTAssertEqual(timing.firstAudio(), 18)
    timing = TurnTiming()
    XCTAssertNil(timing.firstAction())
    XCTAssertNil(timing.firstAudio())
  }

  @MainActor func testLatencyPrefersNativeReceiptOverAudioOrProposal() {
    let model = listeningSession()
    func metric(_ name: String, _ value: Double) {
      model.receive(["event": "metric", "epoch": 0, "turn": 1, "name": name, "ms": value])
    }
    metric("first_output_ms", 120)
    XCTAssertTrue(model.latency.isEmpty)
    metric("first_audible_ms", 930)
    XCTAssertEqual(model.latency, "First audio 930 ms")
    metric("first_applied_ms", 2350)
    XCTAssertEqual(model.latency, "First action receipt 2350 ms")
    metric("first_audible_ms", 2500)
    XCTAssertEqual(model.latency, "First action receipt 2350 ms")
    model.receive(["event": "invalidate", "epoch": 0, "turn": 2])
    metric("first_applied_ms", 100)
    XCTAssertTrue(model.latency.isEmpty)
  }

  @MainActor func testSlowTurnsNeverInventStatusOrAudio() async throws {
    let audio = TestPlayback()
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: audio)
    model.bindSession()
    model.ready = true
    model.keepFocus = true
    model.start()
    defer { model.stop() }
    model.draft = "下一页"
    model.submit()
    model.receive(["event": "invalidate", "epoch": 1, "turn": 1, "submission": 1])
    model.receive([
      "event": "status", "message": "Thinking…", "epoch": 1, "turn": 1, "progress_voice": true,
    ])
    try await Task.sleep(for: .milliseconds(1350))
    XCTAssertEqual(model.status, "Thinking…")
    XCTAssertTrue(model.reply.isEmpty)
    XCTAssertEqual(audio.blocks, 0)

    model.mic = true
    model.receive(["event": "invalidate", "epoch": 1, "turn": 2, "voice_commit": true])
    model.receive(["event": "utterance", "epoch": 1, "turn": 2, "text": "Next page"])
    model.receive([
      "event": "status", "message": "Thinking…", "epoch": 1, "turn": 2,
      "progress_voice": true, "voice_elapsed_ms": 3100,
    ])
    try await Task.sleep(for: .milliseconds(50))
    XCTAssertEqual(model.status, "Thinking…")
    XCTAssertEqual(audio.blocks, 0)
    model.receive(["event": "reply", "epoch": 1, "turn": 2, "text": "Answer", "spoken": true])
    model.receive(["event": "idle", "epoch": 1, "turn": 2])
    XCTAssertFalse(model.busy)
    XCTAssertEqual(audio.blocks, 0)
    model.receive(["event": "pcm", "epoch": 1, "turn": 2, "pcm": "AAA="])
    XCTAssertEqual(audio.blocks, 1)
  }

  @MainActor private func typedSession(_ audio: TestPlayback) -> Companion {
    let model = Companion(
      defaults: UserDefaults(suiteName: UUID().uuidString)!,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: audio)
    model.bindSession()
    model.ready = true
    model.keepFocus = true
    model.voice = true
    model.start()
    return model
  }

  @MainActor private func playback(
    _ model: Companion, _ command: String, submission: Int? = nil
  ) {
    var message: Message = [
      "event": "status", "epoch": 1, "turn": 1, "message": "Thinking…", "playback": command,
    ]
    if let submission { message["submission"] = submission }
    model.receive(message)
  }

  @MainActor func testOverlappingAcknowledgementKeepsTheCommittedEdit() {
    let model = typedSession(TestPlayback())
    defer { model.stop() }
    model.draft = "Edit the title"
    model.submit()
    model.draft = "Acknowledgement"
    model.submit()
    model.receive(["event": "invalidate", "epoch": 1, "turn": 1, "submission": 1])
    playback(model, "hold", submission: 2)
    playback(model, "resume")
    XCTAssertEqual(model.committedRequest, "Edit the title")
    model.draft = "Change the subtitle"
    model.submit()
    model.receive(["event": "invalidate", "epoch": 1, "turn": 2, "submission": 3])
    XCTAssertEqual(model.committedRequest, "Change the subtitle")
    model.receive(["event": "invalidate", "epoch": 1, "turn": 3, "submission": 2])
    XCTAssertTrue(model.committedRequest.isEmpty)
  }

  @MainActor func testTypedHoldQueuesOnlyInFlightPlaybackUntilRelease() {
    let audio = TestPlayback()
    let model = typedSession(audio)
    defer { model.stop() }
    model.receive(["event": "invalidate", "epoch": 1, "turn": 1])
    model.draft = "Acknowledgement"
    model.submit()
    let pcm: Message = ["event": "pcm", "epoch": 1, "turn": 1, "pcm": "AQA="]
    model.receive(pcm)
    model.receive(["event": "pcm", "epoch": 1, "turn": 1, "pcm": "AgA="])
    playback(model, "hold", submission: 1)
    model.receive(pcm)
    XCTAssertEqual(audio.queued, [Data([1, 0]), Data([2, 0])])
    XCTAssertEqual(audio.blocks, 0)
    playback(model, "resume")
    model.receive(pcm)
    XCTAssertEqual(audio.played, [Data([1, 0]), Data([2, 0]), Data([1, 0])])
  }

  @MainActor func testEarlierReleaseCannotPlayThroughNewerSubmission() {
    let audio = TestPlayback()
    let model = typedSession(audio)
    defer { model.stop() }
    model.receive(["event": "invalidate", "epoch": 1, "turn": 1])
    model.draft = "First"
    model.submit()
    let pcm: Message = ["event": "pcm", "epoch": 1, "turn": 1, "pcm": "AQA="]
    model.receive(pcm)
    model.draft = "Second"
    model.submit()
    playback(model, "hold", submission: 1)
    playback(model, "resume")
    model.receive(pcm)
    XCTAssertEqual(audio.queued.count, 2)
    XCTAssertEqual(audio.blocks, 0)
    playback(model, "hold", submission: 2)
    playback(model, "discard")
    XCTAssertTrue(audio.queued.isEmpty)
    XCTAssertEqual(audio.blocks, 0)
  }

  @MainActor func testReplacementAndTakeoverDiscardInFlightAudio() {
    for takeover in [false, true] {
      let audio = TestPlayback()
      let model = typedSession(audio)
      defer { model.stop() }
      model.receive(["event": "invalidate", "epoch": 1, "turn": 1])
      model.draft = "Replacement"
      model.submit()
      model.receive(["event": "pcm", "epoch": 1, "turn": 1, "pcm": "AQA="])
      XCTAssertEqual(audio.queued.count, 1)
      if takeover {
        model.takeControl()
        model.receive(["event": "invalidate", "epoch": 1, "turn": 2, "takeover": 1])
      } else {
        model.receive(["event": "invalidate", "epoch": 1, "turn": 2, "submission": 1])
      }
      playback(model, "resume")
      XCTAssertTrue(audio.queued.isEmpty)
      XCTAssertEqual(audio.blocks, 0)
    }
  }

  @MainActor private func listeningSession() -> Companion {
    let model = Companion()
    model.active = true
    model.mic = true
    model.receive(["event": "invalidate", "epoch": 0, "turn": 1])
    model.receive(["event": "listening", "epoch": 0, "turn": 1])
    return model
  }

  @MainActor func testSpeechReadoutTracksTwoCommittedTurnsOnly() {
    let model = listeningSession()
    model.receive(["event": "partial", "epoch": 0, "turn": 1, "text": "tentative"])
    XCTAssertTrue(model.recentUtterances.isEmpty)
    model.receive(["event": "invalidate", "epoch": 0, "turn": 2])
    model.receive(["event": "utterance", "epoch": 0, "turn": 2, "text": "  First command "])
    model.receive(["event": "status", "epoch": 0, "turn": 2, "message": "Thinking…"])
    model.receive(["event": "reply", "epoch": 0, "turn": 2, "text": "A reply"])
    model.receive(["event": "utterance", "epoch": 0, "turn": 2, "text": "duplicate"])
    XCTAssertEqual(model.recentUtterances, ["First command"])
    XCTAssertTrue(model.compact)
    model.receive(["event": "invalidate", "epoch": 0, "turn": 3])
    XCTAssertTrue(model.reply.isEmpty)
    XCTAssertTrue(model.partial.isEmpty)
    model.receive(["event": "partial", "epoch": 0, "turn": 3, "text": "provisional correction"])
    model.receive(["event": "invalidate", "epoch": 0, "turn": 4])
    model.receive(["event": "utterance", "epoch": 0, "turn": 4, "text": "换成蓝色"])
    model.receive(["event": "invalidate", "epoch": 0, "turn": 3])
    model.receive(["event": "utterance", "epoch": 0, "turn": 3, "text": "stale"])
    model.receive(["event": "reply", "epoch": 0, "turn": 3, "text": "obsolete"])
    model.receive(["event": "utterance", "epoch": 1, "turn": 4, "text": "wrong epoch"])
    XCTAssertTrue(model.reply.isEmpty)
    XCTAssertEqual(model.recentUtterances, ["换成蓝色", "First command"])
    model.receive(["event": "invalidate", "epoch": 0, "turn": 5])
    model.receive(["event": "utterance", "epoch": 0, "turn": 5, "text": "   "])
    XCTAssertEqual(model.recentUtterances.count, 2)
    let long = String(repeating: "あ", count: 500)
    model.receive(["event": "utterance", "epoch": 0, "turn": 5, "text": long])
    XCTAssertEqual(model.recentUtterances, [String(long.prefix(239)) + "…", "换成蓝色"])
    model.receive(["event": "idle", "epoch": 0, "turn": 5])
    XCTAssertEqual(model.recentUtterances.count, 2)
  }

  @MainActor func testPhysicalTakeoverWaitsForMatchingBarrier() {
    let model = listeningSession()
    model.takeControl()
    model.receive(["event": "invalidate", "epoch": 0, "turn": 2])
    model.receive(["event": "reply", "epoch": 0, "turn": 2, "text": "obsolete"])
    XCTAssertTrue(model.reply.isEmpty)
    model.receive(["event": "invalidate", "epoch": 0, "turn": 3, "takeover": 1])
    model.receive(["event": "invalidate", "epoch": 0, "turn": 4])
    model.receive(["event": "utterance", "epoch": 0, "turn": 4, "text": "a correction"])
    XCTAssertTrue(model.active && model.listening)
    XCTAssertEqual(model.recentUtterances, ["a correction"])
  }

  @MainActor func testPrivacyChangesAndCancellationEraseSpeech() {
    for operation in ["clear", "cancel", "pause", "stop", "micOff", "micError"] {
      let model = listeningSession()
      let message: Message = ["event": "utterance", "epoch": 0, "turn": 1, "text": "A command"]
      model.receive(message)
      XCTAssertEqual(model.recentUtterances.count, 1)
      model.receive(["event": "partial", "epoch": 0, "turn": 1, "text": "in progress"])
      switch operation {
      case "clear": model.clearSpeechReadout()
      case "cancel": model.cancelTask()
      case "pause": model.pause()
      case "stop": model.stop()
      case "micOff": model.mic = false
      default: model.receive(["event": "mic_error", "epoch": 0, "turn": 1])
      }
      model.receive(message)
      XCTAssertTrue(model.recentUtterances.isEmpty, operation)
      XCTAssertTrue(model.partial.isEmpty, operation)
    }
  }

  @MainActor func testNonVoiceAndUncommittedInputStayOutOfReadout() {
    let model = Companion(
      readDesktopAccess: {
        DesktopAccess(accessibility: true, screenRecording: true)
      }, capture: IsolatedCapture(), activity: IsolatedActivity())
    model.ready = true
    let speak = model.voice
    model.voice = false
    defer {
      model.stop()
      model.voice = speak
    }
    model.start()
    model.receive(["event": "invalidate", "epoch": 1, "turn": 1])
    model.receive(["event": "utterance", "epoch": 1, "turn": 1, "text": "wrong mode"])
    model.mic = true
    model.receive(["event": "utterance", "epoch": 1, "turn": 1, "text": "before listening"])
    model.receive(["event": "listening", "epoch": 1, "turn": 1])
    model.draft = "typed input"
    model.submit()
    model.receive(["event": "utterance", "epoch": 1, "turn": 1, "text": "superseded"])
    model.receive(["event": "invalidate", "epoch": 1, "turn": 2])
    model.receive(["event": "status", "epoch": 1, "turn": 2, "message": "Thinking…"])
    XCTAssertTrue(model.recentUtterances.isEmpty)
  }

  @MainActor func testPremiereUsesVerifiedVersionThenLegacyIdentifier() {
    let version = "com.adobe.PremierePro.27"
    let legacy = "com.adobe.PremierePro"
    let url = URL(fileURLWithPath: "/Applications/Premiere.app")
    var lookedUp: [String] = []
    let preferred = Adapters.installed(
      "premiere",
      locate: {
        lookedUp.append($0)
        return url
      }, identify: { _ in version })
    XCTAssertEqual(lookedUp, [version])
    XCTAssertEqual(preferred?.id, version)
    XCTAssertEqual(preferred?.url, url)
    let fallback = Adapters.installed(
      "premiere", locate: { $0 == legacy ? url : nil }, identify: { _ in legacy })
    XCTAssertEqual(fallback?.id, legacy)
    XCTAssertNil(
      Adapters.installed("premiere", locate: { _ in url }, identify: { _ in version + ".beta" }))
    XCTAssertNil(Adapters.installed("premiere", locate: { _ in nil }))
    XCTAssertNil(
      Adapters.installed(
        version,
        locate: { _ in
          XCTFail("Not an app key")
          return url
        }))
  }
}
