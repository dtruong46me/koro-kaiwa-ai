"""
FastAPI app của demo đặt bàn. Chạy: python main.py --reservation

App chưa có đăng nhập nên chỉ phục vụ máy đang chạy: từ chối Host lạ và
từ chối yêu cầu ghi đến từ trang web khác.
"""
from __future__ import annotations

import csv
import io
import statistics
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src.config import Settings, get_settings

from . import scenarios
from .realtime import MODELS, Call, RealtimeError
from .repository import FMT, Repository
from .service import BookingService, load_store

STATIC = Path(__file__).with_name("static")
HOSTS = ["127.0.0.1", "localhost"]
PASS_MARK = 27


class CallIn(BaseModel):
    sdp: str = Field(max_length=100_000)
    model: str
    scenario: str | None = None


class DoneIn(BaseModel):
    done: bool


class BlockIn(BaseModel):
    table_id: str
    start: datetime
    end: datetime


class ResultIn(BaseModel):
    run: str = Field(min_length=1, max_length=40)
    speech_ok: bool
    blocking: bool
    note: str = Field(default="", max_length=500)


def summarize(rows: list[dict], total: int) -> list[dict]:
    """Tổng kết theo đợt và model. Chỉ lần chạy đầu của mỗi kịch bản được tính điểm."""
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        if r["attempt"] == 1:
            groups.setdefault((r["run"], r["model"]), []).append(r)
    out = []
    for (run, model), rs in groups.items():
        passed = sum(1 for r in rs if r["data_ok"] and r["speech_ok"] and not r["blocking"])
        blocking = sum(r["blocking"] for r in rs)
        verdict = "fail" if blocking else "running" if len(rs) < total else \
            "pass" if passed >= PASS_MARK else "fail"
        waits = [r["latency_ms"] for r in rs if r["latency_ms"] is not None]
        out.append({"run": run, "model": model, "done": len(rs), "total": total, "passed": passed,
                    "blocking": blocking, "verdict": verdict,
                    "avg_cost_usd": sum(r["cost_usd"] for r in rs) / len(rs),
                    "latency_ms": int(statistics.median(waits)) if waits else None})
    return out


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    store = load_store()
    repo = Repository(settings.reservation_db)
    live = BookingService(repo, store)
    calls: dict[str, Call] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        for call in list(calls.values()):
            await call.end("Tắt ứng dụng")

    app = FastAPI(title="Demo lễ tân đặt bàn", lifespan=lifespan)
    app.state.live = live

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD") and origin and \
                urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "Yêu cầu từ trang khác bị từ chối."}, 403)
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)

    def get_call(call_id: str) -> Call:
        if call_id not in calls:
            raise HTTPException(404, "Không có cuộc gọi này.")
        return calls[call_id]

    def view(call: Call) -> dict:
        state = call.state()
        if call.scenario and call.status == "ended":
            state["data_errors"] = scenarios.compare(call.service, call.scenario)
        return state

    # --- Trang ---

    @app.get("/")
    def call_page():
        return FileResponse(STATIC / "call.html")

    @app.get("/staff")
    def staff_page():
        return FileResponse(STATIC / "staff.html")

    @app.get("/results")
    def results_page():
        return FileResponse(STATIC / "results.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # --- Gọi thử ---

    @app.get("/api/config")
    def config():
        key = settings.openai_api_key.strip()
        return {
            "store": store.name, "models": MODELS, "default_model": settings.reservation_model,
            "has_key": bool(key) and not key.endswith("..."), "now": scenarios.load()["now"],
            "scenarios": [{**{k: s[k] for k in ("id", "title", "lines", "act", "phone")},
                           "inject": "inject" in s} for s in scenarios.load()["scenarios"]],
        }

    @app.post("/api/calls")
    async def start_call(body: CallIn):
        if body.model not in (*MODELS, settings.reservation_model):
            raise HTTPException(422, "Model không được hỗ trợ.")
        scenario = scenarios.load()["by_id"].get(body.scenario) if body.scenario else None
        if body.scenario and scenario is None:
            raise HTTPException(422, "Không có kịch bản này.")
        if any(c.status != "ended" for c in calls.values()):
            raise HTTPException(409, "Đang có một cuộc gọi khác. Hãy kết thúc cuộc gọi đó trước.")
        call = Call(settings, scenarios.build(store) if scenario else live, body.model, scenario,
                    on_end=lambda c: repo.save_call(c.id, c.started_at, {**c.state(), "tools": c.tools.log}))
        calls[call.id] = call  # ghi trước khi chờ mạng để chặn hai cuộc gọi cùng lúc
        try:
            answer = await call.start(body.sdp)
        except RealtimeError as e:
            del calls[call.id]
            raise HTTPException(502, str(e)) from e
        except BaseException:
            del calls[call.id]
            raise
        return {"id": call.id, "sdp": answer}

    @app.get("/api/calls/{call_id}")
    def call_state(call_id: str):
        return view(get_call(call_id))

    @app.post("/api/calls/{call_id}/ready")
    async def call_ready(call_id: str):
        call = get_call(call_id)
        try:
            await call.greet()
        except TimeoutError:
            await call.end("Không mở được kênh điều khiển tới OpenAI")
        return view(call)

    @app.post("/api/calls/{call_id}/end")
    async def call_end(call_id: str):
        call = get_call(call_id)
        await call.end("Người gọi cúp máy")
        return view(call)

    @app.post("/api/calls/{call_id}/inject")
    def call_inject(call_id: str):
        call = get_call(call_id)
        if not call.scenario or "inject" not in call.scenario:
            raise HTTPException(422, "Kịch bản này không có bước chiếm suất.")
        if call.status == "ended":
            raise HTTPException(409, "Cuộc gọi đã kết thúc.")
        scenarios.inject(call.service, call.scenario)
        return {"ok": True}

    # --- Chấm điểm ---

    @app.post("/api/calls/{call_id}/result")
    def save_result(call_id: str, body: ResultIn):
        call = get_call(call_id)
        if not call.scenario or call.status != "ended":
            raise HTTPException(409, "Chỉ chấm được cuộc gọi kịch bản đã kết thúc.")
        if any(r["call_id"] == call_id for r in repo.results()):
            raise HTTPException(409, "Cuộc gọi này đã được chấm.")
        s = call.state()
        return repo.add_result(
            run=body.run.strip(), scenario=s["scenario"], model=s["model"], call_id=call_id,
            data_ok=int(not scenarios.compare(call.service, call.scenario)),
            speech_ok=int(body.speech_ok), blocking=int(body.blocking), note=body.note,
            cost_usd=s["cost_usd"], latency_ms=s["latency_ms"], seconds=s["seconds"],
            created_at=datetime.now().isoformat(timespec="seconds"))

    @app.get("/api/results")
    def results():
        rows = repo.results()
        return {"summary": summarize(rows, len(scenarios.load()["scenarios"])), "rows": rows}

    @app.get("/api/results.csv")
    def results_csv():
        rows, buf = repo.results(), io.StringIO()
        fields = ["run", "model", "scenario", "attempt", "data_ok", "speech_ok", "blocking",
                  "cost_usd", "latency_ms", "seconds", "note", "created_at"]
        writer = csv.DictWriter(buf, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=ket-qua.csv"})

    # --- Màn hình nhân viên ---

    @app.get("/api/staff")
    def staff():
        now = live.clock().strftime(FMT)
        return {
            "store": store.name, "now": now, "tables": list(store.tables),
            "reservations": [r for r in repo.reservations() if r["end"] >= now or not r["copied"]],
            "items": repo.staff_items(), "blocks": [b for b in repo.blocks() if b["end"] >= now],
        }

    @app.post("/api/staff/reservations/{res_id}")
    def mark_copied(res_id: int, body: DoneIn):
        # Không dùng update_reservation: ghi vào sổ không phải là sửa đặt bàn.
        if not repo.set_copied(res_id, body.done):
            raise HTTPException(404, "Không có đặt bàn này.")
        return {"ok": True}

    @app.post("/api/staff/items/{item_id}")
    def mark_item(item_id: int, body: DoneIn):
        if not repo.set_staff_item_done(item_id, body.done):
            raise HTTPException(404, "Không có mục này.")
        return {"ok": True}

    @app.post("/api/staff/blocks")
    def add_block(body: BlockIn):
        if body.table_id not in store.tables or body.end <= body.start:
            raise HTTPException(422, "Bàn hoặc khoảng giờ không hợp lệ.")
        start, end = body.start.replace(tzinfo=None), body.end.replace(tzinfo=None)
        with repo.transaction():
            taken = body.table_id in repo.booked_tables(start, end)
            block_id = repo.add_block(body.table_id, start, end)
        return {"id": block_id, "has_reservation": taken}

    @app.delete("/api/staff/blocks/{block_id}")
    def delete_block(block_id: int):
        if not repo.delete_block(block_id):
            raise HTTPException(404, "Không có mục này.")
        return {"ok": True}

    return app
