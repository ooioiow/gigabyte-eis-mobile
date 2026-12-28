# GIGABYTE 營運情蒐戰情系統（Mobile-end EIS）

本專案是一套行動端高階主管資訊系統（Executive Information System, EIS）原型，對應技嘉科技「營運情蒐戰情系統 Mobile-end」書面審查題目。系統把結構化營運查詢、公開財報 PDF 檢索、語音確認、多輪追問、異常監控與報告匯出放在同一個手機介面裡。

- 線上 Demo（免登入）：https://gigabyte-eis-mobile.vercel.app
- 本機可在未設定 API Key 的情況下以 Demo 模式啟動

---

## 手機端畫面（390×844）

| 戰情儀表板 | 語音辨識確認 | 多輪追問 | 異常監控 | 建議報告 |
| :---: | :---: | :---: | :---: | :---: |
| ![戰情儀表板](docs/screenshots/tab1_dashboard.png) | ![語音辨識確認](docs/screenshots/tab2_voice_confirm.png) | ![多輪上下文追問](docs/screenshots/tab2_chat.png) | ![異常監控推播](docs/screenshots/tab3_alerts.png) | ![建議報告匯出](docs/screenshots/tab4_report.png) |

---

## 功能概覽

| 功能 | 說明 | 主要檔案 |
| :--- | :--- | :--- |
| 行動端介面 | Mobile-first 四個分頁（戰情、問答、警示、報告），含 PWA `manifest.json`，可加到手機主畫面 | `static/index.html`, `static/styles.css`, `static/app.js`, `static/manifest.json` |
| 語音／文字查詢 | 使用瀏覽器 Web Speech API（`zh-TW`），並提供「模擬語音」按鈕。辨識結束後會先跳出確認卡片，可編修文字、確認送出、重錄或取消 | `static/app.js`, `static/index.html` |
| 多輪追問 | Session 保存產品、年度、季度、對照年度、指標與競品等槽位，支援「去年第四季 AI 伺服器出貨比前年同期多多少？」之後追問「那營收呢？」「那庫存安全嗎？」 | `hybrid_rag.py` |
| 營運數字查詢 | SQLite 存放產品線季度出貨、營收、庫存與競品資料。加減與年增率由 SQL 與 Python 計算；`query_readonly()` 只允許唯讀查詢 | `eis_db.py`, `hybrid_rag.py` |
| PDF 財報檢索 | 讀取 `data/report.pdf`，以主題切段、BM25、可選的 Gemini 向量與 RRF 合併排序；回答附 `[第N頁]`，找不到則回覆「資料中找不到」 | `rag.py`, `config.py`, `hybrid_rag.py` |
| 戰情儀表板 | 可切換 2024 Q1–2026 Q4，顯示 KPI、產品線營收對目標、季度趨勢、競品對比、庫存上下限與年度財報摘要 | `static/app.js`, `eis_db.py`, `server.py` |
| 異常監控 | 掃描出貨／營收未達標、庫存超出上下限、競品年增偏高，並依產品線分派到對應主管；可模擬異常、確認已讀，並預留 `ALERT_WEBHOOK_URL` | `monitor.py`, `server.py` |
| 建議報告 | 彙整當季 KPI、異常與 PDF 策略段落，可在手機預覽，並匯出 Word（`.docx`）、Markdown（`.md`）或列印 | `report_gen.py`, `server.py` |

意圖分流大致如下：數字與跨期比較走 SQL；散熱、關稅、產品策略等文件問題走 PDF RAG；兩者都問則走 HYBRID；明顯超出資料範圍則拒答。

用到模擬資料的回答會在內文直接標示並註明來自哪張資料表。文件沒談到的主題回覆「資料中找不到」；例如問「哪個產品最賺錢」時，系統會先說明沒有各產品獲利，再提供營收排名。

---

## 系統架構

