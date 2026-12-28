"""技嘉科技營運情蒐戰情系統（EIS）— SQLite 資料庫模組。

本模組負責：
1. 建立並初始化 6 張核心營運資料表：
   - annual_financials：真實年度合併財報錨定資料（民國 113/114 年度，對應 2024/2025 年）
   - product_quarterly：五大產品線 2024 Q1 ~ 2026 Q4 季度出貨、營收、市占與庫存上下限
   - competitor_quarterly：三大主要競品 2024 Q1 ~ 2026 Q4 季度營收與 YoY 成長率
   - managers：各事業處與高階主管名冊（供異常監控引擎自動分派推播）
   - alert_rules：異常監控門檻規則定義
   - alert_events：異常監控觸發與主管已讀追蹤紀錄
2. 嚴格保證真實財報錨定數學精度：
   - 2024 Q1~Q4 五大產品線營收加總 == 2651.49 億元
   - 2025 Q1~Q4 五大產品線營收加總 == 3369.37 億元
3. 提供唯讀 SQL 查詢介面（query_readonly）防止任何寫入或 SQL 注入風險。
4. 提供行動端儀表板（get_dashboard_data）與多維度產品比較（get_product_comparison）查詢函式。
"""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

# 五大產品線與三大主要競品常數（供 monitor.py、hybrid_rag.py、前端與測試共用）
PRODUCTS: list[str] = ["AI伺服器", "顯示卡", "主機板", "筆記型電腦", "顯示器"]
COMPETITORS: list[str] = ["華碩 ASUS", "微星 MSI", "美超微 Supermicro"]

# 透明化資料來源免責聲明（真實年報總額錨定 + 模擬內部 EIS 季度明細）
DATA_DISCLAIMER: str = (
    "本系統 2024–2025 年度總營收、毛利、淨利、EPS 與各項財務比率均錨定自技嘉科技民國 115 年"
    "股東常會議事錄（data/report.pdf 第 10 頁）；各季度產品線出貨、營收拆解、庫存水位與競品"
    "對比數據為供系統展示與自動化測試使用之模擬內部 EIS 資料。"
)

# 專案根目錄
PROJECT_ROOT = Path(__file__).resolve().parent

# ==============================================================================
# 1. 真實年度財報錨定資料（來源：data/report.pdf 第 10 頁，民國 113 / 114 年度）
# ==============================================================================
ANNUAL_FINANCIALS_SEED: list[dict[str, Any]] = [
    {
        "year": 2024,
        "revenue_bn": 2651.49,
        "gross_profit_bn": 280.92,
        "net_income_bn": 97.89,
        "eps": 15.03,
        "debt_ratio": 50.51,
        "roe": 23.13,
        "roa": 11.55,
        "net_margin": 4.06,
        "current_ratio": 271.22,
        "quick_ratio": 145.49,
        "source": "技嘉科技民國 115 年股東常會議事錄第 10 頁（113 年度合併財報）",
    },
    {
        "year": 2025,
        "revenue_bn": 3369.37,
        "gross_profit_bn": 351.85,
        "net_income_bn": 121.90,
        "eps": 18.20,
        "debt_ratio": 60.80,
        "roe": 22.85,
        "roa": 10.54,
        "net_margin": 3.94,
        "current_ratio": 170.76,
        "quick_ratio": 93.47,
        "source": "技嘉科技民國 115 年股東常會議事錄第 10 頁（114 年度合併財報）",
    },
]

