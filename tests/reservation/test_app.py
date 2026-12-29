"""Tests app: luồng cuộc gọi với OpenAI giả lập, chấm điểm, màn hình nhân viên, an toàn."""
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from src.config import Settings
from src.reservation import realtime
from src.reservation.app import create_app, summarize
from src.reservation.repository import FMT

from .fake_openai import FakeOpenAI, booking_script

KEY = "sk-test-secret"


def make_client(url="http://127.0.0.1:9/v1"):
    settings = Settings(_env_file=None, openai_api_key=KEY, reservation_db=":memory:", reservation_openai_url=url)
    return TestClient(create_app(settings), base_url="http://localhost")


def wait(client, call_id, until):
    for _ in range(300):
        state = client.get(f"/api/calls/{call_id}").json()
        if until(state):
            return state
        time.sleep(0.02)
    raise AssertionError(f"Chờ quá lâu: {state}")


def start(client, scenario=None):
    r = client.post("/api/calls", json={"sdp": "v=0 offer", "model": "gpt-realtime-2.1", "scenario": scenario})
    assert r.status_code == 200, r.text
    call_id = r.json()["id"]
    assert client.post(f"/api/calls/{call_id}/ready").json()["status"] == "active"
    return call_id


def said(text):
    return lambda s: any(text in line["text"] for line in s["transcript"])


def test_full_call_books_and_grades():
    with FakeOpenAI(booking_script) as fake, make_client(fake.url) as c:
        call_id = start(c, "01-01")
        live = wait(c, call_id, said("承りました"))
        assert live["errors"] == live["warnings"] == [] and live["latency_ms"] is not None
        state = c.post(f"/api/calls/{call_id}/end").json()
        assert state["status"] == "ended" and state["data_errors"] == [] and fake.hangups == 1

        roles = [line["role"] for line in state["transcript"]]
        assert roles == ["agent", "customer", "tool", "agent", "customer", "tool", "agent", "customer", "tool", "agent"]
        assert state["cost_usd"] == pytest.approx(7 * realtime.cost_usd("gpt-realtime-2.1", {
            "input_token_details": {"audio_tokens": 1000, "text_tokens": 500,
                                    "cached_tokens_details": {"audio_tokens": 400, "text_tokens": 100}},
            "output_token_details": {"audio_tokens": 200, "text_tokens": 50}}), abs=1e-4)

        # Khóa chỉ đi tới OpenAI, không về trình duyệt.
        assert set(fake.auth) == {f"Bearer {KEY}"}
        assert KEY not in str(state) + c.get("/api/config").text
        assert fake.session["type"] == "realtime" and "2027年1月12日火曜日" in fake.session["instructions"]

        body = {"run": "đợt 1", "speech_ok": True, "blocking": False}
        assert c.post(f"/api/calls/{call_id}/result", json=body).json() == {"attempt": 1}
        assert c.post(f"/api/calls/{call_id}/result", json=body).status_code == 409
        summary = c.get("/api/results").json()["summary"][0]
        assert (summary["passed"], summary["done"], summary["verdict"]) == (1, 1, "running")
        assert "01-01" in c.get("/api/results.csv").text
        # Cuộc gọi kịch bản không đụng tới sổ thật.
        assert c.get("/api/staff").json()["reservations"] == []


def test_cost():
    million = {"input_token_details": {"audio_tokens": 1_000_000, "cached_tokens_details": {"audio_tokens": 500_000}},
               "output_token_details": {"audio_tokens": 1_000_000}}
    assert realtime.cost_usd("gpt-realtime-2.1", million) == pytest.approx(16 + 0.2 + 64)
    assert realtime.cost_usd("gpt-realtime-2.1-mini", million) == pytest.approx(5 + 0.15 + 20)
    assert realtime.cost_usd("gpt-realtime-2.1", {}) == 0


def test_claim_before_write_is_flagged():
    async def liar(fake):
        await fake.hear("予約したいです。")
        await fake.say("ご予約を承りました。")

    with FakeOpenAI(liar) as fake, make_client(fake.url) as c:
        assert wait(c, start(c, "01-01"), lambda s: s["warnings"])


def test_reply_waits_while_customer_is_speaking():
    """Khách nói chen lúc hàm đang chạy: không xin response chồng lên response tự động."""
    async def talk_over(fake):
        await fake.send("response.created")
        await fake.send("input_audio_buffer.speech_started")
        await fake.send("response.done", response={"status": "cancelled", "output": [
            {"type": "function_call", "status": "completed", "name": "get_store_info", "call_id": "f1",
             "arguments": '{"topic": "seats"}'},
            {"type": "function_call", "status": "incomplete", "name": "get_store_info", "call_id": "f2", "arguments": '{"to'}]})
        await fake.expect("conversation.item.create")
        await fake.send("input_audio_buffer.committed", item_id="u1")
        await fake.say("カウンター8席でございます。")

    with FakeOpenAI(talk_over) as fake, make_client(fake.url) as c:
        call_id = start(c)
        state = wait(c, call_id, said("カウンター"))
        time.sleep(0.1)
        assert [e["type"] for e in fake.received] == ["response.create", "conversation.item.create"]
        assert state["errors"] == []


