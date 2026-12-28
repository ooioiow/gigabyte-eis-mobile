# GIGABYTE 營運情蒐戰情系統（Mobile-end EIS）

> **專案定位**：為技嘉科技「**營運情蒐戰情系統（Mobile-end）**」打造之行動端高階主管資訊系統（Executive Information System, EIS），整合 **SQL 結構化精算引擎**、**PDF 財報混合檢索（Hybrid RAG）**、**多輪上下文語音問答（含語音辨識確認）**、**自動異常監控與指定主管推播**，以及 **一鍵營運建議報告生成（Word `.docx` / Markdown `.md` / PDF 列印）**。  
> **線上公開試玩（免登入、手機直接開）**：**https://gigabyte-eis-mobile.vercel.app**  
> **開箱即用**：支援 **Gemini API 模式** 與 **免金鑰 Demo 降級模式**，無須設定任何 API Key 即可在本機或雲端完整體驗所有功能與通過全套自動化測試。  
> 📖 延伸閱讀：[從頭到尾做了什麼（PROJECT_STORY.md）](PROJECT_STORY.md) ｜ [白話技術原理手冊（GUIDE.md）](GUIDE.md)

---

## 📱 手機端實機畫面預覽（390×844 Mobile-first PWA）

| 1. 行動化戰情儀表板 | 2. 語音辨識確認卡片 | 3. 多輪追問與 SQL 精算 | 4. 異常監控與主管推播 | 5. 建議報告與 Word 匯出 |
| :---: | :---: | :---: | :---: | :---: |
| ![戰情儀表板](docs/screenshots/tab1_dashboard.png) | ![語音辨識確認](docs/screenshots/tab2_voice_confirm.png) | ![多輪上下文追問](docs/screenshots/tab2_chat.png) | ![異常監控推播](docs/screenshots/tab3_alerts.png) | ![建議報告匯出](docs/screenshots/tab4_report.png) |

---

## 🎯 職缺需求 100% 功能對照表

本專案逐項對應技嘉科技「營運情蒐戰情系統（Mobile-end）」書面審查重點與核心場景：

