// One voice call over the gateway's WebSocket. The gateway holds every provider key.
export class Call {
  constructor(conversation, onEvent) {
    this.onEvent = onEvent;
    this.playing = new Set();
    this.next = 0;
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    this.socket = new WebSocket(`${scheme}://${location.host}/api/v1/voice?conversation_id=${encodeURIComponent(conversation)}`);
    this.socket.binaryType = "arraybuffer";
    this.socket.onmessage = ({ data }) => (typeof data === "string" ? this.event(JSON.parse(data)) : this.play(data));
    this.socket.onclose = () => { this.release(); this.onEvent({ type: "closed" }); };
  }
  async event(event) {
    if (event.type === "started") {
      this.rate = event.output_rate;
      if (event.provider !== "mock") {
        try { await this.listen(event.input_rate); }
        catch { this.onEvent({ type: "ended", reason: "The microphone is not available. Allow it in the browser and call again." }); this.end(); return; }
      }
    }
    if (event.type === "interrupted" || event.type === "reconnecting") this.silence();
    this.onEvent(event);
  }
  async listen(rate) {
    if (this.audio) return;
    this.audio = new AudioContext({ sampleRate: rate });
    this.microphone = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
    await this.audio.audioWorklet.addModule("capture-worklet.js");
    const node = new AudioWorkletNode(this.audio, "capture", { numberOfOutputs: 0 });
    node.port.onmessage = ({ data }) => { if (this.socket.readyState === WebSocket.OPEN) this.socket.send(data); };
    this.audio.createMediaStreamSource(this.microphone).connect(node);
  }
  play(data) {
    if (!this.audio) return;
    const pcm = new Int16Array(data);
    const buffer = this.audio.createBuffer(1, pcm.length, this.rate);
    buffer.getChannelData(0).set(Float32Array.from(pcm, (v) => v / 32768));
    const source = this.audio.createBufferSource();
    source.buffer = buffer;
    source.connect(this.audio.destination);
    if (this.next < this.audio.currentTime) this.next = this.audio.currentTime + 0.25; // matches playback.delay_ms
    source.start(this.next);
    this.next += buffer.duration;
    this.playing.add(source);
    source.onended = () => this.playing.delete(source);
  }
  silence() {
    for (const source of this.playing) source.stop();
    this.playing.clear();
    this.next = 0;
  }
  say(text) { this.socket.send(JSON.stringify({ type: "mock.turn", text })); }
  end() { this.socket.close(); }
  release() {
    this.silence();
    this.microphone?.getTracks().forEach((track) => track.stop());
    this.audio?.close();
    this.audio = null;
  }
}
