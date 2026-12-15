# -*- coding: utf-8 -*-
"""检索回归基准：20 查询的 recall@1 / recall@5 / MRR。跑基准=复习核心记忆（recall 命中回能+巩固）。"""
import json, urllib.request

BENCH = [
    ("钢筋取样", 1), ("续播桶归属优先级", 9), ("TVBox 接入固定管线", 13), ("止浆带关键技术", 18),
    ("镀锌层厚度标准", 28), ("C30养护龄期", 29), ("焊接力学性能试验抽样", 32), ("焊接检验批划分", 36),
    ("壁纸帧率契约", 10), ("工法申报材料", 20),
    ("质量部交付硬规则", 2), ("drpyS 引擎核心设计", 5), ("TVBox 风险边界", 7), ("续播桶模型", 8),
    ("TVBox 源池摸底", 15), ("止浆带经济指标", 19), ("技术部工作依据标准", 21), ("焊接外观检查", 31),
    ("接头允许偏差", 33), ("抗拉强度要求", 37),
]

def run_bench(host="127.0.0.1", port=8765):
    r1 = r5 = 0
    mrr = 0.0
    misses = []
    for q, want in BENCH:
        url = f"http://{host}:{port}/recall"
        req = urllib.request.Request(url, data=json.dumps({"query": q, "limit": 5}).encode("utf-8"), headers={"Content-Type": "application/json"})
        try:
            j = json.loads(urllib.request.urlopen(req, timeout=10).read())
        except Exception as e:
            misses.append(f"{q}:ERR {e}")
            continue
        ids = [x["id"] for x in j.get("entries", [])]
        if ids and ids[0] == want:
            r1 += 1
        if want in ids:
            r5 += 1
            mrr += 1.0 / (ids.index(want) + 1)
        else:
            misses.append(f"{q}:want{want} got{ids[:3]}")
    return {"recall_at_1": r1, "recall_at_5": r5, "mrr": round(mrr / len(BENCH), 3), "total": len(BENCH), "misses": misses}

if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(run_bench(), ensure_ascii=False))