| 職缺核心關鍵字 / 審查重點 | 本系統實作功能 | 對應檔案 |
| :--- | :--- | :--- |
| **行動端戰情介面（Mobile-end / PWA）** | Mobile-first 響應式介面（390px 單手操作零橫向捲軸，桌機自動置中模擬手機視框），支援 PWA `manifest.json` 安裝至手機主畫面、深色戰情室主題與 GIGABYTE 品牌橘視覺系統 | `static/index.html`, `static/styles.css`, `static/app.js`, `static/manifest.json` |
| **語音／文字互動查詢（含語音辨識確認）** | 整合瀏覽器 Web Speech API（`zh-TW`）與「模擬語音」測試模式；**語音辨識結束後強制彈出確認卡片**，提供文字編修、「確認送出 / 重錄 / 取消」，杜絕誤辨識直接觸發錯誤決策查詢 | `static/app.js`, `static/index.html`, `server.py` |
| **多輪對話與上下文追問** | Session 記憶機制保存結構化槽位（產品、年度、季度、對照年度、指標、競品），精準支援經典追問流：`「去年第四季 AI 伺服器出貨比前年同期多多少？」` → `「那營收呢？」` → `「那庫存安全嗎？」`，並明確顯示上下文還原結果 | `hybrid_rag.py` (`HybridEISAgent`) |
| **營運數據查詢與精準統計（SQL 精算）** | 建置 SQLite EIS 戰情資料庫（涵蓋 2024 Q1–2026 Q4 五大產品線出貨、營收、市占率、核定庫存上下限、目標達成率與三大競品對比），**所有算術由 SQL + Python 精算，禁止 LLM 瞎算**；唯讀查詢層阻擋任何 DDL/DML 注入 | `eis_db.py`, `hybrid_rag.py` |
| **財報／年報文件檢索（PDF RAG）** | 沿用並無縫整合既有 PDF RAG 引擎：主題切段 + BM25 關鍵字 + Gemini 語意向量 + RRF 排序合併 + 口語轉財報術語 AI 改寫 + `[第N頁]` 頁碼溯源與防幻覺拒答機制 | `rag.py`, `config.py`, `hybrid_rag.py` |
| **視覺化戰情儀表板** | 支援 2024 Q1–2026 Q4 跨季切換、4 大 KPI 指標卡、五大產品線營收 vs 目標圖、季度趨勢折線圖、技嘉 vs 華碩/微星/美超微競品對比圖、庫存上下限健康條、真實年報財報錨定卡片 | `static/app.js`, `eis_db.py`, `server.py` |
| **異常偵測監控與指定主管推播** | 自動掃描出貨未達標、營收未達標、庫存超標/缺貨、競品 YoY 顯著超車，依產品線權責自動路由至指定主管（伺服器事業處、板卡事業處、消費性產品處、營運長暨財務主管），支援即時模擬異常、已讀確認與外部 Webhook（LINE/Teams/Slack）推播擴充 | `monitor.py`, `server.py`, `static/app.js` |
| **營運建議報告自動生成與匯出** | 一鍵整合當季 KPI、異常診斷與 PDF 策略脈絡生成結構化主管簡報，支援手機端即時預覽、下載正式排版 **Word (`.docx`)**、**Markdown (`.md`)** 及白底 **列印 / 另存 PDF** | `report_gen.py`, `server.py`, `static/app.js` |
| **量化評測與自動化品質驗證** | 保留既有 PDF RAG 切段與 AI 改寫量化實驗（14/14 滿分、頁碼 11/11 滿分），並新增免金鑰全端自動化整合測試套件涵蓋 DB、監控、Hybrid Agent、報告匯出與全部 REST API | `tests/evaluate.py`, `tests/test_eis_suite.py`, `results/*.csv` |

---

## 🏗️ 系統架構圖

```mermaid
flowchart TD
    User["行動端高階主管 / 審查官 (Mobile PWA)"]
    VoiceUI["語音輸入 (Web Speech API) + 辨識確認卡片"]
    WebUI["4 分頁行動戰情室 (戰情 / 問答 / 警示 / 報告)"]
    API["FastAPI 後端伺服器 (server.py)"]

    subgraph CoreEngine["核心智慧與監控引擎"]
        Agent["HybridEISAgent 多輪混合問答引擎 (hybrid_rag.py)"]
        Monitor["異常偵測與主管推播引擎 (monitor.py)"]
        ReportGen["建議報告生成器 (report_gen.py)"]
    end

    subgraph DataLayer["雙軌資料與檢索層"]
        SQL["SQLite EIS 資料庫 (eis_db.py / data/eis.db)"]
        PDFRag["PDF RAG 引擎 (rag.py / BM25 + Embedding + RRF)"]
        PDFFile["技嘉 115 年股東常會議事錄 (data/report.pdf)"]
    end

    Webhook["外部推播擴充 (ALERT_WEBHOOK_URL)"]
    Export["正式文件輸出 (.docx / .md / Print PDF)"]

    User --> VoiceUI --> WebUI
    User --> WebUI
    WebUI <--> API
    API --> Agent
    API --> Monitor
    API --> ReportGen

    Agent -->|"SQL 路由: 數字精算 / 同比"| SQL
    Agent -->|"PDF_RAG 路由: 技術 / 策略 / 頁碼"| PDFRag
    PDFRag --> PDFFile

    Monitor -->|"掃描目標達成率 / 庫存上下限 / 競品"| SQL
    Monitor -.->|"選配外部通知"| Webhook

    ReportGen --> SQL
    ReportGen --> Monitor
    ReportGen --> PDFRag
    ReportGen --> Export
```

---

## 📊 實驗數據與自動化驗證結果

