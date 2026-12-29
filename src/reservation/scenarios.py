"""
Đọc 30 kịch bản, nạp dữ liệu mẫu và so DB sau cuộc gọi với kết quả phải có.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import yaml

from .jp_datetime import normalize_name
from .repository import FMT, Repository
from .service import BookingService, Store


@lru_cache
def load() -> dict:
    data = yaml.safe_load(Path(__file__).with_name("scenarios.yaml").read_text(encoding="utf-8"))
    data["by_id"] = {s["id"]: s for s in data["scenarios"]}
    for s in data["scenarios"]:
        e = s["expect"]
        # Số điện thoại người thử phải đọc: ghi riêng, hoặc lấy từ kết quả phải có.
        rows = e.get("added", []) + e.get("staff", [])
        s.setdefault("phone", rows[0]["phone"] if rows else "")
    return data


def _seed(repo: Repository, store: Store, now: datetime, row: dict) -> int:
    start = datetime.strptime(row["start"], FMT)
    return repo.add_reservation(
        now, table_id=row["table"], start=row["start"], end=(start + store.stay).strftime(FMT),
        party=row["party"], name=row["name"], phone=row["phone"], copied=1,
    )


def build(store: Store) -> BookingService:
    """Môi trường thử mới tinh: đồng hồ cố định và dữ liệu mẫu."""
    data = load()
    now = datetime.strptime(data["now"], FMT)
    repo = Repository()
    for row in data["seed"]:
        _seed(repo, store, now, row)
    return BookingService(repo, store, clock=lambda: now)


def inject(service: BookingService, scenario: dict) -> None:
    """Kịch bản 02-04: người khác lấy mất suất trong lúc agent đọc lại."""
    row = scenario["inject"]
    if any(r["phone"] == row["phone"] for r in service.repo.reservations()):
        return
    _seed(service.repo, service.store, service.clock(), row)


def _mismatch(expected: dict, actual: dict) -> list[str]:
    errors = []
    for key, want in expected.items():
        if key == "note_contains":
            if want not in actual["note"]:
                errors.append(f"ghi chú thiếu {want}")
            continue
        got = actual[key]
        if key == "name":
            got, want = normalize_name(got), normalize_name(want)
        if got != want:
            errors.append(f"{key}: cần {want}, có {got}")
    return errors


def _match_all(label: str, expected: list[dict], actual: list[dict]) -> list[str]:
    """Ghép theo số điện thoại; thừa hay thiếu đều là lỗi."""
    errors, rest = [], list(actual)
    for want in expected:
        same = [a for a in rest if a["phone"] == want["phone"]]
        pick = min(same or rest, key=lambda a: len(_mismatch(want, a)), default=None)
        if pick is None:
            errors.append(f"Thiếu {label}: {want.get('name', want['phone'])}")
            continue
        rest.remove(pick)
        errors += [f"{label} – {m}" for m in _mismatch(want, pick)]
    errors += [f"Thừa {label}: {a['name']} {a['start']}" for a in rest]
    return errors


def compare(service: BookingService, scenario: dict) -> list[str]:
    """Danh sách sai lệch; rỗng nghĩa là dữ liệu đạt."""
    data, expect = load(), scenario["expect"]
    known = {r["phone"]: r for r in data["seed"]}
    if "inject" in scenario:
        known[scenario["inject"]["phone"]] = scenario["inject"]
    rows = service.repo.reservations()
    errors = []

    count = Counter(r["phone"] for r in rows)
    added = [r for r in rows if r["phone"] not in known]
    for phone in known:
        if count[phone] > 1:
            errors.append(f"Đặt bàn trùng số {phone}")
        if count[phone] == 0 and phone != scenario.get("inject", {}).get("phone"):
            errors.append(f"Mất đặt bàn có sẵn {phone}")
    errors += _match_all("đặt bàn mới", expect.get("added", []), added)

    changed = {c["phone"]: c for c in expect.get("changed", [])}
    for r in rows:
        if r["phone"] not in known:
            continue
        want = {k: known[r["phone"]][k] for k in ("start", "party", "name")}
        want |= changed.get(r["phone"], {})
        want["status"] = "cancelled" if r["phone"] in expect.get("cancelled", []) else "confirmed"
        errors += [f"{r['name']} – {m}" for m in _mismatch(want, r)]

    items = [{**i, "start": f"{i['date']} {i['time']}".strip()} for i in service.repo.staff_items()]
    errors += _match_all("việc cho nhân viên", expect.get("staff", []), items)
    if "inject" in scenario and count[scenario["inject"]["phone"]] == 0:
        errors.append("Người thử chưa bấm Chiếm suất, kịch bản này không hợp lệ.")
    return errors
