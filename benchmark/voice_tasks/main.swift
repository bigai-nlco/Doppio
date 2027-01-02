// Only local temporary directories are accepted. No Finder, GUI launches or external paths.
import AppKit

let root = URL(fileURLWithPath: FileManager.default.currentDirectoryPath).resolvingSymlinksInPath()
guard root.lastPathComponent == "desktop",
  root.deletingLastPathComponent().lastPathComponent.hasPrefix("voice-check-"),
  root.path.hasPrefix(FileManager.default.temporaryDirectory.resolvingSymlinksInPath().path + "/")
else { exit(2) }
let store = FileWorkspace()
while let line = readLine() {
  var ok = false
  do {
    guard let parts = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [Any],
      parts.count == 2,
      let request = parts[0] as? String, var data = parts[1] as? [String: Any]
    else { exit(3) }
    if data["op"] as? String == "create_folder" {
      data = [
        "op": "file", "verb": "create", "kind": "folder", "base": "desktop", "name": data["name"]!,
      ]
    }
    let command = try store.command(data, request: request)
    let item = try store.apply(
      command, desktop: root, current: root.appendingPathComponent("Finder"),
      trash: root.appendingPathComponent("Trash"), valid: { true })
    try store.remember(item, after: command)
    ok = item.isFileURL
  } catch {}
  print(ok ? "{\"ok\":true}" : "{\"ok\":false}")
  fflush(stdout)
}
