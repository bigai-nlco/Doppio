import AppKit
import ImageIO
import UniformTypeIdentifiers

private final class ResourceSession: NSObject, URLSessionTaskDelegate {
  func urlSession(
    _ session: URLSession, task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse,
    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
  ) { completionHandler(nil) }
}

/// The host resolves the verified link. No generated URL, cookies, referrer, redirect or executable format.
@MainActor enum ImageDownload {
  static func save(_ data: Message, on target: Surface, valid: () -> Bool, started: () -> Void)
    async throws
  {
    guard target.app == Chrome.bundle, data.count == 3, let id = data["id"] as? String,
      let base = data["base"] as? String, ["desktop", "downloads"].contains(base),
      let directory = FileManager.default.urls(
        for: base == "desktop" ? .desktopDirectory : .downloadsDirectory, in: .userDomainMask
      ).first,
      directory.resolvingSymlinksInPath().path == directory.path,
      let control = Accessibility.visible(target).first(where: {
        $0.id == id && $0.role == "AXLink"
      })
    else { throw FileIssue.denied }
    let link = try await BrowserLink.resolve(
      ["op": "press", "id": id], control: control, on: target)
    guard valid(), let url = link.resource(on: target),
      let type = UTType(filenameExtension: url.pathExtension),
      [UTType.png, .jpeg, .gif, .heic, .webP, .tiff].contains(type)
    else { throw FileIssue.denied }
    let name = url.lastPathComponent
    guard !name.hasPrefix("."), name.utf8.count <= 200,
      name.rangeOfCharacter(from: CharacterSet(charactersIn: "/:\\").union(.controlCharacters))
        == nil
    else { throw FileIssue.denied }
    let destination = directory.appendingPathComponent(name)
    guard !FileManager.default.fileExists(atPath: destination.path) else {
      throw FileIssue.conflict
    }
    let configuration = URLSessionConfiguration.ephemeral
    configuration.httpCookieStorage = nil
    configuration.urlCredentialStorage = nil
    configuration.timeoutIntervalForResource = 7
    let session = URLSession(
      configuration: configuration, delegate: ResourceSession(), delegateQueue: nil)
    defer { session.invalidateAndCancel() }
    let (stream, response) = try await session.bytes(from: url)
    let limit = 12 * 1024 * 1024
    guard let http = response as? HTTPURLResponse, http.statusCode == 200, http.url == url,
      http.mimeType?.hasPrefix("image/") == true, response.expectedContentLength <= limit
    else { throw FileIssue.denied }
    var image = Data()
    for try await byte in stream {
      guard image.count < limit else { throw FileIssue.denied }
      image.append(byte)
      if image.count % 65536 == 0 {
        try Task.checkCancellation()
        await Task.yield()
      }
    }
    guard let src = CGImageSourceCreateWithData(image as CFData, nil),
      CGImageSourceGetStatus(src) == .statusComplete,
      CGImageSourceGetType(src) as String? == type.identifier,
      link.resource(on: target) == url, directory.resolvingSymlinksInPath().path == directory.path,
      valid()
    else { throw FileIssue.denied }
    started()
    try image.write(to: destination, options: .withoutOverwriting)
    guard try Data(contentsOf: destination) == image else { throw FileIssue.unconfirmed }
  }
}
