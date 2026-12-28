"""跑 tests/questions.csv，結果寫到 results 資料夾。自動判分只是初評，最後要人工看過。"""
import csv
import re
import sys
import time

import config
from rag import Rag, get_client


def clean(text):
    return re.sub(r"[\s,，]", "", text)


def main(search_only=False, output="results/最新測試.csv"):
    rag = Rag(None if search_only else get_client())
    with open("tests/questions.csv", encoding="utf-8-sig") as f:
        questions = list(csv.DictReader(f))
    rows = []
    for q in questions:
        evidence = [clean(e) for e in q["evidence"].split("|") if e]

        def has_evidence(chunk):
            return any(e in clean(chunk["text"]) for e in evidence)

        true_pages = {c["page"] for c in rag.chunks if has_evidence(c)}
        found = rag.search(q["question"])
        row = {"id": q["id"], "question": q["question"], "expected": q["accept"],
               "true_pages": sorted(true_pages),
               "found_it": any(map(has_evidence, found)) if evidence else ""}
        if not search_only:
            r = rag.answer(q["question"], found)
            if q["type"] == "人工判斷":
                right, page_ok = "", ""
            elif evidence:
                right = any(clean(a) in clean(r["answer"]) for a in q["accept"].split("|"))
                page_ok = bool(r["pages"]) and set(r["pages"]) <= true_pages
            else:
                right, page_ok = config.NOT_FOUND in r["answer"], ""
            row.update(rewritten=rag.rewrites.get(q["question"], ""),
                       **{f"秒_{k}": round(v, 1) for k, v in rag.seconds.items()})
            row.update(answer=r["answer"], pages=r["pages"], answer_ok=right,
                       page_ok=page_ok, my_check="")
        rows.append(row)
        print(q["id"], {k: row[k] for k in ("found_it", "answer_ok", "page_ok") if k in row}, flush=True)
        if not search_only:
            time.sleep(config.PAUSE)
    with open(output, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    has_answer = [r for r in rows if r["found_it"] != ""]
    print(f"\n搜尋找到答案：{sum(r['found_it'] for r in has_answer)}/{len(has_answer)}")
    graded = [r for r in rows if r.get("answer_ok", "") != ""]
    if not search_only:
        print(f"回答正確（初評）：{sum(r['answer_ok'] for r in graded)}/{len(graded)}（另有 {len(rows) - len(graded)} 題人工判斷）")
        print(f"頁碼正確（初評）：{sum(r['page_ok'] for r in has_answer)}/{len(has_answer)}")
    return {"搜尋": sum(r["found_it"] for r in has_answer),
            "回答": sum(r["answer_ok"] for r in graded),
            "頁碼": sum(bool(r.get("page_ok")) for r in has_answer), "段數": len(rag.chunks),
            "題數": len(graded), "有答案題數": len(has_answer),
            "平均秒數": round(sum(v for r in rows for k, v in r.items() if k.startswith("秒_")) / len(rows), 1)}


if __name__ == "__main__":
    main("--search-only" in sys.argv)
