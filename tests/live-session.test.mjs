import assert from "node:assert/strict";
import { test } from "node:test";
import { describeCall, outcome } from "../benchmark/live_audio/session.js";

function turn(fields, ...signals) {
  return { sent: 0, accepted: 0, ...fields, signals: new Set(signals) };
}

test("a reply never masks failure and a native readback survives summary", () => {
  const summary = outcome => ({status:"done",execution:{outcome}});
  assert.equal(outcome(turn({reply:true,end:summary("failed")},"planner_failed"))[1],"bad");
  for (const code of ["folder_open_verified","window_search_verified","folder_move_verified"]) {
    assert.equal(outcome(turn({sent:1,accepted:1,end:summary(code)}))[1],"ok");
  }
  assert.equal(outcome(turn({sent:1,accepted:1,end:summary("unknown")},"goal_done"))[1],"bad");
  assert.equal(outcome(turn({reply:true},"planner_failed"))[1],"bad");
});

test("a receipt or an interrupted reply does not certify application success", () => {
  assert.deepEqual(outcome(turn({ sent: 1, accepted: 1 })), ["Mac 已接受 · 效果未验证", "warn"]);
  assert.deepEqual(outcome(turn({ sent: 1, refused: 1 }, "delivery_none")), ["Mac 拒绝 · 未执行", "bad"]);
  assert.deepEqual(outcome(turn({ reply: true }, "question", "interrupted_tts")), ["追问 · 无下发", "warn"]);
  assert.equal(outcome(turn({ sent: 1, accepted: 1, uncertain: true }))[1], "bad");
});

test("show missing votes, validation paths and proposed operations", () => {
  const note = describeCall({ role: "decision", questions: ["intent", "window", "routing"],
    result: { intent: "command" }, votes: {window: {choice: "w0", probability: 0.47}} });
  assert.match(note, /command/);
  assert.match(note, /w0（未采纳） 47.0%/);
  assert.match(note, /routing → 未决/);
  assert.match(describeCall({validation:[{path:["alternatives",0,"op"],type:"missing"}]}), /0.op · missing/);
  assert.match(describeCall({result:{alternatives:[{op:"click"}, {op:"ask"}]}}), /click \/ ask/);
});

test("a verified recovery is distinct from an earlier refusal and an unknown effect", () => {
  const recovered = turn({ sent: 2, refused: 1, accepted: 1, lastAccepted: true,
    verified: "字段回读已验证" }, "delivery_none");
  assert.deepEqual(outcome(recovered), ["恢复后 · 字段回读已验证", "ok"]);
  assert.equal(outcome({ ...recovered, uncertain: true })[1], "bad");
});

test("a recovered but unverified last input overrides a verified prefix", () => {
  const t=turn({sent:3,accepted:2,refused:1,lastAccepted:true,verified:"已打开",
    end:{status:"done",execution:{outcome:"unverified"}}});
  assert.equal(outcome(t)[1],"warn");
  assert.match(outcome(t)[0],/未验证/);
});

test("separate verified window effects, partial dispatch and interrupted playback", () => {
  const result = (execution) => outcome(turn({sent: 1, accepted: 1, end: {execution}}));
  for (const outcome of ["window_activated", "window_placed"]) {
    assert.equal(result({outcome})[1], "ok");
  }
  assert.match(result({outcome: "blocked", partial: true})[0], /部分操作/);
  assert.match(result({outcome: "unverified", playback_interrupted: true})[0], /播报被打断/);
  assert.equal(outcome(turn({end: {execution: {outcome: "failed"}}}, "window_verified"))[1], "bad");
});
