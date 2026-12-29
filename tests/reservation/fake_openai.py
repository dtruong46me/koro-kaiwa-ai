"""
OpenAI Realtime giả lập, chạy trên một cổng thật ở localhost.

Nó nhận cuộc gọi như API thật rồi chạy một kịch bản gọi hàm viết sẵn. Chỉ kiểm tra được
phần nối dây của backend; không thay cho lần chạy thử với OpenAI thật.
"""
from __future__ import annotations

import json
import socket
import threading
import time

import uvicorn
from fastapi import FastAPI, Request, Response, WebSocket

USAGE = {"input_token_details": {"audio_tokens": 1000, "text_tokens": 500,
                                 "cached_tokens_details": {"audio_tokens": 400, "text_tokens": 100}},
         "output_token_details": {"audio_tokens": 200, "text_tokens": 50}}


class FakeOpenAI:
    """script(fake) là coroutine điều khiển cuộc gọi; mặc định chỉ chào rồi chờ."""

    def __init__(self, script=None, answer=None, create_status=201):
        self.script, self.answer, self.create_status = script, answer, create_status
        self.session: dict = {}
        self.received: list[dict] = []
        self.auth: list[str] = []
        self.hangups = 0
        self.ws: WebSocket | None = None
        self._n = 0
        app = FastAPI()

        @app.post("/v1/realtime/calls")
        async def create(request: Request):
            self.auth.append(request.headers.get("authorization", ""))
            if self.create_status != 201:
                return Response('{"error": {"message": "Incorrect API key"}}', self.create_status)
            form = await request.form()
            self.session = json.loads(form["session"])
            sdp = await self.answer(form["sdp"]) if self.answer else "v=0 answer"
            return Response(sdp, 201, {"Location": "/v1/realtime/calls/rtc_test"})

        @app.post("/v1/realtime/calls/{call_id}/hangup")
        async def hangup(call_id: str):
            self.hangups += call_id == "rtc_test"
            return {}

        @app.websocket("/v1/realtime")
        async def sideband(ws: WebSocket):
            assert ws.query_params["call_id"] == "rtc_test"
            self.auth.append(ws.headers.get("authorization", ""))
            await ws.accept()
            self.ws = ws
            await self.expect("response.create")
            await self.say("お電話ありがとうございます。")
            if self.script:
                await self.script(self)
            while True:  # giữ kết nối tới khi backend ngắt
                self.received.append(await ws.receive_json())

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/v1"
        self._server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error"))
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self):
        self._thread.start()
        while not self._server.started:
            time.sleep(0.01)
        return self

    def __exit__(self, *_):
        self._server.should_exit = self._server.force_exit = True
        self._thread.join(5)

    async def send(self, kind: str, **data):
        await self.ws.send_json({"type": kind, **data})

    async def expect(self, kind: str) -> dict:
        event = await self.ws.receive_json()
        self.received.append(event)
        assert event["type"] == kind, event
        return event

    async def say(self, text: str, output=()):
        """Agent nói một câu trọn vẹn."""
        self._n += 1
        await self.send("response.created")
        await self.send("output_audio_buffer.started")
        await self.send("response.output_audio_transcript.done", item_id=f"a{self._n}", transcript=text)
        await self.send("response.done", response={"status": "completed", "usage": USAGE, "output": list(output)})

    async def hear(self, text: str):
        """Khách nói một lượt."""
        self._n += 1
        await self.send("input_audio_buffer.speech_started")
        await self.send("input_audio_buffer.speech_stopped")
        await self.send("input_audio_buffer.committed", item_id=f"u{self._n}")
        await self.send("conversation.item.input_audio_transcription.completed", item_id=f"u{self._n}", transcript=text)

    async def call(self, name: str, **args) -> dict:
        """Agent gọi hàm; trả về kết quả backend gửi lại."""
        self._n += 1
        item = {"type": "function_call", "status": "completed", "name": name,
                "call_id": f"f{self._n}", "arguments": json.dumps(args, ensure_ascii=False)}
        await self.send("response.created")
        await self.send("response.done", response={"status": "completed", "usage": USAGE, "output": [item]})
        reply = (await self.expect("conversation.item.create"))["item"]
        assert reply["type"] == "function_call_output" and reply["call_id"] == item["call_id"]
        await self.expect("response.create")
        return json.loads(reply["output"])


async def booking_script(fake: FakeOpenAI):
    """Kịch bản 01-01 từ đầu đến cuối."""
    await fake.hear("予約をお願いしたいんですが。1月13日の18時、2人です。")
    r = await fake.call("check_availability", date_text="1月13日", time_text="18時", party=2)
    assert r["ok"], r
    await fake.say("お名前とお電話番号をお願いいたします。")
    await fake.hear("渡辺です。090-0000-0001です。")
    r = await fake.call("prepare_action", action="create", date_text="1月13日", time_text="18時", party=2,
                        name_kana="ワタナベ", phone="09000000001")
    await fake.say(r["say"])
    await fake.hear("はい、お願いします。")
    r = await fake.call("create_reservation", token=r["token"])
    assert r["status"] == "saved", r
    await fake.say(r["say"])
