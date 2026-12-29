"""Tests quy tắc đặt bàn: suất, lượt 2 giờ, ngày nghỉ, giới hạn trước/sau."""
import threading
from datetime import date, datetime

import pytest

from src.reservation.repository import Repository
from src.reservation.service import BookingService, Rejected, load_store

NOW = datetime(2027, 1, 12, 14, 0)


def at(day, hour, minute=0, month=1):
    return datetime(2027, month, day, hour, minute)


@pytest.fixture
def svc():
    return BookingService(Repository(), load_store(), clock=lambda: NOW)


def book(svc, start, party=2, n=1):
    return svc.create(start, party, "テスト", f"090-0000-{n:04}")


def rejected(fn, *args):
    with pytest.raises(Rejected) as e:
        fn(*args)
    return e.value


def test_two_tables_then_full(svc):
    assert book(svc, at(15, 19))["table_id"] == "A"
    assert book(svc, at(15, 19))["table_id"] == "B"
    err = rejected(book, svc, at(15, 19))
    assert err.status == "full"
    assert err.data["alternatives"] == [at(15, 17), at(15, 21)]


def test_stay_is_two_hours(svc):
    book(svc, at(15, 17)), book(svc, at(15, 17))
    assert rejected(book, svc, at(15, 18, 30)).status == "full"
    assert book(svc, at(15, 19))["end"] == "2027-01-15 21:00"


@pytest.mark.parametrize("start, party, status", [
    (at(18, 19), 2, "closed_day"), (at(12, 19, month=2), 2, "too_far"), (at(12, 15, 30), 2, "outside_hours"),
    (at(13, 21, 30), 2, "outside_hours"), (at(13, 19, 15), 2, "not_on_slot"), (at(11, 19), 2, "past"),
    (at(13, 19), 5, "large_party"), (at(13, 19), 0, "invalid_party"),
])
def test_rules(svc, start, party, status):
    assert rejected(svc.ensure_available, start, party).status == status


def test_limits_are_inclusive(svc):
    assert svc.ensure_available(at(11, 19, month=2), 4) == "A"
    svc.clock = lambda: at(12, 17)
    assert svc.ensure_available(at(12, 19), 2) == "A"
    svc.clock = lambda: at(12, 17, 1)
    assert rejected(svc.ensure_available, at(12, 19), 2).status == "too_soon"


def test_closed_day_offers_open_neighbours(svc):
    assert rejected(svc.ensure_available, at(18, 19), 2).data["open_days"] == [
        date(2027, 1, 17), date(2027, 1, 19)]


def test_change_may_overlap_itself_and_failure_keeps_old(svc):
    mine = book(svc, at(15, 19))
    assert svc.change(mine["id"], at(15, 20), 3)["start"] == "2027-01-15 20:00"
    book(svc, at(16, 19)), book(svc, at(16, 19))
    assert rejected(svc.change, mine["id"], at(16, 19), 3).status == "full"
    kept = svc.repo.get_reservation(mine["id"])
    assert (kept["start"], kept["party"], kept["status"]) == ("2027-01-15 20:00", 3, "confirmed")


def test_cancel_frees_slot_and_cannot_repeat(svc):
    a, _ = book(svc, at(15, 19)), book(svc, at(15, 19))
    svc.cancel(a["id"])
    assert book(svc, at(15, 19))["table_id"] == "A"
    assert rejected(svc.cancel, a["id"]).status == "not_found"


def test_block_removes_slot(svc):
    for t in "AB":
        block = svc.repo.add_block(t, at(15, 17), at(15, 23))
    assert rejected(book, svc, at(15, 19)).status == "full"
    svc.repo.delete_block(block)
    assert book(svc, at(15, 19))["table_id"] == "B"


def test_find_needs_both_name_and_phone(svc):
    svc.create(at(15, 19), 2, "サトウ", "090-0000-0001")
    assert len(svc.find("サトウ", "090-0000-0001")) == 1
    assert len(svc.find("サトウハナコ", "090-0000-0001")) == 1
    assert svc.find("スズキ", "090-0000-0001") == []
    assert svc.find("サトウ", "090-0000-0002") == []
    assert svc.find("", "090-0000-0001") == []


def test_concurrent_bookings_never_exceed_tables(svc):
    outcomes, gate = [], threading.Barrier(8)

    def go(n):
        gate.wait()
        try:
            outcomes.append(book(svc, at(15, 19), n=n)["table_id"])
        except Rejected as e:
            outcomes.append(e.status)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(outcomes) == ["A", "B"] + ["full"] * 6
