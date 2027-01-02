import AppKit
import Darwin

enum FileIssue: Error { case denied, conflict, unconfirmed }

/// Data-only request. The caller supplies roots and the committed user utterance.
struct FileCommand {
  let verb: String, folder: Bool, onDesktop: Bool
  let name: String, parent: String, destination: String, replacement: String, text: String

  fileprivate let usesPrevious: Bool
  init(_ d: [String: Any], request: String) throws {
    try self.init(d, request: request, previous: nil)
  }
  fileprivate init(_ d: [String: Any], request: String, previous: String?) throws {
    guard !request.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
      Set(d.keys).isSubset(of: [
        "op", "verb", "kind", "base", "name", "parent", "destination", "new_name", "text",
      ]),
      d.values.allSatisfy({ $0 is String }), d["op"] as? String == "file",
      let verb = d["verb"] as? String,
      ["create", "open", "append", "rename", "copy", "move", "trash", "restore"].contains(verb),
      let kind = d["kind"] as? String, ["file", "folder"].contains(kind),
      let base = d["base"] as? String, ["desktop", "current"].contains(base),
      let name = d["name"] as? String, !name.isEmpty || verb == "create"
    else { throw FileIssue.denied }
    self.verb = verb
    folder = kind == "folder"
    onDesktop = base == "desktop"
    self.name = name
    parent = d["parent"] as? String ?? ""
    destination = d["destination"] as? String ?? ""
    replacement = d["new_name"] as? String ?? ""
    text = d["text"] as? String ?? ""
    func folded(_ value: String) -> String {
      value.precomposedStringWithCompatibilityMapping.lowercased().filter { !$0.isWhitespace }
    }
    usesPrevious = !name.isEmpty && !folded(request).contains(folded(name))
    for (index, leaf) in [name, parent, destination, replacement].enumerated() where !leaf.isEmpty {
      guard leaf.utf8.count <= 240, !leaf.hasPrefix("."), !leaf.hasPrefix("~"),
        !leaf.hasSuffix("."),
        leaf == leaf.trimmingCharacters(in: .whitespacesAndNewlines),
        leaf.rangeOfCharacter(
          from: CharacterSet(charactersIn: "/:\\").union(.controlCharacters).union(.newlines))
          == nil,
        ![
          "app", "bundle", "pkg", "framework", "plugin", "workflow", "action", "command", "scpt",
          "terminal", "webloc", "url", "dmg", "prefpane",
        ].contains((leaf as NSString).pathExtension.lowercased()),
        folded(request).contains(folded(leaf))
          || (index == 0 && previous == leaf
            && ["append", "open", "rename", "copy", "move"].contains(verb))
      else { throw FileIssue.denied }
    }
    guard text.utf8.count <= 64000, !text.utf8.contains(0),
      text.isEmpty || (!folder && ["create", "append"].contains(verb)),
      verb != "append" || !text.isEmpty, verb != "rename" || !replacement.isEmpty,
      replacement.isEmpty || ["rename", "copy", "move"].contains(verb),
      destination.isEmpty || ["copy", "move"].contains(verb),
      !["copy", "move"].contains(verb) || !destination.isEmpty || !replacement.isEmpty
    else { throw FileIssue.denied }
  }
}

