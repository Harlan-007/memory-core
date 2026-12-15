# dream.py：离线做梦（dreaming）——L0 原话→L1 条目的整理报告：待归并、相似可合并、salient、僵尸记忆
# 无 LLM 版：纯向量相似度 + 能量衰减规则，只出报告不动数据（整理需判断，由人/主 agent 决定是否执行）
import sqlite3, os, datetime, re
import numpy as np
from embedding import cosine

DATA = os.environ.get("MEMORY_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
DB = os.path.join(DATA, "memory.db")
DECAY_PER_DAY = 0.9
MERGE_SIM = 0.90      # 向量相似度 > 此值且字符重叠高 → 可合并候选（embeddinggemma 对同主题不同条款判分偏高，加字面约束）
CHAR_SIM = 0.5        # 字符 bigram Dice > 此值 → 字面近重复（同主题不同条款通常 <0.4）
SUSPECT_SIM = 0.80    # 弱关联下限：向量相似度在此区间且字面不同 → 疑似隐藏关联（同主题不同条款）
SALIENT_ENERGY = 0.7  # 能量 > 此值 → salient（被频繁召回回能）
ZOMBIE_ENERGY = 0.05  # 能量 < 此值 → 僵尸（久未召回，可作废候选）

def current_energy(energy, last_access):
    if not last_access:
        return energy or 1.0
    try:
        days = (datetime.datetime.now() - datetime.datetime.fromisoformat(last_access)).total_seconds() / 86400
    except Exception:
        days = 0.0
    return (energy or 1.0) * (DECAY_PER_DAY ** max(0.0, days))

def char_similarity(a, b):
    """字符 bigram 重叠度（Dice 系数）：辅助判断字面是否近重复"""
    def bigrams(t):
        t = re.sub(r"\s+", "", t)
        return set(t[i:i + 2] for i in range(len(t) - 1))
    A, B = bigrams(a), bigrams(b)
    if not A or not B:
        return 0.0
    return 2 * len(A & B) / (len(A) + len(B))


def dream():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    # 1) 待归并原话：messages 还没被任何条目引用
    orphans = [dict(x) for x in c.execute(
        "SELECT id, content, role, source, created_at FROM messages m "
        "WHERE NOT EXISTS (SELECT 1 FROM entry_sources es WHERE es.message_id = m.id) AND (m.source IS NULL OR m.source NOT LIKE '%iteration%') ORDER BY id").fetchall()]
    # 2) 活跃 final 条目（排除作废与错/过时标记）
    finals = [dict(x) for x in c.execute(
        "SELECT id, content, energy, last_access FROM entries WHERE status='final' "
        "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated')) "
        "ORDER BY id").fetchall()]
    # 2b) 合并候选含 draft：draft 也可能有真重复（如文档标题句），纳入两两比较
    actives = [dict(x) for x in c.execute(
        "SELECT id, content, energy, last_access FROM entries WHERE status IN ('final','draft') "
        "AND (tag IS NULL OR (tag NOT LIKE 'summary:%' AND tag NOT LIKE 'distill:%')) "
        "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated')) "
        "ORDER BY id").fetchall()]
    vecs = {eid: np.frombuffer(blob, dtype=np.float32) for eid, blob in c.execute("SELECT entry_id, vector FROM entry_vectors").fetchall()}
    # 3) 相似可合并：两两余弦 > MERGE_SIM
    merges = []
    n = len(actives)
    for i in range(n):
        for j in range(i + 1, n):
            a, b = actives[i], actives[j]
            if a["id"] in vecs and b["id"] in vecs:
                s = cosine(vecs[a["id"]], vecs[b["id"]])
                if s > MERGE_SIM and char_similarity(a["content"] or "", b["content"] or "") > CHAR_SIM:
                    merges.append({"a": a["id"], "b": b["id"], "sim": round(float(s), 3),
                                   "a_content": a["content"][:40], "b_content": b["content"][:40]})
    # 3b) 弱关联发现：语义相关但字面不同（同主题不同条款），提示隐藏关联
    suspects = []
    for i in range(n):
        for j in range(i + 1, n):
            a, b = actives[i], actives[j]
            if a["id"] in vecs and b["id"] in vecs:
                s = cosine(vecs[a["id"]], vecs[b["id"]])
                if SUSPECT_SIM <= s <= MERGE_SIM and char_similarity(a["content"] or "", b["content"] or "") < CHAR_SIM:
                    suspects.append({"a": a["id"], "b": b["id"], "sim": round(float(s), 3),
                                     "a_content": a["content"][:40], "b_content": b["content"][:40]})
    suspects.sort(key=lambda x: -x["sim"])
    suspects = suspects[:20]
    # 4) salient / 僵尸：按当前能量
    salients, zombies = [], []
    for f in finals:
        e = current_energy(f["energy"], f["last_access"])
        row = {"id": f["id"], "energy": round(e, 3), "content": f["content"][:40]}
        if e > SALIENT_ENERGY:
            salients.append(row)
        elif e < ZOMBIE_ENERGY:
            zombies.append(row)
    c.close()
    suggestions = []
    if merges:
        suggestions.append(f"合并 {len(merges)} 对重复条目")
    if zombies:
        suggestions.append(f"归档 {len(zombies)} 条僵尸记忆")
    if orphans:
        suggestions.append(f"提取 {len(orphans)} 条孤儿原话")
    if suspects:
        suggestions.append(f"审视 {len(suspects)} 对弱关联（同主题不同条款，建议保持独立）")
    if salients:
        suggestions.append(f"核心记忆 {len(salients)} 条，保持巩固")
    if not (merges or zombies or orphans or suspects):
        suggestions.append("记忆库健康，无需整理")
    return {"orphans": orphans, "merges": merges, "suspects": suspects, "salients": salients, "zombies": zombies, "suggestions": suggestions}
