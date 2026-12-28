"""技嘉營運情蒐戰情系統（GIGABYTE EIS Mobile-end）FastAPI 後端伺服器。

整合四大核心模組：
- eis_db：SQLite 營運戰情資料庫（真實 2024/2025 年報總額錨定 + 模擬內部明細）
- monitor：即時異常監控與指定主管推播引擎
- hybrid_rag：SQL + PDF 混合檢索與多輪上下文追問代理
- report_gen：高階營運建議報告生成與 Word (.docx) / Markdown (.md) 匯出
"""

from __future__ import annotations

import logging
import urllib.parse
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import Body, FastAPI, Header, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import eis_db
import hybrid_rag
import monitor
import report_gen

logger = logging.getLogger("gigabyte_eis")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

_initialized: bool = False
_agent: Optional[hybrid_rag.HybridEISAgent] = None
_session_qa: dict[str, list[dict[str, Any]]] = {}

VALID_SIMULATE_SCENARIOS = {
    "gpu_overstock",
    "server_miss",
    "mb_stockout",
    "competitor_surge",
}


def _ensure_initialized() -> None:
    """確保資料庫與基準異常監控已完成初始化（相容 Lifespan 與 Serverless/TestClient）。"""
    global _initialized
    if not _initialized:
        eis_db.init_db()
        monitor.run_monitoring_scan(2026, 4)
        _initialized = True


def _get_agent() -> hybrid_rag.HybridEISAgent:
    """取得單例 HybridEISAgent，若尚未初始化則自動啟動。"""
    global _agent
    _ensure_initialized()
    if _agent is None:
        _agent = hybrid_rag.HybridEISAgent()
    return _agent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """伺服器啟動時自動建置資料庫、掃描 2026 Q4 基準異常並預熱 Hybrid Agent。"""
    _ensure_initialized()
    try:
        _get_agent()
    except Exception as exc:  # pragma: no cover
        logger.warning("Agent pre-warm encountered an issue: %s", exc)
    yield


app = FastAPI(
    title="GIGABYTE EIS 營運情蒐戰情系統 API",
    description="技嘉科技 Mobile-first 營運情蒐戰情室後端（Hybrid RAG + SQLite 戰情 + 異常推播 + 建議報告）",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------------------------------------------------------------------------
# Pydantic Request Schemas
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    session_id: str = Field(default="default", min_length=1, max_length=128)
    message: str = Field(..., min_length=1, max_length=2000)
    input_mode: str = Field(default="text")


class ScanRequest(BaseModel):
    year: int = Field(default=2026, ge=2024, le=2026)
    quarter: int = Field(default=4, ge=1, le=4)


class SimulateRequest(BaseModel):
    scenario: str = Field(default="gpu_overstock")


class ReportRequest(BaseModel):
    year: int = Field(default=2026, ge=2024, le=2026)
    quarter: int = Field(default=4, ge=1, le=4)
    focus: str = Field(default="綜合營運與異常診斷", max_length=200)
    session_id: Optional[str] = Field(default=None, max_length=128)


# ---------------------------------------------------------------------------
# Frontend & PWA Entry
# ---------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="前端頁面尚未建置 (static/index.html)")
    return FileResponse(
        path=str(index_path),
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/manifest.json", include_in_schema=False)
def serve_manifest() -> FileResponse:
    manifest_path = STATIC_DIR / "manifest.json"
    if not manifest_path.exists():
        raise HTTPException(status_code=404, detail="manifest.json not found")
    return FileResponse(path=str(manifest_path), media_type="application/manifest+json")


@app.get("/favicon.ico", include_in_schema=False)
def serve_favicon() -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#FF6B00"/>'
        '<text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" '
        'fill="#FFFFFF" font-family="sans-serif" font-size="38" font-weight="800">G</text>'
        "</svg>"
    )
    return Response(content=svg, media_type="image/svg+xml")


# ---------------------------------------------------------------------------
# Health & Dashboard Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/health")
def api_health() -> dict[str, Any]:
    """系統健康檢查與執行模式（Gemini / Demo）。"""
    agent = _get_agent()
    status = agent.get_status()
    alerts_info = monitor.list_alerts(include_acked=True)
    return {
        "status": "ok",
        "service": "GIGABYTE EIS 營運情蒐戰情系統",
        "mode": status.get("mode", "demo"),
        "chunks_count": status.get("chunks_count", 0),
        "db_ready": status.get("db_ready", True),
        "unread_alerts": alerts_info.get("unread_count", 0),
    }


@app.get("/api/dashboard")
def api_dashboard(
    year: int = Query(default=2026, ge=2024, le=2026),
    quarter: int = Query(default=4, ge=1, le=4),
) -> dict[str, Any]:
    """取得指定季度的戰情儀表板 KPI、產品線明細、庫存上下限、季度趨勢與競品對比。"""
    _ensure_initialized()
    try:
        return eis_db.get_dashboard_data(year=year, quarter=quarter)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Hybrid RAG Multi-turn Chat Endpoints
# ---------------------------------------------------------------------------

@app.post("/api/chat")
def api_chat(
    req: ChatRequest,
    x_gemini_api_key: Optional[str] = Header(default=None, alias="X-Gemini-Api-Key"),
) -> dict[str, Any]:
    """語音／文字多輪 AI 營運問答（SQL 精算 + PDF 財報檢索 + 上下文指代消解）。"""
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="問題內容不可為空白")

    input_mode = req.input_mode if req.input_mode in ("text", "voice") else "text"
    agent = _get_agent()
    result = agent.ask(
        session_id=req.session_id,
        message=message,
        input_mode=input_mode,
        api_key=x_gemini_api_key,
    )

    # 紀錄最近問答摘要，提供後續生成營運建議報告時引用
    history = _session_qa.setdefault(req.session_id, [])
    history.append(
        {
            "question": result.get("resolved_question") or message,
            "original_question": message,
            "answer": result.get("answer", ""),
            "route": result.get("route", ""),
            "input_mode": input_mode,
        }
    )
    if len(history) > 10:
        del history[:-10]

    return result


