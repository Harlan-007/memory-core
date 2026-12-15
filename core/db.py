# -*- coding: utf-8 -*-
"""memory-core 基础层：连库 + 常量 + 纯函数 + SQL 辅助 + 维护状态（从 main.py 机械切分）"""
import sqlite3, os, datetime, threading
import temporal_graph as tg
from dream import ZOMBIE_ENERGY

DATA = os.environ.get("MEMORY_DATA_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"))

DECAY_PER_DAY = 0.9   # 每天能量 ×0.9：一周≈0.48，一月≈0.04

RECALL_BOOST = 0.2    # 召回命中回能

ENERGY_MAX = 1.0


def current_energy(energy, last_access, importance=None, stability=0, updated_at=None):
    """按距上次回能的天数做指数衰减；未记录回能则按 updated_at 衰减（避免从未召回的老条目永不衰减）"""
    if not last_access:
        if not updated_at:
            return energy or ENERGY_MAX
        last_access = updated_at
    try:
        days = (datetime.datetime.now() - datetime.datetime.fromisoformat(last_access)).total_seconds() / 86400
    except Exception:
        days = 0.0
    eff = (importance if importance is not None else 1.0) + 0.05 * (stability or 0)
    eff = max(0.1, min(1.0, eff))
    dd = DECAY_PER_DAY ** (2.0 - eff)
    return (energy or ENERGY_MAX) * (dd ** max(0.0, days))

_IMPORT_KEYWORDS = ["标准", "规范", "不得", "必须", "应", "验收", "要求", "满足", "规定", "合格", "GB"]


def _importance(content, tag, source_count):
    # 规则式重要度（0.1-1.0）：规范词强信号 + 多出处 + 长文本提升，summary 层固定高
    text = content or ""
    if tag and tag.startswith("summary:"):
        return 0.9
    imp = 0.5
    if any(k in text for k in _IMPORT_KEYWORDS):
        imp += 0.25
    if source_count is not None:
        if source_count >= 2:
            imp += 0.15
        elif source_count == 0:
            imp -= 0.1
    if len(text) >= 20:
        imp += 0.1
    return max(0.1, min(1.0, imp))

def _confidence(source_counts):
    """来源加权可信度：manual/verify 1.0，doc 0.8，extract 0.7，无来源 0.5；多来源取最高"""
    if not source_counts:
        return 0.85
    score = 0.85
    for src, n in source_counts.items():
        w = 1.0 if src in ("manual", "verify") else 0.8 if src == "doc" else 0.7
        score = max(score, w)
    return round(score, 2)



def _do_confidence(c, dry_run):
    """重算所有非作废条目的来源加权可信度，返回 (updated, distribution)"""
    from collections import Counter
    rows = [dict(x) for x in c.execute("SELECT id FROM entries WHERE status != 'void'").fetchall()]
    dist = {}
    updated = 0
    for r in rows:
        srcs = [x["source"] for x in c.execute(
            "SELECT DISTINCT m.source FROM entry_sources es LEFT JOIN messages m ON m.id = es.message_id "
            "WHERE es.entry_id = ?", (r["id"],)).fetchall() if x["source"]]
        conf = _confidence(Counter(srcs))
        dist[conf] = dist.get(conf, 0) + 1
        if not dry_run:
            c.execute("UPDATE entries SET confidence = ? WHERE id = ?", (conf, r["id"]))
        updated += 1
    return updated, dist


_RULE_KEYWORDS = ["应", "不得", "必须", "符合", "满足", "不低于", "不大于", "不小于", "合格", "标准", "要求", "规定", "验收", "允许偏差"]

_METHOD_KEYWORDS = ["用于", "适用", "采用", "执行", "依据", "按照", "流程", "方法", "步骤"]

_DECISION_KEYWORDS = ["决定", "结论", "建议", "选用", "选择", "方案", "策略"]


def _entry_type(content, tag):
    """规则式条目类型分类：rule=规范规则 / method=方法 / decision=决策 / fact=事实 / summary=聚合层"""
    if tag and tag.startswith("summary:"):
        return "summary"
    text = content or ""
    if any(k in text for k in _RULE_KEYWORDS):
        return "rule"
    if any(k in text for k in _METHOD_KEYWORDS):
        return "method"
    if any(k in text for k in _DECISION_KEYWORDS):
        return "decision"
    return "fact"


DB = os.path.join(DATA, "memory.db")


def conn():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=30000")
    c.execute("PRAGMA journal_mode=WAL")
    return c



def _resolve_domain_ids(c, domain):
    """解析 domain 参数为域 id 列表（父域展开：统称域覆盖其所有子域）；返回 None=all/[]=无匹配"""
    if not domain or str(domain) == "all":
        return None
    if str(domain).isdigit():
        root = int(domain)
    else:
        dr = c.execute("SELECT id FROM domains WHERE name=?", (domain,)).fetchone()
        root = dr["id"] if dr else -1
        if root < 0:
            return []
    ids = [x[0] for x in c.execute(
        "WITH RECURSIVE sub(id) AS (SELECT id FROM domains WHERE id=? "
        "UNION ALL SELECT d.id FROM domains d JOIN sub s ON d.parent_id=s.id) "
        "SELECT id FROM sub", (root,)).fetchall()]
    return ids or [root]



