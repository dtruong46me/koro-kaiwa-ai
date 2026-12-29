"""
Các hàm model được gọi trong một cuộc điện thoại.

Ba chốt chặn nằm ở đây chứ không phó mặc cho prompt:
  1. Muốn ghi phải có token từ prepare_action, tức là đã có câu đọc lại (復唱).
  2. Sau câu đọc lại khách phải nói ít nhất một lượt thì token mới dùng được.
  3. Câu báo thành công chỉ được trả về sau khi DB đã ghi xong.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
from datetime import date, datetime, time
from typing import Any

from .jp_datetime import (
    Unclear, is_katakana, normalize_name, normalize_phone, resolve_date, resolve_time,
    speak_date, speak_time,
)
from .repository import FMT
from .service import BookingService, Rejected

log = logging.getLogger(__name__)

PRIORITY_KINDS = {"staff_request", "complaint", "allergy", "too_soon", "same_day_cancel"}
CALLBACK_KINDS = [
    "slot_full", "large_party", "not_found", "question", "unclear",
    "too_soon", "staff_request", "complaint", "allergy",
]

_TEXT = {"type": "string"}
_DATE = {"type": "string", "description": "お客様が言った日付をそのまま。例: 今度の金曜、来週の土曜、1月15日。自分で計算しない。"}
_TIME = {"type": "string", "description": "お客様が言った時刻をそのまま。例: 7時、夜7時半、19時。"}
_PARTY = {"type": "integer", "description": "人数"}
_NAME = {"type": "string", "description": "お名前の読みをカタカナで。漢字は使わない。"}
_PHONE = {"type": "string", "description": "電話番号。聞こえた数字をすべて。"}


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function", "name": name, "description": description,
        "parameters": {
            "type": "object", "properties": properties, "required": required,
            "additionalProperties": False,
        },
    }


TOOLS = [
    _tool("check_availability", "空席を確認する。日付・時刻・人数がそろったら必ず呼ぶ。",
          {"date_text": _DATE, "time_text": _TIME, "party": _PARTY},
          ["date_text", "time_text", "party"]),
    _tool("prepare_action",
          "予約の登録・変更・キャンセルの前に必ず呼ぶ。復唱文と token を返す。まだ何も登録されない。"
          "内容が一つでも変わったら、もう一度呼ぶ。",
          {"action": {"type": "string", "enum": ["create", "change", "cancel"]},
           "reservation_id": {"type": "integer", "description": "変更・キャンセルのとき。find_reservation の結果の id。"},
           "date_text": _DATE, "time_text": _TIME, "party": _PARTY,
           "name_kana": _NAME, "phone": _PHONE,
           "note": {"type": "string", "description": "アレルギーなどの要望"}},
          ["action"]),
    _tool("create_reservation", "復唱にお客様が同意した後、新しい予約を登録する。", {"token": _TEXT}, ["token"]),
    _tool("change_reservation", "復唱にお客様が同意した後、予約を変更する。", {"token": _TEXT}, ["token"]),
    _tool("cancel_reservation", "復唱にお客様が同意した後、予約をキャンセルする。", {"token": _TEXT}, ["token"]),
    _tool("find_reservation", "変更・キャンセルの前に予約を探す。お名前と電話番号の両方が必要。",
          {"name_kana": _NAME, "phone": _PHONE}, ["name_kana", "phone"]),
    _tool("get_store_info", "お店について答える前に必ず呼ぶ。結果にないことは答えない。",
          {"topic": {"type": "string", "enum": [
              "opening_hours", "closed_days", "last_arrival", "seats", "booking_rules",
              "cancellation_policy", "late_policy", "other"]}},
          ["topic"]),
    _tool("create_callback", "スタッフからの折り返しを登録する。お名前と電話番号を聞いてから呼ぶ。",
          {"kind": {"type": "string", "enum": CALLBACK_KINDS,
                    "description": "slot_full=満席, large_party=5名以上, not_found=予約が見つからない, "
                                   "question=店舗情報にない質問, unclear=聞き取れない, too_soon=2時間以内, "
                                   "staff_request=人と話したい, complaint=苦情, allergy=アレルギー"},
           "name_kana": _NAME, "phone": _PHONE, "date_text": _DATE, "time_text": _TIME, "party": _PARTY,
           "budget_per_person": {"type": "integer", "description": "一人あたりの予算（円）"},
           "detail": {"type": "string", "description": "スタッフ向けの短い要約"}},
          ["kind", "name_kana", "phone", "detail"]),
]

_COMMIT = {"create_reservation": "create", "change_reservation": "change", "cancel_reservation": "cancel"}
_ASK = {
    "unclear_date": "恐れ入ります。ご希望の日にちをもう一度お願いいたします。",
    "unclear_time": "恐れ入ります。ご希望のお時間をもう一度お願いいたします。",
    "unclear_name": "恐れ入ります。お名前の読み方をもう一度お願いいたします。",
    "unclear_phone": "恐れ入ります。お電話番号をもう一度お願いいたします。",
    "unclear_party": "恐れ入ります。何名様でいらっしゃいますか。",
}
_NOT_SAVED = "申し訳ございません。ご予約はまだ確定しておりません。スタッフより折り返しお電話いたします。"


def _speak(dt: datetime) -> str:
    return f"{speak_date(dt.date())}、{speak_time(dt.time())}"


def _start_of(res: dict) -> datetime:
    return datetime.strptime(res["start"], FMT)


class ToolSession:
    """Trạng thái gọi hàm của một cuộc gọi."""

    def __init__(self, service: BookingService, call_id: str) -> None:
        self.service, self.call_id = service, call_id
        self.committed: list[str] = []       # các hành động đã ghi thành công
        self.log: list[dict] = []
        self._draft: dict | None = None      # chỉ bản nháp mới nhất còn hiệu lực
        self._done: dict[str, dict] = {}     # token đã ghi → kết quả, chống ghi trùng
        self._found: set[int] = set()        # đặt bàn đã xác minh tên + số trong cuộc gọi này
        self._has_callback = False
        self._closed = False

    def on_agent_speech(self) -> None:
        """Agent vừa nói một câu; nếu đang có bản nháp thì đó là câu đọc lại."""
        if self._draft:
            self._draft["read"] = True

    def on_user_turn(self) -> None:
        """Khách vừa nói một lượt; chỉ tính là trả lời khi đã nghe câu đọc lại."""
        if self._draft and self._draft["read"]:
            self._draft["answered"] = True

    def handle(self, name: str, arguments: str | dict) -> dict:
        """Chạy một hàm và luôn trả về dict; lỗi bất ngờ cũng thành câu nói an toàn."""
        args: Any = arguments
        try:
            if isinstance(arguments, str):
                args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments phải là object")
            if name in _COMMIT:
                result = self._commit(_COMMIT[name], str(args.get("token", "")))
            elif name in {t["name"] for t in TOOLS}:
                result = getattr(self, f"_{name}")(args)
            else:
                result = {"ok": False, "status": "unknown_function"}
        except Unclear as e:
            result = {"ok": False, "status": str(e.args[0]), "say": _ASK[e.args[0]]}
            if e.candidates:
                result["candidates"] = [speak_date(d) for d in e.candidates]
                result["say"] = "恐れ入ります。" + "、それとも".join(result["candidates"]) + "でしょうか。"
        except Rejected as e:
            result = self._rejection(e)
        except Exception:
            log.exception("Lỗi khi chạy hàm %s", name)
            result = {"ok": False, "status": "system_error", "say": _NOT_SAVED,
                      "next": "create_callback を呼ぶ。"}
        self.log.append({"name": name, "args": args, "result": result})
        return result

    def close(self) -> None:
        """Cuộc gọi kết thúc. Nếu khách cúp máy giữa chừng thì báo nhân viên."""
        if self._closed:
            return
        self._closed = True
        d = self._draft
        if d and d["action"] == "create" and not self._has_callback:
            self._staff_item("dropped_call", d["name"], d["phone"], d["start"].date(), d["start"].time(),
                             d["party"], detail="確認の前に電話が切れました。予約は入っていません。")

    # --- Đọc tham số ---

    def _date(self, args: dict) -> date:
        try:
            return resolve_date(str(args.get("date_text") or ""), self.service.clock())
        except Unclear as e:
            raise Unclear("unclear_date", e.candidates) from e

    @staticmethod
    def _time(args: dict) -> time:
        try:
            return resolve_time(str(args.get("time_text") or ""))
        except Unclear as e:
            raise Unclear("unclear_time") from e

    @staticmethod
    def _party(args: dict) -> int:
        m = re.search(r"\d+", str(args.get("party") or ""))
        if not m or int(m[0]) < 1:
            raise Unclear("unclear_party")
        return int(m[0])

    @staticmethod
    def _contact(args: dict) -> tuple[str, str]:
        name = normalize_name(str(args.get("name_kana") or ""))
        if not is_katakana(name):
            raise Unclear("unclear_name")
        phone = normalize_phone(str(args.get("phone") or ""))
        if phone is None:
            raise Unclear("unclear_phone")
        return name, phone

    # --- Hàm chỉ đọc ---

    def _check_availability(self, args: dict) -> dict:
        start, party = datetime.combine(self._date(args), self._time(args)), self._party(args)
        self.service.ensure_available(start, party)
        return {"ok": True, "status": "available", "slot": _speak(start), "party": party,
                "next": "お名前と電話番号を伺い、prepare_action を呼ぶ。まだ予約は確定していない。"}

    def _find_reservation(self, args: dict) -> dict:
        name, phone = self._contact(args)
        found = self.service.find(name, phone)
        if not found:
            return {"ok": False, "status": "not_found",
                    "say": "恐れ入ります。こちらではご予約を確認できませんでしたので、"
                           "スタッフが確認のうえ、折り返しお電話いたします。",
                    "next": "「予約がない」と断定しない。create_callback（not_found）を呼ぶ。"}
        self._found |= {r["id"] for r in found}
        return {"ok": True, "reservations": [
            {"id": r["id"], "slot": _speak(_start_of(r)), "party": r["party"]} for r in found]}

    def _get_store_info(self, args: dict) -> dict:
        text = self.service.store.info.get(str(args.get("topic")))
        if text:
            return {"ok": True, "say": text}
        return {"ok": False, "status": "unknown_info",
                "say": "申し訳ございません。こちらでは分かりかねますので、"
                       "スタッフから折り返しお電話いたしましょうか。",
                "next": "推測で答えない。希望されたら create_callback（question）を呼ぶ。"}

    # --- Chuẩn bị và ghi ---

    def _prepare_action(self, args: dict) -> dict:
        self._draft = None  # nội dung đổi thì token cũ hết hiệu lực
        action = args.get("action")
        if action == "create":
            start, party = datetime.combine(self._date(args), self._time(args)), self._party(args)
            self.service.ensure_available(start, party)
            name, phone = self._contact(args)
            note = str(args.get("note") or "")
            draft = {"start": start, "party": party, "name": name, "phone": phone, "note": note}
            readback = (f"復唱いたします。{_speak(start)}から{party}名様、{name}様、"
                        f"お電話番号は{phone}{f'、ご要望は{note}' if note else ''}でお間違いないでしょうか。")
        elif action in ("change", "cancel"):
            res = self._verified(args)
            old = _start_of(res)
            if action == "cancel":
                draft = {"res": res}
                readback = f"{_speak(old)}から{res['party']}名様、{res['name']}様のご予約をキャンセルしてよろしいでしょうか。"
            else:
                day = self._date(args) if args.get("date_text") else old.date()
                at = self._time(args) if args.get("time_text") else old.time()
                start = datetime.combine(day, at)
                party = self._party(args) if args.get("party") else res["party"]
                if (start, party) == (old, res["party"]):
                    return {"ok": False, "status": "no_change", "next": "変更したい内容を伺う。"}
                self.service.ensure_available(start, party, exclude_id=res["id"])
                draft = {"res": res, "start": start, "party": party}
                readback = (f"{res['name']}様のご予約を、{_speak(start)}から{party}名様に"
                            "変更してよろしいでしょうか。")
        else:
            return {"ok": False, "status": "invalid_action"}
        token = secrets.token_hex(4)
        self._draft = {**draft, "action": action, "token": token, "read": False, "answered": False}
        return {"ok": True, "token": token, "say": readback,
                "next": f"say をそのまま読み、お客様の返事を待つ。同意されたら {action}_reservation を呼ぶ。"
                        "まだ何も登録されていない。"}

    def _verified(self, args: dict) -> dict:
        try:
            res_id = int(args.get("reservation_id") or 0)
        except (TypeError, ValueError):
            res_id = 0
        res = self.service.repo.get_reservation(res_id) if res_id in self._found else None
        if res is None or res["status"] != "confirmed":
            raise Rejected("not_verified")
        return res

    def _commit(self, action: str, token: str) -> dict:
        if token in self._done:
            return self._done[token]
        d = self._draft
        if d is None or d["token"] != token or d["action"] != action:
            return {"ok": False, "status": "invalid_token", "next": "prepare_action をもう一度呼ぶ。"}
        if not d["answered"]:
            return {"ok": False, "status": "not_confirmed",
                    "next": "まだ登録していない。復唱を読み、お客様の返事を聞いてから呼ぶ。"}
        try:
            if action == "create":
                res = self.service.create(d["start"], d["party"], d["name"], d["phone"], d["note"])
                say = "ご予約を承りました。ご来店を心よりお待ちしております。"
            elif action == "change":
                res = self.service.change(d["res"]["id"], d["start"], d["party"])
                say = f"{_speak(d['start'])}から{d['party']}名様に変更いたしました。"
            else:
                res = self.service.cancel(d["res"]["id"])
                say = "ご予約をキャンセルいたしました。ご連絡ありがとうございました。"
        finally:
            self._draft = None
        # Từ đây DB đã ghi xong: lỗi ở bước báo nhân viên không được biến thành "chưa đặt".
        self.committed.append(action)
        result = {"ok": True, "status": "saved", "say": say}
        self._done[token] = result
        try:
            result["say"] += self._after_commit(action, res)
        except Exception:
            log.exception("Đã ghi đặt bàn %s nhưng không tạo được mục cho nhân viên", res["id"])
        return result

    def _after_commit(self, action: str, res: dict) -> str:
        start = _start_of(res)
        contact = (res["name"], res["phone"], start.date(), start.time(), res["party"])
        if action == "create" and re.search(r"アレルギ|allerg", res["note"], re.I):
            self._staff_item("allergy", *contact, detail=res["note"])
            return "アレルギーにつきましては、スタッフが確認のうえ、折り返しお電話いたします。"
        if action == "cancel" and start.date() == self.service.clock().date():
            self._staff_item("same_day_cancel", *contact, detail="当日キャンセル")
        return ""

    # --- Gọi lại ---

    def _create_callback(self, args: dict) -> dict:
        name, phone = self._contact(args)
        kind = args.get("kind") if args.get("kind") in CALLBACK_KINDS else "question"
        detail = [str(args.get("detail") or "")]
        day = at = party = None
        # Không để mất yêu cầu gọi lại chỉ vì ngày giờ khó hiểu: giữ nguyên lời khách.
        try:
            day = self._date(args) if args.get("date_text") else None
        except Unclear:
            detail.append(f"日付: {args['date_text']}")
        try:
            at = self._time(args) if args.get("time_text") else None
        except Unclear:
            detail.append(f"時刻: {args['time_text']}")
        if args.get("party"):
            party = self._party(args)
            if party > self.service.store.max_party and kind not in PRIORITY_KINDS:
                kind = "large_party"
        budget = re.search(r"\d+", str(args.get("budget_per_person") or "").replace(",", ""))
        self._staff_item(kind, name, phone, day, at, party, " / ".join(filter(None, detail)),
                         int(budget[0]) if budget else None)
        self._draft = None
        say = "かしこまりました。スタッフより折り返しお電話いたします。"
        if day and not self.committed:
            say = "ご予約はまだ確定しておりません。スタッフより折り返しお電話いたします。"
        return {"ok": True, "status": "callback_saved", "say": say}

    def _staff_item(self, kind: str, name: str, phone: str, day: date | None, at: time | None,
                    party: int | None, detail: str, budget: int | None = None) -> None:
        self._has_callback = True
        self.service.repo.upsert_staff_item(
            self.service.clock(), self.call_id, kind, priority=int(kind in PRIORITY_KINDS),
            name=name, phone=phone, date=day.isoformat() if day else "",
            time=at.strftime("%H:%M") if at else "", party=party, budget=budget, detail=detail,
        )

    # --- Từ chối ---

    def _rejection(self, e: Rejected) -> dict:
        r: dict[str, Any] = {"ok": False, "status": e.status}
        alts = [_speak(a) for a in e.data.get("alternatives", [])]
        store = self.service.store
        if e.status in ("full", "not_on_slot"):
            r["alternatives"] = alts
            head = ("あいにくそのお時間は、こちらでご案内できるお席がございません。" if e.status == "full"
                    else "ご予約は30分単位で承っております。")
            if alts:
                times = "、または".join(speak_time(a.time()) for a in e.data["alternatives"])
                r["say"] = f"{head}{times}でしたらご用意できます。いかがでしょうか。"
                r["next"] = "お客様が断ったら create_callback（slot_full）を提案する。"
            else:
                r["say"] = f"{head}スタッフが確認のうえ、折り返しお電話を差し上げてもよろしいでしょうか。"
                r["next"] = "他の時間を案内しない。同意されたら create_callback（slot_full）を呼ぶ。"
        elif e.status == "closed_day":
            days = "、または".join(speak_date(d) for d in e.data["open_days"])
            r["say"] = f"申し訳ございません。その日は定休日でございます。{days}はいかがでしょうか。"
        elif e.status == "too_far":
            r["say"] = f"ご予約は{speak_date(e.data['last_day'])}まで承っております。別の日はいかがでしょうか。"
        elif e.status == "outside_hours":
            r["say"] = (f"ご予約は{speak_time(store.first_arrival)}から{speak_time(store.last_arrival)}までの"
                        "ご来店で承っております。お時間はいかがなさいますか。")
        elif e.status == "large_party":
            r["say"] = ("5名様以上のご予約は、スタッフより折り返しお電話いたします。"
                        "お名前とお電話番号をお伺いしてもよろしいでしょうか。")
            r["next"] = "席があるともないとも言わない。create_callback（large_party）を呼ぶ。"
        elif e.status == "too_soon":
            r["say"] = "お時間が近いため、スタッフが確認のうえ、至急折り返しお電話いたします。"
            r["next"] = "席を約束しない。create_callback（too_soon）を呼ぶ。"
        elif e.status == "past":
            r["say"] = _ASK["unclear_date"]
        elif e.status == "not_verified":
            r["next"] = "先に find_reservation でお名前と電話番号を確認する。"
        else:
            r["say"], r["next"] = _NOT_SAVED, "create_callback を呼ぶ。"
        return r
