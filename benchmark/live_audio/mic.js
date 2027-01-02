// 20 ms per packet. The AudioContext runs at 48 kHz, with mono downmix in the graph.
class Mic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.packet = new Int16Array(320);
    this.count = this.sum = this.index = 0;
  }
  process(inputs) {
    const mono = inputs[0][0];
    if (!mono) return true;
    for (const x of mono) {
      this.sum += x;
      if (++this.count < 3) continue;
      this.packet[this.index++] = Math.round(Math.max(-1, Math.min(1, this.sum / 3)) * 32767);
      this.count = this.sum = 0;
      if (this.index === this.packet.length) {
        this.port.postMessage(this.packet.buffer, [this.packet.buffer]);
        this.packet = new Int16Array(320);
        this.index = 0;
      }
    }
    return true; // Outputs stay silent. Never monitor the microphone locally.
  }
}
registerProcessor("mic", Mic);