# ==============================================================================
# 2. 五大產品線季度明細種子資料（2024 Q1 ~ 2026 Q4，共 60 筆）
#    - 2024 全年加總精確等於 2651.49 億元（Q1 551.50 + Q2 639.20 + Q3 704.35 + Q4 756.44）
#    - 2025 全年加總精確等於 3369.37 億元（Q1 728.40 + Q2 812.60 + Q3 879.80 + Q4 948.57）
#    - AI伺服器為最強成長引擎：2025 Q4 出貨 94.0k（vs 2024 Q4 68.0k，+26.0k / +38.24%），
#      營收 612.80 億（vs 2024 Q4 446.84 億，+165.96 億 / +37.14%）
#    - 2026 Q4 預設含兩項產品異常：
#      (1) 顯示卡庫存 305.0k > 核定上限 275.0k
#      (2) 筆記型電腦出貨 118.0k < 目標 145.0k、營收 35.40 億 < 目標 44.00 億
# ==============================================================================
# 欄位順序：
# (year, quarter, product, shipments_k, target_shipments_k, revenue_bn, target_revenue_bn,
#  market_share_pct, inventory_k, inv_min_k, inv_max_k, note)
PRODUCT_QUARTERLY_SEED: list[tuple[Any, ...]] = [
    # --- 2024 Q1 (合計 551.50 億) ---
    (2024, 1, "AI伺服器", 46.5, 45.0, 298.40, 290.00, 11.8, 8.2, 5.0, 14.0, "H100 機櫃穩健放量"),
    (2024, 1, "顯示卡", 820.0, 800.0, 126.80, 125.00, 19.2, 145.0, 100.0, 210.0, "RTX 40 Super 系列首發帶動"),
    (2024, 1, "主機板", 2450.0, 2400.0, 76.50, 75.00, 24.8, 390.0, 280.0, 520.0, "中高階 Z790/B650 需求平穩"),
    (2024, 1, "筆記型電腦", 96.0, 95.0, 28.60, 28.00, 4.1, 21.0, 14.0, 32.0, "AORUS AI 電競筆電新品鋪貨"),
    (2024, 1, "顯示器", 235.0, 230.0, 21.20, 20.50, 6.8, 46.0, 32.0, 68.0, "QD-OLED 電競螢幕導入市場"),
    # --- 2024 Q2 (合計 639.20 億) ---
    (2024, 2, "AI伺服器", 55.8, 54.0, 362.50, 350.00, 12.4, 9.4, 6.0, 15.0, "CSP 與區域雲端客戶訂單加溫"),
    (2024, 2, "顯示卡", 885.0, 870.0, 138.40, 136.00, 19.5, 152.0, 105.0, 215.0, "通路去化順暢，毛利維持高檔"),
    (2024, 2, "主機板", 2610.0, 2550.0, 82.10, 80.00, 25.1, 410.0, 290.0, 540.0, "Computex 新品帶動經銷拉貨"),
    (2024, 2, "筆記型電腦", 108.0, 105.0, 32.40, 32.00, 4.3, 23.5, 15.0, 34.0, "歐洲與東南亞電競需求回升"),
    (2024, 2, "顯示器", 260.0, 255.0, 23.80, 23.00, 7.1, 50.0, 35.0, 72.0, "OLED Care 保護技術獲市場好評"),
    # --- 2024 Q3 (合計 704.35 億) ---
    (2024, 3, "AI伺服器", 62.4, 60.0, 408.60, 395.00, 13.1, 10.2, 6.5, 16.5, "H200 整機櫃與液冷方案開始出貨"),
    (2024, 3, "顯示卡", 940.0, 920.0, 149.25, 146.00, 19.8, 165.0, 110.0, 225.0, "開學季與 3A 遊戲大作帶動換機潮"),
    (2024, 3, "主機板", 2740.0, 2700.0, 86.80, 85.00, 25.4, 430.0, 300.0, 560.0, "X870 新平台上市拉升 ASP"),
    (2024, 3, "筆記型電腦", 115.0, 112.0, 34.50, 34.00, 4.4, 25.0, 16.0, 36.0, "返校促銷順利達成季目標"),
    (2024, 3, "顯示器", 276.0, 270.0, 25.20, 24.50, 7.4, 53.0, 36.0, 75.0, "高更新率電競顯示器出貨創高"),
    # --- 2024 Q4 (合計 756.44 億) ---
    (2024, 4, "AI伺服器", 68.0, 65.0, 446.84, 435.00, 13.6, 11.0, 7.0, 18.0, "年底資料中心資本支出認列高峰"),
    (2024, 4, "顯示卡", 985.0, 960.0, 157.60, 155.00, 20.1, 172.0, 115.0, 235.0, "歐美雙十一與黑五銷售優於預期"),
    (2024, 4, "主機板", 2820.0, 2780.0, 89.40, 88.00, 25.6, 445.0, 310.0, 580.0, "Z890 高階旗艦板卡出貨強勁"),
    (2024, 4, "筆記型電腦", 121.0, 118.0, 36.20, 35.50, 4.5, 26.5, 16.0, 38.0, "年底節慶促銷支撐出貨成長"),
    (2024, 4, "顯示器", 288.0, 280.0, 26.40, 26.00, 7.6, 55.0, 38.0, 78.0, "高階 OLED 產品占比突破三成"),
    # --- 2025 Q1 (合計 728.40 億) ---
    (2025, 1, "AI伺服器", 66.2, 64.0, 435.20, 420.00, 14.2, 11.8, 8.0, 19.0, "GIGAPOD 叢集方案接單能見度高"),
    (2025, 1, "顯示卡", 935.0, 910.0, 148.50, 145.00, 20.4, 168.0, 115.0, 235.0, "RTX 50 旗艦新世代顯卡首發搶購"),
    (2025, 1, "主機板", 2680.0, 2650.0, 84.30, 83.00, 25.8, 420.0, 300.0, 570.0, "AI PC 裝機潮維持穩定出貨"),
    (2025, 1, "筆記型電腦", 116.0, 114.0, 34.80, 34.00, 4.6, 25.0, 16.0, 36.0, "導入 GiMATE AI 助理軟體提升賣點"),
    (2025, 1, "顯示器", 280.0, 275.0, 25.60, 25.00, 7.9, 54.0, 36.0, 76.0, "北美電商通路市占穩步墊高"),
    # --- 2025 Q2 (合計 812.60 億) ---
    (2025, 2, "AI伺服器", 75.8, 73.0, 502.40, 485.00, 14.9, 13.2, 8.5, 21.0, "GB200 NVL72 液冷整機櫃開始放量"),
    (2025, 2, "顯示卡", 995.0, 970.0, 158.90, 155.00, 20.8, 176.0, 120.0, 245.0, "RTX 5070/5080 主流型號放量"),
    (2025, 2, "主機板", 2770.0, 2720.0, 87.60, 86.00, 26.0, 438.0, 310.0, 585.0, "歐洲與亞太 DIY 市場動能強"),
    (2025, 2, "筆記型電腦", 122.0, 120.0, 36.50, 36.00, 4.7, 26.5, 17.0, 38.0, "RTX 50 行動版電競筆電順利量產"),
    (2025, 2, "顯示器", 296.0, 290.0, 27.20, 26.50, 8.2, 58.0, 38.0, 80.0, "4K 240Hz OLED 旗艦機種熱銷"),
    # --- 2025 Q3 (合計 879.80 億) ---
    (2025, 3, "AI伺服器", 83.4, 80.0, 554.60, 540.00, 15.5, 14.5, 9.5, 23.0, "馬來西亞與美國組裝產能加入貢獻"),
    (2025, 3, "顯示卡", 1040.0, 1020.0, 166.80, 164.00, 21.1, 186.0, 125.0, 255.0, "高階風之力與水冷顯卡供不應求"),
    (2025, 3, "主機板", 2870.0, 2840.0, 91.20, 90.00, 26.2, 452.0, 320.0, 600.0, "企業工作站主機板需求同步擴張"),
    (2025, 3, "筆記型電腦", 128.0, 126.0, 38.40, 38.00, 4.8, 28.0, 18.0, 40.0, "返校檔期 AI 創作筆電表現亮眼"),
    (2025, 3, "顯示器", 312.0, 305.0, 28.80, 28.00, 8.5, 60.0, 40.0, 82.0, "全球電競顯示器市占突破 8.5%"),
    # --- 2025 Q4 (合計 948.57 億；2025 全年精確等於 3369.37 億) ---
    (2025, 4, "AI伺服器", 94.0, 90.0, 612.80, 590.00, 16.4, 16.0, 10.0, 25.0, "GB200/GB300 液冷機櫃與 GIGAPOD 爆發成長"),
    (2025, 4, "顯示卡", 1075.0, 1050.0, 172.47, 170.00, 21.4, 192.0, 125.0, 260.0, "年終旺季 RTX 50 全系列出貨創佳績"),
    (2025, 4, "主機板", 2940.0, 2900.0, 93.80, 92.00, 26.5, 465.0, 325.0, 610.0, "高階板卡市占穩居全球前二"),
    (2025, 4, "筆記型電腦", 132.0, 130.0, 39.60, 39.00, 4.9, 29.0, 18.0, 40.0, "年底促銷檔期出貨穩健達標"),
    (2025, 4, "顯示器", 324.0, 315.0, 29.90, 29.50, 8.8, 62.0, 40.0, 84.0, "OLED 全產品線帶動平均單價提升"),
    # --- 2026 Q1 (模擬當年度營運進度：935.40 億) ---
    (2026, 1, "AI伺服器", 96.8, 94.0, 625.00, 610.00, 16.8, 16.8, 10.5, 26.0, "主權 AI 與企業私有雲專案持續交貨"),
    (2026, 1, "顯示卡", 1030.0, 1010.0, 166.20, 163.00, 21.5, 198.0, 125.0, 260.0, "農曆年節後補貨需求穩定"),
    (2026, 1, "主機板", 2860.0, 2820.0, 91.50, 90.00, 26.6, 455.0, 320.0, 605.0, "新一代平台滲透率穩步提升"),
    (2026, 1, "筆記型電腦", 125.0, 122.0, 37.80, 37.00, 4.8, 28.5, 18.0, 40.0, "商務與電競雙線出貨符合預期"),
    (2026, 1, "顯示器", 318.0, 310.0, 29.40, 29.00, 8.9, 61.0, 40.0, 84.0, "新一代雙模電競螢幕開始鋪貨"),
    # --- 2026 Q2 (1012.20 億) ---
    (2026, 2, "AI伺服器", 104.5, 102.0, 678.00, 660.00, 17.2, 17.6, 11.0, 26.5, "GB300 平台量產順利推升單價"),
    (2026, 2, "顯示卡", 1080.0, 1060.0, 174.80, 172.00, 21.7, 214.0, 130.0, 265.0, "中階新品推出帶動通路進貨"),
    (2026, 2, "主機板", 2950.0, 2900.0, 94.60, 93.00, 26.8, 468.0, 330.0, 610.0, "區域經銷拉貨動能健康"),
    (2026, 2, "筆記型電腦", 131.0, 130.0, 39.40, 39.00, 4.8, 31.0, 18.0, 41.0, "面板與記憶體成本微幅上升"),
    (2026, 2, "顯示器", 336.0, 330.0, 31.20, 30.50, 9.1, 63.0, 41.0, 86.0, "電競賽事贊助帶動品牌曝光"),
    # --- 2026 Q3 (1088.60 億) ---
    (2026, 3, "AI伺服器", 112.0, 109.0, 728.50, 710.00, 17.5, 18.8, 11.5, 27.5, "浸沒式液冷與直接液冷方案占比攀升"),
    (2026, 3, "顯示卡", 1110.0, 1090.0, 181.20, 178.00, 21.8, 248.0, 130.0, 270.0, "通路為年底旺季提前拉高備貨"),
    (2026, 3, "主機板", 3020.0, 2980.0, 97.40, 96.00, 27.0, 478.0, 335.0, 615.0, "DIY 升級潮推升出貨表現"),
    (2026, 3, "筆記型電腦", 134.0, 136.0, 40.20, 41.00, 4.6, 35.5, 18.0, 42.0, "歐洲消費市場轉趨保守，略低於原估"),
    (2026, 3, "顯示器", 348.0, 340.0, 32.50, 32.00, 9.3, 65.0, 42.0, 87.0, "商用與電競雙線出貨穩定"),
    # --- 2026 Q4 (預設監控季度：內建 2 項產品異常 + 1 項競品異常，啟動即有真實警示) ---
    (2026, 4, "AI伺服器", 118.0, 115.0, 768.00, 750.00, 17.8, 19.5, 12.0, 28.0, "北美與歐洲 AI 工廠專案如期交付"),
    (2026, 4, "顯示卡", 1120.0, 1100.0, 184.50, 182.00, 21.9, 305.0, 135.0, 275.0, "【異常】歐洲與北美通路備貨過量，期末庫存超出核定上限 10.9%"),
    (2026, 4, "主機板", 3080.0, 3020.0, 99.60, 98.00, 27.1, 485.0, 340.0, 620.0, "高階平台拉貨穩健，庫存處於安全區間"),
    (2026, 4, "筆記型電腦", 118.0, 145.0, 35.40, 44.00, 4.3, 39.0, 18.0, 42.0, "【異常】終端消費疲軟與同業價格戰，出貨與營收達成率均低於 82%"),
    (2026, 4, "顯示器", 358.0, 350.0, 33.80, 33.00, 9.4, 66.0, 42.0, 88.0, "OLED 電競螢幕穩健超標達成"),
]

