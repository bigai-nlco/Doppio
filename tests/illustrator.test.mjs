import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import vm from "node:vm"

// Execute only the fixed resource, with in-memory document objects and no Adobe IPC.
const script = readFileSync(new URL("../mac/Resources/clock.jsx", import.meta.url), "utf8")
const owner = "04CF3619-A008-46A7-B4E9-E67CD712076F"

function collection(make) {
  const items = []
  items.add = () => {
    const item = make()
    item.remove = () => items.splice(items.indexOf(item), 1)
    items.push(item)
    return item
  }
  items.getByName = name => {
    const match = items.find(item => item.name === name)
    if (!match) throw new Error("Missing test item")
    return match
  }
  return items
}

function documentFixture() {
  let time = 0
  const faults = {}
  function group() {
    const paths = collection(() => ({
      pathPoints: [],
      setEntirePath(points) {
        const updating = this.pathPoints.length === 2
        this.pathPoints = Array.from(points, pair => ({anchor: [...pair]}))
        if (faults.hand && updating && this.name === "Minute") {
          this.pathPoints[0].anchor[0] = NaN
        }
      }
    }))
    paths.ellipse = (top, left, width, height) => Object.assign(paths.add(), {
      top, left, width, height, pathPoints: [{}, {}, {}, {}]
    })
    const texts = collection(() => ({width: 30, height: 50, textRange: {characterAttributes: {}}}))
    return {
      pathItems: paths, textFrames: texts,
      get pageItems() { return [...paths, ...texts] }
    }
  }
  const layers = collection(() => ({visible: true, groupItems: collection(group)}))
  const doc = {layers, artboards: [{artboardRect: [0, 800, 800, 0]}]}
  const unused = layers.add()
  unused.name = "Unrelated layer"
  const marker = unused.groupItems.add().textFrames.add()
  marker.contents = "D7-keep"
  const app = {activeDocument: doc, documents: {add: () => doc}, redraw() {}}
  const clock = class extends Date {
    constructor() { super(2026, 1, 1, 0, 0, time) }
  }
  function run(mode, rail = false, id = owner) {
    const body = script.replace("__MODE__", mode).replace("__RAIL__", String(rail))
      .replace("__ID__", id).replace("__SIZE__", "800")
    return vm.runInNewContext(body, {
      app, RGBColor: class {}, DocumentColorSpace: {RGB: 1}, Date: clock,
    }, {timeout: 500})
  }
  return {
    run, layers, artboard: doc.artboards[0], marker, faults,
    advance(seconds) { time += seconds }
  }
}

function fixture() {
  const f = documentFixture()
  assert.match(f.run("create"), /^Verified hands/)
  return {...f, groups: f.layers[1].groupItems}
}

function onAdd(items, prepare) {
  const add = items.add
  items.add = () => {
    const item = add()
    prepare(item)
    return item
  }
}

for (const rail of [false, true]) {
  const style = rail ? "railway" : "numbered"
  for (const [stage, inject] of [
    ["layer naming", (f, fail) => {
      onAdd(f.layers, layer => Object.defineProperty(layer, "name", {set: fail}))
    }],
    ["group allocation", (f, fail) => {
      onAdd(f.layers, layer => { layer.groupItems.add = fail })
    }],
    ["artboard access", (f, fail) => {
      Object.defineProperty(f.artboard, "artboardRect", {get: fail})
    }],
    ["group cleanup after a hand readback error", (f, fail) => {
      f.faults.hand = true
      onAdd(f.layers, layer => onAdd(layer.groupItems, group => { group.remove = fail }))
    }]
  ]) {
    test(`Failed ${stage} removes only the new ${style} clock layer`, () => {
      const f = documentFixture()
      const [unrelated] = f.layers
      let calls = 0
      inject(f, () => {
        calls++
        throw new Error(stage)
      })
      assert.match(f.run("create", rail), /^ERROR/)
      assert.equal(calls, 1)
      assert.equal(f.layers.length, 1)
      assert.equal(f.layers[0], unrelated)
      assert.equal(unrelated.groupItems[0].textFrames[0], f.marker)
      assert.equal(f.marker.contents, "D7-keep")
    })
  }

  test(`An incomplete ${style} clock is discarded before the group gets its name`, () => {
    const f = documentFixture()
    let created
    onAdd(f.layers, layer => onAdd(layer.groupItems, group => {
      created = group
      Object.defineProperty(group, "pageItems", {value: []})
    }))
    assert.match(f.run("create", rail), /^ERROR/)
    assert.equal(created.name, undefined)
    assert.equal(f.layers.length, 1)
    assert.equal(f.marker.contents, "D7-keep")
  })
}

