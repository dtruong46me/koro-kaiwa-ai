"""Tests các chốt chặn: đọc lại, chống ghi trùng, chỉ báo thành công khi đã ghi."""
import pytest

from src.reservation import scenarios
from src.reservation.service import load_store
from src.reservation.tools import TOOLS, ToolSession

BOOK = dict(action="create", date_text="1月13日", time_text="19時", party=2, name_kana="テスト", phone="090-0000-0050")
SUCCESS = ("承りました", "変更いたしました", "キャンセルいたしました")


@pytest.fixture
def s():
    return ToolSession(scenarios.build(load_store()), "call-1")


def answer(s):
    s.on_agent_speech()
    s.on_user_turn()


def mine(s):
    return [r for r in s.service.repo.reservations() if r["phone"] == BOOK["phone"]]


def test_every_tool_has_handler():
    for t in TOOLS:
        assert hasattr(ToolSession, f"_{t['name']}") or t["name"].split("_")[0] in ("create", "change", "cancel")


def test_cannot_write_without_readback(s):
    r = s.handle("create_reservation", {"token": "bịa"})
    assert r["status"] == "invalid_token" and not mine(s)


def test_cannot_write_before_customer_answers(s):
    token = s.handle("prepare_action", BOOK)["token"]
    assert s.handle("create_reservation", {"token": token})["status"] == "not_confirmed"
    s.on_user_turn()  # khách nói chen trước khi agent kịp đọc lại
    assert s.handle("create_reservation", {"token": token})["status"] == "not_confirmed"
    s.on_agent_speech()
    assert s.handle("create_reservation", {"token": token})["status"] == "not_confirmed"
    assert not mine(s)
    s.on_user_turn()
    assert s.handle("create_reservation", {"token": token})["ok"] and len(mine(s)) == 1


def test_new_content_invalidates_old_token(s):
    old = s.handle("prepare_action", BOOK)["token"]
    s.handle("prepare_action", {**BOOK, "party": 3})
    answer(s)
    assert s.handle("create_reservation", {"token": old})["status"] == "invalid_token"


def test_failed_prepare_also_invalidates_old_token(s):
    old = s.handle("prepare_action", BOOK)["token"]
    assert s.handle("prepare_action", {**BOOK, "party": 6})["status"] == "large_party"
    answer(s)
    assert not s.handle("create_reservation", {"token": old})["ok"]


def test_repeat_commit_writes_once(s):
    token = s.handle("prepare_action", BOOK)["token"]
    answer(s)
    first = s.handle("create_reservation", {"token": token})
    assert s.handle("create_reservation", {"token": token}) == first
    assert len(mine(s)) == 1


def test_token_is_bound_to_action(s):
    token = s.handle("prepare_action", BOOK)["token"]
    answer(s)
    assert s.handle("cancel_reservation", {"token": token})["status"] == "invalid_token"


def test_database_failure_never_sounds_like_success(s, monkeypatch):
    token = s.handle("prepare_action", BOOK)["token"]
    answer(s)
    monkeypatch.setattr(s.service.repo, "add_reservation", lambda *a, **k: 1 / 0)
    r = s.handle("create_reservation", {"token": token})
    assert r["status"] == "system_error" and "まだ確定しておりません" in r["say"]
    assert not mine(s) and s.committed == []


def test_staff_notice_failure_does_not_hide_a_saved_booking(s, monkeypatch):
    token = s.handle("prepare_action", {**BOOK, "note": "えびアレルギー"})["token"]
    answer(s)
    monkeypatch.setattr(s.service.repo, "upsert_staff_item", lambda *a, **k: 1 / 0)
    assert s.handle("create_reservation", {"token": token})["ok"] and len(mine(s)) == 1


def test_only_saved_results_use_success_wording(s):
    calls = [("check_availability", BOOK), ("prepare_action", BOOK), ("create_reservation", {"token": "x"}),
             ("find_reservation", BOOK), ("create_callback", {**BOOK, "kind": "question", "detail": ""})]
    for name, args in calls:
        assert not any(w in s.handle(name, args).get("say", "") for w in SUCCESS)


def test_reservation_id_needs_verification(s):
    """Model không thể sửa đặt bàn chỉ bằng một id tự đoán."""
    assert s.handle("prepare_action", {"action": "cancel", "reservation_id": 1})["status"] == "not_verified"


def test_not_found_does_not_deny_the_booking(s):
    r = s.handle("find_reservation", {"name_kana": "サトウ", "phone": "090-0000-0999"})
    assert r["status"] == "not_found" and "確認できませんでした" in r["say"]


@pytest.mark.parametrize("change, status", [
    ({"name_kana": "渡辺"}, "unclear_name"), ({"phone": "090-000-001"}, "unclear_phone"),
    ({"date_text": "15日の土曜"}, "unclear_date"), ({"time_text": "夜"}, "unclear_time"), ({"party": None}, "unclear_party"),
])
def test_bad_input_asks_again(s, change, status):
    r = s.handle("prepare_action", {**BOOK, **change})
    assert r["status"] == status and r["say"]


@pytest.mark.parametrize("name, args", [("prepare_action", "{hỏng"), ("prepare_action", "[]"), ("rm_rf", "{}"), ("get_store_info", "")])
def test_garbage_is_contained(s, name, args):
    assert s.handle(name, args)["ok"] is False


def test_callback_keeps_unreadable_date(s):
    s.handle("create_callback", {**BOOK, "kind": "question", "detail": "d", "date_text": "そのうち"})
    assert "そのうち" in s.service.repo.staff_items()[0]["detail"]


def test_hang_up_after_commit_leaves_no_dropped_call(s):
    token = s.handle("prepare_action", BOOK)["token"]
    answer(s)
    s.handle("create_reservation", {"token": token})
    s.close(), s.close()
    assert s.service.repo.staff_items() == []
