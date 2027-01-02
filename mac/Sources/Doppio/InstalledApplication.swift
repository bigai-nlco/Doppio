import AppKit
import CryptoKit

/// Plain GUI launches only. Paths, executables and the inventory stay on the Mac.
struct InstalledApplication: Equatable {
  let name: String
  let bundle: String
  let url: URL
  let key: String

  var aliases: [String] {
    var names = Set<String>()
    let words = name.split(separator: " ")
    if words.count > 1, let product = bundle.split(separator: ".").last, product.count >= 4 {
      for i in 1..<words.count {
        let alias = String(words.prefix(i).compactMap(\.first)) + words.dropFirst(i).joined()
        if alias.lowercased() == product.lowercased() { names.insert(String(product)) }
      }
    }
    let localized = (FileManager.default.displayName(atPath: url.path) as NSString)
      .deletingPathExtension
    if url.pathExtension == "app", localized != name,
      (2...80).contains(localized.unicodeScalars.count),
      localized.range(of: #"^[\p{L}\p{N} ._+-]+$"#, options: .regularExpression) != nil
    {
      names.insert(localized)
    }
    return names.sorted()
  }
  var descriptor: Message {
    var result: Message = ["name": name, "bundle": bundle, "key": key]
    let alternative = aliases
    if !alternative.isEmpty { result["aliases"] = alternative }
    return result
  }

  static func read(_ url: URL) -> Self? {
    let name = url.deletingPathExtension().lastPathComponent
    guard url.pathExtension == "app", url.resolvingSymlinksInPath().path == url.path,
      (2...80).contains(name.unicodeScalars.count),
      name.range(of: #"^[\p{L}\p{N} ._+-]+$"#, options: .regularExpression) != nil,
      let app = Bundle(url: url), let id = app.bundleIdentifier,
      Surface.permitsApplication(id),
      id.range(of: #"^[a-zA-Z0-9][a-zA-Z0-9._-]{1,199}$"#, options: .regularExpression) != nil,
      app.infoDictionary?["CFBundlePackageType"] as? String == "APPL",
      app.infoDictionary?["LSBackgroundOnly"] as? Bool != true,
      app.infoDictionary?["LSUIElement"] as? Bool != true,
      let binary = app.executableURL, binary.lastPathComponent != "applet",
      binary.resolvingSymlinksInPath().deletingLastPathComponent().path
        == url.appendingPathComponent("Contents/MacOS").path,
      FileManager.default.isExecutableFile(atPath: binary.path)
    else { return nil }
    var identity = id + "|" + url.path
    for file in [url, url.appendingPathComponent("Contents/Info.plist"), binary] {
      var info = stat()
      guard lstat(file.path, &info) == 0, info.st_mode & S_IFMT == (file == url ? S_IFDIR : S_IFREG)
      else { return nil }
      identity +=
        "|\(info.st_dev):\(info.st_ino):\(info.st_ctimespec.tv_sec):\(info.st_ctimespec.tv_nsec)"
    }
    let token = SHA256.hash(data: Data(identity.utf8)).prefix(8).map { String(format: "%02x", $0) }
      .joined()
    return Self(name: name, bundle: id, url: url, key: "app_" + token)
  }

  static func discover(excluding: Set<String>) -> [Self] {
    let manager = FileManager.default
    let roots = manager.urls(
      for: .applicationDirectory, in: [.localDomainMask, .userDomainMask, .systemDomainMask])
    let candidates = Set(
      roots.flatMap {
        root -> [URL] in
        guard
          let scan = manager.enumerator(
            at: root, includingPropertiesForKeys: [.isPackageKey],
            options: [.skipsHiddenFiles, .skipsPackageDescendants])
        else { return [] }
        var apps = [URL]()
        for case let url as URL in scan {
          if url.pathExtension == "app" {
            apps.append(url)
            scan.skipDescendants()
          } else if scan.level >= 8 {
            scan.skipDescendants()
          }
        }
        return apps
      }
    ).compactMap { read($0) }.filter { !excluding.contains($0.bundle) }
    let names = Dictionary(grouping: candidates, by: { $0.name.lowercased() })
    let bundles = Dictionary(grouping: candidates, by: \.bundle)
    return Array(
      candidates.filter {
        names[$0.name.lowercased()]?.count == 1 && bundles[$0.bundle]?.count == 1
      }.sorted { $0.name < $1.name }.prefix(256))
  }

  func matches(_ request: String) -> Bool {
    let options: String.CompareOptions = [.caseInsensitive, .widthInsensitive]
    return ([name] + aliases).contains { label in
      let normalized = label.precomposedStringWithCompatibilityMapping.folding(
        options: options, locale: nil)
      let body = normalized.filter { !$0.isWhitespace }.map {
        NSRegularExpression.escapedPattern(for: String($0))
      }.joined(separator: #"\s*"#)
      return !body.isEmpty
        && request.precomposedStringWithCompatibilityMapping.folding(options: options, locale: nil)
          .range(
            of: "(?<![a-z0-9])" + body + "(?![a-z0-9])", options: .regularExpression) != nil
    }
  }
}
