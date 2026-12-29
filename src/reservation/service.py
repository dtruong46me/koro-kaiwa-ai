"""
Quy tắc đặt bàn của quán. Đây là nơi duy nhất quyết định còn bàn hay không và ghi dữ liệu.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import yaml

from .repository import FMT, Repository

Clock = Callable[[], datetime]


def japan_now() -> datetime:
    """Giờ Nhật hiện tại, không kèm múi giờ (toàn bộ module dùng giờ Nhật)."""
    return datetime.now(ZoneInfo("Asia/Tokyo")).replace(tzinfo=None, second=0, microsecond=0)


@dataclass(frozen=True)
class Store:
    name: str
    tables: dict[str, int]
    first_arrival: time
    last_arrival: time
    slot: timedelta
    closed_weekdays: frozenset[int]
    stay: timedelta
    min_notice: timedelta
    max_days_ahead: int
    max_party: int
    info: dict[str, str]


def load_store(path: Path = Path(__file__).with_name("store.yaml")) -> Store:
    d = yaml.safe_load(path.read_text(encoding="utf-8"))
    hours, rules = d["hours"], d["rules"]
    return Store(
        name=d["name"],
        tables={t["id"]: t["seats"] for t in d["agent_tables"]},
        first_arrival=time.fromisoformat(hours["first_arrival"]),
        last_arrival=time.fromisoformat(hours["last_arrival"]),
        slot=timedelta(minutes=hours["slot_minutes"]),
        closed_weekdays=frozenset(hours["closed_weekdays"]),
        stay=timedelta(minutes=rules["stay_minutes"]),
        min_notice=timedelta(minutes=rules["min_notice_minutes"]),
        max_days_ahead=rules["max_days_ahead"],
        max_party=rules["max_party"],
        info=d["info"],
    )


class Rejected(Exception):
    """Yêu cầu không thực hiện được. status là mã ngắn, data là dữ liệu kèm theo."""

    def __init__(self, status: str, **data):
        super().__init__(status)
        self.status, self.data = status, data


class BookingService:
    def __init__(self, repo: Repository, store: Store, clock: Clock = japan_now) -> None:
        self.repo, self.store, self.clock = repo, store, clock

    # --- Kiểm tra ---

    def check_rules(self, start: datetime, party: int) -> None:
        """Ném Rejected nếu yêu cầu nằm ngoài quy tắc quán, chưa xét còn bàn hay không."""
        st, now = self.store, self.clock()
        if party < 1:
            raise Rejected("invalid_party")
        if party > st.max_party:
            raise Rejected("large_party")
        if start < now:
            raise Rejected("past")
        last_day = now.date() + timedelta(days=st.max_days_ahead)
        if start.date() > last_day:
            raise Rejected("too_far", last_day=last_day)
        if start.date().weekday() in st.closed_weekdays:
            raise Rejected("closed_day", open_days=self._open_days_near(start.date()))
        if not st.first_arrival <= start.time() <= st.last_arrival:
            raise Rejected("outside_hours")
        since_open = start - datetime.combine(start.date(), st.first_arrival)
        if since_open % st.slot:
            raise Rejected("not_on_slot", alternatives=self.alternatives(start, party))
        if start - now < st.min_notice:
            raise Rejected("too_soon")

    def _open_days_near(self, day: date) -> list[date]:
        today = self.clock().date()
        near = (day + timedelta(days=d) for d in (-1, 1))
        return [d for d in near if d >= today and d.weekday() not in self.store.closed_weekdays]

    def free_table(self, start: datetime, party: int, exclude_id: int | None = None) -> str | None:
        busy = self.repo.busy_tables(start, start + self.store.stay, exclude_id)
        fits = [t for t, seats in self.store.tables.items() if seats >= party and t not in busy]
        return fits[0] if fits else None

    def alternatives(self, wanted: datetime, party: int, exclude_id: int | None = None) -> list[datetime]:
        """Tối đa 2 giờ còn suất gần nhất trong cùng ngày."""
        st, now, found = self.store, self.clock(), []
        t = datetime.combine(wanted.date(), st.first_arrival)
        while t.time() <= st.last_arrival:
            if t != wanted and t - now >= st.min_notice and self.free_table(t, party, exclude_id):
                found.append(t)
            t += st.slot
        return sorted(sorted(found, key=lambda x: (abs(x - wanted), x))[:2])

    def ensure_available(self, start: datetime, party: int, exclude_id: int | None = None) -> str:
        """Trả về mã bàn còn trống, hoặc ném Rejected."""
        self.check_rules(start, party)
        table = self.free_table(start, party, exclude_id)
        if table is None:
            raise Rejected("full", alternatives=self.alternatives(start, party, exclude_id))
        return table

    # --- Ghi: luôn kiểm tra lại suất trong cùng một transaction ---

    def create(self, start: datetime, party: int, name: str, phone: str, note: str = "") -> dict:
        with self.repo.transaction():
            table = self.ensure_available(start, party)
            res_id = self.repo.add_reservation(
                self.clock(), table_id=table, start=start.strftime(FMT),
                end=(start + self.store.stay).strftime(FMT),
                party=party, name=name, phone=phone, note=note,
            )
        return self.repo.get_reservation(res_id)

    def change(self, res_id: int, start: datetime, party: int) -> dict:
        """Đổi tại chỗ trong một transaction: lỗi thì đặt bàn cũ còn nguyên."""
        with self.repo.transaction():
            self._require_confirmed(res_id)
            table = self.ensure_available(start, party, exclude_id=res_id)
            self.repo.update_reservation(
                res_id, self.clock(), table_id=table, start=start.strftime(FMT),
                end=(start + self.store.stay).strftime(FMT), party=party, copied=0,
            )
        return self.repo.get_reservation(res_id)

    def cancel(self, res_id: int) -> dict:
        with self.repo.transaction():
            self._require_confirmed(res_id)
            self.repo.update_reservation(res_id, self.clock(), status="cancelled", copied=0)
        return self.repo.get_reservation(res_id)

    def _require_confirmed(self, res_id: int) -> dict:
        res = self.repo.get_reservation(res_id)
        if res is None or res["status"] != "confirmed":
            raise Rejected("not_found")
        return res

    def find(self, name: str, phone: str) -> list[dict]:
        """Tìm đặt bàn sắp tới. Phải khớp cả tên lẫn số, để không lộ thông tin người khác."""
        now = self.clock().strftime(FMT)
        return [
            r for r in self.repo.reservations()
            if r["status"] == "confirmed" and r["start"] >= now and r["phone"] == phone
            and name and (name.startswith(r["name"]) or r["name"].startswith(name))
        ]
