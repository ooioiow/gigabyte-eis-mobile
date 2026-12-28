# 從頭到尾我們做了什麼？— 技嘉 EIS 營運情蒐戰情系統升級全紀錄

這份文件用最白話的方式，完整記錄我們如何把你原本的單機版 `gigabyte-rag` 命令列問答小工具，一步步改造成符合 **[政大職涯平台 #4397：技嘉科技「營運情蒐戰情系統 Mobile-end」](https://cd.nccu.edu.tw/job/view/4397)** 職缺要求、而且**任何人打開就能用**的行動戰情系統。

---

## 一、先回答你最關心的問題：SQL 到底在哪裡出現？不用人輸入 SQL 語法嗎？

**完全不用人輸入 SQL 語法！** 企業高階主管（例如董事長、副總）不可能在手機上自己寫 `SELECT ... FROM ... WHERE ...`；這套系統的核心價值就是 **「你講白話中文，程式幫你自動翻成 SQL 去查資料庫」**。

### 你的一句話在背後經歷了什麼？

```mermaid
flowchart LR
    A["主管打字或講語音：\n『去年第四季 AI 伺服器出貨比前年同期多多少？』"] --> B["hybrid_rag.py\n意圖分流器 + 多輪指代消解"]
    B -->|"判斷：這題在問精準數字與跨期比較"| C["自動組裝安全的唯讀 SQL\nSELECT year, quarter, shipments_k\nFROM product_quarterly\nWHERE product = 'AI伺服器' ..."]
    C --> D[("SQLite 資料庫\ndata/eis.db")]
    D -->|"回傳精確原始列\n2025 Q4: 94.00K\n2024 Q4: 68.00K"| E["Python 精準加減算 YoY\n+26.00K (+38.24%)"]
    E --> F["手機對話框顯示自然語言回答\n＋ 可點開『🔍 展開檢視自動執行的 SQL 語法與數據』"]
```

### 你可以在哪裡「親眼看到」這個 SQL？

1. **在手機網頁畫面裡直接看**：
   切到 **「問答」** 分頁 → 問一題數字問題（例如點「去年第四季 AI 伺服器出貨比前年同期多多少？」或追問「那營收呢？」）→ 在 AI 回答氣泡下方點擊 **`▶ 🔍 展開檢視自動執行的 SQL 語法與數據`**，畫面就會直接把 **實際執行的 SQL 語法（程式碼黑框）** 跟 **查出來的原始表格** 展開給你看！
2. **在程式碼裡看**：
   - **建表與查詢引擎**：[eis_db.py](eis_db.py) 的 `init_db()` 建立了 6 張 SQLite 資料表，`query_readonly(sql, params)` 負責安全執行 `SELECT` 查詢（並且會直接封鎖任何 `DROP / DELETE / UPDATE / INSERT` 攻擊）。
   - **白話轉 SQL 的地方**：[hybrid_rag.py](hybrid_rag.py) 會先把「去年第四季」轉成 `year=2025, quarter=4`、把「AI 伺服器」對齊產品名稱、把追問「那營收呢？」繼承上一輪的產品與期別，再自動生成並執行對應的 `SELECT ... FROM product_quarterly` 查詢。
3. **為什麼不用原本的 PDF RAG 直接回答就好？**
   - **PDF RAG（你原本的強項）** 擅長回答「文字政策與技術描述」（例如：散熱方式、關稅因應策略、OLED Care）。
   - **SQLite + 自動 SQL** 擅長做「跨期加減乘除、目標達成率、庫存上下限比對」（讓資料庫與 Python 算數學，才不會發生 AI 瞎算的幻覺）。
   - 兩者合在一起就是職缺要求的 **Hybrid RAG + Database**！

---

## 二、起點 vs 終點：我們從頭到尾做了哪些改變？

### 起點（你原本的專案）
你原本已經有一個寫得很乾淨的 PDF RAG 原型：
- [rag.py](rag.py)、[config.py](config.py)、[ask.py](ask.py)：讀 [data/report.pdf](data/report.pdf)（技嘉 115 年股東常會議事錄）→ 主題切段 → BM25 + Gemini Embedding 混合檢索（RRF）→ AI 口語改寫 → 回答並附 `[第N頁]` 頁碼。
- [tests/evaluate.py](tests/evaluate.py) 與 `results/`：已經做完 4 種切段比較與 AI 改寫 A/B 實驗（回答正確率從 12/14 提升到 **14/14**）。

### 對照技嘉職缺 #4397 後發現的 6 大缺口
因為這個職缺明確寫了**「無須面試，僅書面審查」**，且列出四大交付成果（RAG、行動端 UI＋語音確認與多輪追問、異常監控與主管推播、建議報告生成）與 `Database / 資料分析 / 財務背景` 條件，我們先逐題對齊了 6 個設計決策，接著用 **Swarm 平行開發團隊** 一次補齊：

| 階段 | 我們做了什麼 | 產出檔案 |
|---|---|---|
| **1. 職缺拆解與設計對齊** | 爬取政大職涯平台 #4397 完整規格、分析現有 `report.pdf` 第 10–12 頁真實財報數字，定案「全套 MVP ＋ 透明化資料錨定 ＋ 免金鑰 Demo 降級 ＋ 白話教學」。 | 實作計畫書 |
| **2. 建置戰情資料庫（Database）** | 建立 6 張 SQLite 資料表，讓 2024（`2,651.49` 億）與 2025（`3,369.37` 億）各季產品線營收加總 **100% 精確對齊真實年報**，並補齊 2026 Q4 庫存上下限與競品（華碩/微星/美超微）測試資料。 | [eis_db.py](eis_db.py) |
| **3. 建置異常監控與主動推播** | 撰寫規則監控引擎：自動偵測出貨/營收未達標、庫存超出核定上下限、競品暴衝，依產品線分派給指定主管，提供 4 種「一鍵模擬異常觸發」與真實 Webhook 接口。 | [monitor.py](monitor.py) |
| **4. 升級為多輪 Hybrid RAG** | 完全保留你原本的 [rag.py](rag.py) 不破壞；外層封裝多輪記憶（支援「去年第四季 AI 伺服器出貨…？」→「那營收呢？」）、四路意圖分流（SQL / PDF / 混合 / 拒答）、免 API Key 降級與缺 PDF 自動備援。 | [hybrid_rag.py](hybrid_rag.py) |
| **5. 建置建議報告生成器** | 一鍵把當季 KPI、異常警示與財報策略彙整成正式報告，支援手機預覽、下載真正可編輯的 **Word (`.docx`)**、**Markdown (`.md`)** 與列印 PDF。 | [report_gen.py](report_gen.py) |
| **6. 打造 Mobile-end 行動端 PWA** | 用 FastAPI + 原生深色 GIGABYTE 橘戰情介面打造 4 分頁手機 App：戰情儀表板（Chart.js 圖表＋庫存健康條）、問答（Web Speech 語音＋**語音辨識確認框**＋SQL 檢視）、警示推播中心、報告匯出，並加入「新手導覽」與「自訂 API Key 設定」。 | [server.py](server.py)、[static/](static/index.html) |
| **7. 讓每個人都能一鍵啟動與上雲** | 修正 Windows `start_web.bat`（改標準 CRLF + ASCII）、補齊 Mac/Linux `start_web.sh`、`.env.example`、Docker/Render/Vercel 部署設定檔。 | [start_web.bat](start_web.bat)、[start_web.sh](start_web.sh)、[.env.example](.env.example)、[render.yaml](render.yaml)、[vercel.json](vercel.json) |
| **8. 全面驗證與書面審查包裝** | 撰寫免金鑰整合測試套件（7/7 全過）、確認舊版 `evaluate.py` 相容無損、以真實 Chrome `390×844` 手機視窗跑完 4 分頁實測與截圖、產出專業 `README.md` 與白話原理講義 `GUIDE.md`。 | [tests/test_eis_suite.py](tests/test_eis_suite.py)、[README.md](README.md)、[GUIDE.md](GUIDE.md)、[docs/screenshots/](docs/screenshots) |

---

## 三、如何讓「大家」都能用這個軟體？

我們已經把「別人拿去用會踩到的坑」全部排雷完畢：

1. **免設定、免付費 API Key 也能跑（零門檻 Demo 模式）**
   - 不管別人是下載專案還是打開線上網址，完全不用申請 API Key，SQL 精算、圖表、語音確認、異常推播、Word 報告下載全部都能直接玩。
   - 如果對方想體驗完整 Gemini AI 潤飾，只要點畫面右上角 **`⚙️`**，把自己的 Gemini API Key 貼在瀏覽器裡即可（**只存在對方自己的瀏覽器，不會寫進伺服器，公開多人共用完全安全**）。
2. **就算缺少 PDF 檔也不會當機**
   - 我們在 [hybrid_rag.py](hybrid_rag.py) 內建了公開年報摘要備援知識庫，同時調整了 `.gitignore` 讓公開的 `data/report.pdf` 可以跟著專案一起上雲。
3. **三種分享方式（任選一種）**：
   - **方式 A（最推薦，放履歷 QR Code）**：把本資料夾推上 GitHub → 到 [Render](https://render.com) 或 [Vercel](https://vercel.com) 匯入該 Repo（設定檔 `render.yaml` / `vercel.json` 已經寫好）→ 3 分鐘取得公開 `https://...` 網址，手機掃 QR Code 誰都能開！
   - **方式 B（傳給同學／朋友本機跑）**：壓縮整個資料夾（記得不要包含你私人的 `.env`），Windows 使用者雙擊 `start_web.bat`，Mac/Linux 使用者執行 `./start_web.sh`，自動裝好環境開瀏覽器。
   - **方式 C（同一個 Wi-Fi 區網讓手機連進來）**：啟動伺服器時把 `--host` 改為 `0.0.0.0`，同 Wi-Fi 的手機輸入 `http://<你的電腦IP>:8000` 即可直接操作。

---

## 四、下一步建議閱讀順序

1. 先打開網頁體驗 2 分鐘，順便點右上角 **`❓`** 與問答裡的 **`🔍 展開檢視自動執行的 SQL 語法與數據`**。
2. 閱讀 [GUIDE.md](GUIDE.md) 了解每個模組的白話技術原理與履歷 STAR 寫法。
3. 參考 [README.md](README.md) 底部步驟推上 GitHub 並部署公開網址，產出 QR Code 附在技嘉實習履歷中！
