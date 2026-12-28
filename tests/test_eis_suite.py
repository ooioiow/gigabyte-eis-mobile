"""技嘉科技營運情蒐戰情系統（GIGABYTE EIS Mobile-end）全端自動化測試套件。

特性：
- 使用 Python 標準庫 unittest 與 FastAPI TestClient，完全不依賴 GEMINI_API_KEY 或網路即可 100% 通過。
- 涵蓋五大核心層：
  1. eis_db：資料庫初始化、真實 2024/2025 年報營收加總錨定、唯讀 SQL 安全防注入。
  2. monitor：2026 Q4 基準異常掃描與主管分派、異常模擬（gpu_overstock / server_miss）、已讀與重置。
  3. hybrid_rag：HybridEISAgent(use_llm=False) 四輪連貫問答（出貨比較 → 「那營收呢？」上下文追問 → PDF 散熱技術與第 12 頁引用 → 超出範圍拒答）。
  4. report_gen：結構化報告生成與 .docx（以 python-docx 實際解析驗證文字與表格）/ .md 匯出。
  5. server：FastAPI 所有主要 REST API 端點整合驗證。
"""

from __future__ import annotations

import io
import unittest

from docx import Document
from fastapi.testclient import TestClient

import config
import eis_db
import hybrid_rag
import monitor
import report_gen
import server


class TestEISDatabase(unittest.TestCase):
    """1. 測試 eis_db.py 初始化、真實年報財報錨定精度與唯讀查詢安全性。"""

    @classmethod
    def setUpClass(cls) -> None:
        eis_db.init_db(force_reset=True)

    def test_2024_and_2025_revenue_anchor_exact_sum(self) -> None:
        """驗證 2024 / 2025 五大產品線 Q1~Q4 營收加總精確等於年報公告金額。"""
        rows_2024 = eis_db.query_readonly(
            "SELECT ROUND(SUM(revenue_bn), 2) AS total_rev FROM product_quarterly WHERE year = ?",
            (2024,),
        )
        rows_2025 = eis_db.query_readonly(
            "SELECT ROUND(SUM(revenue_bn), 2) AS total_rev FROM product_quarterly WHERE year = ?",
            (2025,),
        )
        self.assertEqual(len(rows_2024), 1)
        self.assertEqual(len(rows_2025), 1)
        self.assertEqual(round(float(rows_2024[0]["total_rev"]), 2), 2651.49)
        self.assertEqual(round(float(rows_2025[0]["total_rev"]), 2), 3369.37)

        # 同步驗證 annual_financials 錨定表紀錄一致
        annual = eis_db.query_readonly(
            "SELECT year, revenue_bn, eps FROM annual_financials ORDER BY year ASC"
        )
        by_year = {int(r["year"]): r for r in annual}
        self.assertEqual(round(float(by_year[2024]["revenue_bn"]), 2), 2651.49)
        self.assertEqual(round(float(by_year[2025]["revenue_bn"]), 2), 3369.37)
        self.assertEqual(round(float(by_year[2025]["eps"]), 2), 18.20)

    def test_query_readonly_allows_select_and_blocks_writes(self) -> None:
        """驗證 query_readonly 允許 SELECT/WITH，且全面阻擋 DROP/DELETE/UPDATE/INSERT。"""
        # 合法 SELECT 與 WITH CTE
        ok_select = eis_db.query_readonly("SELECT COUNT(*) AS cnt FROM product_quarterly")
        self.assertEqual(int(ok_select[0]["cnt"]), 60)

        ok_with = eis_db.query_readonly(
            "WITH cte AS (SELECT product, revenue_bn FROM product_quarterly WHERE year = 2025) "
            "SELECT COUNT(*) AS cnt FROM cte"
        )
        self.assertEqual(int(ok_with[0]["cnt"]), 20)

        # 惡意或非法寫入／DDL／多語句一律 raise ValueError
        dangerous_sqls = [
            "DROP TABLE product_quarterly",
            "DELETE FROM product_quarterly WHERE year = 2024",
            "UPDATE product_quarterly SET revenue_bn = 0 WHERE year = 2025",
            "INSERT INTO managers (name, title, role, scope, email, channel) "
            "VALUES ('x', 'x', 'x', 'x', 'x', 'x')",
            "SELECT * FROM managers; DROP TABLE managers",
            "/* comment */ DELETE FROM alert_events",
            "PRAGMA user_version = 99",
        ]
        for bad_sql in dangerous_sqls:
            with self.subTest(sql=bad_sql):
                with self.assertRaises(ValueError):
                    eis_db.query_readonly(bad_sql)


