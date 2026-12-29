// Hàm dùng chung cho ba trang. Mọi chữ đều gán qua textContent, không chèn HTML.
export const $ = (id) => document.getElementById(id);

export function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

export async function api(path, method = "GET", body) {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    throw new Error(typeof d === "string" ? d : `Yêu cầu không thành công (${res.status}).`);
  }
  return data;
}

export function showError(error) {
  $("error").textContent = error ? error.message || String(error) : "";
  $("error").hidden = !error;
}

const WEEKDAYS = "日月火水木金土";
export function when(text) {
  const [day, time = ""] = text.split(" ");
  if (!day) return "–";
  const [y, m, d] = day.split("-").map(Number);
  return `${d}/${m} (${WEEKDAYS[new Date(y, m - 1, d).getDay()]}) ${time}`.trim();
}

export const seconds = (ms) => (ms === null ? "–" : `${(ms / 1000).toFixed(1)} giây`);
export const usd = (n) => `$${n.toFixed(3)}`;
