import AppKit

@testable import Doppio

/// Hardware-free transport for test clients. Never binds a host window.
final class IsolatedCapture: Capture {
  private(set) var started = false
  private(set) var starts = 0
  var hasWindow = true
  var hasFrame = true
  override var ready: Bool { started && hasFrame }
  override func start(_ approved: Surface) {
    starts += 1
    started = true
  }
  override func stop() { started = false }
  override func initialSurface() -> Surface? {
    guard hasWindow else { return nil }
    return Surface(
      app: "dev.doppio.fixture", pid: 1, id: 7, bounds: CGRect(x: 0, y: 0, width: 640, height: 400))
  }
  override func canSubmit() -> Bool { ready }
  override func acceptsAnnotation(window: String?) -> Bool { ready && window == nil }
}

@MainActor final class IsolatedActivity: ActivityMonitoring {
  private(set) var available = false
  var allow = true
  func start(_ input: @escaping (NSEvent, Bool) -> Void) { available = allow }
  func stop() { available = false }
}

/// Count audio queued by the client without opening a device.
final class TestPlayback: Audio {
  private(set) var blocks = 0
  override func start(mic: Bool, voice: Bool, send: @escaping (Data) -> Void) throws {}
  override func play(_ data: Data) -> Bool {
    blocks += 1
    return true
  }
}

/// Record microphone lifecycle without inspecting a route or opening a device.
final class IsolatedAudio: Audio {
  var authorized = true
  var permissionReply: (@Sendable (Bool) -> Void)?
  private(set) var recording = false
  private(set) var starts = 0

  override var hasMicrophone: Bool { true }
  override var microphoneAuthorized: Bool { authorized }
  override func requestMicrophoneAccess(_ completion: @escaping @Sendable (Bool) -> Void) {
    permissionReply = completion
  }
  override func start(mic: Bool, voice: Bool, send: @escaping (Data) -> Void) throws {
    recording = mic
    if mic { starts += 1 }
  }
  override func stop() { recording = false }
}
