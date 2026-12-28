"""技嘉營運情蒐戰情系統 — 高階主管營運建議報告生成器（支援 Word .docx 與 Markdown .md 匯出）。

核心功能：
1. generate_report(year, quarter, focus, recent_qa, agent) -> dict：
   - 整合 eis_db.get_dashboard_data(year, quarter) 之五大產品線 KPI、庫存上下限、競品數據與真實年度財報錨點；
   - 整合 monitor.list_alerts() 之即時營運異常警示與指定通知主管清單；
   - 整合 PDF 年報／議事錄（透過 agent.rag 或獨立 rag.Rag(None)）之技術優勢與 2026 供應鏈策略引用 [第N頁]；
   - 若處於 Gemini 模式，由 Gemini 撰寫高階主管語氣之執行摘要與行動建議，失敗或 Demo 模式則自動以
     高品質財務規則引擎產出完整專業報告，確保 100% 零當機。
2. get_report(report_id) -> dict | None：
   - 從記憶體快取與本機暫存 JSON 讀取已生成的報告。
3. export_report_bytes(report_id, fmt="docx") -> tuple[bytes, str, str]：
   - 使用 python-docx 動態生成繁體中文排版之正式 Word (.docx) 報告（含封面資訊、免責聲明、
     結構化章節、五大產品線 KPI 表格、異常警示彙總表），或輸出 UTF-8 Markdown (.md) 檔案。
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

import config
import eis_db
import monitor
import rag

DATA_DISCLAIMER = (
    "【資料透明聲明】本報告中 2024／2025 年度合併總營收、毛利、稅後純益、EPS 與財務比率均錨定自"
    "技嘉科技 115 年股東常會議事錄（data/report.pdf 第 10 頁真實公開財報）；"
    "各產品線季度明細、核定庫存上下限、2026 營運推演與競品季資料為展示用模擬 EIS 內部數據，僅供系統驗證與管理流程示範。"
)

# 模組層級記憶體快取：{report_id: report_dict}
_REPORT_CACHE: dict[str, dict[str, Any]] = {}

# 獨立的輕量 PDF 檢索器快取（當呼叫端未傳入 agent 時使用）
_FALLBACK_RAG: rag.Rag | None = None


# ---------------------------------------------------------------------------
# 暫存目錄與資料抽取輔助函式
# ---------------------------------------------------------------------------

def _get_cache_dir() -> Path:
    """取得可寫入的報告暫存目錄（優先使用 data/reports，唯讀環境自動切換至系統 tmp）。"""
    candidate = Path(os.getcwd()) / "data" / "reports"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return candidate
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "gigabyte_eis_reports"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _get_rag_instance(agent: Any = None) -> rag.Rag:
    """複用 agent.rag 或建立不需 API 金鑰的輕量 rag.Rag(None)。"""
    global _FALLBACK_RAG
    if agent is not None and getattr(agent, "rag", None) is not None:
        return agent.rag
    if _FALLBACK_RAG is None:
        _FALLBACK_RAG = rag.Rag(None)
    return _FALLBACK_RAG


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _extract_pdf_strategy_points(focus: str, agent: Any = None) -> list[dict[str, Any]]:
    """從 PDF 年報檢索與報告主題高度相關的策略與技術亮點（附 [第N頁]）。"""
    rag_engine = _get_rag_instance(agent)
    query = f"{focus} 2026年經營展望 全球化供應策略 關稅 GIGAPOD 閉環液體冷卻系統 GiMATE OLEDCare"
    try:
        found = rag_engine.search(query)
    except Exception:
        found = []

    points: list[dict[str, Any]] = []
    seen_pages: set[int] = set()
    for chunk in found:
        page = int(chunk["page"])
        text = chunk["text"].strip()
        # 優先保留營業報告書策略頁（第 10~12 頁）及其他相關頁
        snippet = text[:210] + ("…" if len(text) > 210 else "")
        if page not in seen_pages or len(points) < 3:
            points.append({"page": page, "snippet": snippet})
            seen_pages.add(page)
        if len(points) >= 4:
            break
    return points


def _build_kpi_table(products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """將 dashboard 回傳的產品線資料轉成結構化 KPI 報表（含合計列）。"""
    rows: list[dict[str, Any]] = []
    tot_rev = 0.0
    tot_t_rev = 0.0
    tot_ship = 0.0
    tot_t_ship = 0.0
    ms_list: list[float] = []

    for p in products:
        name = p.get("product") or p.get("name") or "未命名產品"
        rev = _safe_float(p.get("revenue_bn"))
        t_rev = _safe_float(p.get("target_revenue_bn"))
        ship = _safe_float(p.get("shipments_k"))
        t_ship = _safe_float(p.get("target_shipments_k"))
        ms = _safe_float(p.get("market_share_pct"))
        inv = _safe_float(p.get("inventory_k"))
        mn = _safe_float(p.get("inv_min_k"))
        mx = _safe_float(p.get("inv_max_k"))

        rev_ach = round((rev / t_rev) * 100, 1) if t_rev else 0.0
        if inv > mx and mx > 0:
            inv_status = "⚠️ 超標"
        elif inv < mn and mn > 0:
            inv_status = "⚠️ 缺貨"
        else:
            inv_status = "✅ 安全"

        tot_rev += rev
        tot_t_rev += t_rev
        tot_ship += ship
        tot_t_ship += t_ship
        if ms > 0:
            ms_list.append(ms)

        rows.append(
            {
                "產品線": name,
                "實際營收(億)": round(rev, 2),
                "目標營收(億)": round(t_rev, 2),
                "營收達成率(%)": rev_ach,
                "實際出貨(K)": round(ship, 2),
                "目標出貨(K)": round(t_ship, 2),
                "市占率(%)": round(ms, 2),
                "目前庫存(K)": round(inv, 2),
                "核定區間(K)": f"{mn:.0f}~{mx:.0f}",
                "庫存狀態": inv_status,
            }
        )

    if rows:
        tot_ach = round((tot_rev / tot_t_rev) * 100, 1) if tot_t_rev else 0.0
        avg_ms = round(sum(ms_list) / len(ms_list), 2) if ms_list else 0.0
        rows.append(
            {
                "產品線": "合計／平均",
                "實際營收(億)": round(tot_rev, 2),
                "目標營收(億)": round(tot_t_rev, 2),
                "營收達成率(%)": tot_ach,
                "實際出貨(K)": round(tot_ship, 2),
                "目標出貨(K)": round(tot_t_ship, 2),
                "市占率(%)": avg_ms,
                "目前庫存(K)": "-",
                "核定區間(K)": "-",
                "庫存狀態": "-",
            }
        )
    return rows


def _build_alerts_summary(alerts_payload: dict[str, Any]) -> dict[str, Any]:
    """將 monitor.list_alerts() 整理成報告專用的異常警示摘要結構。"""
    alerts = alerts_payload.get("alerts") or []
    unread = int(alerts_payload.get("unread_count", 0))
    high_cnt = 0
    items: list[dict[str, Any]] = []

    for a in alerts:
        sev = str(a.get("severity") or "medium").lower()
        if sev in ("high", "critical", "嚴重", "高"):
            high_cnt += 1
        items.append(
            {
                "id": a.get("id"),
                "severity": sev,
                "title": a.get("title") or a.get("rule_code") or a.get("metric_label") or "營運異常",
                "target": (
                    a.get("target_name")
                    or a.get("product")
                    or a.get("competitor")
                    or a.get("target")
                    or "全公司"
                ),
                "message": a.get("message") or a.get("detail") or "",
                "manager": a.get("manager_name") or a.get("manager") or "指定主管",
                "manager_role": a.get("manager_role") or a.get("manager_title") or a.get("department") or "",
                "acknowledged": bool(a.get("acknowledged", False)),
            }
        )

    return {
        "total": len(alerts),
        "unread": unread,
        "high_severity": high_cnt,
        "items": items,
    }


def _try_gemini_executive_polish(
    agent: Any,
    period_label: str,
    focus: str,
    kpi_table: list[dict[str, Any]],
    alerts_summary: dict[str, Any],
    pdf_points: list[dict[str, Any]],
) -> tuple[str | None, list[str] | None]:
    """若處於 Gemini 模式，邀請 Gemini 潤飾執行摘要與高階行動建議；失敗回傳 (None, None)。"""
    if agent is None or getattr(agent, "mode", "demo") != "gemini":
        return None, None
    client = getattr(agent, "client", None)
    if client is None:
        return None, None

    prompt = (
        f"你是技嘉科技營運情蒐分析幕僚，請依據以下真實精算資料，為高階主管撰寫繁體中文：\n"
        f"1. 一段 90~130 字的執行摘要（嚴禁更動任何數字）。\n"
        f"2. 3 條具體可執行的管理行動建議（每條以「- 」開頭，對應異常產品線與責任主管）。\n\n"
        f"報告期別：{period_label}｜焦點：{focus}\n"
        f"KPI 表格：{json.dumps(kpi_table, ensure_ascii=False)}\n"
        f"異常警示：{json.dumps(alerts_summary['items'][:5], ensure_ascii=False)}\n"
        f"年報策略摘要：{json.dumps(pdf_points, ensure_ascii=False)}\n"
        "輸出格式：第一段為執行摘要，換行後以「- 」列出 3 條行動建議。"
    )

    try:
        reply = client.interactions.create(
            model=config.CHAT_MODEL,
            timeout=25,
            system_instruction="你是嚴謹的企業財務與營運幕僚，只根據輸入數據撰寫繁體中文摘要，絕不捏造數字。",
            input=prompt,
        ).output_text.strip()
        if not reply:
            return None, None
        lines = [ln.strip() for ln in reply.splitlines() if ln.strip()]
        bullets = [ln.lstrip("-•* ").strip() for ln in lines if ln.startswith(("-", "•", "*"))]
        body_lines = [ln for ln in lines if not ln.startswith(("-", "•", "*"))]
        body = " ".join(body_lines).strip()
        if body and len(bullets) >= 2:
            return body, bullets[:4]
    except Exception:
        pass
    return None, None


# ---------------------------------------------------------------------------
# 主函式 1：生成營運建議報告
# ---------------------------------------------------------------------------

def generate_report(
    year: int = 2026,
    quarter: int = 4,
    focus: str = "綜合營運與異常診斷",
    recent_qa: list[dict[str, Any]] | None = None,
    agent: Any = None,
) -> dict[str, Any]:
    """整合戰情指標、異常警示與 PDF 策略脈絡，產出結構化高階營運建議報告並快取。"""
    if year not in (2024, 2025, 2026) or quarter not in (1, 2, 3, 4):
        raise ValueError(f"無效的報告期別：{year} Q{quarter}（僅支援 2024 Q1 ~ 2026 Q4）")

    eis_db.init_db()
    dashboard = eis_db.get_dashboard_data(year=year, quarter=quarter)
    alerts_payload = monitor.list_alerts(include_acked=True)

    period_label = f"{year} Q{quarter}"
    focus_clean = (focus or "綜合營運與異常診斷").strip()
    products = dashboard.get("products") or []
    competitors = dashboard.get("competitors") or []
    kpis = dashboard.get("kpis") or {}
    annual_anchor = dashboard.get("annual_anchor") or {}

    kpi_table = _build_kpi_table(products)
    alerts_summary = _build_alerts_summary(alerts_payload)
    pdf_points = _extract_pdf_strategy_points(focus_clean, agent=agent)

    # 取得關鍵聚合數值（若 dashboard kpis 欄位命名不同則由 kpi_table 合計列自動補足）
    summary_row = kpi_table[-1] if kpi_table else {}
    total_rev = _safe_float(
        kpis.get("total_revenue_bn", kpis.get("revenue_bn", summary_row.get("實際營收(億)", 0.0)))
    )
    rev_yoy = kpis.get("revenue_yoy_pct", kpis.get("yoy_pct"))
    rev_ach = _safe_float(summary_row.get("營收達成率(%)", 0.0))
    avg_ms = _safe_float(kpis.get("avg_market_share_pct", summary_row.get("市占率(%)", 0.0)))

    # 找出最強營收引擎與需優先關注的產品線
    product_rows = [r for r in kpi_table if r["產品線"] != "合計／平均"]
    top_product = max(product_rows, key=lambda x: x["實際營收(億)"]) if product_rows else None
    lagging_products = [r for r in product_rows if r["營收達成率(%)"] < 96.0]
    inv_issue_products = [r for r in product_rows if r["庫存狀態"] != "✅ 安全"]

    # 檢查是否啟用 Gemini 潤飾，否則走高品質財務規則引擎
    ai_exec_body, ai_action_bullets = _try_gemini_executive_polish(
        agent, period_label, focus_clean, kpi_table, alerts_summary, pdf_points
    )
    mode = "gemini" if ai_exec_body else "demo"

    # --- 建構五大專業報告章節 ---
    yoy_desc = f"（YoY {'+' if _safe_float(rev_yoy) >= 0 else ''}{_safe_float(rev_yoy):.2f}%）" if rev_yoy is not None else ""
    top_desc = (
        f"其中「{top_product['產品線']}」單季貢獻 {top_product['實際營收(億)']:,.2f} 億元"
        f"（達成率 {top_product['營收達成率(%)']:.1f}%），為集團核心成長引擎。"
        if top_product
        else ""
    )

    exec_body = ai_exec_body or (
        f"技嘉科技於 {period_label} 實現季度合併營收新台幣 {total_rev:,.2f} 億元{yoy_desc}，"
        f"整體目標達成率 {rev_ach:.1f}%，五大產品線平均市占率維持 {avg_ms:.2f}%。"
        f"{top_desc}目前系統即時監控共追蹤 {alerts_summary['total']} 筆異常警示"
        f"（其中未讀 {alerts_summary['unread']} 筆、高風險 {alerts_summary['high_severity']} 筆），"
        f"建議管理層聚焦「{focus_clean}」立即分派各事業處落實改善。"
    )

    # 年度真實財報錨點摘要（源自 PDF 第 10 頁）
    anchor_bullets = [
        f"當期季度總營收：新台幣 {total_rev:,.2f} 億元{yoy_desc}，整體營收目標達成率 {rev_ach:.1f}%。",
        "真實年度財報基準：2025 年合併營收 3,369.37 億元（較 2024 年 2,651.49 億元成長 +27.07%）、"
        "稅後純益 121.90 億元、基本每股盈餘 EPS 18.20 元、ROE 22.85% [第10頁]。",
    ]
    if annual_anchor and isinstance(annual_anchor, dict):
        y25 = annual_anchor.get("2025") or annual_anchor.get(2025)
        if isinstance(y25, dict) and y25.get("debt_ratio"):
            anchor_bullets.append(
                f"財務結構觀察：2025 年負債佔資產比率為 {y25['debt_ratio']}%（2024 年為 50.51%），"
                "反映 AI 伺服器擴張期營運週轉與備料需求上升，宜嚴控各產品線庫存上下限 [第10頁]。"
            )

    # 第二節：產品線與庫存體檢
    prod_bullets: list[str] = []
    for r in product_rows:
        prod_bullets.append(
            f"{r['產品線']}：營收 {r['實際營收(億)']:,.2f} 億（目標達成率 {r['營收達成率(%)']:.1f}%）、"
            f"出貨 {r['實際出貨(K)']:,.1f}K、市占率 {r['市占率(%)']:.1f}%、"
            f"庫存 {r['目前庫存(K)']:,.1f}K（核定 {r['核定區間(K)']}K，{r['庫存狀態']}）。"
        )
    prod_body = (
        f"{period_label} 共有 {len(lagging_products)} 個產品線營收達成率低於 96%，"
        f"以及 {len(inv_issue_products)} 個產品線庫存偏離核定安全上下限，需列為本季營運檢討重點。"
    )

    # 第三節：異常警示與指定主管追蹤
    if alerts_summary["items"]:
        alert_bullets = [
            f"[{item['severity'].upper()}] {item['target']}｜{item['title']}：{item['message']}"
            f"（指定主管：{item['manager_role']} {item['manager']}；"
            f"狀態：{'已讀' if item['acknowledged'] else '未讀待處置'}）"
            for item in alerts_summary["items"][:6]
        ]
        alert_body = (
            f"異常監控引擎共偵測 {alerts_summary['total']} 項營運與競品異常，"
            "已依產品線自動路由推播至對應事業處主管之行動端戰情中心。"
        )
    else:
        alert_bullets = ["目前無未處理之營運異常警示，各項指標均位於核定閾值內。"]
        alert_body = "本季所有監控規則均正常通過，建議維持每週自動掃描頻率。"

    # 第四節：競品動態
    comp_bullets: list[str] = []
    for c in competitors:
        c_name = c.get("competitor") or c.get("name") or "競品"
        c_rev = _safe_float(c.get("revenue_bn"))
        c_yoy = _safe_float(c.get("yoy_pct"))
        c_focus = c.get("focus_product") or "核心產品"
        comp_bullets.append(
            f"{c_name}：{period_label} 營收 {c_rev:,.2f} 億元（YoY {'+' if c_yoy >= 0 else ''}{c_yoy:.1f}%），"
            f"主力佈局為「{c_focus}」。"
        )
    comp_body = (
        f"同業競爭態勢方面，{period_label} 持續追蹤華碩（ASUS）、微星（MSI）與美超微（Supermicro）之季度營收動能，"
        "作為技嘉伺服器與板卡定價及通路資源配置依據。"
    )

    # 第五節：年報策略連結與行動建議
    default_actions: list[str] = []
    for item in alerts_summary["items"][:3]:
        target = item["target"]
        mgr = f"{item['manager_role']} {item['manager']}".strip()
        if "庫存" in item["title"] or "超標" in item["message"] or "overstock" in item["title"].lower():
            default_actions.append(
                f"【庫存去化｜{mgr}】針對「{target}」庫存超出核定上限，啟動通路促銷折讓並下修下月拉貨排程，目標 4 週內回歸核定區間。"
            )
        elif "缺貨" in item["title"] or "低於下限" in item["message"]:
            default_actions.append(
                f"【緊急補料｜{mgr}】針對「{target}」庫存低於安全下限，協調關鍵零組件急單並啟動彈性產能調度，避免旺季斷鏈。"
            )
        elif "競品" in item["title"] or any(k in target for k in ("華碩", "微星", "美超微")):
            default_actions.append(
                f"【競品防禦｜{mgr}】因應「{target}」營收高速成長，強化 GIGAPOD 整櫃級液冷專案綁定與高毛利旗艦通路行銷 [第12頁]。"
            )
        else:
            default_actions.append(
                f"【目標追趕｜{mgr}】針對「{target}」業績落後目標，召開週檢討會議調整通路激勵方案並加快新品（AI PC／RTX 50）鋪貨節奏 [第11頁]。"
            )

    if len(default_actions) < 3:
        default_actions.append(
            "【全球供應鏈韌性｜營運長暨財務主管】持續落實台灣、美國、馬來西亞、印度、巴西等全球彈性產能與在地化組裝，降低關稅與地緣風險 [第12頁]。"
        )
    if len(default_actions) < 4:
        default_actions.append(
            "【AI 產品差異化｜伺服器暨消費事業處】擴大閉環液體冷卻／浸沒式冷卻與 GIGAPOD 整櫃部署，並深化筆電 GiMATE AI Agent 與顯示器 OLED Care 賣點 [第11頁][第12頁]。"
        )

    strategy_bullets = ai_action_bullets or default_actions
    if pdf_points:
        strategy_body = (
            "結合技嘉 114 年度營業報告書策略脈絡，建議將短期異常處置與中長期技術護城河同步推進："
            f"（已引用年報第 {', '.join(str(p['page']) for p in pdf_points[:3])} 頁）。"
        )
    else:
        strategy_body = "依據本季異常診斷與營運目標缺口，擬定下列跨部門執行方案："

    sections: list[dict[str, Any]] = [
        {
            "heading": "一、高階執行摘要（Executive Summary）",
            "body": exec_body,
            "bullets": anchor_bullets,
        },
        {
            "heading": f"二、{period_label} 五大產品線營運與庫存體檢",
            "body": prod_body,
            "bullets": prod_bullets,
        },
        {
            "heading": "三、異常警示診斷與指定主管追蹤",
            "body": alert_body,
            "bullets": alert_bullets,
        },
        {
            "heading": f"四、{period_label} 競品動態與市場定位",
            "body": comp_body,
            "bullets": comp_bullets or ["本季尚無競品紀錄。"],
        },
        {
            "heading": "五、年報策略連結與具體行動建議",
            "body": strategy_body,
            "bullets": strategy_bullets,
        },
    ]

    # 若有近期對話問答，收錄為第六節供會議延續討論
    if recent_qa:
        qa_bullets = []
        for idx, qa in enumerate(recent_qa[-5:], start=1):
            q_txt = str(qa.get("question") or qa.get("original_question") or "").strip()
            a_txt = str(qa.get("answer") or "").replace("\n", " ").strip()
            if len(a_txt) > 140:
                a_txt = a_txt[:139] + "…"
            if q_txt:
                qa_bullets.append(f"Q{idx}：{q_txt} → {a_txt}")
        if qa_bullets:
            sections.append(
                {
                    "heading": "六、本次戰情室 AI 問答重點摘錄",
                    "body": "以下彙整管理層於本次對話階段針對營運指標與文件之重點追問紀錄：",
                    "bullets": qa_bullets,
                }
            )

    # 組合完整 Markdown 報告內容
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_id = f"EIS-{year}Q{quarter}-{uuid.uuid4().hex[:6].upper()}"
    title = f"技嘉科技 {period_label} 營運情蒐與決策建議報告"

    markdown_text = _render_markdown(
        title=title,
        report_id=report_id,
        period_label=period_label,
        focus=focus_clean,
        generated_at=generated_at,
        mode=mode,
        sections=sections,
        kpi_table=kpi_table,
        alerts_summary=alerts_summary,
        pdf_points=pdf_points,
    )

    report_obj: dict[str, Any] = {
        "report_id": report_id,
        "title": title,
        "period_label": period_label,
        "focus": focus_clean,
        "generated_at": generated_at,
        "mode": mode,
        "sections": sections,
        "kpi_table": kpi_table,
        "alerts_summary": alerts_summary,
        "markdown": markdown_text,
        "disclaimer": DATA_DISCLAIMER,
    }

    # 同時快取於模組字典與磁碟暫存檔
    _REPORT_CACHE[report_id] = report_obj
    try:
        cache_file = _get_cache_dir() / f"{report_id}.json"
        cache_file.write_text(json.dumps(report_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass

    return report_obj


def _render_markdown(
    title: str,
    report_id: str,
    period_label: str,
    focus: str,
    generated_at: str,
    mode: str,
    sections: list[dict[str, Any]],
    kpi_table: list[dict[str, Any]],
    alerts_summary: dict[str, Any],
    pdf_points: list[dict[str, Any]],
) -> str:
    """產出乾淨可閱讀、亦適合直接轉 PDF 或寄送主管信箱的 Markdown 文件。"""
    lines = [
        f"# {title}",
        "",
        f"- **報告編號**：`{report_id}`",
        f"- **分析期別**：{period_label}",
        f"- **分析焦點**：{focus}",
        f"- **產出時間**：{generated_at}",
        f"- **生成模式**：{'Gemini AI 幕僚潤飾' if mode == 'gemini' else '高精度財務規則引擎（Demo 模式）'}",
        "",
        f"> {DATA_DISCLAIMER}",
        "",
    ]

    for sec in sections:
        lines.append(f"## {sec['heading']}")
        lines.append("")
        if sec.get("body"):
            lines.append(sec["body"])
            lines.append("")
        for b in sec.get("bullets") or []:
            lines.append(f"- {b}")
        lines.append("")

    if kpi_table:
        headers = list(kpi_table[0].keys())
        lines.append("## 附表一、五大產品線核心 KPI 明細表")
        lines.append("")
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("| " + " | ".join(["---"] * len(headers)) + " |")
        for row in kpi_table:
            lines.append("| " + " | ".join(str(row.get(h, "")) for h in headers) + " |")
        lines.append("")

    if alerts_summary.get("items"):
        lines.append("## 附表二、即時異常警示與指定通知主管清單")
        lines.append("")
        lines.append("| 嚴重度 | 標的 | 異常項目 | 指定通知主管 | 狀態 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in alerts_summary["items"]:
            mgr = f"{item['manager_role']} {item['manager']}".strip()
            st = "已讀" if item["acknowledged"] else "未讀"
            lines.append(
                f"| {item['severity'].upper()} | {item['target']} | {item['title']} | {mgr} | {st} |"
            )
        lines.append("")

    if pdf_points:
        lines.append("## 附錄、年報與議事錄參考摘錄")
        lines.append("")
        for pt in pdf_points:
            lines.append(f"- **[第{pt['page']}頁]** {pt['snippet']}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------------------
# 主函式 2：讀取快取報告
# ---------------------------------------------------------------------------

def get_report(report_id: str) -> dict[str, Any] | None:
    """依 report_id 取得已生成之報告；先查記憶體快取，再查暫存 JSON 檔。"""
    if report_id in _REPORT_CACHE:
        return _REPORT_CACHE[report_id]

    cache_file = _get_cache_dir() / f"{report_id}.json"
    if cache_file.exists():
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            _REPORT_CACHE[report_id] = data
            return data
        except (OSError, json.JSONDecodeError):
            return None
    return None


# ---------------------------------------------------------------------------
# 主函式 3：匯出正式 Word (.docx) 與 Markdown (.md) 位元組流
# ---------------------------------------------------------------------------

def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    """替 Word 表格儲存格加上背景底色。"""
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_table_borders(table: Any, color: str = "CBD5E1") -> None:
    """替 Word 表格套用簡潔現代感細框線。"""
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)


def _apply_cjk_font(run: Any, size_pt: float = 10.5, bold: bool = False, color: RGBColor | None = None) -> None:
    """統一套用微軟正黑體，確保繁體中文於 Word / LibreOffice 顯示整齊美觀。"""
    run.font.name = "Microsoft JhengHei"
    run.font.size = Pt(size_pt)
    run.bold = bold
    if color is not None:
        run.font.color.rgb = color
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    r_fonts.set(qn("w:eastAsia"), "Microsoft JhengHei")


def _build_docx_bytes(report: dict[str, Any]) -> bytes:
    """使用 python-docx 動態產出含繁體中文標題、KPI 表格、異常警示摘要與免責聲明的正式 Word 檔。"""
    doc = Document()

    # 頁面邊界設定（商務簡報風格）
    for sec in doc.sections:
        sec.top_margin = Inches(0.7)
        sec.bottom_margin = Inches(0.7)
        sec.left_margin = Inches(0.7)
        sec.right_margin = Inches(0.7)

    # 預設字型
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Microsoft JhengHei"
    normal_style.font.size = Pt(10.5)

    brand_orange = RGBColor(0xFF, 0x6B, 0x00)
    dark_navy = RGBColor(0x0F, 0x17, 0x2A)
    muted_gray = RGBColor(0x47, 0x55, 0x69)

    # 1. 標題區
    p_brand = doc.add_paragraph()
    p_brand.paragraph_format.space_after = Pt(2)
    r_brand = p_brand.add_run("GIGABYTE EIS｜營運情蒐戰情系統")
    _apply_cjk_font(r_brand, size_pt=10, bold=True, color=brand_orange)

    p_title = doc.add_paragraph()
    p_title.paragraph_format.space_after = Pt(6)
    r_title = p_title.add_run(report["title"])
    _apply_cjk_font(r_title, size_pt=18, bold=True, color=dark_navy)

    meta_text = (
        f"報告編號：{report['report_id']}  ｜  分析期別：{report['period_label']}  ｜  "
        f"分析焦點：{report.get('focus', '綜合營運與異常診斷')}  ｜  產出時間：{report['generated_at']}"
    )
    p_meta = doc.add_paragraph()
    p_meta.paragraph_format.space_after = Pt(8)
    r_meta = p_meta.add_run(meta_text)
    _apply_cjk_font(r_meta, size_pt=9, bold=False, color=muted_gray)

    # 2. 資料透明聲明框（以 1x1 帶底色表格呈現）
    disc_tbl = doc.add_table(rows=1, cols=1)
    disc_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    disc_cell = disc_tbl.cell(0, 0)
    _set_cell_shading(disc_cell, "FFF7ED")
    _set_table_borders(disc_tbl, color="FDBA74")
    p_disc = disc_cell.paragraphs[0]
    p_disc.paragraph_format.space_before = Pt(4)
    p_disc.paragraph_format.space_after = Pt(4)
    r_disc = p_disc.add_run(report.get("disclaimer", DATA_DISCLAIMER))
    _apply_cjk_font(r_disc, size_pt=9, bold=False, color=RGBColor(0x9A, 0x34, 0x12))

    doc.add_paragraph().paragraph_format.space_after = Pt(2)

    # 3. 報告內文各章節
    for section in report.get("sections") or []:
        p_h = doc.add_paragraph()
        p_h.paragraph_format.space_before = Pt(10)
        p_h.paragraph_format.space_after = Pt(4)
        r_h = p_h.add_run(section.get("heading", ""))
        _apply_cjk_font(r_h, size_pt=13, bold=True, color=dark_navy)

        if section.get("body"):
            p_b = doc.add_paragraph()
            p_b.paragraph_format.space_after = Pt(4)
            r_b = p_b.add_run(section["body"])
            _apply_cjk_font(r_b, size_pt=10.5, bold=False, color=dark_navy)

        for bullet in section.get("bullets") or []:
            p_li = doc.add_paragraph(style="List Bullet")
            p_li.paragraph_format.space_after = Pt(2)
            r_li = p_li.add_run(str(bullet))
            _apply_cjk_font(r_li, size_pt=10, bold=False, color=dark_navy)

    # 4. 五大產品線 KPI 表格
    kpi_table = report.get("kpi_table") or []
    if kpi_table:
        p_kh = doc.add_paragraph()
        p_kh.paragraph_format.space_before = Pt(12)
        p_kh.paragraph_format.space_after = Pt(6)
        r_kh = p_kh.add_run("附表一、五大產品線核心 KPI 明細表")
        _apply_cjk_font(r_kh, size_pt=12.5, bold=True, color=brand_orange)

        headers = list(kpi_table[0].keys())
        tbl = doc.add_table(rows=1 + len(kpi_table), cols=len(headers))
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(tbl, color="CBD5E1")

        # 表頭列
        for col_idx, h in enumerate(headers):
            cell = tbl.cell(0, col_idx)
            _set_cell_shading(cell, "0F172A")
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(str(h))
            _apply_cjk_font(r, size_pt=8.5, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

        # 資料列
        for row_idx, row_data in enumerate(kpi_table, start=1):
            is_summary = row_data.get("產品線") == "合計／平均"
            fill = "FFEDD5" if is_summary else ("F8FAFC" if row_idx % 2 == 0 else "FFFFFF")
            for col_idx, h in enumerate(headers):
                cell = tbl.cell(row_idx, col_idx)
                _set_cell_shading(cell, fill)
                p = cell.paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT if col_idx == 0 else WD_ALIGN_PARAGRAPH.CENTER
                r = p.add_run(str(row_data.get(h, "")))
                _apply_cjk_font(r, size_pt=8.5, bold=is_summary, color=dark_navy)

    # 5. 異常警示摘要表
    alerts_items = (report.get("alerts_summary") or {}).get("items") or []
    if alerts_items:
        p_ah = doc.add_paragraph()
        p_ah.paragraph_format.space_before = Pt(12)
        p_ah.paragraph_format.space_after = Pt(6)
        r_ah = p_ah.add_run("附表二、即時異常警示與指定主管追蹤清單")
        _apply_cjk_font(r_ah, size_pt=12.5, bold=True, color=brand_orange)

        a_headers = ["嚴重度", "標的", "異常摘要", "指定通知主管", "狀態"]
        atbl = doc.add_table(rows=1 + len(alerts_items), cols=len(a_headers))
        atbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(atbl, color="CBD5E1")

        for col_idx, h in enumerate(a_headers):
            cell = atbl.cell(0, col_idx)
            _set_cell_shading(cell, "1E293B")
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(h)
            _apply_cjk_font(r, size_pt=8.5, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

        for row_idx, item in enumerate(alerts_items, start=1):
            fill = "FEF2F2" if item.get("severity") in ("high", "critical") else "FFFFFF"
            vals = [
                str(item.get("severity", "")).upper(),
                str(item.get("target", "")),
                f"{item.get('title', '')}：{item.get('message', '')}".strip("："),
                f"{item.get('manager_role', '')} {item.get('manager', '')}".strip(),
                "已讀" if item.get("acknowledged") else "未讀",
            ]
            for col_idx, val in enumerate(vals):
                cell = atbl.cell(row_idx, col_idx)
                _set_cell_shading(cell, fill)
                p = cell.paragraphs[0]
                r = p.add_run(val)
                _apply_cjk_font(r, size_pt=8.5, bold=(col_idx == 0), color=dark_navy)

    # 6. 頁尾註記
    p_foot = doc.add_paragraph()
    p_foot.paragraph_format.space_before = Pt(14)
    p_foot.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r_foot = p_foot.add_run("本文件由 GIGABYTE EIS 營運情蒐戰情系統自動產出。")
    _apply_cjk_font(r_foot, size_pt=8.5, bold=False, color=muted_gray)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def export_report_bytes(report_id: str, fmt: str = "docx") -> tuple[bytes, str, str]:
    """將指定報告匯出為 Word (.docx) 或 Markdown (.md) 位元組流。

    回傳：(bytes_data, media_type, filename)
    """
    report = get_report(report_id)
    if report is None:
        raise KeyError(f"找不到報告編號：{report_id}")

    fmt_clean = (fmt or "docx").lower().strip()
    period_tag = str(report.get("period_label", "report")).replace(" ", "_")

    if fmt_clean == "md":
        md_bytes = report["markdown"].encode("utf-8")
        filename = f"技嘉營運建議報告_{period_tag}_{report_id}.md"
        return md_bytes, "text/markdown; charset=utf-8", filename

    if fmt_clean == "docx":
        docx_bytes = _build_docx_bytes(report)
        filename = f"技嘉營運建議報告_{period_tag}_{report_id}.docx"
        return (
            docx_bytes,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename,
        )

    raise ValueError(f"不支援的匯出格式：{fmt}（僅支援 docx 與 md）")
