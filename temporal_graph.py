# temporal_graph.py：轻量时序图谱——实体索引 + 共现边 + 时间线（graphiti 双时态边的简化版）
# 时态语义：实体随条目 updated_at 出现/消失；边=两实体共享条目，边权重=共现条目数，last_seen 标记关系是否仍在活跃
import sqlite3, os, datetime
from semantic_gate import extract_entities
from relation_extract import extract_relations

DATA = os.environ.get("MEMORY_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
DB = os.path.join(DATA, "memory.db")

def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c

def ensure_tables(c):
    c.execute("""CREATE TABLE IF NOT EXISTS entities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        class TEXT,
        first_seen TEXT,
        last_seen TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS entity_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity_id INTEGER NOT NULL REFERENCES entities(id),
        entry_id INTEGER NOT NULL REFERENCES entries(id),
        seen_at TEXT,
        invalid_at TEXT
    )""")
    # 迁移：老库补 invalid_at 列（graphiti 双时态边，幂等）
    try:
        c.execute("ALTER TABLE entity_links ADD COLUMN invalid_at TEXT")
    except Exception:
        pass
    c.execute("""CREATE TABLE IF NOT EXISTS relations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        head TEXT NOT NULL,
        rel TEXT NOT NULL,
        tail TEXT NOT NULL,
        entry_id INTEGER NOT NULL REFERENCES entries(id),
        seen_at TEXT,
        invalid_at TEXT
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_relations_entry ON relations(entry_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_relations_head ON relations(head)")

def build_index():
    """从活跃 final 条目提取实体，重建实体索引 + 关联"""
    c = conn()
    ensure_tables(c)
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    c.execute("DELETE FROM entity_links WHERE invalid_at IS NULL")  # 只重建有效边，保留失效历史(invalid_at)
    # 不 DELETE entities：保留 first_seen（实体首次出现历史）与孤儿实体
    rows = c.execute(
        "SELECT id, content, updated_at, tag FROM entries WHERE status='final' "
        "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated')) "
"AND (tag IS NULL OR (tag NOT LIKE 'summary:%' AND tag NOT LIKE 'distill:%'))").fetchall()
    n_entities = 0
    for r in rows:
        ents = extract_entities(r["content"])
        # tag 前缀作为 domain 实体：让「规则/结论/英文技术词」类无名词条目也能入图，
        # 通过同一 domain 自动聚成主题簇（如 TVBox/EchoMusic/质量部/科技部）
        tag = (r["tag"] or "").strip()
        if tag:
            base = tag[8:] if tag.startswith("summary:") else tag
            domain = base.split("-")[0].strip().lower()
            if domain and domain not in ents:
                ents[domain] = "domain"
        seen = r["updated_at"] or now
        for name, cls in ents.items():
            row = c.execute("SELECT id, first_seen FROM entities WHERE name=?", (name,)).fetchone()
            if row:
                eid = row["id"]
                c.execute("UPDATE entities SET last_seen=?, class=COALESCE(class,?) WHERE id=?", (seen, cls, eid))
            else:
                cur = c.execute("INSERT INTO entities(name, class, first_seen, last_seen) VALUES(?,?,?,?)", (name, cls, seen, seen))
                eid = cur.lastrowid
                n_entities += 1
            rev = c.execute("UPDATE entity_links SET invalid_at=NULL, seen_at=? WHERE entity_id=? AND entry_id=? AND invalid_at IS NOT NULL", (seen, eid, r["id"]))
            if rev.rowcount == 0:
                c.execute("INSERT INTO entity_links(entity_id, entry_id, seen_at) VALUES(?,?,?)", (eid, r["id"], seen))
    # 关系三元组（Graphiti 式关系边）：规则式抽取 (head, rel, tail)，排除 summary 主题概览
    c.execute("DELETE FROM relations WHERE invalid_at IS NULL")  # 只重建有效关系，保留失效历史
    rel_count = 0
    for r in rows:
        tag = (r["tag"] or "").strip()
        if tag.startswith("summary:"):
            continue
        for h, rel, t in extract_relations(r["content"] or ""):
            c.execute("INSERT INTO relations(head, rel, tail, entry_id, seen_at) VALUES(?,?,?,?,?)",
                      (h, rel, t, r["id"], r["updated_at"] or now))
            rel_count += 1
    # 孤立/僵尸实体清理：无有效边（invalid_at IS NULL）的实体删除（含碎片实体与全部失效的僵尸实体）
    # 先删僵尸实体（无有效边）的失效边，避免外键约束阻止删实体
    c.execute("DELETE FROM entity_links WHERE invalid_at IS NOT NULL AND entity_id NOT IN (SELECT DISTINCT entity_id FROM entity_links WHERE invalid_at IS NULL)")
    _cur = c.execute("DELETE FROM entities WHERE id NOT IN (SELECT DISTINCT entity_id FROM entity_links WHERE invalid_at IS NULL)")
    orphan_cleaned = _cur.rowcount
    c.commit()
    c.close()
    return {"ok": True, "entities": n_entities, "entries": len(rows), "relations": rel_count, "orphan_cleaned": orphan_cleaned}

def index_entry(c, entry_id):
    """单条条目实体索引：条目定稿(final)后立即调用，让新记忆即时入图（不需等全量 build）"""
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    r = c.execute("SELECT id, content, updated_at, tag, status FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not r or r["status"] != "final":
        return {"ok": False, "error": "entry not found or not final"}
    tag = (r["tag"] or "").strip()
    if tag.startswith("summary:") or tag.startswith("distill:"):
        return {"ok": True, "entry_id": entry_id, "entities": 0, "skipped": tag.split(":")[0]}
    # 清旧有效边（重建这条条目的实体关联）
    c.execute("UPDATE entity_links SET invalid_at=? WHERE entry_id=? AND invalid_at IS NULL", (now, entry_id))
    ents = extract_entities(r["content"])
    if tag:
        base = tag[8:] if tag.startswith("summary:") else tag
        domain = base.split("-")[0].strip().lower()
        if domain and domain not in ents:
            ents[domain] = "domain"
    seen = r["updated_at"] or now
    n_entities = 0
    for name, cls in ents.items():
        row = c.execute("SELECT id, first_seen FROM entities WHERE name=?", (name,)).fetchone()
        if row:
            eid = row["id"]
            c.execute("UPDATE entities SET last_seen=?, class=COALESCE(class,?) WHERE id=?", (seen, cls, eid))
        else:
            cur = c.execute("INSERT INTO entities(name, class, first_seen, last_seen) VALUES(?,?,?,?)", (name, cls, seen, seen))
            eid = cur.lastrowid
            n_entities += 1
        rev = c.execute("UPDATE entity_links SET invalid_at=NULL, seen_at=? WHERE entity_id=? AND entry_id=? AND invalid_at IS NOT NULL", (seen, eid, entry_id))
        if rev.rowcount == 0:
            c.execute("INSERT INTO entity_links(entity_id, entry_id, seen_at) VALUES(?,?,?)", (eid, entry_id, seen))
    # 关系三元组
    c.execute("DELETE FROM relations WHERE entry_id=?", (entry_id,))
    rel_count = 0
    for h, rel, t in extract_relations(r["content"] or ""):
        c.execute("INSERT INTO relations(head, rel, tail, entry_id, seen_at) VALUES(?,?,?,?,?)", (h, rel, t, entry_id, seen))
        rel_count += 1
    return {"ok": True, "entry_id": entry_id, "entities": n_entities, "relations": rel_count}


_pr_cache = {"key": None, "data": {}}


def pagerank(c, iters=30, damping=0.85):
    """实体共现图 PageRank：识别全局核心实体（被重要实体连接）vs 边缘实体"""
    key = c.execute("SELECT COUNT(*) FROM entity_links WHERE invalid_at IS NULL").fetchone()[0]
    if _pr_cache["key"] == key:
        return _pr_cache["data"]
    edges = c.execute(
            "SELECT el1.entity_id AS a, el2.entity_id AS b FROM entity_links el1 "
            "JOIN entity_links el2 ON el1.entry_id=el2.entry_id AND el2.invalid_at IS NULL "
            "WHERE el1.invalid_at IS NULL AND el1.entity_id != el2.entity_id").fetchall()
    adj = {}
    for a, b in edges:
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    N = len(adj)
    if N == 0:
        _pr_cache["key"] = key
        _pr_cache["data"] = {}
        return {}
    pr = {n: 1.0 / N for n in adj}
    for _ in range(iters):
        new_pr = {}
        for n in adj:
            score = 0.0
            for m in adj[n]:
                score += pr[m] / max(1, len(adj[m]))
            new_pr[n] = (1.0 - damping) / N + damping * score
        pr = new_pr
    mx = max(pr.values()) or 1.0
    result = {n: round(v / mx, 4) for n, v in pr.items()}
    _pr_cache["key"] = key
    _pr_cache["data"] = result
    return result

def list_entities(domain_ids=None):
    """实体索引列表；domain_ids 过滤（父域展开后的域 id 列表，含跨域桥）"""
    c = conn()
    q = ("SELECT e.id, e.name, e.class, e.first_seen, e.last_seen, COUNT(el.entry_id) AS n_entries, "
        "(SELECT COUNT(DISTINCT el2.entity_id) FROM entity_links el1 "
        "JOIN entity_links el2 ON el1.entry_id=el2.entry_id AND el2.invalid_at IS NULL "
        "WHERE el1.entity_id=e.id AND el1.invalid_at IS NULL AND el2.entity_id!=e.id) AS degree, "
        "(SELECT COUNT(DISTINCT en.tag) FROM entity_links el1 "
        "JOIN entity_links el2 ON el1.entry_id=el2.entry_id AND el2.invalid_at IS NULL "
        "JOIN entries en ON en.id=el2.entry_id "
        "WHERE el1.entity_id=e.id AND el1.invalid_at IS NULL AND el2.entity_id!=e.id "
        "AND (en.tag IS NOT NULL AND en.tag NOT LIKE 'summary:%' AND en.tag NOT LIKE 'distill:%')) AS bridge_domains ")
    params = []
    if domain_ids is not None:
        if not domain_ids:
            q += "FROM entities e WHERE 1=0 GROUP BY e.id ORDER BY n_entries DESC, e.name"
        else:
            q += ("FROM entities e LEFT JOIN entity_links el ON el.entity_id=e.id AND el.invalid_at IS NULL "
                  "WHERE e.id IN (SELECT el.entity_id FROM entity_links el "
                  "JOIN entries en ON en.id=el.entry_id "
                  "WHERE el.invalid_at IS NULL AND en.domain_id IN (%s)) " % ",".join("?" * len(domain_ids))
                  + "GROUP BY e.id ORDER BY n_entries DESC, e.name")
            params.extend(domain_ids)
    else:
        q += "FROM entities e LEFT JOIN entity_links el ON el.entity_id=e.id AND el.invalid_at IS NULL GROUP BY e.id ORDER BY n_entries DESC, e.name"
    rows = [dict(x) for x in c.execute(q, params).fetchall()]
    pr = pagerank(c)
    for r in rows:
        r["pagerank"] = pr.get(r["id"], 0.0)
    c.close()
    return {"entities": rows}

def entity_timeline(name):
    """某实体的时间线：哪些条目、何时（时态查询：first_seen→last_seen）"""
    c = conn()
    ent = c.execute("SELECT id, name, class, first_seen, last_seen FROM entities WHERE name=?", (name,)).fetchone()
    if not ent:
        c.close()
        return {"entity": name, "found": False}
    rows = [dict(x) for x in c.execute(
        "SELECT e.id AS entry_id, e.tag, e.content, el.seen_at "
        "FROM entity_links el JOIN entries e ON e.id=el.entry_id "
        "WHERE el.entity_id=? AND el.invalid_at IS NULL ORDER BY el.seen_at", (ent["id"],)).fetchall()]
    rels = [dict(x) for x in c.execute(
        "SELECT head, rel, tail, entry_id, seen_at FROM relations "
        "WHERE invalid_at IS NULL AND (head=? OR tail=? OR head LIKE ? OR tail LIKE ?) "
        "ORDER BY id DESC LIMIT 50", (name, name, f"%{name}%", f"%{name}%")).fetchall()]
    co = [dict(x) for x in c.execute(
        "SELECT en.name, en.class, COUNT(DISTINCT el2.entry_id) AS n "
        "FROM entity_links el1 "
        "JOIN entity_links el2 ON el2.entry_id=el1.entry_id AND el2.invalid_at IS NULL "
        "JOIN entities en ON en.id=el2.entity_id "
        "WHERE el1.entity_id=? AND el1.invalid_at IS NULL AND el2.entity_id!=? "
        "GROUP BY el2.entity_id ORDER BY n DESC LIMIT 10", (ent["id"], ent["id"])).fetchall()]
    c.close()
    return {"entity": name, "class": ent["class"], "first_seen": ent["first_seen"], "last_seen": ent["last_seen"],
            "timeline": rows, "relations": rels, "co_entities": co}

def entity_graph(limit=50):
    """实体共现图（Graphiti 时序边）：边权重 = Σ时效衰减（每次共现按 seen_at 距今指数衰减），HALF_LIFE=30 天"""
    c = conn()
    now = datetime.datetime.now()
    HALF_LIFE = 30.0
    links = c.execute(
        "SELECT el.entry_id, el.seen_at, en.name FROM entity_links el JOIN entities en ON en.id=el.entity_id WHERE el.invalid_at IS NULL").fetchall()
    by_entry = {}
    for entry_id, seen_at, name in links:
        by_entry.setdefault(entry_id, []).append((name, seen_at))
    edges = {}
    for entry_id, pairs in by_entry.items():
        names = sorted(set(n for n, _ in pairs))
        seen_ts = max((s for _, s in pairs), default=None)
        days = 0.0
        if seen_ts:
            try:
                days = max(0.0, (now - datetime.datetime.fromisoformat(seen_ts)).days)
            except Exception:
                days = 0.0
        freshness = 0.5 ** (days / HALF_LIFE)
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                a, b = names[i], names[j]
                key = (a, b)
                d = edges.setdefault(key, {"w": 0.0, "count": 0})
                d["w"] += freshness
                d["count"] += 1
    out = [{"a": a, "b": b, "weight": round(d["w"], 3), "co_occurrences": d["count"]}
           for (a, b), d in sorted(edges.items(), key=lambda x: -x[1]["w"])[:limit]]
    c.close()
    return {"edges": out, "n_nodes": len(by_entry)}


def reconnect_entities(c, entry_ids):
    """边失效重连：条目作废后，受影响实体 last_seen 回退到最新有效 seen_at；无有效边的实体 n_entries 归 0"""
    if not entry_ids:
        return {"entities": 0, "orphaned": 0}
    ph = ",".join("?" * len(entry_ids))
    eids = [r[0] for r in c.execute(
        f"SELECT DISTINCT entity_id FROM entity_links WHERE entry_id IN ({ph})", tuple(entry_ids)).fetchall()]
    orphaned = 0
    for eid in eids:
        latest = c.execute(
            "SELECT seen_at FROM entity_links WHERE entity_id=? AND invalid_at IS NULL ORDER BY seen_at DESC LIMIT 1",
            (eid,)).fetchone()
        if latest:
            c.execute("UPDATE entities SET last_seen=? WHERE id=?", (latest[0], eid))
        else:
            orphaned += 1
    return {"entities": len(eids), "orphaned": orphaned}


def list_relations(rel=None, entity=None, limit=100):
    """关系三元组查询：可按关系类型/实体过滤（关系图的可查询面）"""
    c = conn()
    q = "SELECT id, head, rel, tail, entry_id, seen_at FROM relations WHERE invalid_at IS NULL"
    args = []
    if rel:
        q += " AND rel=?"
        args.append(rel)
    if entity:
        q += " AND (head=? OR tail=?)"
        args.extend([entity, entity])
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    rows = [dict(x) for x in c.execute(q, args).fetchall()]
    c.close()
    return {"relations": rows}