class TestEISMonitor(unittest.TestCase):
    """2. 測試 monitor.py 基準異常掃描、主管自動路由、異常模擬與重置流程。"""

    def setUp(self) -> None:
        monitor.reset_demo_data()

    @classmethod
    def tearDownClass(cls) -> None:
        monitor.reset_demo_data()

    def test_baseline_2026_q4_scan_and_manager_routing(self) -> None:
        """驗證基準 2026 Q4 掃描抓出預設異常並分派給正確主管。"""
        listed = monitor.list_alerts(include_acked=True)
        alerts = listed["alerts"]
        self.assertGreaterEqual(len(alerts), 3)
        self.assertEqual(listed["unread_count"], len(alerts))

        # 檢查預設異常標的與負責主管路由正確性
        by_target = {(a["target_name"], a["rule_code"]): a for a in alerts}
        self.assertIn(("顯示卡", "INV_OVERSTOCK"), by_target)
        self.assertEqual(by_target[("顯示卡", "INV_OVERSTOCK")]["manager_name"], "林佳穎")

        self.assertIn(("筆記型電腦", "SHIPMENT_MISS"), by_target)
        self.assertEqual(by_target[("筆記型電腦", "SHIPMENT_MISS")]["manager_name"], "張哲維")

        self.assertIn(("筆記型電腦", "REVENUE_MISS"), by_target)
        self.assertEqual(by_target[("筆記型電腦", "REVENUE_MISS")]["manager_name"], "張哲維")

        self.assertIn(("美超微 Supermicro", "COMPETITOR_SURGE"), by_target)
        self.assertEqual(by_target[("美超微 Supermicro", "COMPETITOR_SURGE")]["manager_name"], "黃建宏")

    def test_simulate_anomalies_acknowledge_and_reset(self) -> None:
        """驗證 gpu_overstock 與 server_miss 模擬觸發新警示、已讀確認與資料重置。"""
        # 1) 模擬顯示卡庫存超標
        sim_gpu = monitor.simulate_anomaly("gpu_overstock")
        self.assertEqual(sim_gpu["scenario"], "gpu_overstock")
        self.assertGreaterEqual(len(sim_gpu["triggered_alerts"]), 1)
        self.assertTrue(
            any(
                a["target_name"] == "顯示卡" and a["manager_name"] == "林佳穎"
                for a in sim_gpu["triggered_alerts"]
            )
        )

        # 2) 模擬 AI 伺服器出貨與營收未達標
        sim_srv = monitor.simulate_anomaly("server_miss")
        self.assertEqual(sim_srv["scenario"], "server_miss")
        self.assertGreaterEqual(len(sim_srv["triggered_alerts"]), 1)
        self.assertTrue(
            any(
                a["target_name"] == "AI伺服器" and a["manager_name"] == "陳志豪"
                for a in sim_srv["triggered_alerts"]
            )
        )

        # 3) 驗證 acknowledge_alert 正常降低未讀數
        before_ack = monitor.list_alerts(include_acked=True)
        target_id = sim_srv["triggered_alerts"][0]["id"]
        ack_res = monitor.acknowledge_alert(target_id)
        self.assertTrue(ack_res["ok"])
        self.assertTrue(ack_res["acknowledged"])
        self.assertEqual(ack_res["unread_count"], before_ack["unread_count"] - 1)

        # 4) 驗證 reset_demo_data 恢復基準狀態（無 AI 伺服器未達標異常）
        reset_res = monitor.reset_demo_data()
        self.assertTrue(reset_res["ok"])
        after_reset = monitor.list_alerts(include_acked=True)
        self.assertFalse(
            any(a["target_name"] == "AI伺服器" for a in after_reset["alerts"])
        )
        self.assertGreaterEqual(after_reset["unread_count"], 3)


