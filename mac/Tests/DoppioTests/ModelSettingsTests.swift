import AppKit
import SwiftUI
import XCTest

@testable import Doppio

final class ModelSettingsTests: XCTestCase {
  private func draft(_ role: ModelRole) throws -> ModelDraft {
    try ModelDraft(
      role: role,
      response: [
        "revision": "version", "has_key": true,
        "fields": [
          "model": "configured", "base_url": "https://example.invalid/v1", "key_env": "OLD_KEY",
          "voice": "Primary", "mandarin_voice": "Secondary", "wire": "batch",
        ],
      ])
  }

  func testNoKeyReadbackOrImplicitTransfer() throws {
    var form = try draft(.reasoning)
    XCTAssertEqual(form.auth, .saved)
    var changes = try XCTUnwrap(form.request["changes"] as? Message)
    XCTAssertNil(changes["key_env"])
    XCTAssertNil(changes["api_key"])
    XCTAssertNil(changes["wire"])
    form.auth = .inline
    form.key = "temporary"
    form.setURL("https://new.example.invalid/v1")
    XCTAssertFalse(form.canKeepKey)
    XCTAssertTrue(form.key.isEmpty && form.keyEnv.isEmpty)
    changes = try XCTUnwrap(form.request["changes"] as? Message)
    XCTAssertEqual(changes["api_key"] as? String, "")
    XCTAssertEqual(changes["key_env"] as? String, "")
  }

  func testSpeechProviderPresetsAndFieldsAreIndependent() throws {
    var asr = try draft(.asr)
    var tts = try draft(.tts)
    asr.select(.elevenlabs)
    XCTAssertEqual(asr.modelID, "scribe_v2_realtime")
    XCTAssertTrue(asr.baseURL.hasPrefix("wss://"))
    XCTAssertEqual(asr.auth, .inline)
    XCTAssertEqual(tts.api, .batch)
    asr.language = "zh"
    let recognition = try XCTUnwrap(asr.request["changes"] as? Message)
    XCTAssertEqual(recognition["language"] as? String, "zh")
    XCTAssertNil(recognition["voice"])
    tts.select(.elevenlabs)
    XCTAssertTrue(tts.voice.isEmpty && tts.mandarinVoice.isEmpty)
    XCTAssertTrue(tts.baseURL.hasPrefix("https://"))
    tts.voice = "voiceID"
    let speech = try XCTUnwrap(tts.request["changes"] as? Message)
    XCTAssertEqual(speech["voice"] as? String, "voiceID")
    XCTAssertNil(speech["mandarin_voice"])
    XCTAssertNil(speech["language"])
    tts.select(.dashscope)
    XCTAssertEqual(tts.voice, "Cherry")
    XCTAssertTrue(tts.baseURL.hasPrefix("wss://"))
    let dash = try XCTUnwrap(tts.request["changes"] as? Message)
    XCTAssertTrue(dash["mandarin_voice"] is NSNull)
    tts.select(.vllm)
    XCTAssertTrue(tts.baseURL.hasPrefix("http://"))
    XCTAssertEqual(tts.auth, .none)
    XCTAssertEqual(asr.language, "zh")
    XCTAssertEqual(asr.api, .elevenlabs)
  }

  func testStreamingPresetAndPrivateNetworkConsent() throws {
    var asr = try draft(.asr)
    var tts = try draft(.tts)
    asr.select(.sglang)
    tts.select(.sglang)
    XCTAssertEqual(asr.baseURL, "ws://127.0.0.1:8000/v1")
    XCTAssertEqual(tts.baseURL, "http://127.0.0.1:8001/v1")
    XCTAssertEqual(tts.voice, "default")
    XCTAssertEqual(asr.auth, .none)
    asr.language = "zh"
    asr.setURL("ws://10.0.0.2:8000/v1")
    asr.allowPrivateHTTP = true
    let values = try XCTUnwrap(asr.request["changes"] as? Message)
    XCTAssertEqual(values["wire"] as? String, "sglang")
    XCTAssertEqual(values["language"] as? String, "zh")
    XCTAssertEqual(values["allow_private_http"] as? Bool, true)
    XCTAssertEqual(values["decode_interval_ms"] as? Int, 600)
    XCTAssertEqual(values["silence_ms"] as? Int, 300)
    asr.setURL("ws://10.0.0.3:8000/v1")
    XCTAssertFalse(asr.allowPrivateHTTP)
  }

