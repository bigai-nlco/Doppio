import Darwin
import Foundation

/// A directory move is a single no-replace rename, never a copy/delete pair.
struct FolderTransfer {
  let source: FolderNavigation
  let destination: FolderNavigation
  struct Proof {
    let root: FolderIdentity
    let source: FolderIdentity
    let destination: FolderIdentity
  }

  init?(_ action: Message, request: String) {
    func named(_ key: String) -> FolderNavigation? {
      guard let leaf = action[key] as? String,
        !leaf.unicodeScalars.contains(where: { $0.properties.generalCategory == .format })
      else { return nil }
      return FolderNavigation(
        ["op": "open_folder", "target": "desktop", "name": leaf, "selection": "named"],
        request: request)
    }
    guard action.count == 4, action["op"] as? String == "move_folder",
      action["target"] as? String == "desktop", let source = named("name"),
      let destination = named("destination"),
      source.name.caseInsensitiveCompare(destination.name) != .orderedSame
    else { return nil }
    self.source = source
    self.destination = destination
  }

  func proof(in root: URL) throws -> Proof {
    var info = stat()
    guard lstat(root.path, &info) == 0, info.st_mode & S_IFMT == S_IFDIR, info.st_uid == geteuid()
    else { throw Failure("Desktop folder unresolved") }
    let source = try source.resolve(in: root, last: nil)
    let destination = try destination.resolve(in: root, last: nil)
    guard source.device == info.st_dev, destination.device == info.st_dev,
      source.inode != destination.inode
    else { throw Failure("Desktop folder unresolved") }
    return Proof(
      root: FolderIdentity(root.lastPathComponent, info), source: source, destination: destination)
  }

  func move(in root: URL, proof: Proof, valid: () -> Bool, started: () -> Void) throws {
    let fd = try DesktopFolder.directory(root)
    defer { close(fd) }
    let to = openat(fd, destination.name, O_DIRECTORY | O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
    guard to >= 0 else { throw Failure("Desktop folder unresolved") }
    defer { close(to) }
    var info = stat()
    func matches(_ identity: FolderIdentity) -> Bool {
      info.st_uid == geteuid() && info.st_mode & S_IFMT == S_IFDIR
        && FolderIdentity(identity.name, info) == identity
    }
    func stable() -> Bool {
      fstat(fd, &info) == 0 && matches(proof.root) && proof.root.matches(root)
        && fstat(to, &info) == 0 && matches(proof.destination)
        && fstatat(fd, destination.name, &info, AT_SYMLINK_NOFOLLOW) == 0
        && matches(proof.destination)
    }
    try Task.checkCancellation()
    guard valid(), source.name == proof.source.name, destination.name == proof.destination.name,
      stable(), fstatat(fd, source.name, &info, AT_SYMLINK_NOFOLLOW) == 0 && matches(proof.source)
    else { throw Failure("Review authority changed") }
    guard renameatx_np(fd, source.name, to, source.name, UInt32(RENAME_EXCL)) == 0
    else { throw Failure(errno == EEXIST ? "Desktop name occupied" : "Desktop move failed") }
    started()
    guard stable(), fstatat(fd, source.name, &info, AT_SYMLINK_NOFOLLOW) < 0, errno == ENOENT,
      fstatat(to, source.name, &info, AT_SYMLINK_NOFOLLOW) == 0, matches(proof.source)
    else { throw Failure("Desktop move unconfirmed") }
  }
}
