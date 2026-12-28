"""技嘉營運情蒐戰情系統 — Hybrid RAG 多輪對話引擎（SQL 精算 + PDF 檢索）。

核心設計理念：
1. 意圖分流（Route）：
   - SQL：凡涉及出貨、營收、市占、庫存、目標達成率、競品數據、年度財報數字比較，
     一律由 SQLite 查表並透過 Python 進行精確加減與 YoY% 計算，杜絕 LLM 算術幻覺。
   - PDF_RAG：散熱技術、GIGAPOD、關稅與全球供應鏈策略、OLED Care、GiMATE、資本額等
     非結構化文件問題，直接複用現有 rag.Rag 檢索並保留 [第N頁] 頁碼與原文片段。
   - HYBRID：同時詢問量化績效與技術／策略優勢時，並行執行 SQL 精算與 PDF 檢索並整合回覆。
   - OUT_OF_SCOPE：明顯超出系統資料範圍（如 2027 年營收、台積電等非追蹤公司），
     明確回覆「資料中找不到」以避免幻覺。
2. 多輪對話狀態（Session Memory & 指代消解）：
   - 針對每個 session_id 追蹤 {product, year, quarter, compare_year, metric, competitor, last_route}。
   - 支援「去年第四季 AI 伺服器出貨比前年同期多多少？」→「那營收呢？」→「那庫存安全嗎？」
     等連續追問，自動補齊前輪主詞與期別並顯示還原後問題。
3. 雙模式優雅降級：
   - 有合法 GEMINI_API_KEY 且 use_llm != False 時啟用 Gemini 模式；
   - 無金鑰、金鑰失效或遇到 429 限流時自動降級為 Demo 模式（BM25 檢索 + 規則精算），
     確保審查與離線展示絕不當機。
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

import config
import eis_db
import rag

# 以 2026 年為基準年：「今年」= 2026、「去年」= 2025、「前年」= 2024
BASE_YEAR = 2026
VALID_YEARS = (2024, 2025, 2026)

DATA_DISCLAIMER = (
    "【資料透明聲明】2024／2025 年度總營收、毛利、純益、EPS 與財務比率均錨定自"
    "技嘉科技 115 年股東常會議事錄（data/report.pdf 第 10 頁真實財報）；"
    "各產品線季度明細、庫存上下限、2026 年營運與競品季資料為系統展示用模擬 EIS 內部數據。"
)

# 直接寫在回答裡的標示：使用者不必往下找聲明，也知道數字的性質與根據
SIMULATED_NOTE = "※ 以上為展示用**模擬資料**，非技嘉或競品的實際數字（根據：{table} 資料表）。"

# 問「哪個產品最賺錢」時的線索。資料只有各產品營收，沒有成本與獲利
PRODUCT_PROFIT_CUES = ("最賺錢", "最會賺", "賺最多", "獲利最高", "獲利最好", "最獲利", "毛利最高", "利潤最高")

# ---------------------------------------------------------------------------
# 口語別名與語意對齊字典
# ---------------------------------------------------------------------------

PRODUCT_ALIASES: dict[str, tuple[str, ...]] = {
    "AI伺服器": (
        "ai伺服器",
        "ai 伺服器",
        "ai server",
        "伺服器",
        "server",
        "gigapod",
        "技鋼",
        "超算",
    ),
    "顯示卡": (
        "顯示卡",
        "顯卡",
        "繪圖卡",
        "gpu",
        "rtx",
        "vga",
        "ai box",
    ),
    "主機板": (
        "主機板",
        "主板",
        "motherboard",
        "mb",
        "x870",
    ),
    "筆記型電腦": (
        "筆記型電腦",
        "筆電",
        "laptop",
        "notebook",
        "nb",
        "aero",
        "gimate",
    ),
    "顯示器": (
        "顯示器",
        "螢幕",
        "monitor",
        "oled螢幕",
        "oled顯示器",
        "oled",
    ),
}

COMPETITOR_ALIASES: dict[str, tuple[str, ...]] = {
    "華碩 ASUS": ("華碩", "asus"),
    "微星 MSI": ("微星", "msi"),
    "美超微 Supermicro": ("美超微", "supermicro", "smci"),
}

# 明顯超出系統資料範圍之外部企業或無關主題
OUT_OF_SCOPE_ENTITIES = (
    "台積電",
    "tsmc",
    "鴻海",
    "聯發科",
    "輝達",
    "nvidia",
    "蘋果",
    "apple",
    "特斯拉",
    "tesla",
    "微軟",
    "microsoft",
    "google",
    "三星",
    "samsung",
    "英特爾",
    "intel",
    "廣達",
    "緯創",
    "仁寶",
    "和碩",
)

OUT_OF_SCOPE_TOPICS = (
    "明天股價",
    "股價預測",
    "目標價",
    "比特幣",
    "天氣",
    "樂透",
    "食譜",
    "大樂透",
)

# PDF 非結構化技術與策略關鍵詞
PDF_KEYWORDS = (
    "散熱",
    "液冷",
    "液體冷卻",
    "浸沒式",
    "gigapod",
    "關稅",
    "供應鏈",
    "供應策略",
    "在地化",
    "產能",
    "馬來西亞",
    "印度",
    "巴西",
    "海外",
    "只有台灣",
    "oled",
    "烙印",
    "燒屏",
    "保固",
    "gimate",
    "資本額",
    "股本",
    "公司治理",
    "董事長",
    "總經理",
    "會計主管",
    "發展策略",
    "經營展望",
    "展望",
    "技術優勢",
    "優勢",
    "特色",
    "差異化",
    "競爭力",
    "產業鏈",
    "扮演什麼角色",
    "理念",
    "永續",
    "x3d",
    "hawk fan",
    "evolution of ten",
    "ai功能",
    "ai 功能",
    "賣給他們",
    "快速用上ai",
    "導入ai",
    "策略",
    "佈局",
    "布局",
    "怎麼應對",
    "放心",
)

# 量化營運指標關鍵詞（對應 SQL 精算）
METRIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    "shipments": ("出貨量", "出貨", "銷量", "台數", "片數", "賣了多少"),
    "revenue": ("營業收入", "營收", "營業額", "銷售額", "業績", "收入"),
    "inventory": ("安全庫存", "庫存水位", "庫存", "存貨", "備貨", "超標", "缺貨", "上下限"),
    "market_share": ("市占率", "市佔率", "市占", "市佔", "市場份額", "份額"),
    "target": ("目標達成率", "達成率", "達標", "未達標", "目標", "落後"),
    "competitor": ("競品", "競爭對手", "對手", "同業", "超車"),
    "annual": (
        "每股盈餘",
        "每股賺",
        "eps",
        "營業毛利",
        "毛利",
        "稅後純益",
        "純益",
        "淨利",
        "獲利",
        "負債比",
        "負債佔資產",
        "欠別人的錢",
        "roe",
        "股東權益報酬率",
        "roa",
        "資產報酬率",
        "流動比率",
        "速動比率",
        "純益率",
        "財報",
    ),
}

# 混合查詢常見「績效＋策略」雙重視角關鍵詞
QUANT_OVERVIEW_CUES = (
    "表現如何",
    "營運表現",
    "表現",
    "績效",
    "成長",
    "多多少",
    "成長幾成",
    "比較",
    "數據",
    "數字",
    "排名",
    "概況",
    "最高",
    "最賺錢",
)

# 多輪追問的語言線索
FOLLOW_UP_CUES = (
    "那",
    "呢",
    "它",
    "他",
    "這個",
    "該產品",
    "同期間",
    "同期",
    "改成",
    "換成",
    "再看",
    "順便",
    "還有",
    "安全嗎",
    "達標嗎",
    "表現呢",
)

# Demo 模式 PDF BM25 專用同義詞擴充（不修改 rag.py，僅於查詢前補上財報正式詞彙）
DEMO_PDF_EXPANSIONS: list[tuple[tuple[str, ...], str]] = [
    (("散熱", "冷卻", "液冷"), "伺服器 閉環液體冷卻系統 浸沒式冷卻系統 散熱"),
    (("快速用上ai", "導入ai", "賣給他們", "gigapod"), "GIGAPOD 整櫃級 AI超算 伺服器 快速導入AI能力"),
    (("關稅", "美國", "貿易", "供應鏈", "只有台灣", "海外產能", "海外工廠"), "全球關稅 全球化供應策略 彈性調整台灣 馬來西亞 印度 巴西 在地化組裝 供應鏈韌性"),
    (("oled", "烙印", "燒屏", "放心", "顯示器"), "顯示器 OLED OLEDCare 保固 燒屏 壽命"),
    (("筆電", "筆記型電腦", "ai功能", "gimate"), "筆記型電腦 GiMATE AORUS AERO AI Agent"),
    (("資本額", "股本"), "普通股股本 6,698,889 股本 資產負債表"),
    (("顯示卡", "顯卡", "gpu"), "顯示卡 GeForce RTX50 EvolutionofTen 液態金屬 HawkFan AORUSAIBOX"),
    (("股利", "配息", "分紅給股東"), "分派股東現金股利 每股配發 盈餘分派 配息基準日"),
    (("主機板", "主板"), "主機板 AORUS X870 X3DTurboMode D5BionicCorsa EZ-Latch"),
    (("發展策略", "展望", "未來", "產業鏈", "角色"), "2026年經營展望 深化既有核心產品 研發 全球化供應策略 技鋼科技 雲端與地端"),
]

METRIC_LABELS = {
    "shipments": "出貨量",
    "revenue": "營收",
    "inventory": "庫存水位與核定上下限",
    "market_share": "市占率",
    "target": "目標達成率",
    "competitor": "競品營收比較",
    "annual": "年度核心財報指標",
    "overview": "綜合營運表現",
}


# ---------------------------------------------------------------------------
# 工具函式：安全讀取環境變數、格式排版與句段抽取
# ---------------------------------------------------------------------------

def _load_env_key() -> str:
    """從環境變數或 .env 讀取 GEMINI_API_KEY（無金鑰時回傳空字串，絕不中斷程式）。"""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    env_path = os.path.join(os.getcwd(), ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, encoding="utf-8-sig") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() == "GEMINI_API_KEY":
                        val = v.strip().strip("\"'")
                        if val:
                            os.environ.setdefault("GEMINI_API_KEY", val)
                            return val
        except OSError:
            pass
    return ""


def _is_usable_api_key(key: str) -> bool:
    """過濾空字串與常見範例佔位符，避免 Demo 環境誤走 API 逾時。"""
    if not key or len(key) < 12:
        return False
    lower = key.lower()
    placeholders = ("your_api_key", "replace_me", "placeholder", "xxx", "demo_key")
    return not any(p in lower for p in placeholders)


def _format_signed(val: float, unit: str = "") -> str:
    """格式化帶正負號的數值，例如 +12.34 億元 或 -5.20%。"""
    sign = "+" if val > 0 else ""
    return f"{sign}{val:,.2f}{unit}"


def _inventory_status_text(inv_k: float, min_k: float, max_k: float) -> tuple[str, bool]:
    """判斷庫存水位是否落在核定上下限 [inv_min_k, inv_max_k] 內。"""
    if inv_k > max_k:
        over = round(inv_k - max_k, 2)
        return f"⚠️ 超出核定上限（高出上限 {over:,.2f}K，具積壓風險）", False
    if inv_k < min_k:
        short = round(min_k - inv_k, 2)
        return f"⚠️ 低於核定下限（低於下限 {short:,.2f}K，具缺貨風險）", False
    return f"✅ 安全正常（位於核定區間 {min_k:,.1f}K ~ {max_k:,.1f}K 內）", True


def _make_snippet(text: str, max_len: int = 220) -> str:
    """整理 PDF 原文片段，去除多餘換行並裁切至適合手機閱讀的長度。"""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1] + "…"


# 問句中不帶主題的詞，判斷「文件有沒有談到這件事」時先拿掉
_QUESTION_FILLER = re.compile(
    r"技嘉|gigabyte|集團|公司|他們|它們|什麼|甚麼|多少|怎麼|如何|為何|為什麼|哪一?個|哪裡|哪些|哪一年|哪|誰|幾"
    r"|有沒有|是不是|會不會|可以|打算|目前|現在|今年|去年|明年|好不好|賣得|好嗎|請問|一下|告訴我"
    r"|[的了嗎呢吧啊嘛是有在會要做他它這那跟和與及？?！!，,。、\s]"
)


def _document_covers(question: str, chunks: list[dict[str, Any]]) -> bool:
    """問題的主題詞至少一半出現在檢索到的段落，才算文件有談到；否則應回答找不到。"""
    topic_terms: set[str] = set()
    for part in _QUESTION_FILLER.sub(" ", question.lower()).split():
        topic_terms.update(t for t in rag.tokens(part) if len(t) >= 2)
    if not topic_terms:
        return False
    text = "".join(c["text"] for c in chunks).lower()
    return sum(t in text for t in topic_terms) / len(topic_terms) >= 0.5


def _split_sentences(text: str) -> list[str]:
    """將中文長段落切分為句子，方便 Demo 模式做高精準抽取式摘要。"""
    parts = re.split(r"(?<=[。！？；])", text)
    return [p.strip() for p in parts if len(p.strip()) >= 12]


# ---------------------------------------------------------------------------
# 缺檔備援知識庫：即使外部使用者下載或部署時沒有 data/report.pdf 也不會當機
# ---------------------------------------------------------------------------

BUILTIN_FALLBACK_CHUNKS: list[dict[str, Any]] = [
    {
        "page": 10,
        "text": (
            "民國114年度營業報告書：2025年技嘉科技營收創歷史新高達到新台幣3,369.37億元，"
            "較2024年2,651.49億元成長27.07%（增加717.88億元）；營業毛利351.85億元（2024年280.92億元，成長25.25%）；"
            "稅後純益121.90億元（2024年97.89億元，成長24.53%）。"
            "2025年負債佔資產比率60.80%（2024年50.51%）、流動比率170.76%、速動比率93.47%、"
            "資產報酬率ROA 10.54%、股東權益報酬率ROE 22.85%、純益率3.94%、基本每股盈餘EPS 18.20元（2024年15.03元）。"
        ),
    },
    {
        "page": 11,
        "text": (
            "產品線布局：主機板AORUS X870 X3D系列導入X3D Turbo Mode 2.0與D5 Bionic Corsa技術；"
            "顯示卡GeForce RTX 50系列以Evolution of Ten為核心，採液態金屬與Hawk Fan風流設計，並推出AORUS AI BOX；"
            "顯示器聚焦高更新率OLED，透過OLED Care機制與保固方案降低燒屏烙印疑慮；"
            "筆記型電腦涵蓋AORUS、AERO與GAMING系列，透過自研GiMATE AI Agent整合效能調校、散熱管理、音訊優化、降噪與隱私保護。"
        ),
    },
    {
        "page": 12,
        "text": (
            "伺服器與2026年經營展望：技鋼科技提供AI、HPC、Cloud、5G伺服器型號，並提供閉環液體冷卻系統及浸沒式冷卻系統散熱解決方案，"
            "持續升級GIGAPOD整櫃級AI超算解決方案協助中大型企業快速導入AI能力。"
            "展望2026年，深化既有核心產品與研發能量；面對全球關稅與貿易環境變動，採取靈活的全球化供應策略，"
            "彈性調整台灣、中國大陸、美國、馬來西亞、印度、巴西等全球各地生產產能並落實在地化組裝，強化供應鏈韌性。"
        ),
    },
    {
        "page": 20,
        "text": "民國114年資產負債表：技嘉科技股份有限公司普通股股本（實收資本額）為新臺幣6,698,889仟元（約66.99億元）。",
    },
]


class _BuiltinFallbackRag:
    """當 data/report.pdf 不存在時的輕量 BM25 備援引擎，確保任何環境都能零門檻啟動。"""

    def __init__(self) -> None:
        from rank_bm25 import BM25Okapi

        self.client = None
        self.chunks = list(BUILTIN_FALLBACK_CHUNKS)
        self.bm25 = BM25Okapi([rag.tokens(c["text"]) for c in self.chunks])
        self.rewrites: dict[str, str] = {}
        self.seconds: dict[str, float] = {}

    def search(self, question: str) -> list[dict[str, Any]]:
        scores = self.bm25.get_scores(rag.tokens(question))
        ranked = sorted(range(len(self.chunks)), key=lambda i: -scores[i])
        return [self.chunks[i] for i in ranked if scores[i] > 0][:4]


def _init_rag_safe(client: Any) -> Any:
    """優先載入正式 PDF RAG；若檔案不存在或無法開啟則自動切換至內建備援知識庫。"""
    if not os.path.exists(config.PDF_PATH):
        return _BuiltinFallbackRag()
    try:
        return rag.Rag(client)
    except (Exception, SystemExit):
        if client is not None:
            try:
                return rag.Rag(None)
            except (Exception, SystemExit):
                pass
        return _BuiltinFallbackRag()


# ---------------------------------------------------------------------------
# 核心代理類別：HybridEISAgent
# ---------------------------------------------------------------------------

class HybridEISAgent:
    """技嘉營運情蒐 Hybrid RAG 對話代理（支援 SQL 精算、PDF 檢索、多輪追問與雙模式降級）。"""

    def __init__(self, use_llm: bool | None = None) -> None:
        # 1. 確保 SQLite 營運戰情資料庫已經建表並載入種子資料
        eis_db.init_db()

        # 2. 決定執行模式：gemini 或 demo（絕不因沒有金鑰、缺 PDF 或網路異常而當機）
        self.mode: str = "demo"
        self.client: Any = None
        api_key = _load_env_key()

        if use_llm is not False and _is_usable_api_key(api_key):
            try:
                client = rag.get_client()
                self.rag = _init_rag_safe(client)
                self.client = client if getattr(self.rag, "client", None) is not None else None
                self.mode = "gemini" if self.client is not None else "demo"
            except (Exception, SystemExit):
                self.rag = _init_rag_safe(None)
                self.client = None
                self.mode = "demo"
        else:
            self.rag = _init_rag_safe(None)
            self.client = None
            self.mode = "demo"

        # 3. 多輪對話狀態儲存：{session_id: {"history": [...], "slots": {...}}}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.base_year: int = BASE_YEAR

    # -----------------------------------------------------------------------
    # 公開狀態與 Session 管理介面
    # -----------------------------------------------------------------------

    def get_status(self) -> dict[str, Any]:
        """回傳系統執行模式、PDF 知識庫段數與資料庫就緒狀態。"""
        return {
            "mode": self.mode,
            "chunks_count": len(self.rag.chunks),
            "db_ready": True,
        }

    def clear_session(self, session_id: str) -> None:
        """清除指定使用者的多輪記憶與狀態槽位。"""
        self.sessions.pop(session_id, None)

    def _get_session(self, session_id: str) -> dict[str, Any]:
        """取得或初始化 session 結構化槽位與歷史對話。"""
        if session_id not in self.sessions:
            self.sessions[session_id] = {
                "history": [],
                "slots": {
                    "product": None,
                    "year": None,
                    "quarter": None,
                    "compare_year": None,
                    "metric": None,
                    "competitor": None,
                    "last_route": None,
                },
            }
        return self.sessions[session_id]

    # -----------------------------------------------------------------------
    # 第一階段：語意實體解析與多輪指代消解
    # -----------------------------------------------------------------------

    def _extract_entities(self, message: str) -> dict[str, Any]:
        """從單輪提問中抽取產品線、競品、年度、季度、比較年度與指標。"""
        text = message.strip()
        lower = text.lower()

        # 1) 產品別名對齊
        product = None
        for canonical, aliases in PRODUCT_ALIASES.items():
            if any(alias in lower for alias in aliases):
                product = canonical
                break

        # 2) 競品別名對齊
        competitor = None
        for canonical, aliases in COMPETITOR_ALIASES.items():
            if any(alias in lower for alias in aliases):
                competitor = canonical
                break

        # 3) 年度解析（顯式西元年 / 民國年 / 相對年：今年2026、去年2025、前年2024、明年2027）
        explicit_years: list[int] = [int(y) for y in re.findall(r"(20\d{2})", text)]
        for roc in re.findall(r"民國\s*(11\d)", text):
            explicit_years.append(1911 + int(roc))
        explicit_years = list(dict.fromkeys(explicit_years))

        year: int | None = None
        compare_year: int | None = None
        out_of_range_year: int | None = None

        for y in explicit_years:
            if y not in VALID_YEARS:
                out_of_range_year = y

        if "明年" in text:
            out_of_range_year = self.base_year + 1

        if len(explicit_years) >= 2:
            sorted_y = sorted(explicit_years, reverse=True)
            year = sorted_y[0]
            compare_year = sorted_y[1]
        elif len(explicit_years) == 1:
            year = explicit_years[0]

        # 處理相對時間詞（以 2026 為基準年）
        if "今年" in text or "本年度" in text:
            if year is None:
                year = self.base_year
            elif year != self.base_year and compare_year is None:
                compare_year = self.base_year

        if "去年" in text or "上年度" in text:
            if re.search(r"[比與跟較]去年", text):
                compare_year = self.base_year - 1
            elif year is None:
                year = self.base_year - 1
            elif year != self.base_year - 1 and compare_year is None:
                compare_year = self.base_year - 1

        if "前年" in text:
            if re.search(r"[比與跟較]前年", text):
                compare_year = self.base_year - 2
            elif year is None:
                year = self.base_year - 2
            elif year != self.base_year - 2 and compare_year is None:
                compare_year = self.base_year - 2

        # 「比前一年」「YoY」「同期」「年增」「多多少」自動設定 compare_year = year - 1
        wants_compare = any(
            kw in lower
            for kw in ("同期", "比前一年", "與前一年", "yoy", "年增", "年減", "多多少", "少多少", "成長幾成", "成長率", "相比", "比較")
        )
        if wants_compare and year is not None and compare_year is None:
            if (year - 1) in VALID_YEARS:
                compare_year = year - 1

        # 4) 季度解析
        quarter: int | None = None
        explicit_full_year = False
        q_patterns = [
            (r"(?:q1|第一季|第1季|第１季)", 1),
            (r"(?:q2|第二季|第2季|第２季)", 2),
            (r"(?:q3|第三季|第3季|第３季)", 3),
            (r"(?:q4|第四季|第4季|第４季)", 4),
        ]
        for pat, q_num in q_patterns:
            if re.search(pat, lower):
                quarter = q_num
                break
        if quarter is None and any(k in text for k in ("全年", "全年度", "整年")):
            explicit_full_year = True

        # 5) 指標抽取（優先順序：特定指標 > 通用指標）
        metric: str | None = None
        for m_name in ("inventory", "market_share", "target", "shipments", "revenue", "annual", "competitor"):
            if any(kw in lower for kw in METRIC_KEYWORDS[m_name]):
                metric = m_name
                break

        # 若提到競品名稱（如華碩/微星/美超微），優先標記競品查詢
        if competitor and metric in (None, "revenue", "competitor"):
            metric = "competitor"
        # 「競品營收表現如何」沒點名哪一家，仍是競品題，不是技嘉產品線題
        elif metric == "revenue" and product is None and any(kw in lower for kw in METRIC_KEYWORDS["competitor"]):
            metric = "competitor"

        # 6) 判斷是否包含 PDF 策略／技術詞或量化概況詞
        has_pdf_cue = any(kw in lower for kw in PDF_KEYWORDS)
        has_quant_cue = (metric is not None) or any(kw in lower for kw in QUANT_OVERVIEW_CUES)

        return {
            "product": product,
            "competitor": competitor,
            "year": year,
            "quarter": quarter,
            "compare_year": compare_year,
            "explicit_full_year": explicit_full_year,
            "metric": metric,
            "wants_compare": wants_compare,
            "out_of_range_year": out_of_range_year,
            "has_pdf_cue": has_pdf_cue,
            "has_quant_cue": has_quant_cue,
        }

    def _is_out_of_scope(self, message: str, extracted: dict[str, Any]) -> tuple[bool, str]:
        """檢查問題是否明顯超出資料年份或技嘉/追蹤競品範圍，防止模型幻覺。"""
        lower = message.lower()

        # 1) 年份超出 2024~2026（例如 2027 年營收、明年財測）
        if extracted["out_of_range_year"] is not None:
            bad_y = extracted["out_of_range_year"]
            return True, f"詢問年份（{bad_y} 年）超出本系統資料期間（2024 Q1 ~ 2026 Q4）。"

        # 2) 非追蹤外部企業（例如台積電營收、鴻海 EPS）
        mentions_gigabyte = any(k in lower for k in ("技嘉", "gigabyte", "技鋼", "aorus", "aero"))
        for ent in OUT_OF_SCOPE_ENTITIES:
            if ent in lower and not mentions_gigabyte:
                return True, f"「{ent}」並非本系統追蹤之技嘉集團或主要競品（華碩／微星／美超微）。"

        # 3) 明顯與營運情蒐無關的閒聊或預測題
        for topic in OUT_OF_SCOPE_TOPICS:
            if topic in lower:
                return True, f"「{topic}」不在營運情蒐戰情資料庫與技嘉年報範圍內。"

        return False, ""

    def _resolve_context(
        self,
        message: str,
        extracted: dict[str, Any],
        prev_slots: dict[str, Any],
    ) -> tuple[dict[str, Any], bool, str]:
        """核心多輪指代消解：判斷是否繼承前輪槽位，並產出可讀的還原後問題。"""
        lower = message.lower().strip()
        has_prior = any(
            prev_slots.get(k) is not None
            for k in ("product", "year", "quarter", "competitor", "metric")
        )

        # 偵測是否為追問句（例如「那營收呢？」「那庫存安全嗎？」「市占率呢？」「那顯示卡呢？」）
        is_short = len(lower) <= 18
        has_followup_word = any(cue in lower for cue in FOLLOW_UP_CUES)
        missing_subject = (
            extracted["product"] is None
            and extracted["competitor"] is None
            and extracted["year"] is None
            and extracted["quarter"] is None
        )
        switched_product_only = (
            extracted["product"] is not None
            and extracted["year"] is None
            and extracted["quarter"] is None
            and extracted["metric"] is None
            and has_followup_word
        )
        switched_period_only = (
            (extracted["year"] is not None or extracted["quarter"] is not None)
            and extracted["product"] is None
            and extracted["metric"] is None
            and has_followup_word
        )

        # 若本輪是獨立的 PDF 文件題（如「技嘉的伺服器用什麼方法散熱？」），不應錯誤繼承前輪 SQL 槽位
        is_standalone_pdf = (
            extracted["has_pdf_cue"]
            and not extracted["has_quant_cue"]
            and not (is_short and has_followup_word and extracted["product"] is None)
        )

        # 若本輪是獨立的年度財報題（如「2025年每股賺多少錢？」「公司欠別人的錢占總資產多少？」）
        is_standalone_annual = (
            extracted["metric"] == "annual"
            and extracted["product"] is None
            and not has_followup_word
        )

        should_inherit = (
            has_prior
            and not is_standalone_pdf
            and not is_standalone_annual
            and (
                (missing_subject and (has_followup_word or is_short))
                or switched_product_only
                or switched_period_only
            )
        )

        resolved = {
            "product": extracted["product"],
            "competitor": extracted["competitor"],
            "year": extracted["year"],
            "quarter": extracted["quarter"],
            "compare_year": extracted["compare_year"],
            "metric": extracted["metric"],
        }
        context_used = False

        if should_inherit:
            # 依序補齊缺漏的槽位
            if resolved["product"] is None and resolved["competitor"] is None and prev_slots.get("product"):
                resolved["product"] = prev_slots["product"]
                context_used = True
            if resolved["competitor"] is None and resolved["product"] is None and prev_slots.get("competitor"):
                resolved["competitor"] = prev_slots["competitor"]
                context_used = True
            if resolved["year"] is None and prev_slots.get("year") is not None:
                resolved["year"] = prev_slots["year"]
                context_used = True
            if (
                resolved["quarter"] is None
                and not extracted["explicit_full_year"]
                and prev_slots.get("quarter") is not None
            ):
                resolved["quarter"] = prev_slots["quarter"]
                context_used = True
            if resolved["compare_year"] is None and prev_slots.get("compare_year") is not None:
                # 查詢庫存安全度時聚焦當期上下限，不一定強制帶 compare_year，但營收/出貨/市占繼承比較年
                if resolved["metric"] != "inventory":
                    resolved["compare_year"] = prev_slots["compare_year"]
                    context_used = True
            if resolved["metric"] is None and not extracted["has_pdf_cue"] and prev_slots.get("metric"):
                resolved["metric"] = prev_slots["metric"]
                context_used = True

        # 組合清晰可讀的「還原後問題」（前端會顯示「🔗 已結合上下文還原為：...」）
        resolved_question = self._build_resolved_question(message, resolved, extracted, context_used)
        return resolved, context_used, resolved_question

    def _build_resolved_question(
        self,
        original: str,
        resolved: dict[str, Any],
        extracted: dict[str, Any],
        context_used: bool,
    ) -> str:
        """將結構化槽位組合成語意精準的繁體中文問題描述。"""
        if not context_used and not (resolved["year"] and resolved["product"]):
            return original

        period = ""
        if resolved["year"]:
            period = f"{resolved['year']} 年" + (f" Q{resolved['quarter']}" if resolved["quarter"] else " 全年")

        subject = resolved["product"] or resolved["competitor"] or "技嘉全產品線"

        if extracted["has_pdf_cue"] and not extracted["has_quant_cue"]:
            return f"{subject} 的技術優勢與策略說明（延續上下文）"

        metric_label = METRIC_LABELS.get(resolved["metric"] or "overview", "營運表現")

        if resolved["compare_year"]:
            cmp_period = f"{resolved['compare_year']} 年" + (
                f" Q{resolved['quarter']}" if resolved["quarter"] else " 全年"
            )
            if extracted["has_pdf_cue"]:
                return f"{period} {subject} {metric_label}（對比 {cmp_period}）與技術策略優勢"
            return f"{period} {subject} {metric_label}與 {cmp_period} 同期比較"

        if period:
            if extracted["has_pdf_cue"]:
                return f"{period} {subject} {metric_label}與技術策略優勢"
            return f"{period} {subject} {metric_label}分析"

        return original

    def _classify_route(
        self,
        message: str,
        extracted: dict[str, Any],
        resolved: dict[str, Any],
        context_used: bool,
    ) -> str:
        """決定查詢路由：OUT_OF_SCOPE / HYBRID / PDF_RAG / SQL。"""
        oos, _ = self._is_out_of_scope(message, extracted)
        if oos:
            return "OUT_OF_SCOPE"

        has_pdf = extracted["has_pdf_cue"]
        has_sql_signal = (
            resolved["metric"] is not None
            or resolved["competitor"] is not None
            or extracted["has_quant_cue"]
        )

        # 特殊修正：問「資本額 / 股本」屬於資產負債表 PDF 內容，走 PDF_RAG
        if any(k in message for k in ("資本額", "股本")):
            return "PDF_RAG"

        # 同時包含量化績效/數字與技術/策略關鍵字 → HYBRID
        if has_pdf and has_sql_signal:
            return "HYBRID"

        # 僅含 PDF 文件技術/策略關鍵字 → PDF_RAG
        if has_pdf:
            return "PDF_RAG"

        # 若明確問到營運指標、競品、年度財報，或延續前輪 SQL 上下文 → SQL
        if has_sql_signal or (context_used and resolved["product"] is not None):
            return "SQL"

        # 若提及產品線加上年份/季度但未明講策略詞 → SQL 概況查詢
        if resolved["product"] is not None and (resolved["year"] is not None or resolved["quarter"] is not None):
            return "SQL"

        # 其餘一般性開放問題交給 PDF_RAG 檢索年報與議事錄
        return "PDF_RAG"

    # -----------------------------------------------------------------------
    # 第二階段 A：SQL 精算引擎（所有算術皆由 SQL + Python 精確計算）
    # -----------------------------------------------------------------------

    def _run_sql_branch(
        self,
        message: str,
        resolved: dict[str, Any],
    ) -> dict[str, Any]:
        """依據解析後的槽位執行唯讀 SQL 查詢並以 Python 計算差額、YoY% 與狀態。"""
        metric = resolved.get("metric")
        product = resolved.get("product")
        competitor = resolved.get("competitor")
        year = resolved.get("year")
        quarter = resolved.get("quarter")
        compare_year = resolved.get("compare_year")

        # 情況 0：問哪個產品最賺錢。沒有各產品獲利，先講清楚，再給有根據的營收排名
        if product is None and competitor is None and any(k in message for k in PRODUCT_PROFIT_CUES):
            eff_year = year or self.base_year
            eff_quarter = quarter if quarter is not None else (4 if eff_year == self.base_year else None)
            res = self._sql_all_products(eff_year, eff_quarter, "revenue")
            res["answer"] = (
                f"{config.NOT_FOUND}各產品的獲利，無法判斷哪個最賺錢。"
                "若改看營收（營收最高不等於最賺錢）：\n" + res["answer"]
            )
            return self._mark_simulated(res, "product_quarterly")

        # 情況 1：競品營收對比。有指定年度但沒指定季度時，回答全年合計
        if metric == "competitor" or competitor is not None:
            eff_quarter = quarter if quarter is not None else (None if year is not None else 4)
            return self._mark_simulated(
                self._sql_competitor(competitor, year or self.base_year, eff_quarter), "competitor_quarterly"
            )

        # 情況 2：年度官方財報指標（EPS、毛利、純益、負債比、ROE、全公司 2025 vs 2024 營收）
        if metric == "annual" or (
            product is None
            and quarter is None
            and year in (2024, 2025)
            and metric in ("revenue", None)
            and any(k in message for k in ("營收", "成長", "賺", "毛利", "純益", "eps", "負債", "roe", "roa", "財報"))
        ):
            return self._sql_annual_financials(message, year)

        # 情況 3：單一產品線查詢（出貨／營收／庫存／市占／目標／綜合）
        if product is not None:
            eff_year = year or self.base_year
            # 若未指定季度：當提到「去年第四季」時 quarter=4；若只講「2025 表現如何」則看全年
            eff_quarter = quarter
            if compare_year is None and metric in ("shipments", "revenue", "market_share", None) and eff_year - 1 in VALID_YEARS:
                compare_year = eff_year - 1
            return self._mark_simulated(
                self._sql_product_metric(
                    product=product,
                    year=eff_year,
                    quarter=eff_quarter,
                    compare_year=compare_year,
                    metric=metric or "overview",
                ),
                "product_quarterly",
            )

        # 情況 4：全公司五大產品線總覽／庫存巡檢／目標達成排行
        eff_year = year or self.base_year
        eff_quarter = quarter if quarter is not None else (4 if eff_year == self.base_year else None)
        return self._mark_simulated(
            self._sql_all_products(eff_year, eff_quarter, metric or "overview"), "product_quarterly"
        )

    @staticmethod
    def _mark_simulated(result: dict[str, Any], table: str) -> dict[str, Any]:
        """在回答內文直接標示模擬資料與根據；查無資料時不必標示。"""
        if result.get("data_table"):
            result["answer"] += "\n" + SIMULATED_NOTE.format(table=table)
        return result

    def _sql_product_metric(
        self,
        product: str,
        year: int,
        quarter: int | None,
        compare_year: int | None,
        metric: str,
    ) -> dict[str, Any]:
        """查詢單一產品線季度或全年明細，並用 Python 精算差額、YoY% 與庫存安全狀態。"""
        years_to_query = sorted({y for y in (year, compare_year) if y in VALID_YEARS})
        placeholders = ",".join("?" for _ in years_to_query)

        if quarter is not None:
            sql = (
                "SELECT year, quarter, product, shipments_k, target_shipments_k, "
                "revenue_bn, target_revenue_bn, market_share_pct, "
                "inventory_k, inv_min_k, inv_max_k, note "
                "FROM product_quarterly "
                f"WHERE product = ? AND quarter = ? AND year IN ({placeholders}) "
                "ORDER BY year ASC"
            )
            params = (product, quarter, *years_to_query)
            sql_display = (
                f"SELECT year, quarter, product, shipments_k, target_shipments_k, "
                f"revenue_bn, target_revenue_bn, market_share_pct, inventory_k, inv_min_k, inv_max_k "
                f"FROM product_quarterly WHERE product = '{product}' AND quarter = {quarter} "
                f"AND year IN ({', '.join(map(str, years_to_query))}) ORDER BY year ASC;"
            )
            period_label = f"{year} Q{quarter}"
            prev_label = f"{compare_year} Q{quarter}" if compare_year else None
        else:
            sql = (
                "SELECT year, product, "
                "ROUND(SUM(shipments_k), 2) AS shipments_k, "
                "ROUND(SUM(target_shipments_k), 2) AS target_shipments_k, "
                "ROUND(SUM(revenue_bn), 2) AS revenue_bn, "
                "ROUND(SUM(target_revenue_bn), 2) AS target_revenue_bn, "
                "ROUND(AVG(market_share_pct), 2) AS market_share_pct, "
                "ROUND(AVG(inventory_k), 2) AS inventory_k, "
                "ROUND(AVG(inv_min_k), 2) AS inv_min_k, "
                "ROUND(AVG(inv_max_k), 2) AS inv_max_k "
                "FROM product_quarterly "
                f"WHERE product = ? AND year IN ({placeholders}) "
                "GROUP BY year, product ORDER BY year ASC"
            )
            params = (product, *years_to_query)
            sql_display = (
                f"SELECT year, product, ROUND(SUM(shipments_k), 2) AS shipments_k, "
                f"ROUND(SUM(revenue_bn), 2) AS revenue_bn, ROUND(AVG(market_share_pct), 2) AS market_share_pct "
                f"FROM product_quarterly WHERE product = '{product}' "
                f"AND year IN ({', '.join(map(str, years_to_query))}) GROUP BY year, product ORDER BY year ASC;"
            )
            period_label = f"{year} 全年"
            prev_label = f"{compare_year} 全年" if compare_year else None

        rows = eis_db.query_readonly(sql, params)
        by_year = {int(r["year"]): r for r in rows}
        curr = by_year.get(year)
        prev = by_year.get(compare_year) if compare_year else None

        if not curr:
            return {
                "answer": f"{config.NOT_FOUND}（資料庫查無 {product} 於 {period_label} 的紀錄）。",
                "sql_used": sql_display,
                "data_table": [],
                "pdf_citations": [],
                "follow_ups": ["2026 Q4 各產品線營運概況如何？", "去年第四季 AI 伺服器出貨比前年同期多多少？"],
            }

        data_table: list[dict[str, Any]] = []
        lines: list[str] = []

        # --- 出貨量精算 ---
        if metric == "shipments":
            c_val = float(curr["shipments_k"])
            t_val = float(curr["target_shipments_k"])
            ach = round((c_val / t_val) * 100, 2) if t_val else 0.0
            if prev:
                p_val = float(prev["shipments_k"])
                diff = round(c_val - p_val, 2)
                yoy = round((diff / p_val) * 100, 2) if p_val else 0.0
                verb = "多出" if diff >= 0 else "減少"
                lines.append(
                    f"【{product}｜{period_label} vs {prev_label} 出貨量精算】\n"
                    f"• {period_label} 出貨量為 **{c_val:,.2f} 千台（K）**，較 {prev_label}（{p_val:,.2f}K）"
                    f"**{verb} {abs(diff):,.2f} 千台（{_format_signed(yoy, '%')} YoY）**。"
                )
                lines.append(f"• 當期目標出貨量為 {t_val:,.2f}K，目標達成率 **{ach:.2f}%**。")
                data_table.append({
                    "產品線": product,
                    "指標": "出貨量 (K)",
                    prev_label: p_val,
                    period_label: c_val,
                    "差額": _format_signed(diff, "K"),
                    "YoY 成長率": _format_signed(yoy, "%"),
                    "目標達成率": f"{ach:.2f}%",
                })
            else:
                lines.append(
                    f"【{product}｜{period_label} 出貨量精算】\n"
                    f"• 實際出貨量：**{c_val:,.2f} 千台（K）**（目標 {t_val:,.2f}K，達成率 **{ach:.2f}%**）。"
                )
                data_table.append({
                    "產品線": product,
                    "期別": period_label,
                    "實際出貨(K)": c_val,
                    "目標出貨(K)": t_val,
                    "目標達成率": f"{ach:.2f}%",
                })
            follow_ups = ["那營收呢？", "那庫存安全嗎？", "市占率呢？"]

        # --- 營收精算 ---
        elif metric == "revenue":
            c_val = float(curr["revenue_bn"])
            t_val = float(curr["target_revenue_bn"])
            ach = round((c_val / t_val) * 100, 2) if t_val else 0.0
            if prev:
                p_val = float(prev["revenue_bn"])
                diff = round(c_val - p_val, 2)
                yoy = round((diff / p_val) * 100, 2) if p_val else 0.0
                verb = "增加" if diff >= 0 else "減少"
                lines.append(
                    f"【{product}｜{period_label} vs {prev_label} 營收精算】\n"
                    f"• {period_label} 營收為 **新台幣 {c_val:,.2f} 億元**，較 {prev_label}（{p_val:,.2f} 億元）"
                    f"**{verb} {abs(diff):,.2f} 億元（{_format_signed(yoy, '%')} YoY）**。"
                )
                lines.append(f"• 當期目標營收為 {t_val:,.2f} 億元，目標達成率 **{ach:.2f}%**。")
                data_table.append({
                    "產品線": product,
                    "指標": "營收 (億元)",
                    prev_label: p_val,
                    period_label: c_val,
                    "差額": _format_signed(diff, " 億元"),
                    "YoY 成長率": _format_signed(yoy, "%"),
                    "目標達成率": f"{ach:.2f}%",
                })
            else:
                lines.append(
                    f"【{product}｜{period_label} 營收精算】\n"
                    f"• 實際營收：**新台幣 {c_val:,.2f} 億元**（目標 {t_val:,.2f} 億元，達成率 **{ach:.2f}%**）。"
                )
                data_table.append({
                    "產品線": product,
                    "期別": period_label,
                    "實際營收(億)": c_val,
                    "目標營收(億)": t_val,
                    "目標達成率": f"{ach:.2f}%",
                })
            follow_ups = ["那庫存安全嗎？", "市占率呢？", f"{product}有什麼技術優勢？"]

        # --- 庫存上下限安全檢查 ---
        elif metric == "inventory":
            inv_k = float(curr["inventory_k"])
            min_k = float(curr["inv_min_k"])
            max_k = float(curr["inv_max_k"])
            status_text, is_safe = _inventory_status_text(inv_k, min_k, max_k)
            lines.append(
                f"【{product}｜{period_label} 庫存水位安全評估】\n"
                f"• 目前庫存量：**{inv_k:,.2f}K**，公司核定安全上下限為 **{min_k:,.2f}K ~ {max_k:,.2f}K**。\n"
                f"• 判定結果：{status_text}"
            )
            if not is_safe:
                lines.append("• 管理建議：請同步查看「警示」分頁之指定主管推播狀態並調整備料／促銷節奏。")
            data_table.append({
                "產品線": product,
                "期別": period_label,
                "目前庫存(K)": inv_k,
                "核定下限(K)": min_k,
                "核定上限(K)": max_k,
                "安全狀態": "安全" if is_safe else ("超標" if inv_k > max_k else "缺貨"),
            })
            follow_ups = ["市占率呢？", "2026 Q4 哪些產品線有庫存異常？", "那顯示卡呢？"]

        # --- 市占率分析 ---
        elif metric == "market_share":
            c_ms = float(curr["market_share_pct"])
            if prev:
                p_ms = float(prev["market_share_pct"])
                diff_pp = round(c_ms - p_ms, 2)
                lines.append(
                    f"【{product}｜{period_label} 市占率分析】\n"
                    f"• {period_label} 市占率為 **{c_ms:.2f}%**，較 {prev_label}（{p_ms:.2f}%）"
                    f"變動 **{_format_signed(diff_pp, ' 個百分點')}**。"
                )
                data_table.append({
                    "產品線": product,
                    "指標": "市占率 (%)",
                    prev_label: f"{p_ms:.2f}%",
                    period_label: f"{c_ms:.2f}%",
                    "變動(百分點)": _format_signed(diff_pp, " pp"),
                })
            else:
                lines.append(f"【{product}｜{period_label} 市占率】\n• 當期預估市占率為 **{c_ms:.2f}%**。")
                data_table.append({
                    "產品線": product,
                    "期別": period_label,
                    "市占率(%)": c_ms,
                })
            follow_ups = ["那庫存安全嗎？", "那營收呢？", "美超微與華碩最新營收表現如何？"]

        # --- 目標達成率 ---
        elif metric == "target":
            c_rev = float(curr["revenue_bn"])
            t_rev = float(curr["target_revenue_bn"])
            c_ship = float(curr["shipments_k"])
            t_ship = float(curr["target_shipments_k"])
            rev_ach = round((c_rev / t_rev) * 100, 2) if t_rev else 0.0
            ship_ach = round((c_ship / t_ship) * 100, 2) if t_ship else 0.0
            lines.append(
                f"【{product}｜{period_label} 目標達成率診斷】\n"
                f"• 營收達成率：**{rev_ach:.2f}%**（實際 {c_rev:,.2f} 億 vs 目標 {t_rev:,.2f} 億，差額 {_format_signed(round(c_rev - t_rev, 2), ' 億')}）。\n"
                f"• 出貨達成率：**{ship_ach:.2f}%**（實際 {c_ship:,.2f}K vs 目標 {t_ship:,.2f}K，差額 {_format_signed(round(c_ship - t_ship, 2), 'K')}）。"
            )
            data_table.extend([
                {
                    "產品線": product,
                    "項目": "營收 (億元)",
                    "實際值": c_rev,
                    "目標值": t_rev,
                    "達成率": f"{rev_ach:.2f}%",
                },
                {
                    "產品線": product,
                    "項目": "出貨量 (K)",
                    "實際值": c_ship,
                    "目標值": t_ship,
                    "達成率": f"{ship_ach:.2f}%",
                },
            ])
            follow_ups = ["那庫存安全嗎？", "市占率呢？", "2026 Q4 全產品線目標達成率如何？"]

        # --- 單產品綜合表現（常用於 HYBRID 或 overview） ---
        else:
            c_rev = float(curr["revenue_bn"])
            t_rev = float(curr["target_revenue_bn"])
            c_ship = float(curr["shipments_k"])
            t_ship = float(curr["target_shipments_k"])
            c_ms = float(curr["market_share_pct"])
            inv_k = float(curr["inventory_k"])
            min_k = float(curr["inv_min_k"])
            max_k = float(curr["inv_max_k"])
            rev_ach = round((c_rev / t_rev) * 100, 2) if t_rev else 0.0
            status_text, _ = _inventory_status_text(inv_k, min_k, max_k)

            rev_yoy_str = ""
            ship_yoy_str = ""
            if prev:
                p_rev = float(prev["revenue_bn"])
                p_ship = float(prev["shipments_k"])
                rev_diff = round(c_rev - p_rev, 2)
                rev_yoy = round((rev_diff / p_rev) * 100, 2) if p_rev else 0.0
                ship_diff = round(c_ship - p_ship, 2)
                ship_yoy = round((ship_diff / p_ship) * 100, 2) if p_ship else 0.0
                rev_yoy_str = f"（較 {prev_label} {_format_signed(rev_diff, ' 億')} / {_format_signed(rev_yoy, '%')} YoY）"
                ship_yoy_str = f"（較 {prev_label} {_format_signed(ship_diff, 'K')} / {_format_signed(ship_yoy, '%')} YoY）"

            lines.append(
                f"【{product}｜{period_label} 綜合營運數據】\n"
                f"• 營收：**{c_rev:,.2f} 億元**{rev_yoy_str}，目標達成率 **{rev_ach:.2f}%**。\n"
                f"• 出貨量：**{c_ship:,.2f}K**{ship_yoy_str}。\n"
                f"• 市占率：**{c_ms:.2f}%**；庫存狀態：{status_text}。"
            )
            row_dict: dict[str, Any] = {
                "產品線": product,
                "期別": period_label,
                "營收(億)": c_rev,
                "營收達成率": f"{rev_ach:.2f}%",
                "出貨(K)": c_ship,
                "市占率(%)": c_ms,
                "庫存(K)": inv_k,
            }
            if prev:
                row_dict["營收YoY"] = _format_signed(
                    round(((c_rev - float(prev["revenue_bn"])) / float(prev["revenue_bn"])) * 100, 2), "%"
                )
            data_table.append(row_dict)
            follow_ups = ["那庫存安全嗎？", "市占率呢？", f"{product}有什麼技術優勢？"]

        return {
            "answer": "\n".join(lines),
            "sql_used": sql_display,
            "data_table": data_table,
            "pdf_citations": [],
            "follow_ups": follow_ups,
        }

    def _sql_all_products(self, year: int, quarter: int | None, metric: str) -> dict[str, Any]:
        """查詢五大產品線整體營運表現、庫存異常或目標達成排行。"""
        if quarter is not None:
            sql = (
                "SELECT product, shipments_k, target_shipments_k, revenue_bn, target_revenue_bn, "
                "market_share_pct, inventory_k, inv_min_k, inv_max_k "
                "FROM product_quarterly WHERE year = ? AND quarter = ? ORDER BY revenue_bn DESC"
            )
            params: tuple[Any, ...] = (year, quarter)
            sql_display = (
                f"SELECT product, shipments_k, target_shipments_k, revenue_bn, target_revenue_bn, "
                f"market_share_pct, inventory_k, inv_min_k, inv_max_k "
                f"FROM product_quarterly WHERE year = {year} AND quarter = {quarter} ORDER BY revenue_bn DESC;"
            )
            period_label = f"{year} Q{quarter}"
        else:
            sql = (
                "SELECT product, "
                "ROUND(SUM(shipments_k), 2) AS shipments_k, "
                "ROUND(SUM(target_shipments_k), 2) AS target_shipments_k, "
                "ROUND(SUM(revenue_bn), 2) AS revenue_bn, "
                "ROUND(SUM(target_revenue_bn), 2) AS target_revenue_bn, "
                "ROUND(AVG(market_share_pct), 2) AS market_share_pct, "
                "ROUND(AVG(inventory_k), 2) AS inventory_k, "
                "ROUND(AVG(inv_min_k), 2) AS inv_min_k, "
                "ROUND(AVG(inv_max_k), 2) AS inv_max_k "
                "FROM product_quarterly WHERE year = ? GROUP BY product ORDER BY revenue_bn DESC"
            )
            params = (year,)
            sql_display = (
                f"SELECT product, ROUND(SUM(shipments_k), 2) AS shipments_k, "
                f"ROUND(SUM(revenue_bn), 2) AS revenue_bn, ROUND(AVG(market_share_pct), 2) AS market_share_pct "
                f"FROM product_quarterly WHERE year = {year} GROUP BY product ORDER BY revenue_bn DESC;"
            )
            period_label = f"{year} 全年"

        rows = eis_db.query_readonly(sql, params)
        if not rows:
            return {
                "answer": f"{config.NOT_FOUND}（查無 {period_label} 營運明細）。",
                "sql_used": sql_display,
                "data_table": [],
                "pdf_citations": [],
                "follow_ups": ["去年第四季 AI 伺服器出貨比前年同期多多少？", "技嘉 2025 年營收多少？"],
            }

        total_rev = round(sum(float(r["revenue_bn"]) for r in rows), 2)
        total_t_rev = round(sum(float(r["target_revenue_bn"]) for r in rows), 2)
        total_ach = round((total_rev / total_t_rev) * 100, 2) if total_t_rev else 0.0

        anomalies: list[str] = []
        data_table: list[dict[str, Any]] = []
        for r in rows:
            rev = float(r["revenue_bn"])
            t_rev = float(r["target_revenue_bn"])
            ach = round((rev / t_rev) * 100, 2) if t_rev else 0.0
            inv = float(r["inventory_k"])
            mn = float(r["inv_min_k"])
            mx = float(r["inv_max_k"])
            if inv > mx:
                inv_flag = "超標"
                anomalies.append(f"{r['product']}庫存超標（{inv:,.1f}K > 上限 {mx:,.1f}K）")
            elif inv < mn:
                inv_flag = "缺貨"
                anomalies.append(f"{r['product']}庫存偏低（{inv:,.1f}K < 下限 {mn:,.1f}K）")
            else:
                inv_flag = "安全"
            if ach < 95.0:
                anomalies.append(f"{r['product']}營收未達標（達成率 {ach:.1f}%）")

            data_table.append({
                "產品線": r["product"],
                "營收(億)": rev,
                "目標(億)": t_rev,
                "達成率": f"{ach:.1f}%",
                "出貨(K)": float(r["shipments_k"]),
                "市占率(%)": float(r["market_share_pct"]),
                "庫存(K)": inv,
                "庫存狀態": inv_flag,
            })

        top = rows[0]
        top_share = round((float(top["revenue_bn"]) / total_rev) * 100, 1) if total_rev else 0.0
        lines = [
            f"【技嘉五大產品線｜{period_label} 營運總覽】",
            f"• 合計營收：**新台幣 {total_rev:,.2f} 億元**（目標 {total_t_rev:,.2f} 億，總達成率 **{total_ach:.2f}%**）。",
            f"• 營收主力：**{top['product']}**（{float(top['revenue_bn']):,.2f} 億元，占整體 **{top_share:.1f}%**）。",
        ]
        if anomalies:
            lines.append("• 異常項目警示：" + "；".join(anomalies) + "。")
        else:
            lines.append("• 異常項目警示：各產品線目標達成與庫存水位均維持正常。")

        return {
            "answer": "\n".join(lines),
            "sql_used": sql_display,
            "data_table": data_table,
            "pdf_citations": [],
            "follow_ups": [
                "去年第四季 AI 伺服器出貨比前年同期多多少？",
                "顯示卡 2026 Q4 庫存安全嗎？",
                "美超微與華碩 2026 Q4 營收表現如何？",
            ],
        }

    def _sql_competitor_full_year(self, competitor: str | None, year: int) -> dict[str, Any]:
        """競品全年營收（四季加總）與年增率；前一年不滿四季時不計算年增率。"""
        condition = "year IN (?, ?)" + (" AND competitor = ?" if competitor else "")
        sql = (
            "SELECT competitor, year, ROUND(SUM(revenue_bn), 2) AS revenue_bn, COUNT(*) AS quarters "
            f"FROM competitor_quarterly WHERE {condition} GROUP BY competitor, year"
        )
        params: tuple[Any, ...] = (year, year - 1) + ((competitor,) if competitor else ())
        rows = eis_db.query_readonly(sql, params)
        sql_display = sql.replace("?, ?", f"{year}, {year - 1}").replace("= ?", f"= '{competitor}'") + ";"
        totals = {(r["competitor"], r["year"]): r for r in rows}
        current = sorted(
            (r for r in rows if r["year"] == year), key=lambda r: float(r["revenue_bn"]), reverse=True
        )
        lines = [f"【競品營運情報｜{year} 全年（四季合計）】"]
        data_table: list[dict[str, Any]] = []
        for r in current:
            rev = float(r["revenue_bn"])
            prev = totals.get((r["competitor"], year - 1))
            yoy_text = "無前一年資料"
            if prev and prev["quarters"] == r["quarters"] == 4 and float(prev["revenue_bn"]):
                yoy_text = _format_signed(round((rev / float(prev["revenue_bn"]) - 1) * 100, 2), "%")
            lines.append(f"• **{r['competitor']}**：全年營收 **{rev:,.2f} 億元**，YoY **{yoy_text}**。")
            data_table.append({
                "競爭對手": r["competitor"],
                "期別": f"{year} 全年",
                "全年營收(億)": rev,
                "YoY(%)": yoy_text,
            })
        return {
            "answer": "\n".join(lines) if current else f"{config.NOT_FOUND}（查無 {year} 年競品資料）。",
            "sql_used": sql_display,
            "data_table": data_table,
            "pdf_citations": [],
            "follow_ups": [
                "2026 Q4 競品營收表現如何？",
                "2026 Q4 各產品線營運概況如何？",
                "美國加關稅，技嘉打算怎麼應對？",
            ],
        }

    def _sql_competitor(self, competitor: str | None, year: int, quarter: int | None) -> dict[str, Any]:
        """查詢主要競品（華碩／微星／美超微）季度營收與 YoY%，並對照技嘉同期表現。"""
        if quarter is None:
            return self._sql_competitor_full_year(competitor, year)
        if competitor:
            sql = (
                "SELECT year, quarter, competitor, revenue_bn, yoy_pct, focus_product, note "
                "FROM competitor_quarterly WHERE competitor = ? AND year = ? AND quarter = ?"
            )
            params: tuple[Any, ...] = (competitor, year, quarter)
            sql_display = (
                f"SELECT year, quarter, competitor, revenue_bn, yoy_pct, focus_product "
                f"FROM competitor_quarterly WHERE competitor = '{competitor}' "
                f"AND year = {year} AND quarter = {quarter};"
            )
        else:
            sql = (
                "SELECT year, quarter, competitor, revenue_bn, yoy_pct, focus_product, note "
                "FROM competitor_quarterly WHERE year = ? AND quarter = ? ORDER BY yoy_pct DESC"
            )
            params = (year, quarter)
            sql_display = (
                f"SELECT year, quarter, competitor, revenue_bn, yoy_pct, focus_product "
                f"FROM competitor_quarterly WHERE year = {year} AND quarter = {quarter} ORDER BY yoy_pct DESC;"
            )

        rows = eis_db.query_readonly(sql, params)
        gb_rows = eis_db.query_readonly(
            "SELECT ROUND(SUM(revenue_bn), 2) AS rev FROM product_quarterly WHERE year = ? AND quarter = ?",
            (year, quarter),
        )
        gb_rev = float(gb_rows[0]["rev"]) if gb_rows and gb_rows[0]["rev"] is not None else 0.0

        if not rows:
            return {
                "answer": f"{config.NOT_FOUND}（查無 {year} Q{quarter} 競品資料）。",
                "sql_used": sql_display,
                "data_table": [],
                "pdf_citations": [],
                "follow_ups": ["2026 Q4 競品營收表現如何？", "2026 Q4 各產品線營運概況如何？"],
            }

        lines = [f"【競品營運情報｜{year} Q{quarter}】（技嘉同期總營收：{gb_rev:,.2f} 億元）"]
        data_table: list[dict[str, Any]] = []
        for r in rows:
            rev = float(r["revenue_bn"])
            yoy = float(r["yoy_pct"])
            lines.append(
                f"• **{r['competitor']}**：季度營收 **{rev:,.2f} 億元**，"
                f"YoY **{_format_signed(yoy, '%')}**（主力戰場：{r['focus_product']}）。"
            )
            data_table.append({
                "競爭對手": r["competitor"],
                "期別": f"{year} Q{quarter}",
                "季度營收(億)": rev,
                "YoY(%)": _format_signed(yoy, "%"),
                "重點產品": r["focus_product"],
            })

        return {
            "answer": "\n".join(lines),
            "sql_used": sql_display,
            "data_table": data_table,
            "pdf_citations": [],
            "follow_ups": [
                "AI 伺服器 2025 表現如何？有什麼技術優勢？",
                "2026 Q4 各產品線庫存安全嗎？",
                "美國加關稅，技嘉打算怎麼應對？",
            ],
        }

    def _sql_annual_financials(self, message: str, year: int | None) -> dict[str, Any]:
        """查詢真實錨定之年度合併財報（2024 vs 2025，源自 data/report.pdf 第 10 頁）。"""
        sql = (
            "SELECT year, revenue_bn, gross_profit_bn, net_income_bn, eps, "
            "debt_ratio, roe, roa, net_margin, current_ratio, quick_ratio "
            "FROM annual_financials ORDER BY year ASC"
        )
        rows = eis_db.query_readonly(sql)
        by_year = {int(r["year"]): r for r in rows}
        y2024 = by_year.get(2024)
        y2025 = by_year.get(2025)

        if not y2025 or not y2024:
            return {
                "answer": f"{config.NOT_FOUND}（年度財報資料表尚未載入）。",
                "sql_used": sql + ";",
                "data_table": [],
                "pdf_citations": [],
                "follow_ups": ["去年第四季 AI 伺服器出貨比前年同期多多少？"],
            }

        target_y = year if year in (2024, 2025) else 2025
        cur = by_year[target_y]
        rev_diff = round(float(y2025["revenue_bn"]) - float(y2024["revenue_bn"]), 2)
        rev_yoy = round((rev_diff / float(y2024["revenue_bn"])) * 100, 2)
        gp_yoy = round(((float(y2025["gross_profit_bn"]) - float(y2024["gross_profit_bn"])) / float(y2024["gross_profit_bn"])) * 100, 2)
        ni_yoy = round(((float(y2025["net_income_bn"]) - float(y2024["net_income_bn"])) / float(y2024["net_income_bn"])) * 100, 2)

        lower = message.lower()
        lines = [f"【技嘉集團真實年度財報（{target_y} 年度，資料來源：民國 114 年度營業報告書 [第10頁]）】"]

        if any(k in lower for k in ("eps", "每股")):
            lines.append(
                f"• {target_y} 年基本每股盈餘（EPS）為 **{float(cur['eps']):.2f} 元**"
                f"（2024 年為 {float(y2024['eps']):.2f} 元，2025 年為 {float(y2025['eps']):.2f} 元）[第10頁]。"
            )
        elif any(k in lower for k in ("負債", "欠別人的錢")):
            lines.append(
                f"• {target_y} 年負債佔資產比率為 **{float(cur['debt_ratio']):.2f}%**"
                f"（2024 年為 {float(y2024['debt_ratio']):.2f}%，2025 年為 {float(y2025['debt_ratio']):.2f}%）[第10頁]。"
            )
        elif any(k in lower for k in ("roe", "股東權益", "roa", "報酬率")):
            lines.append(
                f"• {target_y} 年股東權益報酬率（ROE）為 **{float(cur['roe']):.2f}%**、"
                f"資產報酬率（ROA）為 **{float(cur['roa']):.2f}%** [第10頁]。"
            )
        else:
            lines.append(
                f"• 2025 年營業收入達 **新台幣 {float(y2025['revenue_bn']):,.2f} 億元**，"
                f"較 2024 年（{float(y2024['revenue_bn']):,.2f} 億元）增加 **{rev_diff:,.2f} 億元（+{rev_yoy:.2f}%，約成長 {rev_yoy / 10:.2f} 成）** [第10頁]。"
            )
            lines.append(
                f"• 2025 年營業毛利 **{float(y2025['gross_profit_bn']):,.2f} 億元**（+{gp_yoy:.2f}%）、"
                f"稅後純益 **{float(y2025['net_income_bn']):,.2f} 億元**（+{ni_yoy:.2f}%）、"
                f"基本每股盈餘 **EPS {float(y2025['eps']):.2f} 元** [第10頁]。"
            )

        data_table = [
            {
                "財報項目": "營業收入 (億元)",
                "2024年": float(y2024["revenue_bn"]),
                "2025年": float(y2025["revenue_bn"]),
                "YoY / 變動": f"+{rev_yoy:.2f}%",
            },
            {
                "財報項目": "營業毛利 (億元)",
                "2024年": float(y2024["gross_profit_bn"]),
                "2025年": float(y2025["gross_profit_bn"]),
                "YoY / 變動": f"+{gp_yoy:.2f}%",
            },
            {
                "財報項目": "稅後純益 (億元)",
                "2024年": float(y2024["net_income_bn"]),
                "2025年": float(y2025["net_income_bn"]),
                "YoY / 變動": f"+{ni_yoy:.2f}%",
            },
            {
                "財報項目": "基本每股盈餘 EPS (元)",
                "2024年": float(y2024["eps"]),
                "2025年": float(y2025["eps"]),
                "YoY / 變動": _format_signed(round(float(y2025["eps"]) - float(y2024["eps"]), 2), " 元"),
            },
            {
                "財報項目": "負債佔資產比率 (%)",
                "2024年": float(y2024["debt_ratio"]),
                "2025年": float(y2025["debt_ratio"]),
                "YoY / 變動": _format_signed(round(float(y2025["debt_ratio"]) - float(y2024["debt_ratio"]), 2), " pp"),
            },
            {
                "財報項目": "股東權益報酬率 ROE (%)",
                "2024年": float(y2024["roe"]),
                "2025年": float(y2025["roe"]),
                "YoY / 變動": _format_signed(round(float(y2025["roe"]) - float(y2024["roe"]), 2), " pp"),
            },
        ]

        # 順帶附上第 10 頁 PDF 引用作為真實財報佐證
        p10_chunks = [c for c in self.rag.chunks if c["page"] == 10]
        citations = (
            [{"page": 10, "snippet": _make_snippet(p10_chunks[1]["text"] if len(p10_chunks) > 1 else p10_chunks[0]["text"])}]
            if p10_chunks
            else []
        )

        return {
            "answer": "\n".join(lines),
            "sql_used": sql + ";",
            "data_table": data_table,
            "pdf_citations": citations,
            "follow_ups": [
                "去年第四季 AI 伺服器出貨比前年同期多多少？",
                "技嘉的伺服器用什麼方法散熱？",
                "美國加關稅，技嘉打算怎麼應對？",
            ],
        }

    # -----------------------------------------------------------------------
    # 第二階段 B：PDF RAG 檢索引擎（複用 rag.Rag + Demo 自動抽取降級）
    # -----------------------------------------------------------------------

    def _expand_pdf_query_for_demo(self, question: str) -> str:
        """Demo 模式專用：替口語提問補上財報正式詞彙，提升 BM25 召回率。"""
        lower = question.lower()
        extras: list[str] = []
        for triggers, boost_terms in DEMO_PDF_EXPANSIONS:
            if any(t in lower for t in triggers):
                extras.append(boost_terms)
        return f"{question} {' '.join(extras)}".strip() if extras else question

    def _synthesize_demo_pdf_answer(self, question: str, found: list[dict[str, Any]]) -> str:
        """Demo 模式：從 rag.Rag 檢索出的段落中抽取最相關句段並強制附上 [第N頁] 頁碼。"""
        if not found:
            return config.NOT_FOUND

        q_tokens = set(rag.tokens(self._expand_pdf_query_for_demo(question)))
        scored: list[tuple[float, int, str]] = []

        # 針對常見高頻主題優先強化頁碼與句子精準度
        for rank, chunk in enumerate(found[:4]):
            page = int(chunk["page"])
            text = chunk["text"]
            # 資產負債表等數字表格沒有句號，直接保留精簡段落
            sentences = _split_sentences(text)
            if not sentences:
                scored.append((3.0 - rank * 0.4, page, _make_snippet(text, 180)))
                continue
            for s in sentences:
                s_tokens = set(rag.tokens(s))
                overlap = len(q_tokens & s_tokens)
                bonus = max(0.0, 1.5 - rank * 0.35)
                if "普通股股本" in s and any(k in question for k in ("資本額", "股本")):
                    overlap += 8
                score = overlap + bonus
                scored.append((score, page, s))

        scored.sort(key=lambda x: -x[0])

        picked_lines: list[str] = []
        seen_texts: set[str] = set()
        for _, page, sent in scored:
            clean = sent.strip()
            if clean in seen_texts:
                continue
            seen_texts.add(clean)
            picked_lines.append(f"• {clean} [第{page}頁]")
            if len(picked_lines) >= 3:
                break

        if not picked_lines:
            top = found[0]
            picked_lines.append(f"• {_make_snippet(top['text'], 200)} [第{top['page']}頁]")

        # 特殊友善補充：資本額換算億元（普通股股本 6,698,889 仟元 = 66.99 億元）
        header = "根據技嘉科技 115 年股東常會議事錄暨 114 年度營業報告書記載："
        if any(k in question for k in ("資本額", "股本")) and any("6,698,889" in c["text"] for c in found):
            top_p = next(c["page"] for c in found if "6,698,889" in c["text"])
            return (
                f"{header}\n"
                f"• 技嘉科技普通股股本（實收資本額）為 **新台幣 6,698,889 仟元（約 66.99 億元）** [第{top_p}頁]。"
            )

        return header + "\n" + "\n".join(picked_lines)

    def _run_pdf_branch(self, question: str, override_api_key: str | None = None) -> dict[str, Any]:
        """執行 PDF 檢索與回答；支援使用者自帶金鑰，Gemini 呼叫失敗（含 429）時自動無縫降級為 Demo 抽取回答。"""
        effective_query = (
            question if self.mode == "gemini" else self._expand_pdf_query_for_demo(question)
        )

        # 若外部使用者於瀏覽器自帶個人 GEMINI_API_KEY（不落地儲存），即時以暫時 Client 生成高階回答
        if override_api_key and _is_usable_api_key(override_api_key):
            found = self.rag.search(self._expand_pdf_query_for_demo(question))
            if found:
                try:
                    from google import genai

                    tmp_client = genai.Client(
                        api_key=override_api_key.strip(),
                        http_options={"timeout": config.TIMEOUT * 1000},
                    )
                    context = "\n\n".join(f"[第{c['page']}頁]\n{c['text']}" for c in found)
                    reply = tmp_client.interactions.create(
                        model=config.CHAT_MODEL,
                        timeout=config.TIMEOUT,
                        system_instruction=(
                            "你是技嘉營運資料的查詢助手，只能根據提供的資料回答，不可使用自己的知識。"
                            "用繁體中文簡短回答，數字要帶單位和年度，每個事實後標示 [第N頁]。"
                            f"資料不足以回答時，只輸出「{config.NOT_FOUND}」。"
                        ),
                        input=f"資料：\n{context}\n\n問題：{question}",
                    ).output_text.strip()
                    citations = [
                        {"page": int(c["page"]), "snippet": _make_snippet(c["text"])}
                        for c in found[:4]
                    ]
                    return {
                        "answer": reply or config.NOT_FOUND,
                        "pdf_citations": citations,
                        "follow_ups": self._suggest_pdf_followups(question),
                    }
                except Exception:
                    pass

        # Gemini 模式優先嘗試呼叫 rag.Rag.answer()
        if self.mode == "gemini" and getattr(self.rag, "client", None) is not None:
            try:
                res = self.rag.answer(question)
                found = res.get("found", [])
                citations = [
                    {"page": int(c["page"]), "snippet": _make_snippet(c["text"])}
                    for c in found[:4]
                ]
                return {
                    "answer": res.get("answer") or config.NOT_FOUND,
                    "pdf_citations": citations,
                    "follow_ups": self._suggest_pdf_followups(question),
                }
            except Exception:
                # 遇到 API 限流 (429) / 逾時 / 金鑰異常 → 優雅降級為 Demo 模式
                self.mode = "demo"
                self.rag.client = None
                effective_query = self._expand_pdf_query_for_demo(question)

        # Demo 模式（或降級後）：直接複用 self.rag.search() 的 BM25 檢索
        found = self.rag.search(effective_query)
        recognized = effective_query != question   # 有對應到同義詞表的主題，代表文件談過
        if not found or not (recognized or _document_covers(question, found[:4])):
            return {
                "answer": config.NOT_FOUND,
                "pdf_citations": [],
                "follow_ups": [
                    "技嘉的伺服器用什麼方法散熱？",
                    "美國加關稅，技嘉打算怎麼應對？",
                ],
            }

        answer_text = self._synthesize_demo_pdf_answer(question, found)
        citations = [
            {"page": int(c["page"]), "snippet": _make_snippet(c["text"])}
            for c in found[:4]
        ]
        return {
            "answer": answer_text,
            "pdf_citations": citations,
            "follow_ups": self._suggest_pdf_followups(question),
        }

    def _suggest_pdf_followups(self, question: str) -> list[str]:
        """根據 PDF 提問主題提供 3 個高價值引導追問。"""
        if any(k in question for k in ("散熱", "伺服器", "gigapod")):
            return [
                "去年第四季 AI 伺服器出貨比前年同期多多少？",
                "大公司想快速用上AI，技嘉有什麼產品可以賣給他們？",
                "美國加關稅，技嘉打算怎麼應對？",
            ]
        if any(k in question for k in ("關稅", "供應鏈", "展望")):
            return [
                "技嘉 2025 年營收多少？比前一年成長幾成？",
                "AI 伺服器 2025 表現如何？有什麼技術優勢？",
                "2026 Q4 各產品線營運概況如何？",
            ]
        return [
            "去年第四季 AI 伺服器出貨比前年同期多多少？",
            "技嘉的伺服器用什麼方法散熱？",
            "美國加關稅，技嘉打算怎麼應對？",
        ]

    # -----------------------------------------------------------------------
    # 主入口：ask()
    # -----------------------------------------------------------------------

    def ask(
        self,
        session_id: str,
        message: str,
        input_mode: str = "text",
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """處理單輪或多輪使用者問答，回傳完整結構化結果（含 SQL 表格、PDF 引用與推薦追問）。"""
        t0 = time.time()
        clean_msg = message.strip()
        session = self._get_session(session_id)
        prev_slots = session["slots"]

        # 1. 先檢查是否明顯超出系統資料範圍（避免將台積電／2027年等題目誤套用前輪上下文）
        extracted = self._extract_entities(clean_msg)
        oos, oos_reason = self._is_out_of_scope(clean_msg, extracted)
        if oos:
            resolved = {
                "product": None,
                "competitor": None,
                "year": None,
                "quarter": None,
                "compare_year": None,
                "metric": None,
            }
            context_used = False
            resolved_question = clean_msg
            route = "OUT_OF_SCOPE"
        else:
            # 2. 結合 Session 歷史槽位進行指代消解並決定意圖路由
            resolved, context_used, resolved_question = self._resolve_context(
                clean_msg, extracted, prev_slots
            )
            route = self._classify_route(clean_msg, extracted, resolved, context_used)

        sql_used: str | None = None
        data_table: list[dict[str, Any]] = []
        pdf_citations: list[dict[str, Any]] = []
        follow_ups: list[str] = []
        answer_text: str = ""

        # 3. 依路由執行對應引擎
        if route == "OUT_OF_SCOPE":
            answer_text = (
                f"{config.NOT_FOUND}。{oos_reason}\n"
                "本系統可回答：技嘉 2024 Q1 ~ 2026 Q4 各產品線出貨／營收／庫存／市占、"
                "華碩／微星／美超微競品對比，以及民國 114 年度營業報告書與議事錄內容。"
            )
            follow_ups = [
                "去年第四季 AI 伺服器出貨比前年同期多多少？",
                "技嘉 2025 年營收多少？比前一年成長幾成？",
                "美國加關稅，技嘉打算怎麼應對？",
            ]

        elif route == "SQL":
            sql_res = self._run_sql_branch(clean_msg, resolved)
            answer_text = sql_res["answer"]
            sql_used = sql_res["sql_used"]
            data_table = sql_res["data_table"]
            pdf_citations = sql_res.get("pdf_citations", [])
            follow_ups = sql_res.get("follow_ups", [])

        elif route == "PDF_RAG":
            pdf_query = resolved_question if context_used else clean_msg
            pdf_res = self._run_pdf_branch(pdf_query, override_api_key=api_key)
            answer_text = pdf_res["answer"]
            pdf_citations = pdf_res["pdf_citations"]
            follow_ups = pdf_res["follow_ups"]

        else:  # HYBRID：同時結合 SQL 精算數據與 PDF 年報策略／技術優勢
            sql_res = self._run_sql_branch(clean_msg, resolved)
            pdf_topic = (
                f"{resolved['product']} 技術優勢 散熱 策略 產品特色 {clean_msg}"
                if resolved.get("product")
                else clean_msg
            )
            pdf_res = self._run_pdf_branch(pdf_topic, override_api_key=api_key)

            sql_used = sql_res["sql_used"]
            data_table = sql_res["data_table"]
            pdf_citations = pdf_res["pdf_citations"] or sql_res.get("pdf_citations", [])
            answer_text = (
                "【營運數據精算（SQL 資料庫）】\n"
                f"{sql_res['answer']}\n\n"
                "【技術優勢與策略脈絡（年報 PDF 文件）】\n"
                f"{pdf_res['answer']}"
            )
            follow_ups = [
                "那庫存安全嗎？",
                "市占率呢？",
                "美國加關稅，技嘉打算怎麼應對？",
            ]

        # 4. 更新 Session Memory 槽位（OUT_OF_SCOPE 不覆蓋原本有效的對話上下文）
        if route != "OUT_OF_SCOPE":
            if resolved.get("product") is not None:
                prev_slots["product"] = resolved["product"]
            if resolved.get("competitor") is not None:
                prev_slots["competitor"] = resolved["competitor"]
            if resolved.get("year") is not None:
                prev_slots["year"] = resolved["year"]
            if resolved.get("quarter") is not None:
                prev_slots["quarter"] = resolved["quarter"]
            elif extracted.get("explicit_full_year"):
                prev_slots["quarter"] = None
            if resolved.get("compare_year") is not None:
                prev_slots["compare_year"] = resolved["compare_year"]
            if resolved.get("metric") is not None:
                prev_slots["metric"] = resolved["metric"]
            prev_slots["last_route"] = route

        session["history"].append({"role": "user", "text": clean_msg, "route": route})
        session["history"].append({"role": "assistant", "text": answer_text, "route": route})
        if len(session["history"]) > 20:
            session["history"] = session["history"][-20:]

        latency_sec = round(time.time() - t0, 3)

        active_mode = "gemini" if (api_key and _is_usable_api_key(api_key)) else self.mode
        return {
            "session_id": session_id,
            "mode": active_mode,
            "input_mode": input_mode,
            "original_question": clean_msg,
            "resolved_question": resolved_question,
            "context_used": context_used,
            "route": route,
            "answer": answer_text,
            "sql_used": sql_used,
            "data_table": data_table,
            "pdf_citations": pdf_citations,
            "follow_up_suggestions": follow_ups[:3],
            "latency_sec": latency_sec,
            "disclaimer": DATA_DISCLAIMER,
        }
