import CoreGraphics
import ImageIO
import Vision

/// Local nomination only for editors without a usable visible-range attribute.
/// No new screen capture. Only the focused editor crop reaches Vision.
enum VisibleText {
  struct Crop {
    let pixels: CGRect
    let screen: CGRect

    init?(field: CGRect, window: CGRect, width: Int, height: Int) {
      guard !window.isEmpty, (1...1536).contains(width), (1...1536).contains(height) else {
        return nil
      }
      let area = field.intersection(window)
      guard !area.isEmpty else { return nil }
      let sx = CGFloat(width) / window.width
      let sy = CGFloat(height) / window.height
      let x = ceil((area.minX - window.minX) * sx)
      let y = ceil((area.minY - window.minY) * sy)
      let w = floor((area.maxX - window.minX) * sx) - x
      let h = floor((area.maxY - window.minY) * sy) - y
      guard w >= 8, h >= 8 else { return nil }
      pixels = CGRect(x: x, y: y, width: w, height: h)
      screen = CGRect(
        x: window.minX + x / sx, y: window.minY + y / sy, width: w / sx, height: h / sy)
    }

    func center(_ box: CGRect) -> CGPoint? {
      guard !box.isEmpty, CGRect(x: 0, y: 0, width: 1, height: 1).contains(box) else { return nil }
      return CGPoint(
        x: screen.minX + screen.width * box.midX,
        y: screen.maxY - screen.height * box.midY)
    }
  }

  static func nominate(_ text: String, field: CGRect, window: CGRect, image: Data) async throws
    -> CGPoint
  {
    let worker = Task.detached(priority: .userInitiated) { () throws -> CGPoint in
      guard !Task.isCancelled, image.count <= 2_000_000,
        let source = CGImageSourceCreateWithData(image as CFData, nil),
        let full = CGImageSourceCreateImageAtIndex(source, 0, nil),
        let crop = Crop(field: field, window: window, width: full.width, height: full.height),
        let part = full.cropping(to: crop.pixels)
      else { throw Failure("Exact text unavailable") }
      let request = VNRecognizeTextRequest()
      request.recognitionLevel = .accurate
      request.usesLanguageCorrection = false
      request.automaticallyDetectsLanguage = true
      let reader = VNImageRequestHandler(cgImage: part)
      do { try reader.perform([request]) } catch { throw Failure("Exact text unavailable") }
      guard !Task.isCancelled, let lines = request.results, lines.count <= 80 else {
        throw Failure("Exact text unavailable")
      }
      var result: CGPoint?
      for line in lines {
        guard let candidate = line.topCandidates(1).first else { continue }
        let value = candidate.string
        guard let range = value.range(of: text, options: .literal) else { continue }
        guard result == nil, value[range.upperBound...].range(of: text, options: .literal) == nil
        else { throw Failure("Text occurs more than once") }
        guard candidate.confidence >= 0.90,
          let box = try? candidate.boundingBox(for: range), let point = crop.center(box.boundingBox)
        else { throw Failure("Exact text unavailable") }
        result = point
      }
      guard let result else { throw Failure("Exact text unavailable") }
      return result
    }
    return try await withTaskCancellationHandler {
      let point = try await worker.value
      try Task.checkCancellation()
      return point
    } onCancel: {
      worker.cancel()
    }
  }
}