### 1. PDF RAG 切段策略比較實驗（`results/切段_總表.csv`）

在未開啟 AI 問題改寫（`REWRITE = False`）、固定每次檢索送給模型約 2,000 字上下文的公平基準下，於 10 題基準測集（8 題有標準答案 + 2 題無答案拒答測試）比較四種切段設計：

| 切段策略 | 切分方式與參數 | 總段數 | 搜尋命中（滿分 8） | 回答正確（滿分 10） | 頁碼正確（滿分 8） | 觀察結論 |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `A_200字` | 固定字數 200 / 重疊 40 | 193 | 6 / 8 | 8 / 10 | 6 / 8 | 切段過碎，第 4 題 OLED 烙印保固脈絡斷裂漏檢 |
| `B_400字` | 固定字數 400 / 重疊 80 | 104 | 7 / 8 | 9 / 10 | 7 / 8 | 命中率回升，但可能切斷表格或章節標題 |
| `C_800字` | 固定字數 800 / 重疊 160 | 52 | 7 / 8 | 9 / 10 | 7 / 8 | 單段偏長，混入跨主題雜訊 |
| **`D_按主題`（採用）** | **標題切段 + 上限 800 / 重疊 160** | **98** | **7 / 8** | **9 / 10** | **7 / 8** | **語意邊界完整、嚴格不跨頁，後續分段自動繼承標題** |

> **關鍵發現**：四種切段在未改寫前，皆卡在第 7 題「公司欠別人的錢，占總資產多少？」——原因在於**使用者口語與財報專有名詞（負債占資產比率）詞彙斷層**，而非切段長度問題。

---

### 2. Query Rewrite（AI 口語轉財報術語）對照實驗（`results/改寫_總表.csv`）

採用 `D_按主題`（98 段）並將測試集擴充至 **15 題**（含 11 題有答案、3 題無答案防幻覺拒答題、1 題開放式人工判斷題，共 14 題自動判分）：

| 設計版本 | 搜尋命中（有答案題） | 回答正確（自動判分） | 頁碼正確（有答案題） | 總段數 | 平均每題耗時 | 關鍵差異說明 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| 沒有改寫 (`REWRITE=False`) | 10 / 11 (90.9%) | 12 / 14 (85.7%) | 9 / 11 (81.8%) | 98 | 3.7 秒 | 口語題 #7「欠別人的錢」與 #12「他資本額多少」失敗；#14 產業鏈定位漏答 |
| **有 AI 改寫 (`REWRITE=True`)** | **11 / 11 (100%)** | **14 / 14 (100%)** | **11 / 11 (100%)** | **98** | **6.5 秒** | **搜尋、回答、頁碼全面滿分**；3 題無答案題 100% 誠實拒答「資料中找不到」，零頁碼幻覺 |

> **改寫實例**：
> - `「公司欠別人的錢，占總資產多少？」` → 改寫為 `「負債總額佔總資產之比率」` → 精準命中 `[第10頁]`：`114年為60.80%，113年為50.51%`。
> - `「他資本額多少?」` → 改寫為 `「查閱實收資本額與股本規模之財務資訊。」` → 精準命中 `[第20頁][第32頁]`：`普通股股本為新臺幣6,698,889千元`。

---

### 3. 新增 EIS 營運戰情全端整合測試摘要（`tests/test_eis_suite.py`）

免設定 `GEMINI_API_KEY` 即可透過 `python -m unittest tests.test_eis_suite -v` 一鍵驗證以下五大模組：

