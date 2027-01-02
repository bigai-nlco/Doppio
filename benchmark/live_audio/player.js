// Output only. The microphone keeps its own processor and runs through every hold.
class Reply extends AudioWorkletProcessor {
  constructor() {
    super();
    this.stream = this.serial = 0;
    this.reset();
    this.port.onmessage = ({data}) => this.receive(data);
  }
  reset() {
    this.main = [];
    this.side = [];
    this.aside = this.paused = false;
    this.samples = this.queued = 0;
  }
  report(phase) {
    this.port.postMessage({phase, stream: this.stream, serial: this.serial, samples: this.samples});
  }
  receive(data) {
    if (data === "clear") return this.reset();
    if (data instanceof ArrayBuffer) {
      if (this.queued + data.byteLength / 2 > 48000) {
        this.reset();
        return this.port.postMessage("overflow");
      }
      this.queued += data.byteLength / 2;
      (this.aside ? this.side : this.main).push({pcm: new Int16Array(data), read: 0});
      return;
    }
    if (data.serial <= this.serial || data.stream < this.stream) return;
    if (data.stream !== this.stream && this.stream && data.phase !== "start") return;
    this.serial = data.serial;
    this.stream = data.stream;
    switch (data.phase) {
      case "start": case "discard": this.reset(); break;
      case "pause": this.paused = true; this.report("pause"); break;
      case "aside": this.aside = true; this.paused = false; break;
      case "resume": this.paused = this.aside = false; this.report("resume"); break;
    }
  }
  process(_, outputs) {
    const out = outputs[0][0];
    out.fill(0);
    if (this.paused) return true;
    // Mono s16le at 24 kHz, two output frames per input sample at 48 kHz.
    for (let i = 0; i < out.length; i += 2) {
      const queue = this.side.length || this.aside ? this.side : this.main;
      if (!queue.length) break;
      const block = queue[0];
      out[i] = out[i + 1] = block.pcm[block.read++] / 32768;
      if (queue === this.main) this.samples++;
      if (block.read === block.pcm.length) queue.shift();
      if (--this.queued === 0) this.report("drained");
    }
    return true;
  }
}
registerProcessor("reply", Reply);