/// No path input or directory listing from the model. Mutations are no-replace.
final class FileWorkspace {
  private struct Identity: Equatable {
    let volume: dev_t
    let inode: ino_t
    let folder: Bool
    init(_ s: stat) throws {
      let type = s.st_mode & S_IFMT
      guard s.st_uid == geteuid(), type == S_IFDIR || (type == S_IFREG && s.st_nlink == 1)
      else { throw FileIssue.denied }
      volume = s.st_dev
      inode = s.st_ino
      folder = type == S_IFDIR
    }
    init(_ url: URL) throws {
      var s = stat()
      guard lstat(url.path, &s) == 0 else { throw FileIssue.denied }
      try self.init(s)
    }
  }
  private var discarded: (URL, URL, Identity, TimeInterval)?
  private var recent: (url: URL, identity: Identity, deadline: TimeInterval)?
  func reset() {
    recent = nil
    discarded = nil
  }
  func remember(_ url: URL, after command: FileCommand) throws {
    recent = nil
    if command.verb != "trash" {
      recent = (url, try Identity(url), ProcessInfo.processInfo.systemUptime + 120)
    }
  }
  func command(_ data: [String: Any], request: String) throws -> FileCommand {
    let previous = recent.flatMap {
      $0.deadline > ProcessInfo.processInfo.systemUptime ? $0.url.lastPathComponent : nil
    }
    return try FileCommand(data, request: request, previous: previous)
  }
  private let fm = FileManager.default
  private func dir(_ url: URL) throws -> Int32 {
    let id = try Identity(url)
    guard id.folder, url.standardizedFileURL.path == url.resolvingSymlinksInPath().path,
      (try url.resourceValues(forKeys: [.isPackageKey, .isAliasFileKey])).isPackage != true
    else { throw FileIssue.denied }
    let fd = open(url.path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_DIRECTORY)
    var s = stat()
    guard fd >= 0, fstat(fd, &s) == 0, (try? Identity(s)) == id else {
      if fd >= 0 { close(fd) }
      throw FileIssue.denied
    }
    return fd
  }
  private func encoded(_ text: String, for url: URL) throws -> Data {
    let ext = url.pathExtension.lowercased()
    guard ["docx", "rtf"].contains(ext) else { return Data(text.utf8) }
    let type: NSAttributedString.DocumentType = ext == "docx" ? .officeOpenXML : .rtf
    let attr = NSAttributedString(string: text)
    return try attr.data(
      from: NSRange(location: 0, length: attr.length), documentAttributes: [.documentType: type])
  }
  private func write(_ bytes: Data, to fd: Int32) throws {
    try bytes.withUnsafeBytes { p in
      var offset = 0
      while offset < p.count {
        let n = Darwin.write(fd, p.baseAddress!.advanced(by: offset), p.count - offset)
        guard n > 0 else { throw FileIssue.unconfirmed }
        offset += n
      }
    }
    guard fsync(fd) == 0 else { throw FileIssue.unconfirmed }
  }
  func apply(
    _ c: FileCommand, desktop: URL, current: URL?, trash: URL?, started: () -> Void = {},
    valid: () -> Bool
  ) throws -> URL {
    guard valid(), let base = c.onDesktop ? desktop : current else { throw FileIssue.denied }
    let baseID = try Identity(base)
    let folder = c.parent.isEmpty ? base : base.appendingPathComponent(c.parent)
    let fd = try dir(folder)
    defer { close(fd) }
    let folderID = try Identity(folder)
    func check() throws {
      guard valid(), try Identity(base) == baseID, try Identity(folder) == folderID else {
        throw FileIssue.denied
      }
    }
    var name = c.name
    var s = stat()
    if name.isEmpty {
      let stem =
        c.folder
        ? NSLocalizedString("Untitled Folder", comment: "New folder")
        : NSLocalizedString("Untitled", comment: "New file")
      for n in 1...1000 {
        name = stem + (n == 1 ? "" : " \(n)") + (c.folder ? "" : ".txt")
        if fstatat(fd, name, &s, AT_SYMLINK_NOFOLLOW) != 0 { break }
      }
    }
    let src = folder.appendingPathComponent(name)
    if c.verb == "create" {
      let bytes = c.folder ? Data() : try encoded(c.text, for: src)
      try check()
      if c.folder {
        guard mkdirat(fd, name, 0o700) == 0 else {
          throw errno == EEXIST ? FileIssue.conflict : FileIssue.denied
        }
        started()
      } else {
        let out = openat(fd, name, O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard out >= 0 else { throw errno == EEXIST ? FileIssue.conflict : FileIssue.denied }
        defer { close(out) }
        started()
        try write(bytes, to: out)
        guard fstat(out, &s) == 0, try Identity(s) == Identity(src),
          try Data(contentsOf: src) == bytes
        else { throw FileIssue.unconfirmed }
      }
      guard try Identity(src).folder == c.folder else { throw FileIssue.unconfirmed }
      return src
    }
    if c.verb == "restore" {
      guard let (original, stored, id, deadline) = discarded, original.path == src.path,
        id.folder == c.folder,
        ProcessInfo.processInfo.systemUptime < deadline, try Identity(stored) == id
      else { throw FileIssue.denied }
      try check()
      guard renameatx_np(AT_FDCWD, stored.path, fd, name, UInt32(RENAME_EXCL)) == 0 else {
        throw FileIssue.conflict
      }
      started()
      discarded = nil
      guard try Identity(src) == id else { throw FileIssue.unconfirmed }
      return src
    }
    guard fstatat(fd, name, &s, AT_SYMLINK_NOFOLLOW) == 0 else { throw FileIssue.denied }
    let id = try Identity(s)
    if c.usesPrevious {
      guard let recent, recent.deadline > ProcessInfo.processInfo.systemUptime,
        recent.url.path == src.path, recent.identity == id
      else { throw FileIssue.denied }
    }
    let values = try src.resourceValues(forKeys: [.isAliasFileKey, .isPackageKey])
    guard id.folder == c.folder, try Identity(src) == id, values.isAliasFile != true,
      values.isPackage != true
    else { throw FileIssue.denied }
    try check()
    switch c.verb {
    case "open":
      // Opening is performed by the main actor after checking foreground authority.
      guard c.folder || (s.st_mode & 0o111) == 0 else { throw FileIssue.denied }
      return src
    case "append":
      guard s.st_size <= 8 * 1024 * 1024, (s.st_mode & 0o111) == 0 else { throw FileIssue.denied }
      let data = try Data(contentsOf: src)
      guard !data.contains(0), String(data: data, encoding: .utf8) != nil else {
        throw FileIssue.denied
      }
      let out = openat(fd, name, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW)
      guard out >= 0 else { throw FileIssue.denied }
      defer { close(out) }
      var proof = stat()
      guard fstat(out, &proof) == 0, try Identity(proof) == id, proof.st_size == s.st_size,
        proof.st_mtimespec.tv_sec == s.st_mtimespec.tv_sec,
        proof.st_mtimespec.tv_nsec == s.st_mtimespec.tv_nsec
      else { throw FileIssue.denied }
      try check()
      started()
      let extra = Data(c.text.utf8)
      try write(extra, to: out)
      guard try Identity(src) == id, try Data(contentsOf: src) == data + extra else {
        throw FileIssue.unconfirmed
      }
      return src
    case "trash":
      var stored: URL
      guard try Identity(src) == id else { throw FileIssue.denied }
      if let trash {
        try fm.createDirectory(at: trash, withIntermediateDirectories: true)
        stored = trash.appendingPathComponent(UUID().uuidString)
        guard renameatx_np(fd, name, AT_FDCWD, stored.path, UInt32(RENAME_EXCL)) == 0 else {
          throw FileIssue.denied
        }
        started()
      } else {
        var result: NSURL?
        started()
        try fm.trashItem(at: src, resultingItemURL: &result)
        guard let result else { throw FileIssue.unconfirmed }
        stored = result as URL
      }
      guard try Identity(stored) == id, !fm.fileExists(atPath: src.path) else {
        throw FileIssue.unconfirmed
      }
      discarded = (src, stored, id, ProcessInfo.processInfo.systemUptime + 180)
      return stored
    case "rename", "move", "copy":
      let parent = c.destination.isEmpty ? folder : base.appendingPathComponent(c.destination)
      let dstName = c.replacement.isEmpty ? name : c.replacement
      let dst = parent.appendingPathComponent(dstName)
      let destination = try dir(parent)
      defer { close(destination) }
      guard !dst.path.hasPrefix(src.path + "/"), try Identity(parent).volume == id.volume,
        try Identity(src) == id
      else { throw FileIssue.denied }
      try check()
      if c.verb == "copy" {
        guard !fm.fileExists(atPath: dst.path) else { throw FileIssue.conflict }
        started()
        guard
          copyfile(
            src.path, dst.path, nil,
            copyfile_flags_t(COPYFILE_ALL | COPYFILE_EXCL | COPYFILE_NOFOLLOW | COPYFILE_RECURSIVE))
            == 0,
          try Identity(src) == id, fm.contentsEqual(atPath: src.path, andPath: dst.path)
        else { throw FileIssue.unconfirmed }
      } else {
        guard renameatx_np(fd, name, destination, dstName, UInt32(RENAME_EXCL)) == 0 else {
          throw FileIssue.conflict
        }
        started()
        guard try Identity(dst) == id, !fm.fileExists(atPath: src.path) else {
          throw FileIssue.unconfirmed
        }
      }
      return dst
    default: throw FileIssue.denied
    }
  }
}
