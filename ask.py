"""互動提問。python ask.py --search-only 只看搜尋結果，不需要金鑰。"""
import sys

from rag import Rag, get_client

search_only = "--search-only" in sys.argv
rag = Rag(None if search_only else get_client())
print("\n技嘉資料問答工具")
print("資料來源：技嘉 115 年股東常會議事錄（內容為 2025 年度）")
print("在下面打字，按 Enter 送出。什麼都不打直接按 Enter 就會離開。")
while question := input("\n請輸入問題：").strip():
    if search_only:
        for c in rag.search(question):
            print(f"  [第{c['page']}頁] {c['text'][:80]}…")
        continue
    print("查詢中……", flush=True)
    try:
        result = rag.answer(question)
    except Exception as error:      # 單題失敗不關閉程式
        print(f"這題查詢失敗（{type(error).__name__}），可以再問一次。")
        continue
    print("\n回答：" + result["answer"])
    if question in rag.rewrites:
        print("（搜尋時改寫成：" + rag.rewrites[question] + "）")
    if result["bad_pages"]:
        print("注意：引用了沒有提供給它的頁碼", result["bad_pages"])