class TestHybridEISAgent(unittest.TestCase):
    """3. 測試 hybrid_rag.HybridEISAgent(use_llm=False) 多輪追問、PDF 引用與防幻覺。"""

    @classmethod
    def setUpClass(cls) -> None:
        monitor.reset_demo_data()
        cls.agent = hybrid_rag.HybridEISAgent(use_llm=False)

    def _answer(self, question: str) -> str:
        """每題用新的 session，避免前一題影響結果。"""
        sid = f"single_{abs(hash(question))}"
        self.agent.clear_session(sid)
        return self.agent.ask(sid, question)["answer"]

    def test_simulated_numbers_are_labelled_in_answer(self) -> None:
        """用到模擬資料的回答要在內文標示；公開財報數字不可被標成模擬。"""
        for q in (
            "去年第四季 AI 伺服器出貨比前年同期多多少？",
            "技嘉2026年第三季的營收是多少？",
            "2026 Q4 競品營收表現如何？",
        ):
            self.assertIn("模擬資料", self._answer(q), q)
        self.assertNotIn("模擬資料", self._answer("技嘉2025年營收多少？比前一年成長幾成？"))

    def test_competitor_year_question_sums_four_quarters(self) -> None:
        """問全年就回答四季合計，不可只給第四季。"""
        total = eis_db.query_readonly(
            "SELECT ROUND(SUM(revenue_bn), 2) AS rev FROM competitor_quarterly WHERE competitor = ? AND year = 2025",
            ("華碩 ASUS",),
        )[0]["rev"]
        answer = self._answer("華碩2025年的營收是多少？")
        self.assertIn(f"{float(total):,.2f}", answer)
        self.assertIn("全年", answer)

    def test_product_profit_is_not_guessed_from_revenue(self) -> None:
        """沒有各產品獲利時先說找不到，再給有根據的營收排名。"""
        for q in ("技嘉現在最賺錢的產品是啥?", "哪個產品獲利最高？"):
            answer = self._answer(q)
            self.assertTrue(answer.startswith(config.NOT_FOUND), q)
            self.assertIn("營收最高不等於最賺錢", answer)

    def test_topics_missing_from_pdf_are_refused(self) -> None:
        """文件沒談到的主題要拒答，談到的不可誤拒。"""
        for q in ("技嘉的手機賣得好嗎？", "員工餐廳好吃嗎？", "技嘉有做電動車嗎？", "執行長薪水多少？"):
            self.assertEqual(self._answer(q), config.NOT_FOUND, q)
        self.assertIn("12元", self._answer("技嘉今年發多少股利？"))
        self.assertIn("九至十三人", self._answer("董事人數打算怎麼改？"))

    def test_four_turn_conversation_and_anti_hallucination(self) -> None:
        """驗證四輪經典互動：SQL 出貨比較 → 「那營收呢？」追問 → PDF 散熱第 12 頁 → 2027 拒答。"""
        sid = "test_four_turn_session"
        self.agent.clear_session(sid)

        # 第 1 輪：去年第四季 AI 伺服器出貨比前年同期多多少？
        r1 = self.agent.ask(sid, "去年第四季 AI 伺服器出貨比前年同期多多少？", input_mode="voice")
        self.assertEqual(r1["mode"], "demo")
        self.assertEqual(r1["input_mode"], "voice")
        self.assertIn(r1["route"], ("SQL", "HYBRID"))
        # 驗證含正確 2025 Q4 (94.0) vs 2024 Q4 (68.0) 與差額 (26.0 / 38.24%)
        ans1 = r1["answer"]
        self.assertIn("94", ans1)
        self.assertIn("68", ans1)
        self.assertIn("26", ans1)
        self.assertIn("38.24", ans1)

        # 第 2 輪：追問「那營收呢？」
        r2 = self.agent.ask(sid, "那營收呢？", input_mode="text")
        self.assertTrue(r2["context_used"])
        self.assertIn("AI伺服器", r2["resolved_question"])
        self.assertIn("營收", r2["resolved_question"])
        self.assertIn(r2["route"], ("SQL", "HYBRID"))
        # 驗證含正確 2025 Q4 (612.80) vs 2024 Q4 (446.84) 與差額 (165.96 / 37.14%)
        ans2 = r2["answer"]
        self.assertIn("612.80", ans2)
        self.assertIn("446.84", ans2)
        self.assertIn("165.96", ans2)
        self.assertIn("37.14", ans2)

        # 第 3 輪：PDF 技術問題「技嘉的伺服器用什麼方法散熱？」
        r3 = self.agent.ask(sid, "技嘉的伺服器用什麼方法散熱？")
        self.assertEqual(r3["route"], "PDF_RAG")
        ans3 = r3["answer"]
        self.assertTrue(
            ("液體冷卻" in ans3) or ("浸沒式" in ans3),
            f"PDF 回答未包含液體冷卻或浸沒式：{ans3}",
        )
        cited_pages = {c["page"] for c in r3["pdf_citations"]}
        self.assertTrue(
            12 in cited_pages or "第12頁" in ans3 or "第 12 頁" in ans3,
            f"PDF 回答與引用未包含第 12 頁：pages={cited_pages}, ans={ans3}",
        )

        # 第 4 輪：超出範圍問題「技嘉 2027 年營收是多少？」
        r4 = self.agent.ask(sid, "技嘉 2027 年營收是多少？")
        self.assertEqual(r4["route"], "OUT_OF_SCOPE")
        self.assertIn(config.NOT_FOUND, r4["answer"])