| 測試模組 | 驗證項目 | 驗收標準 |
| :--- | :--- | :--- |
| **資料庫與真實財報錨定** (`eis_db.py`) | 2024/2025 年度五大產品線季度營收加總對帳、SQL 唯讀防注入保護 | 2024 加總精確等於 `2651.49` 億、2025 加總精確等於 `3369.37` 億；`DROP`/`DELETE`/`UPDATE`/`INSERT` 一律拋出 `ValueError` |
| **異常監控與主管推播** (`monitor.py`) | 2026 Q4 基準掃描、異常模擬（`gpu_overstock`, `server_miss`）、已讀確認與資料重置 | 基準掃描自動抓出異常並路由至對應主管；模擬情境立即觸發新警示；`acknowledge_alert` 與 `reset_demo_data` 狀態一致 |
| **多輪混合問答引擎** (`hybrid_rag.py`) | 4 輪連貫情境：出貨比較 → `「那營收呢？」`上下文追問 → PDF 散熱技術查詢 → 超出範圍拒答 | 路由正確（`SQL`/`HYBRID`/`PDF_RAG`/`OUT_OF_SCOPE`）、第 2 輪 `context_used=True` 且精準繼承 AI 伺服器與 2025/2024 Q4、第 3 輪含「液體冷卻/浸沒式」與 `[第12頁]`、第 4 輪拒答「資料中找不到」 |
| **建議報告生成與匯出** (`report_gen.py`) | 產生結構化報告並匯出 `.docx` 與 `.md` 二進位檔 | `.docx` 可由 `python-docx` 完整解析並包含標題段落與 KPI 表格；`.md` 含完整 UTF-8 報告內容與免責聲明 |
| **FastAPI 全端點驗證** (`server.py`) | 涵蓋 `/api/health`, `/api/dashboard`, `/api/chat`, `/api/alerts`, `/api/alerts/simulate`, `/api/alerts/reset`, `/api/reports/generate`, `/api/reports/{id}/download` | 所有端點回傳 `HTTP 200`、JSON 欄位契約正確、`.docx` / `.md` 下載標頭與檔名正常 |

---

## 🔍 透明化資料設計說明（學術誠信與企業實務）

為了讓審查官清楚辨識「真實公開財報數據」與「模擬內部營運明細」，本系統在資料庫、API 回傳與前端頁面皆採**雙層透明標示**：

1. **真實公開財報錨定（100% 源自 `data/report.pdf` 技嘉 115 年股東常會議事錄第 10 頁）**：
   - **2024 年度（民國 113 年）**：合併營收 **2,651.49 億元**、營業毛利 280.92 億元、稅後淨利 97.89 億元、EPS **15.03 元**、負債比 50.51%、ROE 23.13%。
   - **2025 年度（民國 114 年）**：合併營收 **3,369.37 億元**（年增 **27.07%**）、營業毛利 351.85 億元、稅後淨利 121.90 億元、EPS **18.20 元**、負債比 60.80%、ROE 22.85%。
   - 所有質化產品與策略說明（液體冷卻／浸沒式散熱、GIGAPOD 整櫃級 AI 超算、OLED Care、GiMATE AI Agent、全球關稅供應鏈佈局）皆直接檢索自 `data/report.pdf` 並附精確 `[第N頁]` 出處。
2. **模擬內部 EIS 明細（具數學總額一致性約束）**：
   - 因企業內部各產品線季度出貨台數、核定庫存上下限與競品內部對標屬機密資料，本系統建置 2024 Q1–2026 Q4 之模擬內部明細（`product_quarterly`、`competitor_quarterly`）供完整展示 EIS 戰情、追問與異常推播流程。
   - **嚴格對帳保證**：2024 Q1–Q4 五大產品線模擬營收加總**精確等於 `2,651.49` 億元**；2025 Q1–Q4 加總**精確等於 `3,369.37` 億元**，兼顧展示真實感與數據嚴謹度。

---

## ⚡ 本機 30 秒快速啟動

### 方法一：Windows 一鍵雙擊啟動（最推薦）
1. 雙擊專案根目錄的 **`start_web.bat`**。
2. 腳本會自動確認 `.venv` 虛擬環境與套件、啟動 FastAPI 伺服器，並自動開啟瀏覽器前往 `http://127.0.0.1:8000`。
   - 若要體驗完整 Gemini 語意檢索與高階主管潤飾，請於根目錄 `.env` 填入 `GEMINI_API_KEY=你的金鑰`。
   - **免金鑰也能玩**：未設定 `.env` 時系統會自動切換至 **Demo 模式**，所有儀表板、多輪 SQL 追問、PDF 關鍵字檢索、異常推播與 Word 報告匯出皆 100% 正常運作！

