"""所有設計決定都放在這裡，改完存檔再重跑即可。"""

PDF_PATH = "data/report.pdf"
INDEX_PATH = "data/index.npz"

# 決定 1：一段切多長（字數）。太短會缺上下文，太長會混進不相關的內容
CHUNK_BY = "主題"         # "字數" = 固定長度；"主題" = 遇到標題才切，超過 CHUNK_SIZE 才再切
CHUNK_SIZE = 800
CHUNK_OVERLAP = 160       # 相鄰兩段重疊幾個字，避免答案剛好被切斷

# 決定 2：搜尋方式。1.0 = 只看意思，0.0 = 只看關鍵字，中間 = 兩種混合
MEANING_WEIGHT = 0.5

# 決定 3：搜尋前先請 AI 把口語改成財報用詞，原問題也會一起搜尋
REWRITE = True

# 每題最多給 AI 看多少字（用字數而不是段數，不同切法才能公平比較）
CONTEXT_CHARS = 2000

# 決定 4：找不到答案時要說的話
NOT_FOUND = "資料中找不到"

EMBED_MODEL = "gemini-embedding-2"
EMBED_DIM = 768
CHAT_MODEL = "gemini-3.5-flash-lite"   # 免費額度較大，才夠比較多種設計
TIMEOUT = 60          # 每次最多等幾秒
PAUSE = 5             # 每題之間停幾秒，避免超過每分鐘上限
