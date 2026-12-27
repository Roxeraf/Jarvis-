// Turns microphone samples into 40 ms frames of 16-bit PCM.
class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Int16Array(Math.round(sampleRate * 0.04));
    this.size = 0;
  }
  process([input]) {
    for (const value of input[0] ?? []) {
      this.frame[this.size++] = Math.max(-1, Math.min(1, value)) * 32767;
      if (this.size === this.frame.length) {
        this.port.postMessage(this.frame.slice().buffer);
        this.size = 0;
      }
    }
    return true;
  }
}
registerProcessor("capture", Capture);
