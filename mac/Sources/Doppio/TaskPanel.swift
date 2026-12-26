import SwiftUI

/// Only explicit notes and counts cross sessions. Live titles stay in memory.
@MainActor final class TaskNotes: ObservableObject {
  struct Note: Codable, Identifiable {
    let id: UUID
    let text: String
    var steps: Int
    var proposals: Int
    var restore: Bool? = nil
    var constraints: String? = nil
    var remaining: String? = nil
    var priority: String? = nil

    var key: String { id.uuidString.replacingOccurrences(of: "-", with: "").lowercased() }
  }

  private let key = "taskNotes.v1"
  private let defaults: UserDefaults
  @Published private(set) var items: [Note] = []
  private(set) var readable = true

  init(defaults: UserDefaults) {
    self.defaults = defaults
    guard defaults.object(forKey: key) != nil else { return }
    guard let data = defaults.data(forKey: key), data.count <= 65536,
      let notes = try? PropertyListDecoder().decode([Note].self, from: data),
      notes.count <= 16, Set(notes.map(\.id)).count == notes.count,
      notes.allSatisfy({
        (1...240).contains($0.text.unicodeScalars.count)
          && ($0.constraints ?? "").unicodeScalars.count <= 160
          && ($0.remaining ?? "").unicodeScalars.count <= 160
          && ["high", "normal", "low"].contains($0.priority ?? "normal")
          && (0...Int(Int32.max)).contains($0.steps) && (0...Int(Int32.max)).contains($0.proposals)
      })
    else {
      readable = false
      return
    }
    items = notes
  }

  var saved: [Message] {
    items.compactMap { note -> Message? in
      guard note.restore == true else { return nil }
      return [
        "constraints": note.constraints ?? "", "remaining": note.remaining ?? "",
        "priority": note.priority ?? "normal",
        "key": note.key, "goal": note.text, "steps": note.steps, "proposals": note.proposals,
      ]
    }
  }

  func restore(_ id: UUID, enabled: Bool) {
    guard readable, let index = items.firstIndex(where: { $0.id == id }) else { return }
    var next = items
    next[index].restore = enabled
    _ = store(next)
  }

  func update(_ rows: [TaskRow]) {
    var next = items
    var changed = false
    for row in rows {
      guard let key = row.bookmark,
        let index = next.firstIndex(where: { $0.key == key && $0.restore == true })
      else { continue }
      let retire = row.status == .finished || row.status == .cancelled
      if retire || next[index].steps != row.steps || next[index].proposals != row.proposals {
        next[index].steps = row.steps
        next[index].proposals = row.proposals
        if retire { next[index].restore = false }
        changed = true
      }
    }
    if changed { _ = store(next) }
  }

  func save(
    _ text: String, for task: TaskRow, constraints: String = "", remaining: String = "",
    priority: String = "normal"
  ) -> Bool {
    let note = text.trimmingCharacters(in: .whitespacesAndNewlines)
    guard readable, items.count < 16, (1...240).contains(note.unicodeScalars.count),
      constraints.unicodeScalars.count <= 160, remaining.unicodeScalars.count <= 160,
      ["high", "normal", "low"].contains(priority)
    else {
      return false
    }
    let entry = Note(
      id: UUID(), text: note, steps: task.steps, proposals: task.proposals,
      constraints: constraints, remaining: remaining, priority: priority)
    return store([entry] + items)
  }

  func forget(_ id: UUID) {
    guard readable, items.contains(where: { $0.id == id }) else { return }
    _ = store(items.filter { $0.id != id })
  }

  private func store(_ notes: [Note]) -> Bool {
    guard let data = try? PropertyListEncoder().encode(notes), data.count <= 65536 else {
      return false
    }
    if notes.isEmpty {
      defaults.removeObject(forKey: key)
    } else {
      defaults.set(data, forKey: key)
    }
    items = notes
    return true
  }
}

struct TaskPanel: View {
  @ObservedObject var model: Companion
  @ObservedObject var notes: TaskNotes
  @State private var editing: Int?
  @State private var text = ""
  @State private var constraints = ""
  @State private var remaining = ""
  @State private var priority = "normal"