# ==============================================================================
# 3. 競品季度營收與動態種子資料（2024 Q1 ~ 2026 Q4，共 36 筆）
#    - 2026 Q4 美超微 Supermicro YoY 達 +31.8%，觸發競品超車警示
# ==============================================================================
# (year, quarter, competitor, revenue_bn, yoy_pct, focus_product, note)
COMPETITOR_QUARTERLY_SEED: list[tuple[Any, ...]] = [
    # 2024
    (2024, 1, "華碩 ASUS", 1217.0, 9.2, "AI 筆電 / 顯示卡 / 主機板", "消費性 PC 與電競板卡溫和復甦"),
    (2024, 1, "微星 MSI", 476.0, 8.8, "電競筆電 / 顯示卡 / 主機板", "RTX 40 Super 顯卡帶動板卡成長"),
    (2024, 1, "美超微 Supermicro", 1215.0, 24.5, "AI 伺服器 / 液冷機櫃", "大型雲端 AI 伺服器出貨快速擴張"),
    (2024, 2, "華碩 ASUS", 1449.0, 14.8, "AI 筆電 / 顯示卡 / 伺服器", "Copilot+ PC 與 AI 伺服器雙引擎啟動"),
    (2024, 2, "微星 MSI", 492.0, 10.2, "電競筆電 / 顯示卡", "中階電競筆電與板卡維持穩健"),
    (2024, 2, "美超微 Supermicro", 1368.0, 23.8, "AI 伺服器 / 液冷機櫃", "DLC 直接液冷方案加速搶市"),
    (2024, 3, "華碩 ASUS", 1665.0, 16.5, "AI 筆電 / 伺服器 / 板卡", "旺季效應推升營收創同期新高"),
    (2024, 3, "微星 MSI", 518.0, 11.4, "電競筆電 / 顯示卡 / AIoT", "開學季電競筆電銷售強勁"),
    (2024, 3, "美超微 Supermicro", 1440.0, 21.2, "AI 伺服器 / 液冷機櫃", "受會計稽核議題影響短線接單節奏"),
    (2024, 4, "華碩 ASUS", 1528.0, 15.6, "AI 筆電 / 伺服器 / 板卡", "伺服器營收占比突破雙位數"),
    (2024, 4, "微星 MSI", 510.0, 9.6, "顯示卡 / 主機板 / 電競筆電", "年底節慶促銷支撐板卡出貨"),
    (2024, 4, "美超微 Supermicro", 1395.0, 18.4, "AI 伺服器 / 液冷機櫃", "北美客戶持續消化既有訂單"),
    # 2025
    (2025, 1, "華碩 ASUS", 1368.0, 12.4, "AI 筆電 / 顯示卡 / 伺服器", "RTX 50 系列上市與伺服器放量"),
    (2025, 1, "微星 MSI", 522.0, 9.7, "顯示卡 / 電競筆電 / 主機板", "高階電競顯卡出貨優於預期"),
    (2025, 1, "美超微 Supermicro", 1420.0, 16.9, "AI 伺服器 / 液冷機櫃", "合規整備後重啟 CSP 專案交付"),
    (2025, 2, "華碩 ASUS", 1645.0, 13.5, "AI 伺服器 / 板卡 / AI 筆電", "企業與雲端 AI 伺服器出貨倍增"),
    (2025, 2, "微星 MSI", 548.0, 11.4, "顯示卡 / 主機板 / 伺服器", "跨足 AI 伺服器領域但規模仍小"),
    (2025, 2, "美超微 Supermicro", 1585.0, 15.9, "AI 伺服器 / 液冷機櫃", "GB200 液冷機櫃出貨量爬坡"),
    (2025, 3, "華碩 ASUS", 1882.0, 13.0, "AI 伺服器 / AI 筆電 / 板卡", "歐美與亞太市場同步成長"),
    (2025, 3, "微星 MSI", 576.0, 11.2, "電競筆電 / 顯示卡 / 螢幕", "電競螢幕與筆電產品組合優化"),
    (2025, 3, "美超微 Supermicro", 1710.0, 18.8, "AI 伺服器 / 液冷機櫃", "馬來西亞新廠投產擴大液冷供給"),
    (2025, 4, "華碩 ASUS", 1742.0, 14.0, "AI 伺服器 / 板卡 / 筆電", "旺季伺服器與板卡雙雙成長"),
    (2025, 4, "微星 MSI", 564.0, 10.6, "顯示卡 / 電競筆電 / 主機板", "年終促銷表現平穩"),
    (2025, 4, "美超微 Supermicro", 1690.0, 21.1, "AI 伺服器 / 液冷機櫃", "資料中心大型標案交付加速"),
    # 2026
    (2026, 1, "華碩 ASUS", 1540.0, 12.6, "AI 伺服器 / 板卡 / AI 筆電", "板卡與伺服器維持雙位數成長"),
    (2026, 1, "微星 MSI", 572.0, 9.6, "電競筆電 / 顯示卡 / 主機板", "電競市場競爭加劇，毛利承壓"),
    (2026, 1, "美超微 Supermicro", 1715.0, 20.8, "AI 伺服器 / 液冷機櫃", "持續擴張液冷機櫃市占"),
    (2026, 2, "華碩 ASUS", 1855.0, 12.8, "AI 伺服器 / 板卡 / 筆電", "企業 AI 專案與板卡出貨穩定"),
    (2026, 2, "微星 MSI", 605.0, 10.4, "顯示卡 / 電競筆電 / 螢幕", "積極降價搶攻中階筆電市占"),
    (2026, 2, "美超微 Supermicro", 1920.0, 21.1, "AI 伺服器 / 液冷機櫃", "新一代液冷資料中心大單入帳"),
    (2026, 3, "華碩 ASUS", 2120.0, 12.6, "AI 伺服器 / 筆電 / 板卡", "返校與企業採購動能平穩"),
    (2026, 3, "微星 MSI", 638.0, 10.8, "電競筆電 / 顯示卡 / 螢幕", "歐洲促銷活動推升筆電銷量"),
    (2026, 3, "美超微 Supermicro", 2110.0, 23.4, "AI 伺服器 / 液冷機櫃", "北美大型雲端客戶加速拉貨"),
    # 2026 Q4（美超微 YoY 31.8% 觸發預設競品超車警示）
    (2026, 4, "華碩 ASUS", 1990.0, 14.2, "AI 伺服器 / 板卡 / AI 筆電", "板卡與筆電穩健成長，持續布局 AI 伺服器"),
    (2026, 4, "微星 MSI", 628.0, 11.3, "電競筆電 / 顯示卡 / 主機板", "電競筆電促銷壓縮同業市占"),
    (2026, 4, "美超微 Supermicro", 2227.0, 31.8, "AI 伺服器 / 液冷機櫃", "【異常】接獲北美超大規模雲端液冷大單，YoY 飆升 31.8% 顯著超車"),
]

