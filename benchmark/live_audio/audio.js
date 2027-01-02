import { SessionLog } from "./session.js";

const find = selector => document.querySelector(selector);
const pin = find("input"), button = find("form button"), message = find("output");
const log = new SessionLog();
const mic = find("#mic"), reply = find("#reply"), meters = find("#meters");
let active;

function clearPlayback(session) {
  session.player?.port.postMessage("clear");
  reply.value = 0;
}

function stop(session, note, error = false) {
  if (active !== session) return;
  active = null;
  log.reset();
  for (const track of session.stream?.getTracks() ?? []) track.stop();
  session.socket?.close();
  clearPlayback(session);
  session.audio?.close();
  mic.value = 0;
  pin.disabled = pin.hidden = false;
  meters.hidden = true;
  button.className = "";
  button.textContent = "连接并启用麦克风";
  message.className = error ? "error" : "";
  message.textContent = note;
}

function level(samples) {
  let peak = 0;
  for (const x of samples) peak = Math.max(peak, Math.abs(x));
  return Math.min(1, peak / 15000);
}

function play(session, data) {
  if (!data.byteLength || data.byteLength % 2 || data.byteLength > 3840)
    return stop(session, "播放数据错误，请重新配对。", true);
  reply.value = level(new Int16Array(data));
  session.player.port.postMessage(data, [data]);
}

async function capture(session) {
  const { audio, socket } = session;
  message.textContent = "请允许浏览器使用麦克风…";
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true }
  });
  if (active !== session) {
    stream.getTracks().forEach(track => track.stop());
    return;
  }
  session.stream = stream;
  const lost = () => stop(session, "麦克风已断开，请重新配对。", true);
  stream.getAudioTracks()[0].onended = lost;
  await audio.audioWorklet.addModule("/mic.js");
  if (active !== session) return;
  const node = new AudioWorkletNode(audio, "mic", { channelCount: 1, channelCountMode: "explicit" });
  node.onprocessorerror = lost;
  node.port.onmessage = ({ data }) => {
    if (active !== session || socket.readyState !== WebSocket.OPEN) return;
    if (socket.bufferedAmount > 12800) return stop(session, "网络积压，请重新配对。", true);
    mic.value = level(new Int16Array(data));
    socket.send(data);
  };
  audio.createMediaStreamSource(stream).connect(node).connect(audio.destination);
  message.textContent = "已连接 · 请确认 Doppio 显示 Listening";
}

const errors = {
  offline: "请在目标 Mac 上重新点击麦克风，获取新配对码。",
  invalid: "配对码有误或已过期，请核对后重试。",
  busy: "已有网页连接，请先断开。"
};
find("form").onsubmit = async event => {
  event.preventDefault();
  if (active) return stop(active, "已断开");
  const session = active = {};
  const code = pin.value;
  pin.value = "";
  pin.disabled = pin.hidden = true;
  meters.hidden = false;
  button.className = "stop";
  button.textContent = "断开连接";
  message.className = "";
  message.textContent = "正在配对…";
  try {
    const audio = session.audio = new AudioContext({ sampleRate: 48000, latencyHint: "interactive" });
    await audio.resume();
    if (active !== session) return;
    if (audio.sampleRate !== 48000 || !audio.audioWorklet || !navigator.mediaDevices) throw Error();
    await audio.audioWorklet.addModule("/player.js");
    if (active !== session) return;
    const player = session.player = new AudioWorkletNode(audio, "reply", { numberOfInputs: 0, outputChannelCount: [1] });
    player.connect(audio.destination);
    player.onprocessorerror = () => stop(session, "播放中断，请重新配对。", true);
    player.port.onmessage = ({data}) => {
      if (active !== session) return;
      if (data === "overflow") return stop(session, "播放积压，请重新配对。", true);
      if (data.phase !== "resume") reply.value = 0;
      if (session.socket?.readyState === WebSocket.OPEN) session.socket.send(JSON.stringify(data));
    };
    const socket = session.socket = new WebSocket("wss://" + location.host + "/audio?session=1&playback=1");
    socket.binaryType = "arraybuffer";
    socket.onopen = () => { if (active === session) socket.send(code); };
    socket.onclose = () => stop(session, "连接已关闭。请重新点击目标 Mac 的麦克风配对。");
    socket.onerror = () => stop(session, "连接失败，请检查证书和网络。", true);
    socket.onmessage = ({ data }) => {
      if (active !== session) return;
      if (data instanceof ArrayBuffer) return play(session, data);
      if (data === "clear") return clearPlayback(session);
      if (data === "ready") {
        log.show();
        capture(session).catch(() => stop(session, "无法启动麦克风，请检查权限并重新配对。", true));
      } else if (data.startsWith("{")) {
        try {
          const info = JSON.parse(data);
          if (info.type === "playback") session.player.port.postMessage(info);
          if (info.type === "session" && info.ticket) log.connect(info.ticket);
        } catch {
          log.unavailable();
        }
      } else stop(session, errors[data] ?? "连接异常", true);
    };
  } catch {
    stop(session, "无法启动音频，请使用 Chrome 并检查 HTTPS 证书。", true);
  }
};
window.addEventListener("pagehide", () => { if (active) stop(active, "已断开"); });
