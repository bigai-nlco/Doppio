import AVFoundation
import XCTest

@testable import Doppio

final class PlaybackTests: XCTestCase {
  private func tone(_ count: Int) -> Data {
    let integers = (0..<count).map { i in
      Int16(8192 * sin(2 * Double.pi * 500 * Double(i) / 24000)).littleEndian
    }
    return integers.withUnsafeBytes { Data($0) }
  }

  func testOfflineRenderPausesAtTheNextSampleAndDropsOnlyOnDiscard() throws {
    let engine = AVAudioEngine()
    let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: 24000, channels: 1))
    try engine.enableManualRenderingMode(.offline, format: format, maximumFrameCount: 256)
    let output = try SpeechOutput(engine: engine, dedicated: false, meter: nil)
    try engine.start()
    defer {
      output.stop()
      engine.stop()
    }
    let buffer = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 256))
    func render() throws -> [Int] {
      let status = try engine.renderOffline(128, to: buffer)
      XCTAssertEqual(status, .success)
      let pcm = try XCTUnwrap(buffer.floatChannelData)
      return (0..<Int(buffer.frameLength)).map { Int((pcm[0][$0] * 32768).rounded()) }
    }
    let samples = (1...512).map { Int16($0).littleEndian }
    output.playback("pause")
    XCTAssertTrue(output.play(samples.withUnsafeBytes { Data($0) }))
    XCTAssertTrue(try render().allSatisfy { $0 == 0 })
    output.playback("resume")
    XCTAssertTrue(try render() == Array(1...128))
    output.playback("pause")
    XCTAssertTrue(try render().allSatisfy { $0 == 0 })
    output.playback("resume")
    XCTAssertTrue(try render() == Array(129...256))
    output.playback("discard")
    output.playback("resume")
    XCTAssertTrue(try render().allSatisfy { $0 == 0 })
  }

  func testHeadsetRequiresSettledInputProfile() {
    var startup = HeadsetStartup()
    XCTAssertFalse(startup.input(rate: 48000, channels: 2, at: 0))
    XCTAssertFalse(startup.input(rate: 48000, channels: 2, at: 0.2))
    XCTAssertFalse(startup.input(rate: 24000, channels: 1, at: 0.5))
    XCTAssertFalse(startup.input(rate: 24000, channels: 1, at: 0.72))
    XCTAssertTrue(startup.input(rate: 24000, channels: 1, at: 0.82))
    XCTAssertFalse(startup.input(rate: 0, channels: 1, at: 1))
  }

  func testPCM16DecodesBothHeadsetChannels() throws {
    let decoder = try XCTUnwrap(SpeechPCM(rate: 24000, channels: 2))
    let raw = Data([0, 128, 255, 255, 0, 0, 0, 64, 255, 127])
    let buffer = try XCTUnwrap(decoder.decode(raw)).buffer
    XCTAssertEqual(buffer.frameLength, 5)
    XCTAssertEqual(buffer.format.sampleRate, 24000)
    XCTAssertFalse(buffer.format.isInterleaved)
    let channels = try XCTUnwrap(buffer.floatChannelData)
    for i in 0...1 {
      XCTAssertEqual(
        Array(UnsafeBufferPointer(start: channels[i], count: 5)),
        [-1, -1.0 / 32768, 0, 0.5, 32767.0 / 32768] as [Float])
    }
    XCTAssertNil(decoder.decode(Data()))
    XCTAssertNil(decoder.decode(Data([0, 1, 2])))
    XCTAssertNil(decoder.decode(Data(repeating: 1, count: SpeechPCM.maximumSamples * 2 + 2)))
    XCTAssertNil(SpeechPCM(rate: 0, channels: 2))
    XCTAssertNil(SpeechPCM(rate: 48000, channels: 0))
  }

  func testStreamingResamplerAndPeakAcrossFormats() throws {
    for rate in [16000.0, 24000, 44100, 48000] {
      let decoder = try XCTUnwrap(SpeechPCM(rate: rate, channels: 2))
      let meter = PlaybackMeter()
      let packet = tone(1920)
      for _ in 0..<10 {
        let output = try XCTUnwrap(decoder.decode(packet)).buffer
        XCTAssertEqual(output.format.channelCount, 2)
        XCTAssertEqual(output.format.sampleRate, rate)
        let planes = try XCTUnwrap(output.floatChannelData)
        for i in stride(from: 0, to: Int(output.frameLength), by: 73) {
          XCTAssertEqual(planes[0][i], planes[1][i], accuracy: 0.00001)
        }
        meter.observe(output)
      }
      meter.close()
      meter.observe(try XCTUnwrap(decoder.decode(packet)).buffer)
      let values = meter.report
      XCTAssertEqual(
        Double(try XCTUnwrap(values["render_frames"] as? Int)), 0.8 * rate, accuracy: 128)
      XCTAssertEqual(values["render_nonzero_rms_windows"] as? Int, 10)
      XCTAssertEqual(try XCTUnwrap(values["render_peak"] as? Double), 0.25, accuracy: 0.01)
      XCTAssertEqual(try XCTUnwrap(values["render_rms"] as? Double), 0.177, accuracy: 0.01)
      XCTAssertEqual(values["render_invalid_samples"] as? Int, 0)
      decoder.reset()
      let silence = try XCTUnwrap(decoder.decode(Data(repeating: 0, count: packet.count))).buffer
      let quiet = PlaybackMeter()
      quiet.observe(silence)
      XCTAssertEqual(quiet.report["render_nonzero_rms_windows"] as? Int, 0)
    }
  }

  /// Enable manual mode before touching any engine node. This exercises the
  /// real player and mixer without opening a hardware input or output device.
  @MainActor func testManualOutputGraphAndCutoff() throws {
    let engine = AVAudioEngine()
    let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: 48000, channels: 2))
    try engine.enableManualRenderingMode(.offline, format: format, maximumFrameCount: 4096)
    let speaker = try SpeechOutput(engine: engine, dedicated: true, meter: nil)
    defer {
      speaker.stop()
      engine.stop()
      engine.disableManualRenderingMode()
    }
    try engine.start()
    XCTAssertTrue(speaker.play(tone(1920)))
    XCTAssertTrue(speaker.play(tone(1920)))
    let buffer = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 4096))
    XCTAssertEqual(try engine.renderOffline(3840, to: buffer), .success)
    let meter = PlaybackMeter()
    meter.observe(buffer)
    XCTAssertGreaterThan(try XCTUnwrap(meter.report["render_rms"] as? Double), 0.1)
    speaker.silence()
    XCTAssertEqual(speaker.queued, 0)
    XCTAssertEqual(try engine.renderOffline(3840, to: buffer), .success)
    let after = PlaybackMeter()
    after.observe(buffer)
    XCTAssertEqual(after.report["render_nonzero_rms_windows"] as? Int, 0)
  }
}