# ==============================================================================
# 4. 指定通知主管名冊（供異常監控引擎自動路由推播）
# ==============================================================================
MANAGERS_SEED: list[dict[str, Any]] = [
    {
        "name": "陳志豪",
        "title": "伺服器事業處處長",
        "role": "伺服器事業處",
        "scope": "AI伺服器",
        "email": "chihhao.chen@gigabyte-eis.demo",
        "channel": "行動戰情 App Push / Teams",
    },
    {
        "name": "林佳穎",
        "title": "板卡事業處協理",
        "role": "板卡事業處",
        "scope": "顯示卡,主機板",
        "email": "chiaying.lin@gigabyte-eis.demo",
        "channel": "行動戰情 App Push / Teams",
    },
    {
        "name": "張哲維",
        "title": "消費性產品處協理",
        "role": "消費性產品處",
        "scope": "筆記型電腦,顯示器",
        "email": "chewei.chang@gigabyte-eis.demo",
        "channel": "行動戰情 App Push / LINE Notify",
    },
    {
        "name": "黃建宏",
        "title": "營運長暨財務主管",
        "role": "營運長暨財務主管",
        "scope": "競品,全公司",
        "email": "chienhung.huang@gigabyte-eis.demo",
        "channel": "高階主管行動推播 / Webhook",
    },
]

# ==============================================================================
# 5. 異常監控規則設定（對應核定庫存上下限、目標達成率、競品動態）
# ==============================================================================
ALERT_RULES_SEED: list[dict[str, Any]] = [
    {
        "rule_code": "SHIPMENT_MISS",
        "name": "季度出貨量低於目標",
        "metric": "shipment_achievement_pct",
        "operator": "<",
        "threshold": 95.0,
        "severity": "high",
        "description": "產品線季度實際出貨量低於目標 95%（低於 85% 升級為 critical 緊急警示）",
    },
    {
        "rule_code": "REVENUE_MISS",
        "name": "季度營收低於目標",
        "metric": "revenue_achievement_pct",
        "operator": "<",
        "threshold": 95.0,
        "severity": "high",
        "description": "產品線季度實際營收低於目標 95%（低於 85% 升級為 critical 緊急警示）",
    },
    {
        "rule_code": "INV_OVERSTOCK",
        "name": "庫存高於核定上限",
        "metric": "inventory_k",
        "operator": ">",
        "threshold": 100.0,
        "severity": "high",
        "description": "期末庫存超過核定上限 inv_max_k（超出 25% 以上升級為 critical 緊急警示）",
    },
    {
        "rule_code": "INV_STOCKOUT",
        "name": "庫存低於核定下限",
        "metric": "inventory_k",
        "operator": "<",
        "threshold": 100.0,
        "severity": "high",
        "description": "期末庫存跌破核定安全下限 inv_min_k（低於下限 80% 升級為 critical 缺貨風險）",
    },
    {
        "rule_code": "COMPETITOR_SURGE",
        "name": "競品營收 YoY 顯著超車",
        "metric": "yoy_pct",
        "operator": ">=",
        "threshold": 25.0,
        "severity": "high",
        "description": "主要競品單季營收年增率達 25% 以上（達 32% 以上升級為 critical 競爭威脅）",
    },
]