class TestReportGenerator(unittest.TestCase):
    """4. 測試 report_gen.py 報告生成與 .docx / .md 匯出完整性。"""

    @classmethod
    def setUpClass(cls) -> None:
        monitor.reset_demo_data()
        cls.agent = hybrid_rag.HybridEISAgent(use_llm=False)

    def test_generate_and_export_docx_and_markdown(self) -> None:
        """驗證可產出結構化報告並成功解析匯出之 .docx（含文字與表格）及 .md。"""
        report = report_gen.generate_report(
            year=2026,
            quarter=4,
            focus="綜合營運與異常診斷",
            agent=self.agent,
        )
        rid = report["report_id"]
        self.assertTrue(rid)
        self.assertIsNotNone(report_gen.get_report(rid))
        self.assertGreaterEqual(len(report["sections"]), 4)
        self.assertGreaterEqual(len(report["kpi_table"]), 5)

        # 驗證 Word (.docx) 位元組流可被 python-docx 完整解析且包含文字與表格
        docx_bytes, docx_mime, docx_name = report_gen.export_report_bytes(rid, fmt="docx")
        self.assertIn("wordprocessingml", docx_mime)
        self.assertTrue(docx_name.endswith(".docx"))
        self.assertGreater(len(docx_bytes), 2000)

        doc = Document(io.BytesIO(docx_bytes))
        all_text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
        self.assertIn("技嘉科技", all_text)
        self.assertIn("2026 Q4", all_text)
        self.assertGreaterEqual(len(doc.tables), 2)

        # 驗證 Markdown (.md) 內容與 UTF-8 解碼
        md_bytes, md_mime, md_name = report_gen.export_report_bytes(rid, fmt="md")
        self.assertIn("text/markdown", md_mime)
        self.assertTrue(md_name.endswith(".md"))
        md_text = md_bytes.decode("utf-8")
        self.assertIn("# 技嘉科技 2026 Q4", md_text)
        self.assertIn("3,369.37", md_text)
        self.assertIn("AI伺服器", md_text)


