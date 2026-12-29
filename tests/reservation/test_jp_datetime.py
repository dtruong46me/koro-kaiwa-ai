"""Tests đổi ngày giờ, tên và số điện thoại tiếng Nhật. Hôm nay: thứ Ba 12/1/2027."""
from datetime import date, datetime, time

import pytest

from src.reservation.jp_datetime import (
    Unclear, normalize_name, normalize_phone, resolve_date, resolve_time, speak_date, speak_time,
)

NOW = datetime(2027, 1, 12, 14, 0)


@pytest.mark.parametrize("text, expected", [
    ("今日", (1, 12)), ("明日", (1, 13)), ("あさって", (1, 14)), ("明後日", (1, 14)),
    ("今度の金曜", (1, 15)), ("金曜日", (1, 15)), ("来週の土曜", (1, 23)), ("今週の日曜", (1, 17)),
    ("来週の月曜", (1, 18)), ("再来週の火曜", (1, 26)), ("来週の火曜", (1, 19)),
    ("1月13日の水曜日", (1, 13)), ("十五日の金曜", (1, 15)), ("1月二十九日", (1, 29)),
    ("5日", (2, 5)), ("来月の20日", (2, 20)), ("3日後", (1, 15)), ("2027-01-20", (1, 20)),
    ("1/20", (1, 20)), ("１月２０日", (1, 20)), ("12日", (1, 12)),
])
def test_resolve_date(text, expected):
    assert resolve_date(text, NOW) == date(2027, *expected)


def test_past_month_day_means_next_year():
    assert resolve_date("1月5日", NOW) == date(2028, 1, 5)


@pytest.mark.parametrize("text", ["", "そのうち", "15日の土曜", "2月30日", "火曜"])
def test_unclear_date(text):
    with pytest.raises(Unclear):
        resolve_date(text, NOW)


def test_same_weekday_offers_both():
    with pytest.raises(Unclear) as e:
        resolve_date("火曜", NOW)
    assert e.value.candidates == [date(2027, 1, 12), date(2027, 1, 19)]


@pytest.mark.parametrize("text, expected", [
    ("7時", (19, 0)), ("7時半", (19, 30)), ("夜8時", (20, 0)), ("19時", (19, 0)), ("19時半", (19, 30)),
    ("19:30", (19, 30)), ("夕方6時", (18, 0)), ("午後七時", (19, 0)), ("七時三十分", (19, 30)),
    ("6時15分", (18, 15)), ("午前11時", (11, 0)), ("1時", (13, 0)),
])
def test_resolve_time(text, expected):
    assert resolve_time(text) == time(*expected)


@pytest.mark.parametrize("text", ["", "夜", "25時", "19:75"])
def test_unclear_time(text):
    with pytest.raises(Unclear):
        resolve_time(text)


def test_speak():
    assert speak_date(date(2027, 1, 15)) == "1月15日金曜日"
    assert speak_time(time(19, 30)) == "夜7時半"
    assert speak_time(time(18, 0)) == "夕方6時"


@pytest.mark.parametrize("text, expected", [
    ("わたなべ", "ワタナベ"), ("ワタナベ様", "ワタナベ"), ("サイトー", "サイトウ"),
    ("ﾀｶﾊｼ", "タカハシ"), ("サトウ ハナコ", "サトウハナコ"), ("オーノ", "オウノ"),
])
def test_normalize_name(text, expected):
    assert normalize_name(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("09000000001", "090-0000-0001"), ("０９０－００００－０００１", "090-0000-0001"),
    ("ゼロキュウゼロの、マルマルマルマルの、マルマルゼロハチ", "090-0000-0008"),
    ("〇九〇〇〇〇〇〇〇〇一", "090-0000-0001"), ("03-0000-0000", "03-0000-0000"),
    ("+81 90-0000-0001", "090-0000-0001"),
    ("090-000-0001", None), ("", None), ("190-0000-0001", None),
])
def test_normalize_phone(text, expected):
    assert normalize_phone(text) == expected