def _zombie_candidates(c):
    """找出能量衰减到僵尸阈值的 final 条目（不修改数据）"""
    rows = c.execute(
        "SELECT id, energy, last_access, content, importance, stability, updated_at FROM entries WHERE status='final' "
        "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall()
    out = []
    for r in rows:
        e = current_energy(r["energy"], r["last_access"], r["importance"], r["stability"], r["updated_at"])
        if e < ZOMBIE_ENERGY:
            out.append({"id": r["id"], "energy": round(e, 3), "content": (r["content"] or "")[:40]})
    return out



def _cold_decay(c, dry_run, threshold_days=30, factor=0.9):
    """冷点降能：threshold_days 天未被查询的 final 条目 energy 温和衰减（不被回忆的记忆更快遗忘）"""
    rows = c.execute(
        "SELECT e.id FROM entries e "
        "LEFT JOIN (SELECT top1_id, MAX(created_at) AS last_q FROM queries GROUP BY top1_id) q ON q.top1_id=e.id "
        "WHERE e.status='final' AND e.id NOT IN "
        "(SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated')) "
        "AND e.updated_at < datetime('now','localtime', '-' || ? || ' days') "
        "AND (q.last_q IS NULL OR q.last_q < datetime('now','localtime', '-' || ? || ' days'))",
        (threshold_days, threshold_days)).fetchall()
    if not dry_run:
        for r in rows:
            c.execute("UPDATE entries SET energy=energy*? WHERE id=?", (factor, r["id"]))
    return len(rows)



def _archive_zombie(c, now, zid):
    """作废一条僵尸条目：void + 边失效 + 留痕"""
    c.execute("UPDATE entries SET status='void', updated_at=? WHERE id=?", (now, zid))
    _void_links_and_reconnect(c, now, zid)
    c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) "
              "SELECT id, COALESCE((SELECT MAX(version) FROM entry_revisions r2 WHERE r2.entry_id=entries.id),0)+1, content, ? FROM entries WHERE id=?",
              ("auto-void zombie", zid))



def _void_links_and_reconnect(c, now, eid):
    """条目作废/纠错后：失效其边 + 重连受影响实体 last_seen（graphiti 双时态边 + 边重连）"""
    c.execute("UPDATE entity_links SET invalid_at=? WHERE entry_id=?", (now, eid))
    tg.reconnect_entities(c, [eid])



def _do_merge(c, now, rep, dry_run):
    """真重复合并（dream merges 执行化）：保留出处多者，迁移出处，void 重复，留痕"""
    ops = []
    for m in rep["merges"]:
        a, b, sim = m["a"], m["b"], m["sim"]
        sa = c.execute("SELECT COUNT(*) FROM entry_sources WHERE entry_id=?", (a,)).fetchone()[0]
        sb = c.execute("SELECT COUNT(*) FROM entry_sources WHERE entry_id=?", (b,)).fetchone()[0]
        keep, drop = (a, b) if sa >= sb else (b, a)
        ops.append({"type": "merge", "keep": keep, "drop": drop, "sim": sim})
        if not dry_run:
            c.execute("INSERT OR IGNORE INTO entry_sources(entry_id, message_id, document_id) "
                      "SELECT ?, message_id, document_id FROM entry_sources WHERE entry_id=?", (keep, drop))
            c.execute("UPDATE entries SET status='void', updated_at=? WHERE id=?", (now, drop))
            _void_links_and_reconnect(c, now, drop)
            c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) "
                      "SELECT id, COALESCE((SELECT MAX(version) FROM entry_revisions r2 WHERE r2.entry_id=entries.id),0)+1, content, ? FROM entries WHERE id=?",
                      (f"auto-merged into entry {keep} (sim={sim})", drop))
            c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) "
                      "SELECT id, COALESCE((SELECT MAX(version) FROM entry_revisions r2 WHERE r2.entry_id=entries.id),0)+1, content, ? FROM entries WHERE id=?",
                      (f"merged in entry {drop} (sim={sim})", keep))
    return ops



def _ensure_sync_state(c):
    """初始化 sync_state 单行（跨设备同步游标）"""
    c.execute("INSERT OR IGNORE INTO sync_state(id, last_sync, last_export, revision) VALUES(1, NULL, NULL, 0)")



def _sync_tick(c):
    """写操作后递增 revision（单调版本号，跨设备冲突检测）"""
    _ensure_sync_state(c)
    c.execute("UPDATE sync_state SET revision = revision + 1, updated_at = datetime('now','localtime') WHERE id = 1")



_MAINTAIN_INTERVAL = float(os.environ.get("MEMORY_MAINTAIN_INTERVAL", "21600"))  # 默认 6 小时

_maintain_lock = threading.Lock()

_auto_state = {"enabled": True, "interval_sec": _MAINTAIN_INTERVAL, "last_run": None, "next_run": None, "running": False, "last_changed": False, "last_bench_mrr": None, "last_backup": None}