class TestServerRestAPI(unittest.TestCase):
    """5. 測試 server.py 所有主要 REST API 端點（免金鑰 Demo 模式）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls._prev_agent = server._agent
        monitor.reset_demo_data()
        server._initialized = True
        server._agent = hybrid_rag.HybridEISAgent(use_llm=False)
        cls.client = TestClient(server.app)

    @classmethod
    def tearDownClass(cls) -> None:
        monitor.reset_demo_data()
        server._agent = cls._prev_agent

    def test_all_core_rest_endpoints(self) -> None:
        """端對端驗證健康檢查、儀表板、多輪問答、警示模擬與重置、報告生成與下載。"""
        # 1) GET /api/health
        res_health = self.client.get("/api/health")
        self.assertEqual(res_health.status_code, 200)
        health = res_health.json()
        self.assertEqual(health["status"], "ok")
        self.assertTrue(health["db_ready"])
        self.assertGreater(health["chunks_count"], 0)

        # 2) GET /api/dashboard
        res_dash = self.client.get("/api/dashboard", params={"year": 2026, "quarter": 4})
        self.assertEqual(res_dash.status_code, 200)
        dash = res_dash.json()
        self.assertEqual(dash["period"]["year"], 2026)
        self.assertEqual(dash["period"]["quarter"], 4)
        self.assertEqual(len(dash["products"]), 5)
        self.assertEqual(len(dash["competitors"]), 3)
        self.assertEqual(round(float(dash["annual_anchor"]["2025"]["revenue_bn"]), 2), 3369.37)

        # 3) POST /api/chat（兩輪連貫追問）
        sid = "api_test_session"
        res_c1 = self.client.post(
            "/api/chat",
            json={
                "session_id": sid,
                "message": "去年第四季 AI 伺服器出貨比前年同期多多少？",
                "input_mode": "voice",
            },
        )
        self.assertEqual(res_c1.status_code, 200)
        c1 = res_c1.json()
        self.assertIn(c1["route"], ("SQL", "HYBRID"))
        self.assertIn("26", c1["answer"])

        res_c2 = self.client.post(
            "/api/chat",
            json={"session_id": sid, "message": "那營收呢？", "input_mode": "text"},
        )
        self.assertEqual(res_c2.status_code, 200)
        c2 = res_c2.json()
        self.assertTrue(c2["context_used"])
        self.assertIn("AI伺服器", c2["resolved_question"])
        self.assertIn("165.96", c2["answer"])

        # 4) GET /api/alerts, POST /api/alerts/simulate, POST /api/alerts/reset
        res_alerts = self.client.get("/api/alerts")
        self.assertEqual(res_alerts.status_code, 200)
        alerts_before = res_alerts.json()
        self.assertGreaterEqual(alerts_before["unread_count"], 3)

        res_sim = self.client.post("/api/alerts/simulate", json={"scenario": "gpu_overstock"})
        self.assertEqual(res_sim.status_code, 200)
        sim_data = res_sim.json()
        self.assertEqual(sim_data["scenario"], "gpu_overstock")
        self.assertGreaterEqual(len(sim_data["triggered_alerts"]), 1)

        res_reset = self.client.post("/api/alerts/reset")
        self.assertEqual(res_reset.status_code, 200)
        self.assertTrue(res_reset.json()["ok"])

        # 5) POST /api/reports/generate & GET /api/reports/{id}/download?fmt=docx|md
        res_gen = self.client.post(
            "/api/reports/generate",
            json={
                "year": 2026,
                "quarter": 4,
                "focus": "綜合營運與異常診斷",
                "session_id": sid,
            },
        )
        self.assertEqual(res_gen.status_code, 200)
        rep = res_gen.json()
        rid = rep["report_id"]
        self.assertTrue(rid)

        res_docx = self.client.get(f"/api/reports/{rid}/download", params={"fmt": "docx"})
        self.assertEqual(res_docx.status_code, 200)
        self.assertIn("attachment;", res_docx.headers.get("content-disposition", ""))
        parsed_doc = Document(io.BytesIO(res_docx.content))
        self.assertGreaterEqual(len(parsed_doc.paragraphs), 5)
        self.assertGreaterEqual(len(parsed_doc.tables), 2)

        res_md = self.client.get(f"/api/reports/{rid}/download", params={"fmt": "md"})
        self.assertEqual(res_md.status_code, 200)
        self.assertIn("技嘉科技 2026 Q4", res_md.content.decode("utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