test("Failed style setup never removes the original group", () => {
  const f = fixture()
  const original = f.groups[0]
  f.groups.add = () => { throw new Error("Group allocation") }
  assert.match(f.run("style", true), /^ERROR/)
  assert.equal(f.groups.length, 1)
  assert.equal(f.groups[0], original)
})

test("Failed tick readback keeps the existing clock and its layer", () => {
  const f = fixture()
  const layer = f.layers[1]
  const original = f.groups[0]
  f.faults.hand = true
  assert.match(f.run("tick"), /^ERROR/)
  assert.equal(f.layers[1], layer)
  assert.equal(f.groups[0], original)
})

test("Style update preserves other artwork and ticks use absolute time after a delay", () => {
  const f = fixture()
  const original = f.groups[0]
  assert.equal(original.textFrames.length, 12)
  assert.equal(original.pathItems.length, 64)
  const sibling = f.groups.add()
  sibling.name = "Another group"
  assert.match(f.run("style", true), /^Verified hands/)
  assert.equal(f.marker.contents, "D7-keep")
  assert.deepEqual(f.groups.slice(0, 1), [sibling])
  const face = f.groups[1]
  assert.equal(face.pageItems.length, 65)
  assert.equal(face.textFrames.length, 0)
  f.advance(75)
  assert.match(f.run("tick"), /^Verified hands at 0:1:15/)
  assert.deepEqual(face.pathItems.getByName("Second").pathPoints[1].anchor, [713.2, 400])
  const paddle = face.pathItems.getByName("Paddle")
  assert.ok(Math.abs(paddle.left + paddle.width / 2 - 677.2) < 0.01)
})

test("Missing, ambiguous and edited artwork cannot be replaced or ticked", () => {
  for (const change of [
    f => { f.layers.add().name = f.layers[1].name },
    f => { f.groups.add().name = f.groups[0].name },
    f => { f.layers[1].visible = false },
    f => { f.groups[0].locked = true },
    f => { f.groups[0].pathItems.add().name = "Hand-added path" },
    f => { f.groups[0].textFrames[0].contents = "Revised by hand" },
    f => { f.groups[0].pathItems[1].name = "Hour" },
    f => { f.groups[0].pathItems.getByName("Minute").pathPoints.pop() }
  ]) {
    const f = fixture()
    const original = f.groups[0]
    const endpoint = original.pathItems.getByName("Second").pathPoints[1].anchor
    change(f)
    const before = f.groups.length
    f.advance(20)
    assert.match(f.run("tick"), /^ERROR/)
    assert.match(f.run("style", true), /^ERROR/)
    assert.equal(f.groups.length, before)
    assert.equal(f.groups[0], original)
    assert.equal(original.pathItems.getByName("Second").pathPoints[1].anchor, endpoint)
  }
  assert.match(fixture().run("style", false, "different-owner"), /^ERROR/)
})

test("Failed hand readback discards only the unfinished replacement", () => {
  const f = fixture()
  const original = f.groups[0]
  f.faults.hand = true
  assert.match(f.run("style", true), /^ERROR/)
  assert.equal(f.groups.length, 1)
  assert.equal(f.groups[0], original)
  assert.equal(original.textFrames.length, 12)
  assert.equal(f.marker.contents, "D7-keep")
})
