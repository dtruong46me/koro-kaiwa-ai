import { $, api, el, showError, when } from "./common.js";

const KINDS = {
  slot_full: "Hết suất", large_party: "Nhóm đông", not_found: "Không tìm thấy đặt bàn", question: "Câu hỏi",
  unclear: "Nghe không rõ", too_soon: "Đến trong 2 giờ", staff_request: "Muốn gặp nhân viên",
  complaint: "Khiếu nại", allergy: "Dị ứng", same_day_cancel: "Hủy trong ngày", dropped_call: "Cuộc gọi bị ngắt",
};
const td = (content, className = "") => el("td", { className }, content);
const tag = (text, className = "") => el("span", { className: `tag ${className}`, textContent: text });
const empty = (columns, text) => el("tr", {}, el("td", { colSpan: columns, className: "muted", textContent: text }));

function action(text, run) {
  return el("button", { textContent: text, onclick: async (e) => {
    e.target.disabled = true;
    try { await run(); await refresh(); } catch (err) { showError(err); e.target.disabled = false; }
  } });
}

let last = "";
async function refresh() {
  const data = await api("/api/staff");
  showError();
  // Chỉ vẽ lại khi có thay đổi, để không mất vị trí con trỏ và nút đang bấm.
  const { now, ...content } = data;
  if (JSON.stringify(content) === last) return;
  last = JSON.stringify(content);

  if (!$("b-table").options.length) {
    $("b-table").append(...data.tables.map((t) => el("option", { textContent: t })));
    $("b-date").value = $("b-date").min = now.slice(0, 10);
  }
  $("reservations").replaceChildren(...(data.reservations.map((r) => el("tr", { className: r.copied ? "done" : "" },
    td(when(r.start), "num"), td(r.table_id), td(`${r.party} người`, "num"), td(`${r.name} 様`, "num"), td(r.phone, "num"), td(r.note),
    td(r.status === "cancelled" ? tag("Đã hủy", "bad") : tag("Đã xác nhận", "good")),
    td(action(r.copied ? "Bỏ đánh dấu" : "記入済み", () =>
      api(`/api/staff/reservations/${r.id}`, "POST", { done: !r.copied }))),
  ))));
  if (!data.reservations.length) $("reservations").append(empty(8, "Chưa có đặt bàn nào."));

  $("items").replaceChildren(...data.items.map((i) => {
    const wish = [when(`${i.date} ${i.time}`.trim()), i.party && `${i.party} người`,
      i.budget && `${i.budget.toLocaleString("vi")} yên/người`].filter((x) => x && x !== "–").join(", ");
    return el("tr", { className: i.done ? "done" : "" },
      td(tag(KINDS[i.kind] || i.kind, i.priority && !i.done ? "bad" : "")), td(`${i.name} 様`, "num"), td(i.phone, "num"),
      td(wish || "–", "num"), td(i.detail),
      td(action(i.done ? "Mở lại" : "Đã xử lý", () => api(`/api/staff/items/${i.id}`, "POST", { done: !i.done }))));
  }));
  if (!data.items.length) $("items").append(empty(6, "Không có việc nào."));

  $("blocks").replaceChildren(...data.blocks.map((b) => el("tr", {},
    td(`Bàn ${b.table_id}`), td(`${when(b.start)} đến ${b.end.slice(11)}`, "num"),
    td(action("Mở khóa", () => api(`/api/staff/blocks/${b.id}`, "DELETE"))))));
  if (!data.blocks.length) $("blocks").append(empty(3, "Không khóa bàn nào."));
}

$("block-form").onsubmit = async (event) => {
  event.preventDefault();
  $("block-note").hidden = true;
  const day = $("b-date").value;
  try {
    const { has_reservation } = await api("/api/staff/blocks", "POST", {
      table_id: $("b-table").value, start: `${day}T${$("b-from").value}`, end: `${day}T${$("b-to").value}`,
    });
    $("block-note").textContent = "Bàn này đã có khách đặt trong khoảng vừa khóa. Đặt bàn đó vẫn còn hiệu lực.";
    $("block-note").hidden = !has_reservation;
    await refresh();
  } catch (e) { showError(e); }
};

refresh().catch(showError);
setInterval(() => refresh().catch(showError), 3000);
