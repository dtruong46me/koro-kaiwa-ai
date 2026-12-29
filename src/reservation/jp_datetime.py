"""
Đổi lời nói về ngày giờ, tên và số điện thoại tiếng Nhật sang dữ liệu chuẩn.

Model chỉ gửi nguyên lời khách; mọi phép tính ngày giờ nằm ở đây để kiểm thử được.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta

WEEKDAYS = "月火水木金土日"
_KANJI_DIGITS = {c: i for i, c in enumerate("〇一二三四五六七八九")}
_O_ROW = "オコソトノホモヨロヲゴゾドボポョ"


class Unclear(ValueError):
    """Không suy ra được một giá trị duy nhất; agent phải hỏi lại khách."""

    def __init__(self, reason: str, candidates: list[date] | None = None):
        super().__init__(reason)
        self.candidates = candidates or []


def _kanji_to_int(text: str) -> int:
    """Đổi số chữ Hán dưới 100, ví dụ 二十三 → 23."""
    if "十" in text:
        tens, _, ones = text.partition("十")
        return (_KANJI_DIGITS[tens] if tens else 1) * 10 + (_KANJI_DIGITS[ones] if ones else 0)
    return int("".join(str(_KANJI_DIGITS[c]) for c in text))


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").replace(" ", "")
    # Chỉ đổi chữ số đứng trước đơn vị, để không đụng tới 土日, 一番...
    return re.sub(
        r"[〇一二三四五六七八九十]+(?=月|日|時|分|週)",
        lambda m: str(_kanji_to_int(m.group())),
        text,
    )


def _make_date(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise Unclear(f"Ngày không tồn tại: {month}/{day}") from exc


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _explicit_date(text: str, today: date) -> date | None:
    """Ngày nói bằng số hoặc bằng từ tương đối, không tính thứ trong tuần."""
    if m := re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", text):
        return _make_date(*map(int, m.groups()))
    if m := re.search(r"(\d{1,2})(?:月|/)(\d{1,2})", text):
        month, day = int(m[1]), int(m[2])
        found = _make_date(today.year, month, day) if (month, day) != (2, 29) else None
        if found is None or found < today:
            found = _make_date(today.year + 1, month, day)
        return found
    if m := re.search(r"(\d{1,3})日後", text):
        return today + timedelta(days=int(m[1]))
    if m := re.search(r"(\d{1,2})日", text):
        day, year, month = int(m[1]), today.year, today.month
        if "来月" in text or ("今月" not in text and day < today.day):
            year, month = _next_month(year, month)
        return _make_date(year, month, day)
    relative = (
        (r"明々後日|明明後日|しあさって", 3),
        (r"明後日|あさって", 2),
        (r"明日|明晩|あした|あす", 1),
        (r"今日|本日|今夜|今晩|きょう", 0),
    )
    for pattern, days in relative:
        if re.search(pattern, text):
            return today + timedelta(days=days)
    return None


def resolve_date(text: str, now: datetime) -> date:
    """
    Đổi lời khách thành ngày cụ thể. Tuần bắt đầu từ thứ Hai.

    Raises:
        Unclear: không hiểu, hoặc ngày và thứ không khớp nhau.
    """
    raw, today = _normalize(text), now.date()
    found = _explicit_date(raw, today)
    m = re.search(rf"([{WEEKDAYS}])曜", raw)
    weekday = WEEKDAYS.index(m[1]) if m else None

    if found is not None:
        if weekday is not None and found.weekday() != weekday:
            raise Unclear("Ngày và thứ không khớp nhau.", [found])
        return found
    if weekday is None:
        raise Unclear(f"Không hiểu ngày: {text}")

    monday = today - timedelta(days=today.weekday())
    for word, weeks in (("再来週", 2), ("来週", 1), ("今週", 0)):
        if word in raw:
            return monday + timedelta(weeks=weeks, days=weekday)
    ahead = (weekday - today.weekday()) % 7
    if ahead == 0:
        # "火曜" nói vào thứ Ba: hôm nay hay tuần sau đều có lý.
        raise Unclear("Không rõ là hôm nay hay tuần sau.", [today, today + timedelta(days=7)])
    return today + timedelta(days=ahead)


def resolve_time(text: str) -> time:
    """
    Đổi giờ khách nói sang 24 giờ. Quán chỉ mở buổi tối, nên 「7時」 là 19:00.

    Raises:
        Unclear: không tìm thấy giờ hợp lệ.
    """
    raw = _normalize(text)
    m = re.search(r"(\d{1,2})(?::(\d{2})|時(?:(半)|(\d{1,2})分?)?)", raw)
    if not m:
        raise Unclear(f"Không hiểu giờ: {text}")
    hour = int(m[1])
    minute = 30 if m[3] else int(m[2] or m[4] or 0)
    morning = re.search(r"午前|朝", raw)
    if hour < 12 and not morning:
        hour += 12
    if hour > 23 or minute > 59:
        raise Unclear(f"Giờ không hợp lệ: {text}")
    return time(hour, minute)


def speak_date(d: date) -> str:
    return f"{d.month}月{d.day}日{WEEKDAYS[d.weekday()]}曜日"


def speak_time(t: time) -> str:
    part = "夜" if t.hour >= 19 else "夕方" if t.hour >= 16 else "昼" if t.hour >= 12 else "午前"
    hour = t.hour - 12 if t.hour > 12 else t.hour
    minute = "" if t.minute == 0 else "半" if t.minute == 30 else f"{t.minute}分"
    return f"{part}{hour}時{minute}"


def normalize_name(text: str) -> str:
    """Tên → katakana, bỏ 様/さん và khoảng trắng; サイトー và サイトウ là một."""
    name = unicodedata.normalize("NFKC", text or "")
    name = re.sub(r"(様|さま|サマ|さん|サン)$", "", re.sub(r"[\s・]", "", name))
    name = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in name)
    return re.sub(rf"(?<=[{_O_ROW}])ー", "ウ", name)


def is_katakana(name: str) -> bool:
    return bool(re.fullmatch(r"[ァ-ヶー]+", name))


_SPOKEN_DIGITS = [
    ("ゼロ", "0"), ("マル", "0"), ("まる", "0"), ("ぜろ", "0"), ("レイ", "0"),
    ("キュウ", "9"), ("キュー", "9"), ("ナナ", "7"), ("シチ", "7"), ("ハチ", "8"), ("ロク", "6"),
    ("ヨン", "4"), ("サン", "3"), ("イチ", "1"), ("ニ", "2"), ("ゴ", "5"),
]


def normalize_phone(text: str) -> str | None:
    """Số điện thoại Nhật dạng 090-0000-0001, hoặc None nếu thiếu/thừa chữ số."""
    raw = unicodedata.normalize("NFKC", text or "")
    for spoken, digit in _SPOKEN_DIGITS:
        raw = raw.replace(spoken, digit)
    raw = "".join(str(_KANJI_DIGITS[c]) if c in _KANJI_DIGITS else c for c in raw)
    digits = re.sub(r"\D", "", re.sub(r"^\+81", "0", raw.strip()))
    if not digits.startswith("0") or len(digits) not in (10, 11):
        return None
    if len(digits) == 11:
        return f"{digits[:3]}-{digits[3:7]}-{digits[7:]}"
    if re.match(r"0[5-9]0", digits):
        return None  # di động và 050 luôn có 11 số, nên đây là số đọc thiếu
    # Số cố định có mã vùng dài ngắn khác nhau; chỉ chia nhóm để dễ đọc.
    return f"{digits[:2]}-{digits[2:6]}-{digits[6:]}"