# 唯讀 SQL 安全檢查正則（禁止任何寫入、DDL、附加資料庫與交易控制語句）
_FORBIDDEN_SQL_PATTERN = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|"
    r"ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|COMMIT|ROLLBACK|BEGIN|SAVEPOINT|RELEASE"
    r")\b",
    re.IGNORECASE,
)


def _is_dir_writable(directory: Path) -> bool:
    """檢查指定目錄是否可建立且可寫入（用於偵測 Vercel 等唯讀 Serverless 環境）。"""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".eis_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def get_db_path() -> str:
    """回傳 SQLite 資料庫檔案的絕對路徑。

    優先順序：
    1. 若環境變數 EIS_DB_PATH 有設定，直接使用該路徑。
    2. 若為 Vercel Serverless 環境（VERCEL=1）或專案 data/ 目錄無法寫入，
       自動切換至 /tmp/eis.db（Windows 則為系統暫存目錄下的 eis.db）。
    3. 預設使用專案目錄下的 data/eis.db。
    """
    custom_path = os.environ.get("EIS_DB_PATH", "").strip()
    if custom_path:
        return str(Path(custom_path).resolve())

    # Vercel 等雲端 Serverless 檔案系統多為唯讀，直接改用 /tmp/eis.db
    if os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        return "/tmp/eis.db" if os.name != "nt" else str(Path(tempfile.gettempdir()) / "eis.db")

    preferred_dir = PROJECT_ROOT / "data"
    if _is_dir_writable(preferred_dir):
        return str((preferred_dir / "eis.db").resolve())

    # 若 data/ 為唯讀，優雅退回暫存目錄
    fallback = "/tmp/eis.db" if os.name != "nt" else str(Path(tempfile.gettempdir()) / "eis.db")
    return fallback


def get_connection(readonly: bool = False) -> sqlite3.Connection:
    """建立並回傳 SQLite 連線，設定 Row factory 方便轉成 dict。"""
    db_path = get_db_path()
    if readonly:
        # 使用 SQLite URI mode=ro 加上 PRAGMA query_only 雙重唯讀保護
        uri = f"{Path(db_path).resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.execute("PRAGMA query_only = ON;")
    else:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA foreign_keys = ON;")
    conn.row_factory = sqlite3.Row
    return conn


def _create_schema(conn: sqlite3.Connection) -> None:
    """建立系統所需的 6 張核心資料表與索引。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS annual_financials (
            year INTEGER PRIMARY KEY,
            revenue_bn REAL NOT NULL,
            gross_profit_bn REAL NOT NULL,
            net_income_bn REAL NOT NULL,
            eps REAL NOT NULL,
            debt_ratio REAL NOT NULL,
            roe REAL NOT NULL,
            roa REAL NOT NULL,
            net_margin REAL NOT NULL,
            current_ratio REAL NOT NULL,
            quick_ratio REAL NOT NULL,
            source TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS product_quarterly (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year INTEGER NOT NULL,
            quarter INTEGER NOT NULL,
            product TEXT NOT NULL,
            shipments_k REAL NOT NULL,
            target_shipments_k REAL NOT NULL,
            revenue_bn REAL NOT NULL,
            target_revenue_bn REAL NOT NULL,
            market_share_pct REAL NOT NULL,
            inventory_k REAL NOT NULL,
            inv_min_k REAL NOT NULL,
            inv_max_k REAL NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            UNIQUE(year, quarter, product)
        );

        CREATE TABLE IF NOT EXISTS competitor_quarterly (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year INTEGER NOT NULL,
            quarter INTEGER NOT NULL,
            competitor TEXT NOT NULL,
            revenue_bn REAL NOT NULL,
            yoy_pct REAL NOT NULL,
            focus_product TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            UNIQUE(year, quarter, competitor)
        );

        CREATE TABLE IF NOT EXISTS managers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            title TEXT NOT NULL,
            role TEXT NOT NULL UNIQUE,
            scope TEXT NOT NULL,
            email TEXT NOT NULL,
            channel TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS alert_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule_code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            metric TEXT NOT NULL,
            operator TEXT NOT NULL,
            threshold REAL NOT NULL,
            severity TEXT NOT NULL,
            description TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS alert_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dedup_key TEXT NOT NULL UNIQUE,
            year INTEGER NOT NULL,
            quarter INTEGER NOT NULL,
            rule_code TEXT NOT NULL,
            severity TEXT NOT NULL,
            category TEXT NOT NULL,
            target_name TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            metric_label TEXT NOT NULL,
            actual_value REAL NOT NULL,
            threshold_value REAL NOT NULL,
            threshold_label TEXT NOT NULL,
            manager_id INTEGER NOT NULL,
            manager_name TEXT NOT NULL,
            manager_title TEXT NOT NULL,
            manager_role TEXT NOT NULL,
            push_status TEXT NOT NULL,
            acknowledged INTEGER NOT NULL DEFAULT 0,
            acknowledged_at TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (manager_id) REFERENCES managers(id)
        );

        CREATE INDEX IF NOT EXISTS idx_pq_period ON product_quarterly(year, quarter);
        CREATE INDEX IF NOT EXISTS idx_pq_product ON product_quarterly(product, year, quarter);
        CREATE INDEX IF NOT EXISTS idx_cq_period ON competitor_quarterly(year, quarter);
        CREATE INDEX IF NOT EXISTS idx_alerts_ack ON alert_events(acknowledged, manager_role);
        """
    )


