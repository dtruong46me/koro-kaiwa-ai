import { $, api, el, seconds, showError, usd } from "./common.js";

const td = (content) => el("td", { className: "num" }, content);
const tag = (text, className) => el("span", { className: `tag ${className}`, textContent: text });
const mark = (ok) => tag(ok ? "Đúng" : "Sai", ok ? "good" : "bad");
const VERDICT = { pass: ["Đạt", "good"], fail: ["Không đạt", "bad"], running: ["Chưa đủ", "warn"] };
const empty = (columns) => el("tr", {}, el("td", { colSpan: columns, className: "muted",
  textContent: "Chưa có kết quả. Chọn một kịch bản ở trang Gọi thử để bắt đầu." }));

try {
  const { summary, rows } = await api("/api/results");
  $("summary").replaceChildren(...(summary.length ? summary.map((s) => el("tr", {},
    td(s.run), td(s.model), td(`${s.done}/${s.total}`), td(String(s.passed)), td(String(s.blocking)),
    td(tag(...VERDICT[s.verdict])), td(usd(s.avg_cost_usd)), td(seconds(s.latency_ms)))) : [empty(8)]));
  $("rows").replaceChildren(...(rows.length ? rows.map((r) => el("tr", {},
    td(r.run), td(r.model), td(r.attempt > 1 ? `${r.scenario} (lần ${r.attempt}, không tính)` : r.scenario),
    td(mark(r.data_ok)), td(mark(r.speech_ok)), td(r.blocking ? tag("Có", "bad") : "–"),
    td(usd(r.cost_usd)), td(seconds(r.latency_ms)), el("td", { textContent: r.note }))) : [empty(9)]));
} catch (e) { showError(e); }
