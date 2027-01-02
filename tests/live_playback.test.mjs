import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

function player() {
  const reports = [];
  let instance;
  vm.runInNewContext(readFileSync("benchmark/live_audio/player.js","utf8"), {
    AudioWorkletProcessor: class { port = {postMessage: m => reports.push(m)}; },
    registerProcessor: (_, P) => instance = new P(), ArrayBuffer, Int16Array
  });
  const send = data => instance.port.onmessage({data});
  const control = (phase,serial,stream=1) => send({phase,stream,serial});
  const render = () => {
    const out = new Float32Array(4);
    instance.process([],[[out]]);
    return [...out].map(v=>v*32768);
  };
  return {reports, control, render, pcm: values => send(Int16Array.from(values).buffer)};
}

test("freeze before first sample, during playback and through a priority answer", () => {
  const {reports,control,render,pcm} = player();
  control("start",1);
  control("pause",2);
  pcm([1,2,3,4,5]);
  assert.deepEqual(render(), [0,0,0,0]);
  control("resume",3);
  assert.deepEqual(render(), [1,1,2,2]);
  control("pause",4);
  control("resume",3);
  assert.deepEqual(render(), [0,0,0,0]);
  control("aside",5);
  pcm([7,8,9]);
  control("resume",6);
  assert.deepEqual(render(), [7,7,8,8]);
  assert.deepEqual(render(), [9,9,3,3]);
  assert.deepEqual(render(), [4,4,5,5]);
  assert.equal(reports.at(-1).samples,5);
});
test("discard and stale stream controls never revive audio", () => {
  const {control,render,pcm} = player();
  control("start",1); pcm([1,2,3]); control("discard",2);
  control("start",3,2); control("pause",4,2); pcm([6]);
  control("resume",5,1);
  assert.deepEqual(render(),[0,0,0,0]);
  control("resume",6,2);
  assert.deepEqual(render(),[6,6,0,0]);
});
