"""技嘉科技營運情蒐戰情系統（EIS）— 異常監控與主管推播引擎。

本模組負責定期／即時掃描 SQLite 營運資料庫，偵測以下五類營運異常：
1. SHIPMENT_MISS：產品線季度出貨量低於目標 95%（低於 85% 升級為 critical）
2. REVENUE_MISS：產品線季度營收低於目標 95%（低於 85% 升級為 critical）
3. INV_OVERSTOCK：產品線期末庫存高於核定上限 inv_max_k
4. INV_STOCKOUT：產品線期末庫存低於核定安全下限 inv_min_k
5. COMPETITOR_SURGE：主要競品單季營收 YoY 顯著超車（>= 25%）

每筆異常會依據產品線或競品類別，自動分派給 managers 資料表中的指定主管，
寫入 alert_events 進行去重紀錄，並支援：
- 行動端推播中心查詢與主管角色篩選（list_alerts）
- 主管已讀確認（acknowledge_alert）
- 四種互動展示情境的即時異常模擬（simulate_anomaly）
- 一鍵重置基準測試資料（reset_demo_data）
- 外部 Webhook 推播串接（dispatch_external_webhook，支援 Teams / Slack / LINE）
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any

import eis_db

# 監控門檻常數（與 alert_rules 資料表一致）
TARGET_WARN_RATIO = 0.95        # 達成率低於 95% 觸發警示
TARGET_CRITICAL_RATIO = 0.85    # 達成率低於 85% 升級為緊急（critical）
OVERSTOCK_CRITICAL_RATIO = 1.25 # 庫存超過上限 25% 升級為緊急
STOCKOUT_CRITICAL_RATIO = 0.80  # 庫存低於下限 80% 升級為緊急
COMPETITOR_SURGE_WARN_PCT = 25.0
COMPETITOR_SURGE_CRITICAL_PCT = 32.0

# 四種模擬異常展示情境定義（供前端「模擬異常觸發」與自動化測試使用）
SIMULATION_SCENARIOS: dict[str, dict[str, str]] = {
    "gpu_overstock": {
        "title": "顯示卡庫存暴增超標",
        "description": "模擬歐洲與北美通路退貨與需求放緩，2026 Q4 顯示卡期末庫存飆升至核定上限 140% 以上，自動緊急推播板卡事業處協理林佳穎。",
    },
    "server_miss": {
        "title": "AI 伺服器出貨與營收雙雙未達標",
        "description": "模擬高階液冷機櫃關鍵零組件交期延誤，2026 Q4 AI 伺服器出貨與營收達成率降至約 75%，自動緊急推播伺服器事業處處長陳志豪。",
    },
    "mb_stockout": {
        "title": "主機板庫存跌破核定安全下限",
        "description": "模擬年底 DIY 裝機旺季超預期急單，2026 Q4 主機板期末庫存跌破核定下限 inv_min_k，自動緊急推播板卡事業處協理林佳穎。",
    },
    "competitor_surge": {
        "title": "主要競品（華碩 ASUS）營收 YoY 強勢超車",
        "description": "模擬華碩 ASUS 接獲大型 AI 伺服器與板卡急單，2026 Q4 營收年增率飆升突破 34%，自動緊急推播營運長暨財務主管黃建宏。",
    },
}


def _now_iso() -> str:
    """回傳目前 UTC 時間之 ISO-8601 字串（精確至秒）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_manager_router(conn: Any) -> dict[str, dict[str, Any]]:
    """從 managers 資料表載入主管路由對照表（key 為產品名稱或 '競品' / '全公司'）。"""
    rows = conn.execute("SELECT * FROM managers ORDER BY id ASC").fetchall()
    router: dict[str, dict[str, Any]] = {}
    fallback: dict[str, Any] | None = None
    for r in rows:
        mgr = dict(r)
        scopes = [s.strip() for s in str(mgr["scope"]).split(",") if s.strip()]
        for scope in scopes:
            router[scope] = mgr
        if "全公司" in scopes or "競品" in scopes:
            fallback = mgr
    if fallback is not None:
        router["__default__"] = fallback
    elif rows:
        router["__default__"] = dict(rows[0])
    return router


