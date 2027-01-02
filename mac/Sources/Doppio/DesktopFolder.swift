import AppKit
import Darwin
import Foundation

/// The desktop root is resolved locally. The wire supplies one leaf, never a path.
struct DesktopFolder {
  let name: String

  init?(_ action: Message, request: String) {
    guard action.count == 3, action["op"] as? String == "create_folder",
      action["target"] as? String == "desktop", let name = action["name"] as? String,
      !request.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
      name.utf8.count <= 240, name.unicodeScalars.count <= 100, !name.hasPrefix("."),
      !name.hasSuffix("."), name == name.trimmingCharacters(in: .whitespacesAndNewlines),
      name.rangeOfCharacter(
        from: CharacterSet(charactersIn: "/:\\").union(.controlCharacters)
          .union(.newlines)) == nil,
      name.isEmpty || request.contains(name)
    else { return nil }
    self.name =
      name.isEmpty ? NSLocalizedString("Untitled Folder", comment: "Desktop folder") : name
  }

  /// Opening the Desktop may involve a macOS privacy prompt. Leave the main
  /// actor free to revoke the request, then recheck its authority before mkdir.
  @MainActor func create(valid: () -> Bool) async throws -> FolderIdentity {
    let root = try await Task.detached(priority: .userInitiated) {
      guard
        let desktop = FileManager.default.urls(for: .desktopDirectory, in: .userDomainMask).first
      else { throw Failure("Desktop folder unavailable") }
      return try Self.directory(desktop)
    }.value
    defer { close(root) }
    return try create(in: root, valid: valid)
  }

  static func directory(_ root: URL) throws -> Int32 {
    let descriptor = open(root.path, O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
    guard descriptor >= 0 else { throw Failure("Desktop folder unavailable") }
    var info = stat()
    guard fstat(descriptor, &info) == 0, info.st_uid == geteuid() else {
      close(descriptor)
      throw Failure("Desktop folder unavailable")
    }
    return descriptor
  }

  @discardableResult func create(in root: Int32, valid: () -> Bool) throws -> FolderIdentity {
    try Task.checkCancellation()
    guard valid() else { throw Failure("Review authority changed") }
    // Atomic no-replace creation. Do not enumerate files, follow links or try a
    // different name after a collision or an uncertain result.
    guard mkdirat(root, name, 0o700) == 0 else {
      if errno == EEXIST { throw Failure("Desktop name occupied") }
      throw Failure("Desktop creation failed")
    }
    var item = stat()
    guard fstatat(root, name, &item, AT_SYMLINK_NOFOLLOW) == 0,
      (item.st_mode & S_IFMT) == S_IFDIR, item.st_uid == geteuid()
    else { throw Failure("Desktop creation unconfirmed") }
    return FolderIdentity(name, item)
  }
}

/// Private identity. The model never receives a path or a directory listing.
struct FolderIdentity: Equatable {
  let name: String
  let device: dev_t
  let inode: ino_t
  let birth: timespec

  init(_ name: String, _ info: stat) {
    self.name = name
    device = info.st_dev
    inode = info.st_ino
    birth = info.st_birthtimespec
  }
  static func == (lhs: Self, rhs: Self) -> Bool {
    lhs.name == rhs.name && lhs.device == rhs.device && lhs.inode == rhs.inode
      && lhs.birth.tv_sec == rhs.birth.tv_sec && lhs.birth.tv_nsec == rhs.birth.tv_nsec
  }

  func matches(_ url: URL) -> Bool {
    var info = stat()
    return url.isFileURL && lstat(url.path, &info) == 0 && info.st_mode & S_IFMT == S_IFDIR
      && info.st_uid == geteuid() && FolderIdentity(url.lastPathComponent, info) == self
  }
}

struct FolderNavigation {
  let selection: String
  let name: String
  init?(_ data: Message, request: String) {
    guard data.count == 4, data["op"] as? String == "open_folder",
      data["target"] as? String == "desktop",
      let kind = data["selection"] as? String, ["unique", "named", "last_created"].contains(kind),
      let leaf = data["name"] as? String, (kind == "named") == !leaf.isEmpty,
      DesktopFolder(["op": "create_folder", "target": "desktop", "name": leaf], request: request)
        != nil
    else { return nil }
    name = leaf
    selection = kind
  }

  func resolve(in root: URL, last: FolderIdentity?) throws -> FolderIdentity {
    let fd = try DesktopFolder.directory(root)
    defer { close(fd) }
    let unresolved = Failure("Desktop folder unresolved")
    let names: [String]
    switch selection {
    case "last_created":
      guard let last else { throw unresolved }
      names = [last.name]
    case "named": names = [name]
    default:
      let children = try FileManager.default.contentsOfDirectory(
        at: root, includingPropertiesForKeys: nil, options: .skipsHiddenFiles)
      guard children.count <= 1024 else { throw unresolved }
      names = children.map(\.lastPathComponent)
    }
    var selected: FolderIdentity?
    for leaf in names {
      var info = stat()
      guard fstatat(fd, leaf, &info, AT_SYMLINK_NOFOLLOW) == 0 else { throw unresolved }
      guard info.st_mode & S_IFMT == S_IFDIR else { continue }
      let url = root.appendingPathComponent(leaf, isDirectory: true)
      let attributes = try url.resourceValues(forKeys: [.isPackageKey, .isHiddenKey])
      guard attributes.isPackage == false, attributes.isHidden == false else { continue }
      guard info.st_uid == geteuid(), selected == nil else { throw unresolved }
      selected = FolderIdentity(leaf, info)
    }
    guard let selected, selection != "last_created" || selected == last else { throw unresolved }
    return selected
  }

