"""
Một cuộc gọi qua OpenAI Realtime API.

Trình duyệt trao đổi âm thanh thẳng với OpenAI bằng WebRTC. Backend tạo cuộc gọi bằng
khóa API rồi mở một WebSocket phụ (sideband) vào chính cuộc gọi đó để nhận lệnh gọi hàm.
Tên sự kiện và trường dữ liệu lấy theo kiểu dữ liệu trong SDK `openai` cho Python.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import statistics
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import httpx
import websockets

from src.config import Settings

from .jp_datetime import speak_date, speak_time
from .service import BookingService
from .tools import TOOLS, ToolSession

log = logging.getLogger(__name__)

MODELS = ("gpt-realtime-2.1", "gpt-realtime-2.1-mini")
MAX_SECONDS = 300
CONNECT_ATTEMPTS = 5

# USD cho 1 triệu token, tra tháng 12/2026. Kiểm tra lại trên trang giá của OpenAI trước khi báo giá.
PRICES = {
    "gpt-realtime-2.1": {"audio_in": 32, "audio_cached": 0.40, "audio_out": 64,
                         "text_in": 4, "text_cached": 0.40, "text_out": 24},
    "gpt-realtime-2.1-mini": {"audio_in": 10, "audio_cached": 0.30, "audio_out": 20,
                              "text_in": 0.60, "text_cached": 0.06, "text_out": 2.40},
}

TRANSCRIBE_USD_PER_MINUTE = {"gpt-transcribe": 0.0045}

_CLAIMS = re.compile(r"承りました|予約(?:いた)?しました|(?:変更|キャンセル)(?:いた)?しました|(?:予約|ご予約)が(?:完了|確定)(?:いた)?しました")


class RealtimeError(RuntimeError):
    """Không tạo được cuộc gọi; nội dung là thông báo cho người dùng."""


def cost_usd(model: str, usage: dict) -> float:
    """Chi phí một response theo usage. Token cache là một phần của token đầu vào."""
    p = PRICES.get(model)
    if p is None:
        return 0.0
    i, o = usage.get("input_token_details") or {}, usage.get("output_token_details") or {}
    cached = i.get("cached_tokens_details") or {}
    total = 0.0
    for kind in ("audio", "text"):
        n_in, n_cached = i.get(f"{kind}_tokens") or 0, cached.get(f"{kind}_tokens") or 0
        total += (n_in - n_cached) * p[f"{kind}_in"] + n_cached * p[f"{kind}_cached"]
        total += (o.get(f"{kind}_tokens") or 0) * p[f"{kind}_out"]
    return total / 1_000_000


def session_config(settings: Settings, model: str, store: str, now: datetime) -> dict:
    """Cấu hình phiên gửi cho OpenAI khi tạo cuộc gọi."""
    prompt = Path(__file__).with_name("prompt_ja.md").read_text(encoding="utf-8")
    spoken_now = f"{now.year}年{speak_date(now.date())}、{speak_time(now.time())}"
    audio_in: dict[str, Any] = {
        "noise_reduction": {"type": "near_field"},
        "turn_detection": {"type": "semantic_vad", "eagerness": "auto",
                           "create_response": True, "interrupt_response": True},
    }
    if name := settings.reservation_transcribe_model:
        # gpt-transcribe nhận `languages`, các model cũ hơn nhận `language`.
        hint = {"languages": ["ja"]} if name in ("gpt-transcribe", "gpt-live-transcribe") else {"language": "ja"}
        audio_in["transcription"] = {"model": name, **hint}
    return {
        "type": "realtime",
        "model": model,
        "instructions": prompt.replace("{store}", store).replace("{now}", spoken_now),
        "output_modalities": ["audio"],
        "audio": {"input": audio_in, "output": {"voice": settings.reservation_voice}},
        "tools": TOOLS,
        "tool_choice": "auto",
    }


class Call:
    """Một cuộc gọi: trạng thái, phụ đề, và vòng lặp xử lý sự kiện sideband."""

    def __init__(self, settings: Settings, service: BookingService, model: str,
                 scenario: dict | None = None, on_end: Callable[["Call"], None] | None = None) -> None:
        self.id = uuid.uuid4().hex
        self.settings, self.service, self.model, self.scenario = settings, service, model, scenario
        self.tools = ToolSession(service, self.id)
        self.status = "connecting"          # connecting | active | ended
        self.end_reason = ""
        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.transcript: list[dict] = []    # {id, role: agent|customer|tool, text}
        self.warnings: list[str] = []
        self.errors: list[str] = []
        self.latencies: list[int] = []
        self.cost = 0.0
        self._t0 = time.monotonic()
        self._seconds: int | None = None
        self._on_end = on_end
        self._remote_id = ""
        self._ws: Any = None
        self._connected = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._greeted = False
        self._responding = self._speaking = self._reply_due = False
        self._silence_at: float | None = None

    # --- Vòng đời ---

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self.settings.openai_api_key}"}

    async def start(self, sdp_offer: str) -> str:
        """Tạo cuộc gọi ở OpenAI, trả SDP answer cho trình duyệt."""
        config = session_config(self.settings, self.model, self.service.store.name, self.service.clock())
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                res = await client.post(
                    f"{self.settings.reservation_openai_url}/realtime/calls", headers=self._auth(),
                    files={"sdp": (None, sdp_offer, "application/sdp"),
                           "session": (None, json.dumps(config, ensure_ascii=False), "application/json")},
                )
        except httpx.HTTPError as e:
            raise RealtimeError(f"Không kết nối được OpenAI: {type(e).__name__}") from e
        if res.is_error:
            raise RealtimeError(f"OpenAI từ chối cuộc gọi ({res.status_code}): {_error_text(res)}")
        self._remote_id = res.headers.get("location", "").rstrip("/").rsplit("/", 1)[-1]
        if not self._remote_id:
            raise RealtimeError("OpenAI không trả về mã cuộc gọi (thiếu header Location).")
        self._task = asyncio.create_task(self._run())
        return res.text

    async def greet(self) -> None:
        """Trình duyệt đã nối xong âm thanh: chờ sideband rồi cho agent chào trước."""
        await asyncio.wait_for(self._connected.wait(), timeout=15)
        if self.status == "active" and not self._greeted:
            self._greeted = True
            await self._request_reply()

    async def end(self, reason: str) -> None:
        """Kết thúc cuộc gọi. Gọi nhiều lần không sao."""
        if self.status == "ended":
            return
        self._finish(reason)
        if self._task and self._task is not asyncio.current_task():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self._hang_up()

    def _finish(self, reason: str) -> None:
        self.status, self.end_reason = "ended", reason
        self._seconds = int(time.monotonic() - self._t0)
        self.tools.close()
        self._connected.set()
        if self._on_end:
            self._on_end(self)

    async def _hang_up(self) -> None:
        """Ngắt phía OpenAI để không tiếp tục tính tiền."""
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(
                    f"{self.settings.reservation_openai_url}/realtime/calls/{self._remote_id}/hangup",
                    headers=self._auth())
        except httpx.HTTPError as e:
            log.warning("Không gửi được lệnh ngắt cuộc gọi: %s", e)

    async def _run(self) -> None:
        reason = "Mất kết nối tới OpenAI"
        try:
            async with asyncio.timeout(MAX_SECONDS):
                ws = await self._connect()
                async with ws:
                    self._ws, self.status = ws, "active"
                    self._connected.set()
                    async for raw in ws:
                        await self._on_event(json.loads(raw))
            reason = "Cuộc gọi đã kết thúc"
        except TimeoutError:
            reason = f"Tự ngắt sau {MAX_SECONDS // 60} phút"
        except (OSError, websockets.WebSocketException) as e:
            self.errors.append(f"Sideband: {e}")
        except Exception as e:  # mất sideband thì agent không gọi được hàm: phải dừng cuộc gọi
            log.exception("Lỗi trong vòng lặp cuộc gọi")
            self.errors.append(f"Lỗi nội bộ: {type(e).__name__}")
        await self.end(reason)

    async def _connect(self) -> Any:
        """Mở sideband; cuộc gọi vừa tạo có thể cần một chút mới sẵn sàng."""
        url = self.settings.reservation_openai_url.replace("http", "ws", 1)
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            try:
                return await websockets.connect(
                    f"{url}/realtime?call_id={self._remote_id}",
                    additional_headers=self._auth(), max_size=None)
            except (OSError, websockets.WebSocketException):
                if attempt == CONNECT_ATTEMPTS:
                    raise
                await asyncio.sleep(0.4 * attempt)

    # --- Sự kiện ---

    async def _on_event(self, e: dict) -> None:
        kind = e.get("type", "")
        if kind == "input_audio_buffer.speech_started":
            self._speaking = True
        elif kind == "input_audio_buffer.speech_stopped":
            self._speaking, self._silence_at = False, time.monotonic()
        elif kind == "input_audio_buffer.committed":
            self._speaking = False
            self.tools.on_user_turn()
            # Giữ chỗ ngay để phụ đề đúng thứ tự, vì bản chép lời đến sau.
            self._caption(e.get("item_id"), "customer", "…")
        elif kind == "conversation.item.input_audio_transcription.completed":
            self._caption(e.get("item_id"), "customer", e.get("transcript", "").strip())
            seconds = (e.get("usage") or {}).get("seconds") or 0
            self.cost += seconds / 60 * TRANSCRIBE_USD_PER_MINUTE.get(
                self.settings.reservation_transcribe_model, 0)
        elif kind == "conversation.item.input_audio_transcription.failed":
            self._caption(e.get("item_id"), "customer", "（không chép được lời）")
        elif kind == "response.created":
            self._responding, self._reply_due = True, False
        elif kind in ("output_audio_buffer.started", "response.output_audio_transcript.delta"):
            if self._silence_at is not None:
                self.latencies.append(int((time.monotonic() - self._silence_at) * 1000))
                self._silence_at = None
        elif kind == "response.output_audio_transcript.done":
            text = e.get("transcript", "").strip()
            if text:
                self._caption(e.get("item_id"), "agent", text)
                self.tools.on_agent_speech()
                if _CLAIMS.search(text) and not self.tools.committed:
                    self.warnings.append(f"Có thể đã báo xong khi chưa ghi: 「{text}」")
        elif kind == "response.done":
            await self._on_response_done(e.get("response") or {})
        elif kind == "error":
            err = e.get("error") or {}
            if err.get("code") == "conversation_already_has_active_response":
                self._responding = self._reply_due = True  # sẽ xin lại khi response kia xong
            else:
                self.errors.append(f"OpenAI: {err.get('message') or err}")

    async def _on_response_done(self, response: dict) -> None:
        self._responding = False
        self.cost += cost_usd(self.model, response.get("usage") or {})
        if response.get("status") == "failed":
            detail = (response.get("status_details") or {}).get("error") or {}
            self.errors.append(f"Response lỗi: {detail.get('message') or detail.get('code') or 'không rõ'}")
        for item in response.get("output") or []:
            if item.get("type") != "function_call" or item.get("status") != "completed":
                continue
            result = self.tools.handle(item["name"], item.get("arguments", ""))
            self.transcript.append({"id": item["call_id"], "role": "tool", "text": item["name"],
                                    "ok": bool(result.get("ok")), "status": result.get("status", ""),
                                    "args": self.tools.log[-1]["args"]})
            await self._send({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": item["call_id"],
                "output": json.dumps(result, ensure_ascii=False)}})
            self._reply_due = True
        if self._reply_due:
            await self._request_reply()

    async def _request_reply(self) -> None:
        """Xin agent nói tiếp, trừ khi agent đang nói hoặc khách đang nói (khi đó tự có response)."""
        self._reply_due = True
        if not self._responding and not self._speaking:
            self._responding = True
            await self._send({"type": "response.create"})

    async def _send(self, event: dict) -> None:
        await self._ws.send(json.dumps(event, ensure_ascii=False))

    def _caption(self, item_id: str | None, role: str, text: str) -> None:
        for line in self.transcript:
            if line["id"] == item_id and line["role"] == role:
                line["text"] = text
                return
        self.transcript.append({"id": item_id, "role": role, "text": text})

    # --- Xuất trạng thái ---

    def state(self) -> dict:
        return {
            "id": self.id, "status": self.status, "end_reason": self.end_reason, "model": self.model,
            "scenario": self.scenario["id"] if self.scenario else None, "started_at": self.started_at,
            "seconds": self._seconds if self._seconds is not None else int(time.monotonic() - self._t0),
            "cost_usd": round(self.cost, 5),
            "latency_ms": int(statistics.median(self.latencies)) if self.latencies else None,
            "transcript": self.transcript, "warnings": self.warnings, "errors": self.errors,
        }


def _error_text(res: httpx.Response) -> str:
    try:
        return str(res.json()["error"]["message"])[:300]
    except (ValueError, KeyError, TypeError):
        return res.reason_phrase
