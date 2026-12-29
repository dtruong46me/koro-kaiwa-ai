import { $, api, el, seconds, showError, usd, when } from "./common.js";

const config = await api("/api/config");
const byId = Object.fromEntries(config.scenarios.map((s) => [s.id, s]));
let call = null; // { id, peer, mic, timer }

$("no-key").hidden = config.has_key;
$("now").textContent = when(config.now);
const models = config.models.includes(config.default_model) ? config.models : [config.default_model, ...config.models];
$("model").append(...models.map((m) => el("option", { value: m, textContent: m })));
$("model").value = config.default_model;
$("scenario").append(...config.scenarios.map((s) => el("option", { value: s.id, textContent: `${s.id} ${s.title}` })));
$("run").value = localStorage.getItem("run") || "đợt 1";

function showScript() {
  const s = byId[$("scenario").value];
  $("script").hidden = !s;
  $("inject").hidden = !s?.inject;
  $("inject").disabled = true;
  if (!s) return;
  $("lines").replaceChildren(...s.lines.map((t) => el("li", { textContent: t })));
  $("phone").textContent = s.phone;
  $("act").textContent = s.act;
}
$("scenario").onchange = showScript;
showScript();

function setBusy(busy) {
  $("start").hidden = busy;
  $("stop").hidden = !busy;
  $("scenario").disabled = $("model").disabled = busy;
}

function render(state) {
  const names = { connecting: "Đang kết nối", active: "Đang gọi", ended: `Đã kết thúc: ${state.end_reason}` };
  $("status").textContent = names[state.status];
  $("stats").hidden = false;
  $("s-time").textContent = `${Math.floor(state.seconds / 60)}:${String(state.seconds % 60).padStart(2, "0")}`;
  $("s-cost").textContent = usd(state.cost_usd);
  $("s-wait").textContent = seconds(state.latency_ms);

  const problems = [...state.errors, ...state.warnings];
  $("problems").hidden = !problems.length;
  $("problems").replaceChildren(...problems.map((p) => el("div", { textContent: p })));

  const list = $("captions");
  const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  list.replaceChildren(...state.transcript.map((line) => {
    if (line.role === "tool") {
      const text = `${line.text} → ${line.status || (line.ok ? "ok" : "lỗi")}`;
      return el("li", { className: line.ok ? "tool" : "tool no", textContent: text, title: JSON.stringify(line.args) });
    }
    const who = line.role === "agent" ? "Agent" : "Khách";
    return el("li", { className: line.role }, el("span", { textContent: who }), el("div", { lang: "ja", textContent: line.text }));
  }));
  if (atBottom) list.scrollTop = list.scrollHeight;
}

function closeMedia() {
  clearTimeout(call.timer);
  call.mic?.getTracks().forEach((t) => t.stop());
  call.peer?.close();
  $("audio").srcObject = null;
}

function finish(state) {
  if (!call || call.finished) return;
  call.finished = true;
  closeMedia();
  render(state);
  setBusy(false);
  $("inject").disabled = true;
  if (state.scenario) showGrade(state);
}

async function poll() {
  try {
    const state = await api(`/api/calls/${call.id}`);
    if (call.finished) return;
    if (state.status === "ended") return finish(state);
    render(state);
  } catch (e) {
    showError(e);
  }
  call.timer = setTimeout(poll, 700);
}

async function start() {
  showError();
  setBusy(true);
  $("grade").hidden = true;
  $("captions").replaceChildren();
  $("status").textContent = "Đang xin quyền dùng micro";
  call = {};
  try {
    call.mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    const peer = (call.peer = new RTCPeerConnection());
    peer.ontrack = (e) => { $("audio").srcObject = e.streams[0] || new MediaStream([e.track]); };
    call.mic.getTracks().forEach((t) => peer.addTrack(t, call.mic));
    const channel = peer.createDataChannel("oai-events");
    const opened = new Promise((resolve, reject) => {
      channel.onopen = resolve;
      peer.onconnectionstatechange = () => {
        if (peer.connectionState === "failed") {
          reject(new Error("Không nối được âm thanh tới OpenAI. Kiểm tra mạng hoặc tường lửa."));
          stop();
        }
      };
      setTimeout(() => reject(new Error("Chờ kết nối âm thanh quá lâu.")), 20000);
    });
    opened.catch(() => {}); // lỗi được xử lý ở chỗ await phía dưới

    $("status").textContent = "Đang kết nối";
    await peer.setLocalDescription();
    const { id, sdp } = await api("/api/calls", "POST", {
      sdp: peer.localDescription.sdp, model: $("model").value, scenario: $("scenario").value || null,
    });
    call.id = id;
    await peer.setRemoteDescription({ type: "answer", sdp });
    poll();
    await opened;
    $("inject").disabled = false;
    await api(`/api/calls/${id}/ready`, "POST");
  } catch (e) {
    showError(e.name === "NotAllowedError" ? new Error("Trình duyệt chưa được phép dùng micro.")
      : e.name === "NotFoundError" ? new Error("Không tìm thấy micro.") : e);
    await stop();
  }
}

async function stop() {
  if (!call || call.finished) return;
  if (call.id) {
    try {
      return finish(await api(`/api/calls/${call.id}/end`, "POST"));
    } catch (e) {
      showError(e);
    }
  }
  closeMedia();
  call.finished = true;
  setBusy(false);
  $("status").textContent = "Cuộc gọi chưa được nối";
}

function showGrade(state) {
  const errors = state.data_errors;
  const box = errors.length
    ? el("div", { className: "notice bad" }, el("b", { textContent: "Dữ liệu sai" }),
        el("ul", {}, ...errors.map((t) => el("li", { textContent: t }))))
    : el("div", { className: "notice good", textContent: "Dữ liệu đúng với kịch bản" });
  $("data-result").replaceChildren(box);
  $("speech-ok").checked = $("blocking").checked = false;
  $("note").value = $("saved").textContent = "";
  $("grade-form").querySelector("button").disabled = false;
  $("grade").hidden = false;
}

$("start").onclick = start;
$("stop").onclick = stop;
$("inject").onclick = async () => {
  try {
    await api(`/api/calls/${call.id}/inject`, "POST");
    $("inject").disabled = true;
  } catch (e) { showError(e); }
};
$("grade-form").onsubmit = async (event) => {
  event.preventDefault();
  const button = event.target.querySelector("button");
  button.disabled = true;
  try {
    const { attempt } = await api(`/api/calls/${call.id}/result`, "POST", {
      run: $("run").value, speech_ok: $("speech-ok").checked, blocking: $("blocking").checked, note: $("note").value,
    });
    localStorage.setItem("run", $("run").value);
    $("saved").textContent = attempt === 1 ? "Đã lưu" : `Đã lưu lần chạy ${attempt}, không tính điểm`;
  } catch (e) {
    button.disabled = false;
    showError(e);
  }
};
addEventListener("pagehide", () => {
  if (call?.id && !call.finished) navigator.sendBeacon(`/api/calls/${call.id}/end`);
});