  @MainActor func enter(last: FolderIdentity?, valid: () -> Bool, started: () throws -> Void)
    async throws
  {
    let (root, selected) = try await Task.detached(priority: .userInitiated) {
      guard let url = FileManager.default.urls(for: .desktopDirectory, in: .userDomainMask).first
      else { throw Failure("Desktop folder unavailable") }
      return (url, try resolve(in: url, last: last))
    }.value
    try await Self.show(selected, in: root, valid: valid, started: started)
  }

  @MainActor static func show(
    _ selected: FolderIdentity, in root: URL, valid: () -> Bool, started: () throws -> Void
  ) async throws {
    let url = root.appendingPathComponent(selected.name, isDirectory: true)
    let viewer = FinderWindows.beforeOpening(selected.name)
    let rootFD = try DesktopFolder.directory(root)
    defer { close(rootFD) }
    let childFD = openat(rootFD, selected.name, O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
    guard childFD >= 0 else { throw Failure("Desktop folder unresolved") }
    defer { close(childFD) }
    var info = stat()
    guard fstat(childFD, &info) == 0, FolderIdentity(selected.name, info) == selected,
      selected.matches(url), !Task.isCancelled, valid()
    else { throw Failure("Review authority changed") }
    // Ask the file viewer to display a directory. Never invoke its default handler.
    try started()
    guard NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: url.path)
    else { throw Failure("Finder navigation unconfirmed") }
    let end = ContinuousClock.now.advanced(by: .seconds(3))
    while ContinuousClock.now < end {
      try Task.checkCancellation()
      if let finder = NSWorkspace.shared.frontmostApplication,
        finder.bundleIdentifier == "com.apple.finder"
      {
        let app = AXUIElementCreateApplication(finder.processIdentifier)
        AXUIElementSetMessagingTimeout(app, 0.1)
        if let value = Accessibility.attribute(app, kAXFocusedWindowAttribute),
          CFGetTypeID(value) == AXUIElementGetTypeID(),
          selected.matches(url)
        {
          let focused = value as! AXUIElement
          var document: CFTypeRef?
          let status = AXUIElementCopyAttributeValue(
            focused, kAXDocumentAttribute as CFString, &document)
          if status == .success {
            guard
              let shown = (document as? URL) ?? (document as? String).flatMap(URL.init(string:)),
              selected.matches(shown)
            else {
              throw Failure("Finder navigation unconfirmed")
            }
            return
          }
          // Finder can expose AXDocument but return no value for directories.
          // Never substitute a title for a conflicting document or an AX error.
          if status == .noValue, let viewer, viewer.pid == finder.processIdentifier,
            viewer.confirmed(focused, selected.name), selected.matches(url)
          {
            return
          }
        }
      }
      try await Task.sleep(for: .milliseconds(80))
    }
    throw Failure("Finder navigation unconfirmed")
  }
}

/// Finder can omit document URLs. Bind the handoff to a single new
/// WindowServer window and a matching, independently focused AX document.
/// An already open or renamed window cannot verify this transition.
private struct FinderWindows {
  let pid: pid_t
  let originals: [CGWindowID]

  @MainActor static func beforeOpening(_ name: String) -> Self? {
    let instances = NSRunningApplication.runningApplications(
      withBundleIdentifier: "com.apple.finder")
    guard instances.count == 1, let finder = instances.first else { return nil }
    let pid = finder.processIdentifier
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 0.1)
    guard let ids = read(pid),
      let windows = Accessibility.attribute(app, kAXWindowsAttribute) as? [AXUIElement],
      windows.count <= 64,
      windows.allSatisfy({ window in
        Accessibility.attribute(window, kAXTitleAttribute) as? String != name
      })
    else { return nil }
    return Self(pid: pid, originals: ids)
  }

  private static func read(_ pid: pid_t) -> [CGWindowID]? {
    guard
      let list = CGWindowListCopyWindowInfo(.excludeDesktopElements, kCGNullWindowID) as? [Message]
    else { return nil }
    let owned = list.filter {
      $0[kCGWindowOwnerPID as String] as? pid_t == pid && $0[kCGWindowLayer as String] as? Int == 0
    }
    let ids = owned.compactMap { $0[kCGWindowNumber as String] as? CGWindowID }
    guard ids.count == owned.count, ids.count <= 64 else { return nil }
    return ids
  }

  func confirmed(_ focused: AXUIElement, _ name: String) -> Bool {
    guard let window = Surface.front(), window.pid == pid,
      let windows = Self.read(pid),
      FolderNavigation.isNewFocus(before: originals, after: windows, focused: window.id),
      WindowDirectory.focused(window) == true,
      Accessibility.attribute(focused, kAXTitleAttribute) as? String == name,
      Accessibility.attribute(focused, kAXSubroleAttribute) as? String == kAXStandardWindowSubrole,
      Accessibility.attribute(focused, kAXMainAttribute) as? Bool == true,
      Accessibility.attribute(focused, kAXMinimizedAttribute) as? Bool == false,
      let proxy = Accessibility.attribute(focused, kAXProxyAttribute),
      CFGetTypeID(proxy) == AXUIElementGetTypeID()
    else { return false }
    return true
  }
}

extension FolderNavigation {
  static func isNewFocus<T: Equatable>(before: [T], after: [T], focused: T) -> Bool {
    after.count == before.count + 1 && !before.contains(focused)
      && after.contains(focused) && before.allSatisfy { after.contains($0) }
  }
}