### 方法二：命令列啟動與執行自動化測試（PowerShell）

```powershell
# 1. 建立環境並安裝相依套件（首次執行）
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. 執行全套 EIS 自動化測試（免 GEMINI_API_KEY 即可全數通過）
.venv\Scripts\python.exe -m unittest tests.test_eis_suite -v

# 3. 驗證既有 PDF RAG 搜尋評測相容性（免金鑰）
.venv\Scripts\python.exe -m tests.evaluate --search-only

# 4. 啟動行動端戰情系統伺服器
.venv\Scripts\python.exe -m uvicorn server:app --host 127.0.0.1 --port 8000
```

啟動後請開啟瀏覽器前往 `http://127.0.0.1:8000`（建議按 `F12` 切換手機模擬尺寸 `390×844` 獲得最佳體驗）。

---

## ☁️ 免費雲端部署與履歷 QR Code 製作教學

本專案已內建 `render.yaml`、`Dockerfile`、`vercel.json` 與 `api/index.py`，支援零成本雲端展示，讓書面審查官用手機掃描履歷上的 QR Code 即可直接操作系統！

### 方案 A：Render 一鍵免費部署（最穩定，推薦）
1. 將本專案 Push 至你的 GitHub Repository（確認 `.env` 已被 `.gitignore` 排除，切勿上傳金鑰）。
2. 前往 [Render](https://render.com/) 登入 GitHub → 點擊 **New +** → 選擇 **Blueprint**（或 **Web Service**）。
3. 選擇你的 `gigabyte-rag` 儲存庫，Render 會自動讀取根目錄的 `render.yaml`（與 `Dockerfile`）完成建置。
4. （選配）在 Render 的 **Environment** 分頁新增環境變數 `GEMINI_API_KEY`（若不填也會以 Demo 模式完整運作）。
5. 部署完成後即可取得公開 HTTPS 網址，例如 `https://gigabyte-eis-mobile.onrender.com`。

> **小提醒**：Render 免費方案閒置 15 分鐘會休眠，首次開啟約需等待 20–40 秒喚醒；提交履歷前可先點開測試一次，並於履歷旁備註「雲端免費空間首次載入約需 20 秒喚醒」。

### 方案 B：Vercel Serverless 免費部署（冷啟動更快）
1. 前往 [Vercel](https://vercel.com/) 匯入你的 GitHub Repository。
2. Vercel 會自動讀取 `vercel.json` 與 `api/index.py` 作為 FastAPI 入口；系統內的 `eis_db.get_db_path()` 已內建唯讀檔案系統偵測，會自動將 SQLite 資料庫建立於 `/tmp/eis.db` 確保無權限錯誤。
3. 點擊 **Deploy** 即可獲得 HTTPS 展示連結。

### 產生履歷專用 QR Code（讓主管 3 秒掃碼體驗）
1. 複製你的雲端展示網址（如 `https://你的專案.onrender.com`）。
2. 使用任一免費靜態 QR Code 產生器（或 Python `qrcode` 套件）產生高解析度 PNG/SVG，**建議放於履歷專案區塊右上角**，並搭配一句引導語：
   > *「📱 手機掃碼即時體驗 GIGABYTE EIS 戰情系統（免登入，支援語音確認、多輪追問『那營收呢？』與 Word 報告匯出）」*

---

## 📚 延伸閱讀

- 想知道每個模組背後的運作原理、Hybrid RAG 與多輪追問設計細節，以及這份專案該怎麼寫進履歷？請閱讀白話教學手冊 👉 **[GUIDE.md](./GUIDE.md)**。