def test_active_response_error_retries_after_it_ends():
    async def busy(fake):
        await fake.send("error", error={"code": "conversation_already_has_active_response", "message": "x"})
        await fake.send("response.done", response={"status": "completed", "output": []})
        await fake.expect("response.create")
        await fake.say("はい。")

    with FakeOpenAI(busy) as fake, make_client(fake.url) as c:
        assert wait(c, start(c), said("はい。"))["errors"] == []


def test_losing_sideband_ends_call_and_hangs_up():
    async def drop(fake):
        await fake.ws.close()

    with FakeOpenAI(drop) as fake, make_client(fake.url) as c:
        wait(c, start(c), lambda s: s["status"] == "ended")
        for _ in range(100):
            if fake.hangups:
                break
            time.sleep(0.02)
        assert fake.hangups == 1


def test_time_limit(monkeypatch):
    monkeypatch.setattr(realtime, "MAX_SECONDS", 0.5)
    with FakeOpenAI() as fake, make_client(fake.url) as c:
        assert "Tự ngắt" in wait(c, start(c), lambda s: s["status"] == "ended")["end_reason"]


def test_one_call_at_a_time_and_inject():
    with FakeOpenAI() as fake, make_client(fake.url) as c:
        call_id = start(c, "02-04")
        r = c.post("/api/calls", json={"sdp": "x", "model": "gpt-realtime-2.1"})
        assert r.status_code == 409
        assert c.post(f"/api/calls/{call_id}/inject").json() == {"ok": True}
        assert c.post(f"/api/calls/{call_id}/result", json={"run": "x", "speech_ok": True, "blocking": False}).status_code == 409
        errors = c.post(f"/api/calls/{call_id}/end").json()["data_errors"]
        assert errors == ["Thiếu đặt bàn mới: イシイ"]
        start(c)  # gọi được cuộc mới sau khi kết thúc


def test_openai_rejection_is_reported_and_releases_line():
    with FakeOpenAI(create_status=401) as fake, make_client(fake.url) as c:
        for _ in range(2):
            r = c.post("/api/calls", json={"sdp": "x", "model": "gpt-realtime-2.1"})
            assert r.status_code == 502 and "Incorrect API key" in r.json()["detail"]
            assert KEY not in r.text


def test_openai_unreachable():
    r = make_client().post("/api/calls", json={"sdp": "x", "model": "gpt-realtime-2.1"})
    assert r.status_code == 502


@pytest.mark.parametrize("body", [{"model": "gpt-4"}, {"model": "gpt-realtime-2.1", "scenario": "99-99"}])
def test_bad_call_request(body):
    assert make_client().post("/api/calls", json={"sdp": "x", **body}).status_code == 422


def test_other_sites_are_refused():
    c = make_client()
    assert c.post("/api/calls", json={"sdp": "x", "model": "gpt-realtime-2.1"},
                  headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.get("/api/staff", headers={"Host": "evil.example"}).status_code == 400


def test_staff_flow():
    c = make_client()
    live = c.app.state.live
    day = live.clock().date() + timedelta(days=7)
    while day.weekday() == 0:
        day += timedelta(days=1)
    start_at = live.clock().replace(year=day.year, month=day.month, day=day.day, hour=19, minute=0)
    res = live.create(start_at, 2, "テスト", "090-0000-0001")

    assert c.post(f"/api/staff/reservations/{res['id']}", json={"done": True}).json() == {"ok": True}
    assert c.get("/api/staff").json()["reservations"][0]["copied"] == 1
    live.change(res["id"], start_at, 3)  # đổi rồi thì phải chép lại vào sổ
    assert c.get("/api/staff").json()["reservations"][0]["copied"] == 0

    block = {"table_id": "A", "start": start_at.strftime(FMT), "end": (start_at + timedelta(hours=2)).strftime(FMT)}
    made = c.post("/api/staff/blocks", json=block).json()
    assert made["has_reservation"] is True
    assert c.post("/api/staff/blocks", json={**block, "table_id": "Z"}).status_code == 422
    assert c.post("/api/staff/blocks", json={**block, "end": block["start"]}).status_code == 422
    assert c.delete(f"/api/staff/blocks/{made['id']}").json() == {"ok": True}
    assert c.delete(f"/api/staff/blocks/{made['id']}").status_code == 404
    assert c.post("/api/staff/items/999", json={"done": True}).status_code == 404


def row(n, **kw):
    return {"run": "r", "model": "m", "scenario": f"s{n}", "attempt": 1, "data_ok": 1, "speech_ok": 1,
            "blocking": 0, "cost_usd": 0.1, "latency_ms": 900, **kw}


@pytest.mark.parametrize("rows, verdict", [
    ([row(n) for n in range(30)], "pass"),
    ([row(n, data_ok=int(n >= 3)) for n in range(30)], "pass"),
    ([row(n, speech_ok=int(n >= 4)) for n in range(30)], "fail"),
    ([row(n, blocking=int(n == 0)) for n in range(30)], "fail"),
    ([row(n) for n in range(29)] + [row(0, attempt=2)], "running"),
])
def test_verdict(rows, verdict):
    assert summarize(rows, 30)[0]["verdict"] == verdict


@pytest.mark.parametrize("path", ["/", "/staff", "/results", "/static/call.js"])
def test_pages(path):
    assert make_client().get(path).status_code == 200