@app.delete("/api/chat/{session_id}")
def api_clear_chat(session_id: str) -> dict[str, Any]:
    """清除指定 Session 的多輪對話上下文與狀態槽位。"""
    agent = _get_agent()
    agent.clear_session(session_id)
    _session_qa.pop(session_id, None)
    return {"status": "cleared", "session_id": session_id}


# ---------------------------------------------------------------------------
# Anomaly Monitoring & Manager Notification Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/alerts")
def api_list_alerts(
    manager_role: Optional[str] = Query(default=None),
    include_acked: bool = Query(default=True),
) -> dict[str, Any]:
    """查詢異常警示清單，可依指定主管部門角色與已讀狀態篩選。"""
    _ensure_initialized()
    role = (
        None
        if (not manager_role or manager_role.strip() in ("", "all", "全部"))
        else manager_role.strip()
    )
    return monitor.list_alerts(manager_role=role, include_acked=include_acked)


@app.post("/api/alerts/scan")
def api_scan_alerts(req: Optional[ScanRequest] = Body(default=None)) -> dict[str, Any]:
    """手動立即執行指定季度之營運異常監控掃描。"""
    _ensure_initialized()
    year = req.year if req else 2026
    quarter = req.quarter if req else 4
    return monitor.run_monitoring_scan(year=year, quarter=quarter)


@app.post("/api/alerts/simulate")
def api_simulate_anomaly(req: SimulateRequest) -> dict[str, Any]:
    """模擬觸發特定營運異常情境並立即產出主管推播通知。"""
    _ensure_initialized()
    if req.scenario not in VALID_SIMULATE_SCENARIOS:
        raise HTTPException(
            status_code=400,
            detail=f"不支援的模擬情境：{req.scenario}，可用選項：{sorted(VALID_SIMULATE_SCENARIOS)}",
        )
    try:
        return monitor.simulate_anomaly(scenario=req.scenario)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/alerts/{alert_id}/ack")
def api_ack_alert(alert_id: int) -> dict[str, Any]:
    """將指定警示標記為已讀／已處理。"""
    _ensure_initialized()
    try:
        result = monitor.acknowledge_alert(alert_id)
        if result is None:
            raise HTTPException(status_code=404, detail=f"找不到警示 ID: {alert_id}")
        return result
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/alerts/reset")
def api_reset_alerts() -> dict[str, Any]:
    """重設展示資料庫並重新執行 2026 Q4 基準監控掃描。"""
    global _initialized
    result = monitor.reset_demo_data()
    _initialized = True
    return result


# ---------------------------------------------------------------------------
# Executive Report Generation & Download Endpoints
# ---------------------------------------------------------------------------

@app.post("/api/reports/generate")
def api_generate_report(req: ReportRequest) -> dict[str, Any]:
    """整合戰情指標、異常警示與 PDF 策略脈絡生成營運建議報告。"""
    agent = _get_agent()
    recent_qa = _session_qa.get(req.session_id, [])[-5:] if req.session_id else None
    try:
        report = report_gen.generate_report(
            year=req.year,
            quarter=req.quarter,
            focus=req.focus,
            recent_qa=recent_qa,
            agent=agent,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    rid = report.get("report_id")
    if rid and "download_urls" not in report:
        report["download_urls"] = {
            "docx": f"/api/reports/{rid}/download?fmt=docx",
            "md": f"/api/reports/{rid}/download?fmt=md",
        }
    return report


@app.get("/api/reports/{report_id}/download")
def api_download_report(
    report_id: str,
    fmt: str = Query(default="docx"),
    year: Optional[int] = Query(default=None, ge=2024, le=2026),
    quarter: Optional[int] = Query(default=None, ge=1, le=4),
    focus: Optional[str] = Query(default=None, max_length=200),
) -> Response:
    """下載已生成之營運建議報告（支援 Word .docx 與 Markdown .md；相容 Serverless 冷啟動補建）。"""
    _ensure_initialized()
    fmt_clean = fmt.lower().strip()
    if fmt_clean not in ("docx", "md"):
        raise HTTPException(status_code=400, detail="僅支援 fmt=docx 或 fmt=md")

    target_id = report_id
    if report_gen.get_report(target_id) is None and year is not None and quarter is not None:
        # Vercel Serverless 若剛好跨實例下載，依原參數即時補建，確保 100% 可下載
        regenerated = report_gen.generate_report(
            year=year,
            quarter=quarter,
            focus=focus or "綜合營運與異常診斷",
            agent=_get_agent(),
        )
        target_id = regenerated["report_id"]

    try:
        data_bytes, media_type, filename = report_gen.export_report_bytes(
            target_id, fmt=fmt_clean
        )
    except (KeyError, ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    safe_ascii = f"gigabyte_eis_report_{report_id}.{fmt_clean}"
    encoded_utf8 = urllib.parse.quote(filename or safe_ascii)
    headers = {
        "Content-Disposition": (
            f'attachment; filename="{safe_ascii}"; filename*=UTF-8\'\'{encoded_utf8}'
        ),
        "Cache-Control": "no-store",
    }
    return Response(content=data_bytes, media_type=media_type, headers=headers)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=False)
