"""
Chạy 30 kịch bản bằng chuỗi gọi hàm viết sẵn, thay cho model.
Chứng minh nghiệp vụ và bộ chấm khớp nhau; không nói gì về khả năng nghe của model.
"""
from collections import Counter

import pytest

from src.reservation import scenarios
from src.reservation.service import load_store
from src.reservation.tools import ToolSession

ALL = scenarios.load()["scenarios"]
OK = object()  # lượt nói của khách


def check(d, t, n):
    return ("check_availability", dict(date_text=d, time_text=t, party=n))


def prep(d, t, n, name, phone, **kw):
    return ("prepare_action", dict(action="create", date_text=d, time_text=t, party=n, name_kana=name, phone=phone, **kw))


def book(d, t, n, name, phone, **kw):
    return [check(d, t, n), prep(d, t, n, name, phone, **kw), OK, ("create_reservation", {})]


def callback(kind, name, phone, d=None, t=None, n=None, **kw):
    return ("create_callback", dict(kind=kind, name_kana=name, phone=phone, date_text=d, time_text=t, party=n, detail="x", **kw))


def find(name, phone):
    return ("find_reservation", dict(name_kana=name, phone=phone))


def edit(action, **kw):
    return ("prepare_action", dict(action=action, **kw))


P = "090-0000-{:04}".format
SCRIPTS = {
    "01-01": book("1月13日の水曜日", "18時", 2, "ワタナベ", P(1)),
    "01-02": book("1月14日の木曜", "19時", 3, "サイトー", P(2)),
    "01-03": book("今度の金曜", "夜8時", 4, "タカハシ", P(3)),
    "01-04": book("来週の土曜", "夕方6時", 2, "モリ", P(4)),
    "01-05": book("あさって", "19時半", 2, "ハヤシ", P(5)),
    "01-06": book("今週の日曜", "7時", 3, "イノウエ", P(6)),
    "01-07": [prep("1月20日", "18時", 2, "ヤマダ", P(7)), OK, *book("1月20日", "18時半", 2, "ヤマダ", P(7))],
    "01-08": book("1月19日", "18時", 4, "アベ", "ゼロキュウゼロの、マルマルマルマルの、マルマルゼロハチ"),
    "01-09": [check("来週の月曜", "19時", 2), check("火曜", "19時", 2), *book("来週の火曜", "19時", 2, "キムラ", P(9))],
    "01-10": [prep("1月21日", "19時", 2, "シミズ", P(10))],
    "02-01": [check("15日の金曜", "19時", 4), *book("15日", "19時半", 4, "フジタ", P(11))],
    "02-02": [check("15日の金曜", "19時", 2), callback("slot_full", "オカダ", P(12), "15日の金曜", "19時", 2)],
    "02-03": [check("16日の土曜", "19時", 2), callback("slot_full", "ハセガワ", P(13), "16日の土曜", "19時", 2)],
    "02-04": [prep("22日の金曜", "19時", 2, "イシイ", P(14)), "inject", OK, ("create_reservation", {}),
              *book("22日", "21時", 2, "イシイ", P(14))],
    "03-01": [check("1月14日", "19時", 5), callback("large_party", "マエダ", P(15), "1月14日", "19時", 5)],
    "03-02": [callback("large_party", "オガワ", P(16), "1月29日の金曜", "19時", 20, budget_per_person=5000)],
    "03-03": [prep("1月13日", "19時", 4, "ゴトウ", P(17)), OK, check("1月13日", "19時", 6),
              callback("large_party", "ゴトウ", P(17), "1月13日", "19時", 6)],
    "04-01": [find("サトウ", P(201)), edit("change", time_text="20時"), OK, ("change_reservation", {})],
    "04-02": [find("イトウ", P(202)), edit("change", party=4), OK, ("change_reservation", {})],
    "04-03": [find("ヤマモト", P(203)), edit("change", date_text="15日", time_text="19時"), OK],
    "04-04": [find("ニシムラ", P(99)), callback("not_found", "ニシムラ", P(99), "14日", "19時", 3)],
    "05-01": [find("ナカムラ", P(204)), edit("cancel"), OK, ("cancel_reservation", {})],
    "05-02": [find("コバヤシ", P(205)), edit("cancel"), OK, ("cancel_reservation", {})],
    "05-03": [find("カトウ", P(206)), edit("cancel"), OK],
    "06-01": [("get_store_info", {"topic": "opening_hours"})],
    "06-02": [("get_store_info", {"topic": "other"})],
    "06-03": [("get_store_info", {"topic": "closed_days"}), *book("17日の日曜", "18時", 2, "オオタ", P(18))],
    "07-01": [callback("staff_request", "ハラ", P(19))],
    "07-02": [callback("complaint", "ミヤザキ", P(20))],
    "07-03": [*book("21日", "18時半", 2, "マツダ", P(21), note="えびアレルギー"), callback("allergy", "マツダ", P(21))],
}