```mermaid
flowchart TD
    User["行動端使用者 (Mobile PWA)"]
    VoiceUI["語音輸入 (Web Speech API) + 辨識確認卡片"]
    WebUI["4 分頁行動介面 (戰情 / 問答 / 警示 / 報告)"]
    API["FastAPI 後端伺服器 (server.py)"]

    subgraph CoreEngine["核心引擎"]
        Agent["HybridEISAgent 多輪混合問答 (hybrid_rag.py)"]
        Monitor["異常偵測與主管分派 (monitor.py)"]
        ReportGen["建議報告生成 (report_gen.py)"]
    end

    subgraph DataLayer["資料與檢索"]
        SQL["SQLite EIS 資料庫 (eis_db.py / data/eis.db)"]
        PDFRag["PDF RAG 引擎 (rag.py / BM25 + Embedding + RRF)"]
        PDFFile["技嘉 115 年股東常會議事錄 (data/report.pdf)"]
    end

    Webhook["外部推播擴充 (ALERT_WEBHOOK_URL)"]
    Export["文件輸出 (.docx / .md / Print PDF)"]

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

## 資料範圍

系統把公開財報數字與展示用模擬資料分開標示。

**來自技嘉公開年報／議事錄**

- 2024 年全公司年度營收總額：**2,651.49 億元**
- 2025 年全公司年度營收總額：**3,369.37 億元**

這兩個總額取自 `data/report.pdf`（技嘉 115 年股東常會議事錄）第 10 頁。同一頁也列出營業毛利、稅後純益、EPS、負債比、ROE 等年度合併數字；儀表板上的年度財報摘要使用這些公開數字。PDF 中的產品與策略敘述（例如液體冷卻／浸沒式散熱、GIGAPOD、OLED Care、GiMATE、關稅與產能配置）由 RAG 檢索，並附頁碼。

**展示 EIS 功能用的模擬資料**

- 各季產品線出貨、營收明細、目標值與市占
- 庫存上下限
- 競品（華碩、微星、美超微）季度數據
- 全部 2026 年資料

2024、2025 各季五大產品線模擬營收加總分別對齊上述兩個年度總額，方便儀表板與追問流程對帳。這些季度明細、庫存與競品數字屬於展示用模擬資料。

---

## PDF RAG 評測

評測只使用一份文件：`data/report.pdf`（技嘉 115 年股東常會議事錄，共 36 頁）。其中第 18 頁與第 30 頁是掃描影像，沒有可抽取文字，因此這兩頁不會進入文字切段與檢索。

測試題在 `tests/questions.csv`，共 15 題：14 題由程式自動判分，另 1 題（「技嘉在產業鏈中扮演什麼角色？」）需人工判斷。自動判分規則見 `tests/evaluate.py`：有標準答案的題目檢查回答是否含預期關鍵字，並檢查引用頁碼是否落在含證據的頁；無答案題則檢查是否回覆「資料中找不到」。自動判分是初評，`evaluate.py` 註明最後仍需人工看過。

### 切段比較（`results/切段_總表.csv`）

在關閉 AI 改寫（`REWRITE = False`）、每次約送 2,000 字上下文的條件下，用 10 題基準集（8 題有標準答案、2 題無答案）比較四種切段：

| 切段策略 | 參數 | 總段數 | 搜尋命中（8 題） | 回答正確（10 題） | 頁碼正確（8 題） |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `A_200字` | 固定 200 字 / 重疊 40 | 193 | 6 / 8 | 8 / 10 | 6 / 8 |
| `B_400字` | 固定 400 字 / 重疊 80 | 104 | 7 / 8 | 9 / 10 | 7 / 8 |
| `C_800字` | 固定 800 字 / 重疊 160 | 52 | 7 / 8 | 9 / 10 | 7 / 8 |
| `D_按主題`（目前採用） | 標題切段，上限 800 / 重疊 160 | 98 | 7 / 8 | 9 / 10 | 7 / 8 |

四種切段在未改寫時，都沒答對第 7 題「公司欠別人的錢，占總資產多少？」。問題出在口語與財報用詞（負債占資產比率）不一致。後續系統採用 `D_按主題`，段落不跨頁。

### 查詢改寫對照（`results/改寫_總表.csv`）

同樣使用主題切段（98 段），測試集擴成上述 15 題。自動判分 14 題；頁碼正確率只統計 11 題有標準答案的題目。

| 設計 | 搜尋命中 | 自動判分回答正確 | 頁碼正確 | 平均每題耗時 |
| :--- | :---: | :---: | :---: | :---: |
| 沒有改寫 | 10 / 11 | 12 / 14 | 9 / 11 | 3.7 秒 |
| 有 AI 改寫 | 11 / 11 | 14 / 14 | 11 / 11 | 6.5 秒 |

未改寫時失敗的兩題是：

- 「公司欠別人的錢，占總資產多少？」
- 「他資本額多少？」

開啟改寫後，這兩題分別被改成接近「負債總額佔總資產之比率」與「實收資本額與股本規模」的查詢，因而檢索到第 10 頁與第 20、32 頁。改寫會多一次模型呼叫，平均耗時由 3.7 秒增加到 6.5 秒。

這組結果來自**單一文件、十餘題**的小規模測試，用來觀察查詢改寫能否補上口語與財報術語的落差。它說明改寫在這份測集上有幫助；樣本範圍有限，不宜外推為系統整體準確率。

---

## 協作分工

- **洪啟祐（Terry Hung）**：題目與規格決策、切段與查詢改寫方向、部分測試題設計、公開財報數字核對與實機測試。
- **AI 程式工具（Claude、Antigravity）**：協助完成程式實作與系統整合。

---

## 本機啟動與 Demo 模式

未設定 `GEMINI_API_KEY` 時，系統會進入 Demo 模式：儀表板、SQL 多輪追問、PDF 關鍵字檢索、異常監控與報告匯出仍可操作。若要啟用語意向量檢索、查詢改寫與模型潤飾，複製 `.env.example` 為 `.env` 並填入金鑰。請勿把 `.env` 提交到版本庫。

### Windows

雙擊根目錄的 `start_web.bat`。腳本會建立 `.venv`、安裝相依套件、啟動伺服器，並開啟 `http://127.0.0.1:8000`。

### macOS / Linux

```bash
chmod +x start_web.sh
./start_web.sh
```

### 命令列

```bash
python -m venv .venv
# Windows: .venv\Scripts\python.exe
# macOS / Linux:
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn server:app --host 127.0.0.1 --port 8000
```

啟動後開啟 `http://127.0.0.1:8000`。若用桌機瀏覽器，可用開發者工具切到約 390×844 的手機尺寸。

線上 Demo 已部署於 Vercel：https://gigabyte-eis-mobile.vercel.app 。部署設定在 `vercel.json`，入口為 `app.py`。

---

## 測試

免 `GEMINI_API_KEY` 即可執行整合測試：

```bash
python -m unittest tests.test_eis_suite -v
```

這組測試涵蓋資料庫加總與唯讀查詢、異常監控、Demo 模式多輪問答、報告匯出，以及主要 REST API。

PDF 檢索的搜尋評測（同樣免金鑰）：

```bash
python -m tests.evaluate --search-only
```

完整回答評測、切段比較與改寫對照需要 Gemini API，結果會寫入 `results/`。

線上 Demo 未設定金鑰，因此以關鍵字檢索與同義詞表回答，不經過 AI 改寫。上方 14 題評測是接上 Gemini API 的離線結果，不代表線上 Demo 的成績。
