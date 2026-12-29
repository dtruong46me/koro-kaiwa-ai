"""
Lưu trữ SQLite: đặt bàn, việc cần nhân viên xử lý, suất bị khoá, cuộc gọi, kết quả chấm.
Thời gian lưu theo giờ Nhật, dạng "YYYY-MM-DD HH:MM".
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

FMT = "%Y-%m-%d %H:%M"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY, table_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
    party INTEGER NOT NULL, name TEXT NOT NULL, phone TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'confirmed', copied INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff_items (
    id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, kind TEXT NOT NULL, priority INTEGER NOT NULL,
    name TEXT NOT NULL, phone TEXT NOT NULL, date TEXT NOT NULL, time TEXT NOT NULL,
    party INTEGER, budget INTEGER, detail TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, UNIQUE (call_id, kind)
);
CREATE TABLE IF NOT EXISTS blocks (
    id INTEGER PRIMARY KEY, table_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY, started_at TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY, run TEXT NOT NULL, scenario TEXT NOT NULL, model TEXT NOT NULL,
    attempt INTEGER NOT NULL, call_id TEXT NOT NULL UNIQUE, data_ok INTEGER NOT NULL,
    speech_ok INTEGER NOT NULL, blocking INTEGER NOT NULL, note TEXT NOT NULL,
    cost_usd REAL, latency_ms INTEGER, seconds INTEGER, created_at TEXT NOT NULL
);
"""


class Repository:
    """Một kết nối SQLite dùng chung, có khoá để ghi tuần tự."""

    def __init__(self, path: str = ":memory:") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        self._lock = threading.RLock()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Khối ghi nguyên vẹn: kiểm tra suất và ghi phải nằm chung một khối."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _all(self, sql: str, *args: Any) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _insert(self, table: str, row: dict) -> int:
        cols = ", ".join(row)
        marks = ", ".join("?" * len(row))
        with self._lock:
            return self._db.execute(
                f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())
            ).lastrowid

    def _update(self, table: str, row_id: int, values: dict) -> bool:
        sets = ", ".join(f"{k} = ?" for k in values)
        with self._lock:
            cur = self._db.execute(
                f"UPDATE {table} SET {sets} WHERE id = ?", (*values.values(), row_id)
            )
            return cur.rowcount == 1

    # --- Đặt bàn ---

    def busy_tables(self, start: datetime, end: datetime, exclude_id: int | None = None) -> set[str]:
        """Các bàn có đặt bàn hoặc bị khoá chồng lên khoảng [start, end)."""
        s, e = start.strftime(FMT), end.strftime(FMT)
        rows = self._all(
            "SELECT table_id FROM reservations WHERE status = 'confirmed' AND start < ? AND end > ?"
            " AND id IS NOT ? UNION SELECT table_id FROM blocks WHERE start < ? AND end > ?",
            e, s, exclude_id, e, s,
        )
        return {r["table_id"] for r in rows}

    def booked_tables(self, start: datetime, end: datetime) -> set[str]:
        """Các bàn đã có khách đặt trong khoảng [start, end), không tính phần bị khoá."""
        rows = self._all(
            "SELECT table_id FROM reservations WHERE status = 'confirmed' AND start < ? AND end > ?",
            end.strftime(FMT), start.strftime(FMT),
        )
        return {r["table_id"] for r in rows}

    def set_copied(self, res_id: int, copied: bool) -> bool:
        """Đánh dấu nhân viên đã chép đặt bàn vào sổ giấy (記入済み)."""
        return self._update("reservations", res_id, {"copied": int(copied)})

    def add_reservation(self, now: datetime, **row: Any) -> int:
        stamp = now.strftime(FMT)
        return self._insert("reservations", {**row, "created_at": stamp, "updated_at": stamp})

    def update_reservation(self, res_id: int, now: datetime, **values: Any) -> bool:
        return self._update("reservations", res_id, {**values, "updated_at": now.strftime(FMT)})

    def get_reservation(self, res_id: int) -> dict | None:
        rows = self._all("SELECT * FROM reservations WHERE id = ?", res_id)
        return rows[0] if rows else None

    def reservations(self) -> list[dict]:
        return self._all("SELECT * FROM reservations ORDER BY start, table_id")

    # --- Việc cho nhân viên ---

    def upsert_staff_item(self, now: datetime, call_id: str, kind: str, **values: Any) -> int:
        """Mỗi cuộc gọi chỉ có một mục cho mỗi loại; gọi lại thì cập nhật."""
        old = self._all("SELECT id FROM staff_items WHERE call_id = ? AND kind = ?", call_id, kind)
        if old:
            self._update("staff_items", old[0]["id"], values)
            return old[0]["id"]
        return self._insert(
            "staff_items", {"call_id": call_id, "kind": kind, **values, "created_at": now.strftime(FMT)}
        )

    def staff_items(self) -> list[dict]:
        return self._all("SELECT * FROM staff_items ORDER BY done, priority DESC, id")

    def set_staff_item_done(self, item_id: int, done: bool) -> bool:
        return self._update("staff_items", item_id, {"done": int(done)})

    # --- Khoá suất ---

    def add_block(self, table_id: str, start: datetime, end: datetime) -> int:
        return self._insert(
            "blocks", {"table_id": table_id, "start": start.strftime(FMT), "end": end.strftime(FMT)}
        )

    def delete_block(self, block_id: int) -> bool:
        with self._lock:
            return self._db.execute("DELETE FROM blocks WHERE id = ?", (block_id,)).rowcount == 1

    def blocks(self) -> list[dict]:
        return self._all("SELECT * FROM blocks ORDER BY start, table_id")

    # --- Cuộc gọi và kết quả chấm ---

    def save_call(self, call_id: str, started_at: str, data: dict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO calls VALUES (?, ?, ?)",
                (call_id, started_at, json.dumps(data, ensure_ascii=False)),
            )

    def add_result(self, **row: Any) -> dict:
        """Lưu kết quả; attempt > 1 nghĩa là chạy lại và không tính điểm."""
        with self.transaction():
            n = self._all(
                "SELECT COUNT(*) AS n FROM results WHERE run = ? AND scenario = ? AND model = ?",
                row["run"], row["scenario"], row["model"],
            )[0]["n"]
            self._insert("results", {**row, "attempt": n + 1})
        return {"attempt": n + 1}

    def results(self) -> list[dict]:
        return self._all("SELECT * FROM results ORDER BY run, model, scenario, attempt")