def _resolve_manager(router: dict[str, dict[str, Any]], key: str) -> dict[str, Any]:
    """依據產品名稱或 '競品' 取得負責主管資料。"""
    return router.get(key) or router.get("__default__")  # type: ignore[return-value]


def dispatch_external_webhook(alert: dict[str, Any]) -> dict[str, Any]:
    """將異常警示發送至外部 Webhook（如 Microsoft Teams / Slack / LINE Gateway）。

    若環境變數 ALERT_WEBHOOK_URL 未設定，則優雅降級回傳「未設定、已送達行動端推播中心」，
    絕不因未設定外部網址而報錯或阻斷主流程。
    """
    webhook_url = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return {
            "sent": False,
            "webhook_url_configured": False,
            "channel": "mobile_push_center",
            "status": "未設定外部 ALERT_WEBHOOK_URL，已送達行動端推播中心",
        }

    payload = {
        "system": "GIGABYTE EIS 營運情蒐戰情系統",
        "severity": alert.get("severity"),
        "period": f"{alert.get('year')} Q{alert.get('quarter')}",
        "target": alert.get("target_name"),
        "title": alert.get("title"),
        "message": alert.get("message"),
        "assigned_manager": f"{alert.get('manager_title')} {alert.get('manager_name')}",
        "created_at": alert.get("created_at"),
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            http_status = getattr(resp, "status", 200)
        return {
            "sent": True,
            "webhook_url_configured": True,
            "http_status": http_status,
            "channel": "external_webhook+mobile_push_center",
            "status": f"外部 Webhook 發送成功（HTTP {http_status}）並同步送達行動端推播中心",
        }
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
        return {
            "sent": False,
            "webhook_url_configured": True,
            "channel": "mobile_push_center",
            "error": str(exc),
            "status": f"外部 Webhook 發送失敗（{exc}），已自動備援送達行動端推播中心",
        }


def run_monitoring_scan(
    year: int = 2026,
    quarter: int = 4,
    notify_external: bool = False,
) -> dict[str, Any]:
    """掃描指定季度之產品線與競品指標，產生異常警示並依職責自動分派主管。

    去重邏輯：
    使用 `dedup_key = "{year}Q{quarter}:{rule_code}:{target_name}:{actual_value:.2f}"`。
    - 相同資料重複掃描時具完全冪等性，不會重複灌入相同警示。
    - 當數值惡化或經由模擬異常更新為新數值時，會觸發新的推播警示事件。

    Returns:
        {
            "scanned_period": "2026 Q4",
            "year": 2026,
            "quarter": 4,
            "new_alerts": [...],
            "new_count": int,
            "total_active": int,
        }
    """
    eis_db.init_db(force_reset=False)
    conn = eis_db.get_connection(readonly=False)
    candidates: list[dict[str, Any]] = []
    now_str = _now_iso()

    try:
        router = _load_manager_router(conn)

        # ------------------------------------------------------------------
        # 1. 掃描五大產品線（出貨達成率、營收達成率、庫存上限、庫存下限）
        # ------------------------------------------------------------------
        prod_rows = conn.execute(
            """
            SELECT * FROM product_quarterly
            WHERE year = ? AND quarter = ?
            ORDER BY id ASC
            """,
            (year, quarter),
        ).fetchall()

        for row in prod_rows:
            product = str(row["product"])
            ship = float(row["shipments_k"])
            target_ship = float(row["target_shipments_k"])
            rev = float(row["revenue_bn"])
            target_rev = float(row["target_revenue_bn"])
            inv = float(row["inventory_k"])
            inv_min = float(row["inv_min_k"])
            inv_max = float(row["inv_max_k"])
            mgr = _resolve_manager(router, product)

            # (a) 出貨量低於目標
            if target_ship > 0 and ship < target_ship * TARGET_WARN_RATIO:
                ratio = ship / target_ship
                pct = round(ratio * 100.0, 1)
                shortfall = round(target_ship - ship, 2)
                sev = "critical" if ratio < TARGET_CRITICAL_RATIO else "high"
                candidates.append(
                    {
                        "dedup_key": f"{year}Q{quarter}:SHIPMENT_MISS:{product}:{ship:.2f}",
                        "year": year,
                        "quarter": quarter,
                        "rule_code": "SHIPMENT_MISS",
                        "severity": sev,
                        "category": "product",
                        "target_name": product,
                        "title": f"{product} 季度出貨低於目標（達成率 {pct}%）",
                        "message": (
                            f"{year} Q{quarter}「{product}」實際出貨量 {ship:,.1f} 千單位，"
                            f"較目標 {target_ship:,.1f} 千單位短缺 {shortfall:,.1f} 千單位"
                            f"（達成率 {pct}%），請儘速檢視產能排程與通路拉貨狀況。"
                        ),
                        "metric_label": "季度出貨量 (千單位)",
                        "actual_value": round(ship, 2),
                        "threshold_value": round(target_ship, 2),
                        "threshold_label": f"季度目標 {target_ship:,.1f}",
                        "manager": mgr,
                    }
                )

            # (b) 營收低於目標
            if target_rev > 0 and rev < target_rev * TARGET_WARN_RATIO:
                ratio = rev / target_rev
                pct = round(ratio * 100.0, 1)
                shortfall = round(target_rev - rev, 2)
                sev = "critical" if ratio < TARGET_CRITICAL_RATIO else "high"
                candidates.append(
                    {
                        "dedup_key": f"{year}Q{quarter}:REVENUE_MISS:{product}:{rev:.2f}",
                        "year": year,
                        "quarter": quarter,
                        "rule_code": "REVENUE_MISS",
                        "severity": sev,
                        "category": "product",
                        "target_name": product,
                        "title": f"{product} 季度營收未達標（達成率 {pct}%）",
                        "message": (
                            f"{year} Q{quarter}「{product}」實際營收 {rev:,.2f} 億元，"
                            f"落後季度目標 {target_rev:,.2f} 億元達 {shortfall:,.2f} 億元"
                            f"（達成率 {pct}%），建議評估價格策略與高毛利機種組合。"
                        ),
                        "metric_label": "季度營收 (新台幣億元)",
                        "actual_value": round(rev, 2),
                        "threshold_value": round(target_rev, 2),
                        "threshold_label": f"季度目標 {target_rev:,.2f} 億",
                        "manager": mgr,
                    }
                )

            # (c) 庫存高於核定上限
            if inv > inv_max:
                over_qty = round(inv - inv_max, 2)
                over_pct = round(((inv - inv_max) / inv_max) * 100.0, 1) if inv_max > 0 else 0.0
                sev = "critical" if inv >= inv_max * OVERSTOCK_CRITICAL_RATIO else "high"
                candidates.append(
                    {
                        "dedup_key": f"{year}Q{quarter}:INV_OVERSTOCK:{product}:{inv:.2f}",
                        "year": year,
                        "quarter": quarter,
                        "rule_code": "INV_OVERSTOCK",
                        "severity": sev,
                        "category": "product",
                        "target_name": product,
                        "title": f"{product} 庫存超出核定上限（+{over_pct}%）",
                        "message": (
                            f"{year} Q{quarter}「{product}」期末庫存達 {inv:,.1f} 千單位，"
                            f"已超過核定上限 {inv_max:,.1f} 千單位達 {over_qty:,.1f} 千單位"
                            f"（+{over_pct}%），建議啟動通路去化促銷並調節下季投片。"
                        ),
                        "metric_label": "期末庫存 (千單位)",
                        "actual_value": round(inv, 2),
                        "threshold_value": round(inv_max, 2),
                        "threshold_label": f"核定上限 {inv_max:,.1f}（區間 {inv_min:,.0f}~{inv_max:,.0f}）",
                        "manager": mgr,
                    }
                )

            # (d) 庫存低於核定下限
            if inv < inv_min:
                gap_qty = round(inv_min - inv, 2)
                gap_pct = round(((inv_min - inv) / inv_min) * 100.0, 1) if inv_min > 0 else 0.0
                sev = "critical" if inv <= inv_min * STOCKOUT_CRITICAL_RATIO else "high"
                candidates.append(
                    {
                        "dedup_key": f"{year}Q{quarter}:INV_STOCKOUT:{product}:{inv:.2f}",
                        "year": year,
                        "quarter": quarter,
                        "rule_code": "INV_STOCKOUT",
                        "severity": sev,
                        "category": "product",
                        "target_name": product,
                        "title": f"{product} 庫存跌破安全下限（缺口 -{gap_pct}%）",
                        "message": (
                            f"{year} Q{quarter}「{product}」期末庫存僅剩 {inv:,.1f} 千單位，"
                            f"低於核定安全下限 {inv_min:,.1f} 千單位達 {gap_qty:,.1f} 千單位"
                            f"（-{gap_pct}%），存在旺季斷貨風險，請立即協調緊急補料。"
                        ),
                        "metric_label": "期末庫存 (千單位)",
                        "actual_value": round(inv, 2),
                        "threshold_value": round(inv_min, 2),
                        "threshold_label": f"核定下限 {inv_min:,.1f}（區間 {inv_min:,.0f}~{inv_max:,.0f}）",
                        "manager": mgr,
                    }
                )

        # ------------------------------------------------------------------
        # 2. 掃描三大競品（YoY 顯著超車監控）
        # ------------------------------------------------------------------
        comp_rows = conn.execute(
            """
            SELECT * FROM competitor_quarterly
            WHERE year = ? AND quarter = ?
            ORDER BY id ASC
            """,
            (year, quarter),
        ).fetchall()

        comp_mgr = _resolve_manager(router, "競品")
        for row in comp_rows:
            comp = str(row["competitor"])
            comp_rev = float(row["revenue_bn"])
            yoy_pct = float(row["yoy_pct"])
            focus = str(row["focus_product"])

            if yoy_pct >= COMPETITOR_SURGE_WARN_PCT:
                sev = "critical" if yoy_pct >= COMPETITOR_SURGE_CRITICAL_PCT else "high"
                candidates.append(
                    {
                        "dedup_key": f"{year}Q{quarter}:COMPETITOR_SURGE:{comp}:{yoy_pct:.2f}",
                        "year": year,
                        "quarter": quarter,
                        "rule_code": "COMPETITOR_SURGE",
                        "severity": sev,
                        "category": "competitor",
                        "target_name": comp,
                        "title": f"競品動態：{comp} 營收 YoY 飆升 +{yoy_pct:.1f}%",
                        "message": (
                            f"{year} Q{quarter} 主要競品「{comp}」單季營收達 {comp_rev:,.2f} 億元，"
                            f"年增率高達 +{yoy_pct:.1f}%（超過警戒門檻 +{COMPETITOR_SURGE_WARN_PCT:.0f}%），"
                            f"主力戰場為「{focus}」，建議立即召開競爭策略會議評估市占影響。"
                        ),
                        "metric_label": "競品季度營收 YoY (%)",
                        "actual_value": round(yoy_pct, 2),
                        "threshold_value": COMPETITOR_SURGE_WARN_PCT,
                        "threshold_label": f"警戒門檻 +{COMPETITOR_SURGE_WARN_PCT:.0f}%",
                        "manager": comp_mgr,
                    }
                )

        # ------------------------------------------------------------------
        # 3. 去重寫入 alert_events 並視設定觸發外部 Webhook
        # ------------------------------------------------------------------
        new_alerts: list[dict[str, Any]] = []
        for item in candidates:
            existing = conn.execute(
                "SELECT id FROM alert_events WHERE dedup_key = ?",
                (item["dedup_key"],),
            ).fetchone()
            if existing is not None:
                continue

            mgr = item["manager"]
            push_status = "已送達行動端推播中心"
            alert_payload_preview = {
                "year": item["year"],
                "quarter": item["quarter"],
                "severity": item["severity"],
                "target_name": item["target_name"],
                "title": item["title"],
                "message": item["message"],
                "manager_name": mgr["name"],
                "manager_title": mgr["title"],
                "created_at": now_str,
            }
            if notify_external:
                webhook_res = dispatch_external_webhook(alert_payload_preview)
                push_status = webhook_res["status"]

            cursor = conn.execute(
                """
                INSERT INTO alert_events (
                    dedup_key, year, quarter, rule_code, severity, category,
                    target_name, title, message, metric_label,
                    actual_value, threshold_value, threshold_label,
                    manager_id, manager_name, manager_title, manager_role,
                    push_status, acknowledged, acknowledged_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
                """,
                (
                    item["dedup_key"],
                    item["year"],
                    item["quarter"],
                    item["rule_code"],
                    item["severity"],
                    item["category"],
                    item["target_name"],
                    item["title"],
                    item["message"],
                    item["metric_label"],
                    item["actual_value"],
                    item["threshold_value"],
                    item["threshold_label"],
                    mgr["id"],
                    mgr["name"],
                    mgr["title"],
                    mgr["role"],
                    push_status,
                    now_str,
                ),
            )
            inserted = conn.execute(
                "SELECT * FROM alert_events WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            if inserted is not None:
                alert_dict = dict(inserted)
                alert_dict["acknowledged"] = bool(alert_dict["acknowledged"])
                new_alerts.append(alert_dict)

        conn.commit()
        total_active = int(
            conn.execute("SELECT COUNT(*) FROM alert_events WHERE acknowledged = 0").fetchone()[0]
        )
    finally:
        conn.close()

    return {
        "scanned_period": f"{year} Q{quarter}",
        "year": year,
        "quarter": quarter,
        "new_alerts": new_alerts,
        "new_count": len(new_alerts),
        "total_active": total_active,
    }


def list_alerts(
    manager_role: str | None = None,
    include_acked: bool = True,
) -> dict[str, Any]:
    """查詢異常警示清單與指定通知主管摘要。

    Args:
        manager_role: 依主管角色／部門篩選（如 "伺服器事業處"、"板卡事業處"）；
                      傳 None、空字串或 "全部" 表示顯示全部警示。
        include_acked: 是否包含已標記已讀的歷史警示。

    Returns:
        {"unread_count": int, "total_unread_count": int, "managers": [...], "alerts": [...]}
    """
    eis_db.init_db(force_reset=False)
    conn = eis_db.get_connection(readonly=True)
    try:
        # 1. 取得各主管名冊與各自未讀數
        mgr_rows = conn.execute("SELECT * FROM managers ORDER BY id ASC").fetchall()
        unread_by_role_rows = conn.execute(
            """
            SELECT manager_role, COUNT(*) AS cnt
            FROM alert_events
            WHERE acknowledged = 0
            GROUP BY manager_role
            """
        ).fetchall()
        unread_map = {r["manager_role"]: int(r["cnt"]) for r in unread_by_role_rows}

        managers_out: list[dict[str, Any]] = []
        for r in mgr_rows:
            m = dict(r)
            m["unread_count"] = unread_map.get(m["role"], 0)
            managers_out.append(m)

        total_unread = sum(unread_map.values())

        # 2. 依篩選條件查詢警示清單
        conditions: list[str] = []
        params: list[Any] = []
        role_filter = (manager_role or "").strip()
        if role_filter and role_filter not in {"全部", "all", "ALL"}:
            conditions.append(
                "(manager_role = ? OR manager_title LIKE ? OR manager_name = ?)"
            )
            params.extend([role_filter, f"%{role_filter}%", role_filter])

        if not include_acked:
            conditions.append("acknowledged = 0")

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        alert_rows = conn.execute(
            f"""
            SELECT * FROM alert_events
            {where_clause}
            ORDER BY
                acknowledged ASC,
                CASE severity WHEN 'critical' THEN 1 WHEN 'high' THEN 2 ELSE 3 END ASC,
                id DESC
            """,
            tuple(params),
        ).fetchall()

        alerts_out: list[dict[str, Any]] = []
        filtered_unread = 0
        for r in alert_rows:
            a = dict(r)
            a["acknowledged"] = bool(a["acknowledged"])
            if not a["acknowledged"]:
                filtered_unread += 1
            alerts_out.append(a)

        # 若未包含已讀，但角色有指定，需確保 unread_count 正確對應篩選條件
        if not role_filter or role_filter in {"全部", "all", "ALL"}:
            unread_count = total_unread
        else:
            unread_count = filtered_unread
    finally:
        conn.close()

    return {
        "unread_count": unread_count,
        "total_unread_count": total_unread,
        "managers": managers_out,
        "alerts": alerts_out,
    }


def acknowledge_alert(alert_id: int) -> dict[str, Any]:
    """將指定編號的警示標記為已讀（已處理）。"""
    eis_db.init_db(force_reset=False)
    conn = eis_db.get_connection(readonly=False)
    try:
        row = conn.execute("SELECT * FROM alert_events WHERE id = ?", (alert_id,)).fetchone()
        if row is None:
            raise ValueError(f"找不到編號為 {alert_id} 的異常警示。")

        acked_at = _now_iso()
        conn.execute(
            "UPDATE alert_events SET acknowledged = 1, acknowledged_at = ? WHERE id = ?",
            (acked_at, alert_id),
        )
        conn.commit()

        updated = dict(
            conn.execute("SELECT * FROM alert_events WHERE id = ?", (alert_id,)).fetchone()
        )
        updated["acknowledged"] = bool(updated["acknowledged"])
        remaining_unread = int(
            conn.execute("SELECT COUNT(*) FROM alert_events WHERE acknowledged = 0").fetchone()[0]
        )
    finally:
        conn.close()

    return {
        "ok": True,
        "alert_id": alert_id,
        "acknowledged": True,
        "acknowledged_at": acked_at,
        "unread_count": remaining_unread,
        "alert": updated,
    }


def simulate_anomaly(scenario: str = "gpu_overstock") -> dict[str, Any]:
    """模擬 2026 Q4 突發營運異常並立即觸發監控掃描與主管推播。

    支援四種展示情境：
    - gpu_overstock：顯示卡庫存飆升遠超核定上限
    - server_miss：AI 伺服器出貨與營收雙雙低於季度目標
    - mb_stockout：主機板庫存跌破核定安全下限
    - competitor_surge：華碩 ASUS 營收 YoY 強勢飆升超車

    Returns:
        {"scenario": str, "title": str, "description": str, "triggered_alerts": list[dict], "total_active": int}
    """
    if scenario not in SIMULATION_SCENARIOS:
        valid = ", ".join(SIMULATION_SCENARIOS.keys())
        raise ValueError(f"不支援的模擬情境 '{scenario}'，請使用：{valid}")

    eis_db.init_db(force_reset=False)
    conn = eis_db.get_connection(readonly=False)
    try:
        if scenario == "gpu_overstock":
            row = conn.execute(
                """
                SELECT inventory_k, inv_max_k FROM product_quarterly
                WHERE year = 2026 AND quarter = 4 AND product = '顯示卡'
                """
            ).fetchone()
            curr_inv = float(row["inventory_k"]) if row else 305.0
            inv_max = float(row["inv_max_k"]) if row else 275.0
            # 確保每次觸發都會明顯高於上限且數值更新，保證產生新警示推播
            new_inv = round(max(inv_max * 1.42, curr_inv + 55.0), 1)
            conn.execute(
                """
                UPDATE product_quarterly
                SET inventory_k = ?, note = '【模擬異常】通路積壓加劇，顯示卡庫存急劇超出核定上限'
                WHERE year = 2026 AND quarter = 4 AND product = '顯示卡'
                """,
                (new_inv,),
            )

        elif scenario == "server_miss":
            row = conn.execute(
                """
                SELECT shipments_k, target_shipments_k, revenue_bn, target_revenue_bn
                FROM product_quarterly
                WHERE year = 2026 AND quarter = 4 AND product = 'AI伺服器'
                """
            ).fetchone()
            curr_ship = float(row["shipments_k"]) if row else 118.0
            target_ship = float(row["target_shipments_k"]) if row else 115.0
            curr_rev = float(row["revenue_bn"]) if row else 768.0
            target_rev = float(row["target_revenue_bn"]) if row else 750.0
            new_ship = round(min(target_ship * 0.76, max(curr_ship - 10.0, 40.0)), 1)
            new_rev = round(min(target_rev * 0.75, max(curr_rev - 60.0, 260.0)), 2)
            conn.execute(
                """
                UPDATE product_quarterly
                SET shipments_k = ?, revenue_bn = ?,
                    note = '【模擬異常】液冷機櫃關鍵零組件缺料，AI 伺服器出貨與營收顯著落後目標'
                WHERE year = 2026 AND quarter = 4 AND product = 'AI伺服器'
                """,
                (new_ship, new_rev),
            )

        elif scenario == "mb_stockout":
            row = conn.execute(
                """
                SELECT inventory_k, inv_min_k FROM product_quarterly
                WHERE year = 2026 AND quarter = 4 AND product = '主機板'
                """
            ).fetchone()
            curr_inv = float(row["inventory_k"]) if row else 485.0
            inv_min = float(row["inv_min_k"]) if row else 340.0
            new_inv = round(min(inv_min * 0.72, max(curr_inv - 40.0, 80.0)), 1)
            conn.execute(
                """
                UPDATE product_quarterly
                SET inventory_k = ?,
                    note = '【模擬異常】年底 DIY 裝機急單暴增，主機板庫存跌破核定安全下限'
                WHERE year = 2026 AND quarter = 4 AND product = '主機板'
                """,
                (new_inv,),
            )

        elif scenario == "competitor_surge":
            row = conn.execute(
                """
                SELECT revenue_bn, yoy_pct FROM competitor_quarterly
                WHERE year = 2026 AND quarter = 4 AND competitor = '華碩 ASUS'
                """
            ).fetchone()
            curr_yoy = float(row["yoy_pct"]) if row else 14.2
            curr_rev = float(row["revenue_bn"]) if row else 1990.0
            new_yoy = round(max(34.6, curr_yoy + 4.5), 1)
            new_rev = round(max(2345.0, curr_rev + 120.0), 2)
            conn.execute(
                """
                UPDATE competitor_quarterly
                SET revenue_bn = ?, yoy_pct = ?,
                    note = '【模擬異常】華碩 ASUS 大型 AI 伺服器與板卡急單入帳，營收 YoY 顯著超車'
                WHERE year = 2026 AND quarter = 4 AND competitor = '華碩 ASUS'
                """,
                (new_rev, new_yoy),
            )

        conn.commit()
    finally:
        conn.close()

    scan_result = run_monitoring_scan(year=2026, quarter=4, notify_external=False)
    meta = SIMULATION_SCENARIOS[scenario]
    return {
        "scenario": scenario,
        "title": meta["title"],
        "description": meta["description"],
        "triggered_alerts": scan_result["new_alerts"],
        "total_active": scan_result["total_active"],
    }


def reset_demo_data() -> dict[str, Any]:
    """重置資料庫回原始基準種子資料，並重新執行 2026 Q4 基準異常掃描。"""
    eis_db.init_db(force_reset=True)
    scan_result = run_monitoring_scan(year=2026, quarter=4, notify_external=False)
    return {
        "ok": True,
        "message": "已重置為基準營運資料並完成 2026 Q4 基準異常掃描",
        "scanned_period": scan_result["scanned_period"],
        "alerts_count": len(scan_result["new_alerts"]),
        "total_active": scan_result["total_active"],
        "alerts": scan_result["new_alerts"],
    }