  @MainActor func testEditorAndReloadUseTheSameDisposableConfiguration() async throws {
    let root = (0..<4).reduce(URL(fileURLWithPath: #filePath)) { url, _ in
      url.deletingLastPathComponent()
    }
    let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: temp, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: temp) }
    let file = temp.appendingPathComponent("credentials.yaml")
    try FileManager.default.copyItem(
      at: root.appendingPathComponent("config/credentials.example.yaml"), to: file)
    let old = Bridge(environment: [
      "DOPPIO_ROOT": root.path, "DOPPIO_CONFIG": file.path,
      "DOPPIO_ENV": "/dev/null", "DOPPIO_METRICS_PATH": "",
    ])
    let suite = UUID().uuidString
    let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let capture = IsolatedCapture()
    let audio = IsolatedAudio()
    let model = Companion(
      defaults: defaults,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: capture, activity: IsolatedActivity(), audio: audio, bridge: old)
    defer { model.quit() }
    let client = ModelSettingsClient()
    defer { client.stop() }
    let response = try await client.request(["role": "tts"], using: old)
    var form = try ModelDraft(role: .tts, response: response)
    form.select(.elevenlabs)
    XCTAssertFalse(form.complete)
    form.voice = "voiceID"
    form.key = UUID().uuidString
    XCTAssertTrue(form.complete)
    var bad = form
    bad.voice = "../invalid"
    do {
      _ = try await client.request(bad.request, using: old)
      XCTFail("An invalid voice ID must not change the file")
    } catch let failure as Failure {
      XCTAssertFalse(failure.message.contains(form.key))
    }
    let result = try await client.request(form.request, using: old)
    XCTAssertEqual(result["saved"] as? Bool, true)
    let readback = try await client.request(["role": "tts"], using: old)
    XCTAssertFalse(String(describing: readback).contains(form.key))
    XCTAssertFalse(defaults.dictionaryRepresentation().description.contains(form.key))
    let saved = try ModelDraft(role: .tts, response: readback)
    XCTAssertEqual(saved.auth, .saved)
    XCTAssertEqual(saved.api, .elevenlabs)
    XCTAssertEqual(saved.voice, form.voice)
    // Simulate a previous session without ever sending audio to a running helper.
    model.bindSession()
    model.receive(["event": "ready"])
    model.start(microphone: true)
    XCTAssertTrue(model.active && audio.recording && capture.started)
    model.draft = "unsent"
    model.reloadModels()
    XCTAssertFalse(model.active || model.mic || capture.started || audio.recording)
    XCTAssertTrue(model.paused)
    model.prepareDesktopLaunch()
    XCTAssertFalse(model.automaticStartPending)
    XCTAssertEqual(model.draft, "unsent")
    old.onMessage(["event": "ready", "endpoints": ["tts": "stale"]])
    XCTAssertFalse(model.ready)
    let clock = ContinuousClock()
    let deadline = clock.now.advanced(by: .seconds(10))
    while !model.ready && clock.now < deadline { try await Task.sleep(for: .milliseconds(20)) }
    old.onExit()
    XCTAssertTrue(model.ready)
    XCTAssertTrue(model.paused)
    XCTAssertTrue(model.endpoints["tts"]?.contains(form.modelID) == true)
    XCTAssertTrue(model.missing.contains("reasoning"))
    XCTAssertFalse(model.missing.contains("tts"))
    XCTAssertFalse(model.active || model.mic || model.automaticStartPending)
    XCTAssertEqual(model.bridge.configURL, file)
    let next = try await client.request(["role": "asr"], using: model.bridge)
    XCTAssertEqual(try ModelDraft(role: .asr, response: next).api, .sglang)
  }

  @MainActor func testMissingRecognitionKeyOnlyBlocksMicrophone() throws {
    let suite = UUID().uuidString
    let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let model = Companion(
      defaults: defaults,
      readDesktopAccess: { DesktopAccess(accessibility: true, screenRecording: true) },
      capture: IsolatedCapture(), activity: IsolatedActivity(), audio: IsolatedAudio())
    model.receive(["event": "ready", "missing": ["asr"]])
    var opened: SettingsTab?
    model.openSettings = { opened = $0 }
    model.toggleMic()
    XCTAssertEqual(opened, .models)
    XCTAssertFalse(model.active || model.mic)
    model.start()
    XCTAssertTrue(model.active && !model.mic)
    model.stop()
  }

  @MainActor func testProviderFormsFitTheSheet() throws {
    for role in ModelRole.allCases {
      for provider in (role == .asr || role == .tts ? SpeechAPI.allCases : [.vllm]) {
        var form = try draft(role)
        if role == .asr || role == .tts { form.select(provider) }
        let view = NSHostingView(
          rootView: ModelForm(draft: .constant(form))
            .padding(22).frame(width: 490).background(Color(nsColor: .windowBackgroundColor)))
        view.setFrameSize(view.fittingSize)
        view.layoutSubtreeIfNeeded()
        XCTAssertEqual(view.bounds.width, 490)
        XCTAssertGreaterThan(view.bounds.height, 120)
        XCTAssertLessThan(view.bounds.height, 420)
        if let path = ProcessInfo.processInfo.environment["DOPPIO_SETTINGS_PREVIEW"] {
          for theme in [NSAppearance.Name.aqua, .darkAqua] {
            view.appearance = NSAppearance(named: theme)
            view.layoutSubtreeIfNeeded()
            let bitmap = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: view.bounds))
            view.cacheDisplay(in: view.bounds, to: bitmap)
            let data = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
            let name = "\(path)-\(role.rawValue)-\(provider.rawValue)-\(theme.rawValue).png"
            try data.write(to: URL(fileURLWithPath: name))
          }
        }
      }
    }
  }
}
