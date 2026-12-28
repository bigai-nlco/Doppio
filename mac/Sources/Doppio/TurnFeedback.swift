import AVFoundation
import Foundation

/// Arm only on committed turns. Device playback and successful dispatch retire the
/// same deadline. A progress notice has no transcript and cannot answer a question.
@MainActor final class TurnFeedback {
  static let budget: TimeInterval = 2
  static let outputReserve: TimeInterval = 0.85
  private var deadline: Task<Void, Never>?
  private(set) var origin: TimeInterval?
  private(set) var responded = false
  private(set) var awaitingVoice = false

  static func prepare() {
    LocalCue.chinese.prepare()
    LocalCue.english.prepare()
  }

  static func isNotice(_ text: String) -> Bool {
    text == LocalCue.chinese.text || text == LocalCue.english.text
  }

  func arm(
    chinese: Bool, spoken: Bool, elapsed: TimeInterval = 0,
    fire: @escaping (String, [Data]) -> Void
  ) {
    // Reaching ASR final or receiving the service acknowledgement does
    // not restart an existing local deadline.
    guard origin == nil else { return }
    origin = ProcessInfo.processInfo.systemUptime - elapsed
    let cue = chinese ? LocalCue.chinese : LocalCue.english
    if spoken { cue.prepare() }
    let delay = max(0, Self.budget - Self.outputReserve - elapsed)
    deadline = Task { [weak self] in
      do { try await Task.sleep(for: .seconds(delay)) } catch { return }
      guard let self, !Task.isCancelled else { return }
      self.deadline = nil
      fire(cue.text, spoken ? cue.audio : [])
    }
  }

  func reply(spoken: Bool) {
    if spoken { awaitingVoice = true } else { cancel() }
  }

  func effect() -> TimeInterval? {
    guard let origin, !responded else { return nil }
    responded = true
    deadline?.cancel()
    deadline = nil
    awaitingVoice = false
    return origin
  }

  func cancel() {
    origin = nil
    responded = false
    deadline?.cancel()
    deadline = nil
    awaitingVoice = false
  }
}

/// Synthesize only the two fixed system notices, once per process, into memory.
/// Use the regular player for interruption, echo cancellation and device routing.
@MainActor private final class LocalCue {
  static let chinese = LocalCue("正在处理。", "zh-CN")
  static let english = LocalCue("Working on it.", "en-US")
  let text: String
  private let language: String
  private var synthesizer: AVSpeechSynthesizer?
  private(set) var audio: [Data] = []

  init(_ text: String, _ language: String) {
    self.text = text
    self.language = language
  }

  func prepare() {
    guard audio.isEmpty, synthesizer == nil else { return }
    let synth = AVSpeechSynthesizer()
    synthesizer = synth
    let phrase = AVSpeechUtterance(string: text)
    phrase.voice = AVSpeechSynthesisVoice(language: language)
    let decoder = PCMConverter(rate: 24000)
    var samples = Data()
    synth.write(phrase) { [weak self] buffer in
      guard let pcm = buffer as? AVAudioPCMBuffer else { return }
      // The macOS speech writer terminates installed voices with a single frame.
      if pcm.frameLength <= 1 {
        let rendered = samples
        Task { @MainActor in
          self?.audio = stride(from: 0, to: rendered.count, by: 1920).map {
            rendered.subdata(in: $0..<min(rendered.count, $0 + 1920))
          }
          self?.synthesizer = nil
        }
      } else if let (block, _) = decoder.samples(pcm), samples.count + block.count <= 96000 {
        samples.append(block)
      }
    }
  }
}
