"""比較有沒有 AI 改寫，其他設定都相同。結果寫到 results/改寫_總表.csv。"""
import csv

import config
from tests import evaluate

table = []
for name, on in [("沒有", False), ("有", True)]:
    print(f"\n===== {name} =====", flush=True)
    config.REWRITE = on
    table.append({"設計": name, **evaluate.main(output=f"results/改寫_{name}.csv")})
    with open("results/改寫_總表.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, table[0].keys())
        writer.writeheader()
        writer.writerows(table)
print()
for row in table:
    print(row)