def init_db(force_reset: bool = False) -> str:
    """初始化資料庫並寫入種子資料。

    Args:
        force_reset: 若為 True，會清空所有既有資料表並重新寫入乾淨基準資料。
                     若為 False（預設），僅在資料表為空時寫入種子資料（可安全重複呼叫）。

    Returns:
        資料庫檔案的完整路徑字串。
    """
    db_path = get_db_path()
    conn = get_connection(readonly=False)
    try:
        if force_reset:
            conn.executescript(
                """
                DROP TABLE IF EXISTS alert_events;
                DROP TABLE IF EXISTS alert_rules;
                DROP TABLE IF EXISTS managers;
                DROP TABLE IF EXISTS competitor_quarterly;
                DROP TABLE IF EXISTS product_quarterly;
                DROP TABLE IF EXISTS annual_financials;
                """
            )

        _create_schema(conn)

        # 僅在資料表為空時塞入種子資料，確保一般啟動具冪等性
        if conn.execute("SELECT COUNT(*) FROM annual_financials").fetchone()[0] == 0:
            conn.executemany(
                """
                INSERT INTO annual_financials (
                    year, revenue_bn, gross_profit_bn, net_income_bn, eps,
                    debt_ratio, roe, roa, net_margin, current_ratio, quick_ratio, source
                ) VALUES (
                    :year, :revenue_bn, :gross_profit_bn, :net_income_bn, :eps,
                    :debt_ratio, :roe, :roa, :net_margin, :current_ratio, :quick_ratio, :source
                )
                """,
                ANNUAL_FINANCIALS_SEED,
            )

        if conn.execute("SELECT COUNT(*) FROM product_quarterly").fetchone()[0] == 0:
            conn.executemany(
                """
                INSERT INTO product_quarterly (
                    year, quarter, product, shipments_k, target_shipments_k,
                    revenue_bn, target_revenue_bn, market_share_pct,
                    inventory_k, inv_min_k, inv_max_k, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                PRODUCT_QUARTERLY_SEED,
            )

        if conn.execute("SELECT COUNT(*) FROM competitor_quarterly").fetchone()[0] == 0:
            conn.executemany(
                """
                INSERT INTO competitor_quarterly (
                    year, quarter, competitor, revenue_bn, yoy_pct, focus_product, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                COMPETITOR_QUARTERLY_SEED,
            )

        if conn.execute("SELECT COUNT(*) FROM managers").fetchone()[0] == 0:
            conn.executemany(
                """
                INSERT INTO managers (name, title, role, scope, email, channel)
                VALUES (:name, :title, :role, :scope, :email, :channel)
                """,
                MANAGERS_SEED,
            )

        if conn.execute("SELECT COUNT(*) FROM alert_rules").fetchone()[0] == 0:
            conn.executemany(
                """
                INSERT INTO alert_rules (
                    rule_code, name, metric, operator, threshold, severity, description
                ) VALUES (
                    :rule_code, :name, :metric, :operator, :threshold, :severity, :description
                )
                """,
                ALERT_RULES_SEED,
            )

        conn.commit()
    finally:
        conn.close()

    return db_path


def _strip_sql_comments(sql: str) -> str:
    """移除 SQL 單行（--）與多行（/* */）註解，避免攻擊者利用註解繞過關鍵字檢查。"""
    without_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    without_line = re.sub(r"--[^\n]*", " ", without_block)
    return without_line.strip()


def query_readonly(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    """執行嚴格唯讀的 SQL 查詢（僅允許單一 SELECT 或 WITH 查詢）。

    安全防護機制：
    1. 剝除 SQL 註解並檢查不得為空。
    2. 禁止分號多語句（允許結尾單一分號，其餘一律阻擋）。
    3. 開頭必須是 SELECT 或 WITH。
    4. 禁止出現任何寫入/DDL/PRAGMA 關鍵字（DROP, DELETE, UPDATE, INSERT 等）。
    5. SQLite 連線層額外啟用 mode=ro 與 PRAGMA query_only = ON 雙重保險。

    Raises:
        ValueError: 若 SQL 違反唯讀規則時立即拋出例外。
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("SQL 查詢字串不可為空。")

    cleaned = _strip_sql_comments(sql)
    if not cleaned:
        raise ValueError("SQL 查詢不可僅包含註解。")

    # 允許最尾端單一分號，但禁止多語句堆疊（如 SELECT 1; DROP TABLE ...）
    no_trailing_semi = cleaned[:-1].strip() if cleaned.endswith(";") else cleaned
    if ";" in no_trailing_semi:
        raise ValueError("唯讀查詢禁止執行多條 SQL 語句。")

    # 必須以 SELECT 或 WITH 開頭
    if not re.match(r"^(SELECT|WITH)\b", no_trailing_semi, flags=re.IGNORECASE):
        raise ValueError("唯讀查詢僅允許 SELECT 或 WITH 語句。")

    # 檢查是否夾帶寫入、刪除或結構修改關鍵字（包含 CTE 內的寫入嘗試）
    forbidden_match = _FORBIDDEN_SQL_PATTERN.search(no_trailing_semi)
    if forbidden_match:
        raise ValueError(f"唯讀查詢禁止使用關鍵字：{forbidden_match.group(1).upper()}")

    # 確保資料庫已初始化
    db_path = get_db_path()
    if not Path(db_path).exists():
        init_db(force_reset=False)

    conn = get_connection(readonly=True)
    try:
        cursor = conn.execute(no_trailing_semi, params)
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def _safe_pct(numerator: float, denominator: float) -> float | None:
    """安全計算百分比（四捨五入至小數點後兩位），分母為 0 時回傳 None。"""
    if not denominator:
        return None
    return round((numerator / denominator) * 100.0, 2)


def _classify_inventory(inventory_k: float, inv_min_k: float, inv_max_k: float) -> tuple[str, str]:
    """依據核定庫存上下限判斷庫存健康狀態。"""
    if inventory_k > inv_max_k:
        return "overstock", "超標警示"
    if inventory_k < inv_min_k:
        return "stockout", "低水位警示"
    return "normal", "正常"


def get_dashboard_data(year: int = 2026, quarter: int = 4) -> dict[str, Any]:
    """彙整指定季度的行動端戰情室儀表板資料（格式完全可 JSON 序列化）。

    回傳欄位：
    - period：目前查詢期別資訊
    - available_periods：所有可切換季度（2024 Q1 ~ 2026 Q4）
    - data_disclaimer：真實財報錨定與模擬明細之透明聲明
    - annual_anchor：2024 vs 2025 真實年報財務錨定與 YoY
    - kpis：當季四大核心 KPI 摘要（總營收與 YoY、總出貨與達成率、平均市占、庫存異常數）
    - products：五大產品線當季明細、目標達成率、庫存健康狀態與 YoY
    - trend：2024 Q1 ~ 2026 Q4 全期營收與出貨趨勢序列
    - competitors：當季三大競品營收、YoY 與超車警示標記
    """
    init_db(force_reset=False)

    # 1. 可用季度列表
    period_rows = query_readonly(
        """
        SELECT DISTINCT year, quarter
        FROM product_quarterly
        ORDER BY year ASC, quarter ASC
        """
    )
    available_periods = [
        {"year": int(r["year"]), "quarter": int(r["quarter"]), "label": f"{r['year']} Q{r['quarter']}"}
        for r in period_rows
    ]

    # 若傳入期別無資料，自動導回最後一期
    valid_pairs = {(p["year"], p["quarter"]) for p in available_periods}
    if (year, quarter) not in valid_pairs and available_periods:
        year = available_periods[-1]["year"]
        quarter = available_periods[-1]["quarter"]

    # 2. 真實年度財報錨定
    annual_rows = query_readonly("SELECT * FROM annual_financials ORDER BY year ASC")
    annual_by_year = {str(r["year"]): r for r in annual_rows}
    y2024 = annual_by_year.get("2024")
    y2025 = annual_by_year.get("2025")
    annual_yoy: dict[str, float | None] = {}
    if y2024 and y2025:
        annual_yoy = {
            "revenue_pct": _safe_pct(y2025["revenue_bn"] - y2024["revenue_bn"], y2024["revenue_bn"]),
            "gross_profit_pct": _safe_pct(
                y2025["gross_profit_bn"] - y2024["gross_profit_bn"], y2024["gross_profit_bn"]
            ),
            "net_income_pct": _safe_pct(
                y2025["net_income_bn"] - y2024["net_income_bn"], y2024["net_income_bn"]
            ),
            "eps_diff": round(y2025["eps"] - y2024["eps"], 2),
        }

    annual_anchor = {
        "source": "技嘉科技民國 115 年股東常會議事錄第 10 頁（114／113 年度合併財報）",
        "unit_revenue": "新台幣億元",
        "2024": y2024,
        "2025": y2025,
        "yoy": annual_yoy,
        "records": annual_rows,
    }

    # 3. 當季與去年同期產品明細
    curr_products = query_readonly(
        """
        SELECT * FROM product_quarterly
        WHERE year = ? AND quarter = ?
        ORDER BY id ASC
        """,
        (year, quarter),
    )
    prev_products_rows = query_readonly(
        """
        SELECT * FROM product_quarterly
        WHERE year = ? AND quarter = ?
        """,
        (year - 1, quarter),
    )
    prev_map = {r["product"]: r for r in prev_products_rows}

    products_out: list[dict[str, Any]] = []
    inv_anomaly_count = 0
    for row in curr_products:
        inv_status, inv_label = _classify_inventory(
            row["inventory_k"], row["inv_min_k"], row["inv_max_k"]
        )
        if inv_status != "normal":
            inv_anomaly_count += 1

        prev = prev_map.get(row["product"])
        yoy_rev_pct = (
            _safe_pct(row["revenue_bn"] - prev["revenue_bn"], prev["revenue_bn"]) if prev else None
        )
        yoy_ship_pct = (
            _safe_pct(row["shipments_k"] - prev["shipments_k"], prev["shipments_k"])
            if prev
            else None
        )

        # 計算庫存在核定上下限區間中的視覺百分比（供前端庫存健康條使用）
        span = max(row["inv_max_k"] - row["inv_min_k"], 1.0)
        inv_position_pct = round(((row["inventory_k"] - row["inv_min_k"]) / span) * 100.0, 1)

        products_out.append(
            {
                "product": row["product"],
                "shipments_k": round(float(row["shipments_k"]), 2),
                "target_shipments_k": round(float(row["target_shipments_k"]), 2),
                "shipment_achievement_pct": _safe_pct(
                    row["shipments_k"], row["target_shipments_k"]
                ),
                "revenue_bn": round(float(row["revenue_bn"]), 2),
                "target_revenue_bn": round(float(row["target_revenue_bn"]), 2),
                "revenue_achievement_pct": _safe_pct(row["revenue_bn"], row["target_revenue_bn"]),
                "market_share_pct": round(float(row["market_share_pct"]), 2),
                "inventory_k": round(float(row["inventory_k"]), 2),
                "inv_min_k": round(float(row["inv_min_k"]), 2),
                "inv_max_k": round(float(row["inv_max_k"]), 2),
                "inventory_status": inv_status,
                "inventory_status_label": inv_label,
                "inventory_position_pct": inv_position_pct,
                "yoy_revenue_pct": yoy_rev_pct,
                "yoy_shipments_pct": yoy_ship_pct,
                "note": row["note"],
            }
        )

    # 4. KPI 彙總指標
    total_rev = round(sum(p["revenue_bn"] for p in products_out), 2)
    target_rev = round(sum(p["target_revenue_bn"] for p in products_out), 2)
    total_ship = round(sum(p["shipments_k"] for p in products_out), 2)
    target_ship = round(sum(p["target_shipments_k"] for p in products_out), 2)
    avg_share = (
        round(sum(p["market_share_pct"] for p in products_out) / len(products_out), 2)
        if products_out
        else 0.0
    )

    prev_total_rev = round(sum(r["revenue_bn"] for r in prev_products_rows), 2) if prev_products_rows else 0.0
    rev_yoy_pct = (
        _safe_pct(total_rev - prev_total_rev, prev_total_rev) if prev_total_rev > 0 else None
    )

    active_alerts_row = query_readonly(
        "SELECT COUNT(*) AS cnt FROM alert_events WHERE acknowledged = 0"
    )
    active_alerts_count = int(active_alerts_row[0]["cnt"]) if active_alerts_row else 0

    kpis = {
        "total_revenue_bn": total_rev,
        "target_revenue_bn": target_rev,
        "revenue_achievement_pct": _safe_pct(total_rev, target_rev),
        "revenue_yoy_pct": rev_yoy_pct,
        "total_shipments_k": total_ship,
        "target_shipments_k": target_ship,
        "shipment_achievement_pct": _safe_pct(total_ship, target_ship),
        "avg_market_share_pct": avg_share,
        "inventory_anomalies_count": inv_anomaly_count,
        "active_alerts_count": active_alerts_count,
    }

    # 5. 全期趨勢折線圖資料（2024 Q1 ~ 2026 Q4）
    trend_rows = query_readonly(
        """
        SELECT
            year,
            quarter,
            ROUND(SUM(revenue_bn), 2) AS total_revenue_bn,
            ROUND(SUM(target_revenue_bn), 2) AS target_revenue_bn,
            ROUND(SUM(shipments_k), 2) AS total_shipments_k,
            ROUND(SUM(CASE WHEN product = 'AI伺服器' THEN revenue_bn ELSE 0 END), 2) AS ai_server_revenue_bn,
            ROUND(SUM(CASE WHEN product = '顯示卡' THEN revenue_bn ELSE 0 END), 2) AS gpu_revenue_bn
        FROM product_quarterly
        GROUP BY year, quarter
        ORDER BY year ASC, quarter ASC
        """
    )
    trend = [
        {
            "year": int(r["year"]),
            "quarter": int(r["quarter"]),
            "label": f"{r['year']} Q{r['quarter']}",
            "total_revenue_bn": float(r["total_revenue_bn"]),
            "target_revenue_bn": float(r["target_revenue_bn"]),
            "total_shipments_k": float(r["total_shipments_k"]),
            "ai_server_revenue_bn": float(r["ai_server_revenue_bn"]),
            "gpu_revenue_bn": float(r["gpu_revenue_bn"]),
        }
        for r in trend_rows
    ]

    # 6. 當季競品對比
    comp_rows = query_readonly(
        """
        SELECT competitor, revenue_bn, yoy_pct, focus_product, note
        FROM competitor_quarterly
        WHERE year = ? AND quarter = ?
        ORDER BY revenue_bn DESC
        """,
        (year, quarter),
    )
    competitors_out = [
        {
            "competitor": r["competitor"],
            "revenue_bn": round(float(r["revenue_bn"]), 2),
            "yoy_pct": round(float(r["yoy_pct"]), 2),
            "focus_product": r["focus_product"],
            "note": r["note"],
            "is_surge": float(r["yoy_pct"]) >= 25.0,
        }
        for r in comp_rows
    ]

    return {
        "period": {"year": year, "quarter": quarter, "label": f"{year} Q{quarter}"},
        "available_periods": available_periods,
        "data_disclaimer": DATA_DISCLAIMER,
        "annual_anchor": annual_anchor,
        "kpis": kpis,
        "products": products_out,
        "trend": trend,
        "competitors": competitors_out,
    }


def _aggregate_period(
    product: str | None, year: int, quarter: int | None
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """內部共用輔助函式：彙整單一產品線或全產品線於指定年/季的各項指標。"""
    conditions = ["year = ?"]
    params: list[Any] = [year]
    if quarter is not None:
        conditions.append("quarter = ?")
        params.append(quarter)
    if product is not None:
        conditions.append("product = ?")
        params.append(product)

    sql = f"""
        SELECT year, quarter, product, shipments_k, target_shipments_k,
               revenue_bn, target_revenue_bn, market_share_pct,
               inventory_k, inv_min_k, inv_max_k, note
        FROM product_quarterly
        WHERE {' AND '.join(conditions)}
        ORDER BY quarter ASC, id ASC
    """
    rows = query_readonly(sql, tuple(params))
    if not rows:
        return None, []

    shipments_k = round(sum(float(r["shipments_k"]) for r in rows), 2)
    target_shipments_k = round(sum(float(r["target_shipments_k"]) for r in rows), 2)
    revenue_bn = round(sum(float(r["revenue_bn"]) for r in rows), 2)
    target_revenue_bn = round(sum(float(r["target_revenue_bn"]) for r in rows), 2)
    avg_share = round(sum(float(r["market_share_pct"]) for r in rows) / len(rows), 2)

    # 若為單季則直接使用期末庫存；若為全年則取最後一季的期末庫存總和
    latest_q = max(int(r["quarter"]) for r in rows)
    latest_rows = [r for r in rows if int(r["quarter"]) == latest_q]
    inventory_k = round(sum(float(r["inventory_k"]) for r in latest_rows), 2)
    inv_min_k = round(sum(float(r["inv_min_k"]) for r in latest_rows), 2)
    inv_max_k = round(sum(float(r["inv_max_k"]) for r in latest_rows), 2)
    inv_status, inv_label = _classify_inventory(inventory_k, inv_min_k, inv_max_k)

    summary = {
        "shipments_k": shipments_k,
        "target_shipments_k": target_shipments_k,
        "shipment_achievement_pct": _safe_pct(shipments_k, target_shipments_k),
        "revenue_bn": revenue_bn,
        "target_revenue_bn": target_revenue_bn,
        "revenue_achievement_pct": _safe_pct(revenue_bn, target_revenue_bn),
        "market_share_pct": avg_share,
        "inventory_k": inventory_k,
        "inv_min_k": inv_min_k,
        "inv_max_k": inv_max_k,
        "inventory_status": inv_status,
        "inventory_status_label": inv_label,
    }
    return summary, rows


def get_product_comparison(
    product: str | None,
    year: int,
    quarter: int | None = None,
    compare_year: int | None = None,
) -> dict[str, Any]:
    """比較單一產品線或全產品線在不同年度同期之出貨、營收、市占與庫存。

    專為 Hybrid RAG 多輪追問設計，例如：
    - 「去年第四季 AI 伺服器出貨比前年同期多多少？」
      -> get_product_comparison("AI伺服器", 2025, 4, 2024)
    - 「那營收呢？」
      -> 沿用同一查詢結構讀取 diff["revenue_bn"] 與 diff["revenue_yoy_pct"]

    Args:
        product: 產品名稱（如 "AI伺服器"），傳 None 表示彙總五大產品線。
        year: 主要查詢年份（如 2025）。
        quarter: 季度（1~4），傳 None 表示全年加總。
        compare_year: 比較基準年份（如 2024），傳 None 時自動嘗試比對 year - 1。

    Returns:
        包含 current、previous、diff 與明細 breakdown 的結構化字典。
    """
    init_db(force_reset=False)

    current_summary, current_rows = _aggregate_period(product, year, quarter)

    # 若未指定 compare_year，自動嘗試查詢前一年同期以利 YoY 比較
    eff_compare_year = compare_year if compare_year is not None else (year - 1)
    previous_summary, previous_rows = _aggregate_period(product, eff_compare_year, quarter)
    if previous_summary is None and compare_year is None:
        eff_compare_year = None

    diff: dict[str, float | None] | None = None
    if current_summary is not None and previous_summary is not None:
        ship_diff = round(current_summary["shipments_k"] - previous_summary["shipments_k"], 2)
        rev_diff = round(current_summary["revenue_bn"] - previous_summary["revenue_bn"], 2)
        share_diff = round(
            current_summary["market_share_pct"] - previous_summary["market_share_pct"], 2
        )
        diff = {
            "shipments_k": ship_diff,
            "shipments_yoy_pct": _safe_pct(ship_diff, previous_summary["shipments_k"]),
            "revenue_bn": rev_diff,
            "revenue_yoy_pct": _safe_pct(rev_diff, previous_summary["revenue_bn"]),
            "market_share_diff_pt": share_diff,
        }

    period_label = f"{year} Q{quarter}" if quarter is not None else f"{year} 全年"
    compare_label = (
        (f"{eff_compare_year} Q{quarter}" if quarter is not None else f"{eff_compare_year} 全年")
        if eff_compare_year is not None
        else None
    )

    return {
        "product": product if product is not None else "全產品線",
        "year": year,
        "quarter": quarter,
        "period_label": period_label,
        "compare_year": eff_compare_year,
        "compare_label": compare_label,
        "found": current_summary is not None,
        "current": current_summary,
        "previous": previous_summary,
        "diff": diff,
        "breakdown": current_rows,
        "previous_breakdown": previous_rows,
    }