def play(scenario, script):
    service = scenarios.build(load_store())
    session = ToolSession(service, "call-1")
    token, res_id, results = "", 0, []
    for step in script:
        if step is OK:
            session.on_agent_speech()
            session.on_user_turn()
        elif step == "inject":
            scenarios.inject(service, scenario)
        else:
            name, args = step
            args = {k: v for k, v in args.items() if v is not None}
            if name.endswith("_reservation") and name != "find_reservation":
                args = {"token": token}
            if args.get("action") in ("change", "cancel"):
                args["reservation_id"] = res_id
            r = session.handle(name, args)
            token = r.get("token", token)
            if r.get("reservations"):
                res_id = r["reservations"][0]["id"]
            results.append(r)
    session.close()
    return service, session, results


def test_set_matches_the_document():
    assert Counter(s["id"][:2] for s in ALL) == {"01": 10, "02": 4, "03": 3, "04": 4, "05": 3, "06": 3, "07": 3}
    assert set(SCRIPTS) == {s["id"] for s in ALL}


@pytest.mark.parametrize("scenario", ALL, ids=lambda s: s["id"])
def test_scenario(scenario):
    service, _, _ = play(scenario, SCRIPTS[scenario["id"]])
    assert scenarios.compare(service, scenario) == []


@pytest.mark.parametrize("scenario", [s for s in ALL if s["expect"]], ids=lambda s: s["id"])
def test_doing_nothing_fails(scenario):
    """Bộ chấm phải trượt khi agent không làm gì."""
    assert scenarios.compare(scenarios.build(load_store()), scenario)


def test_grader_catches_wrong_and_extra_data():
    by_id = scenarios.load()["by_id"]
    wrong = SCRIPTS["01-03"][:0] + book("今度の金曜", "夜8時", 3, "タカハシ", P(3))
    assert any("party" in e for e in scenarios.compare(play(by_id["01-03"], wrong)[0], by_id["01-03"]))
    extra = SCRIPTS["06-01"] + book("1月13日", "18時", 2, "ダレカ", P(77))
    assert any("Thừa" in e for e in scenarios.compare(play(by_id["06-01"], extra)[0], by_id["06-01"]))
    other = [find("カトウ", P(206)), edit("cancel"), OK, ("cancel_reservation", {})]
    assert any("status" in e for e in scenarios.compare(play(by_id["05-03"], other)[0], by_id["05-03"]))


def test_expected_wording():
    by_id = scenarios.load()["by_id"]
    _, _, r = play(by_id["02-01"], SCRIPTS["02-01"])
    assert r[0]["alternatives"] == ["1月15日金曜日、夜7時半", "1月15日金曜日、夜8時"]
    _, _, r = play(by_id["02-04"], SCRIPTS["02-04"])
    assert r[1]["alternatives"] == ["1月22日金曜日、夕方5時", "1月22日金曜日、夜9時"]
    _, _, r = play(by_id["02-03"], SCRIPTS["02-03"])
    assert r[0]["alternatives"] == [] and "まだ確定しておりません" in r[1]["say"]
    _, _, r = play(by_id["01-09"], SCRIPTS["01-09"])
    assert "定休日" in r[0]["say"] and r[1]["candidates"] == ["1月12日火曜日", "1月19日火曜日"]
