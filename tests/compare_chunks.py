"""比較四種切段方式，其他設定都相同。結果寫到 results/切段_總表.csv。"""
import csv
import sys

import config
from tests import evaluate

DESIGNS = [("A_200字", "字數", 200, 40), ("B_400字", "字數", 400, 80),
           ("C_800字", "字數", 800, 160), ("D_按主題", "主題", 800, 160)]

search_only = "--search-only" in sys.argv
table = []
main_index = config.INDEX_PATH
config.REWRITE = False      # 這個比較是在加入改寫之前做的
for name, by, size, overlap in DESIGNS:
    print(f"\n===== {name} =====", flush=True)
    config.CHUNK_BY, config.CHUNK_SIZE, config.CHUNK_OVERLAP = by, size, overlap
    if by == "字數":      # 按主題就是正式設定，直接用現有索引
        config.INDEX_PATH = f"data/index_{name}.npz"
    else:
        config.INDEX_PATH = main_index
    score = evaluate.main(search_only, f"results/切段_{name}.csv")
    table.append({"切法": name, **score})
    with open("results/切段_總表.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, table[0].keys())
        writer.writeheader()
        writer.writerows(table)

print("\n切法 / 段數 / 搜尋(滿分8) / 回答(滿分10) / 頁碼(滿分8)")
for row in table:
    print(row["切法"], row["段數"], row["搜尋"], row["回答"], row["頁碼"], sep="  ")