  var body: some View {
    ScrollView {
      VStack(alignment: .leading, spacing: 12) {
        Text("This session").font(.headline)
        Toggle(
          "Return automatically after interruptions",
          isOn: Binding(get: { model.automaticReturn }, set: { model.changeReturn($0) })
        ).disabled(!model.canChangeReturn)
        Text("Manual takeover always needs an explicit resume.").font(.caption)
          .foregroundStyle(.secondary)
        if model.taskRows.isEmpty {
          Text("No current tasks").foregroundStyle(.secondary)
        }
        ForEach(model.taskRows) { row in
          task(row)
          Divider()
        }
        Text("Saved on this Mac").font(.headline)
        Text("Selected notes return as paused tasks. Resume shares the note for guidance in the current window.")
          .font(.caption).foregroundStyle(.secondary)
        if !notes.readable {
          Text("Saved notes could not be read. Saving is disabled.")
        } else if notes.items.count == 16 {
          Text("Delete a note to save another.")
        }
        ForEach(notes.items) { note in
          VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: note.text).textSelection(.enabled)
            if let value = note.constraints, !value.isEmpty { Text(verbatim: value) }
            if let value = note.remaining, !value.isEmpty { Text(verbatim: value) }
            Text("Priority · \(note.priority ?? "normal")").font(.caption)
            Toggle(
              "Restore on next start",
              isOn: Binding(
                get: { note.restore == true },
                set: { notes.restore(note.id, enabled: $0) })
            )
            HStack {
              progress(note.steps, note.proposals)
              Spacer()
              Button("Delete", role: .destructive) { notes.forget(note.id) }
            }
          }
        }
      }.frame(maxWidth: .infinity, alignment: .leading).padding()
    }.frame(width: 340, height: 380).controlSize(.small).foregroundStyle(.primary)
  }

  private func progress(_ steps: Int, _ proposals: Int) -> some View {
    Text("Planning steps \(steps) · Proposals \(proposals)").font(.caption)
      .foregroundStyle(.secondary)
  }

  private func task(_ row: TaskRow) -> some View {
    VStack(alignment: .leading, spacing: 5) {
      HStack {
        Text("#\(row.id)").monospacedDigit()
        Text(row.status.rawValue.capitalized).fontWeight(.medium)
      }
      Text(verbatim: row.title).lineLimit(3)
      progress(row.steps, row.proposals)
      if row.receipt != .none {
        Text("Last receipt · \(row.receipt.rawValue)").font(.caption)
      }
      if let parent = row.parent { Text("Returns to #\(parent)").font(.caption) }
      if row.bookmark != nil { Text("Saved task · guidance only").font(.caption) }
      if row.handoff { Text("You have control").font(.caption).foregroundStyle(.orange) }
      if !row.progress.isEmpty {
        DisclosureGroup("Recent steps") {
          ForEach(row.progress.indices, id: \.self) { index in
            Text(verbatim: row.progress[index]).font(.caption)
          }
        }
      }
      if row.status == .review && !row.resumable {
        Text("Inspect the result before giving a new instruction.").foregroundStyle(.orange)
      }
      HStack {
        Group {
          if row.resumable {
            Button(row.handoff ? "Hand back" : "Resume") { model.manage(row, .resume) }
          }
          if row.status == .running || row.status == .waiting {
            Button("Pause") { model.manage(row, .pause) }
          }
          if ![.finished, .failed, .cancelled].contains(row.status) {
            Button("Cancel") { model.manage(row, .cancel) }
          }
        }.disabled(!model.canManage(row))
        Spacer()
        Button("Add note") {
          editing = row.id
          constraints = ""
          remaining = ""
          priority = "normal"
          text = ""
        }.disabled(!notes.readable || notes.items.count >= 16 || editing != nil)
      }
      if editing == row.id {
        TextField("Local note · no secrets", text: $text, axis: .vertical)
          .lineLimit(1...4).textFieldStyle(.roundedBorder)
        TextField("Constraints · up to 160 characters", text: $constraints)
        TextField("Remaining work · up to 160 characters", text: $remaining)
        Picker("Priority", selection: $priority) {
          Text("High").tag("high")
          Text("Normal").tag("normal")
          Text("Low").tag("low")
        }
        HStack {
          Text("\(text.unicodeScalars.count)/240").font(.caption)
          Spacer()
          Button("Discard") {
            editing = nil
            text = ""
          }
          Button("Save") {
            if notes.save(
              text, for: row, constraints: constraints, remaining: remaining, priority: priority)
            {
              editing = nil
              text = ""
            }
          }.disabled(
            text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
              || text.unicodeScalars.count > 240 || constraints.unicodeScalars.count > 160
              || remaining.unicodeScalars.count > 160)
        }
      }
    }
  }
}
