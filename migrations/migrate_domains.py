# migrate_domains.py — M1 地基：现有 tag 迁移为工作域
# 逻辑：tag 第一段(按'-'分)作 domain name；summary:/distill: 前缀剥离；空 tag -> 未分类
import sqlite3, os, sys
sys.stdout.reconfigure(encoding='utf-8')
DATA = os.environ.get("MEMORY_DATA_DIR", r"D:/C.H.I.N.A/Documents/memory-core-data")
DB = os.path.join(DATA, "memory.db")

def norm_domain(tag):
    t = (tag or "").strip()
    if t.startswith("summary:"):
        t = t[len("summary:"):]
    elif t.startswith("distill:"):
        t = t[len("distill:"):]
    t = t.strip()
    if not t:
        return "未分类"
    # 第一段（'-' 分隔）
    return t.split("-")[0].strip() or t

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
# 1. 建 domains 表（幂等）
c.executescript("""
CREATE TABLE IF NOT EXISTS domains (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  parent_id INTEGER REFERENCES domains(id),
  centroid BLOB,
  description TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_domains_name ON domains(name);
""")
# 2. ALTER entries 加 domain_id（幂等）
cols = [r["name"] for r in c.execute("PRAGMA table_info(entries)").fetchall()]
if "domain_id" not in cols:
    c.execute("ALTER TABLE entries ADD COLUMN domain_id INTEGER REFERENCES domains(id)")
# 3. 收集所有 tag 的第一段
tags = [r["tag"] for r in c.execute("SELECT DISTINCT tag FROM entries WHERE tag != ''").fetchall()]
doms = {}
for t in tags:
    d = norm_domain(t)
    doms.setdefault(d, 0)
    doms[d] += 1
# 4. 插入 domains
for d in doms:
    c.execute("INSERT OR IGNORE INTO domains(name, status) VALUES(?, 'active')", (d,))
# 5. 填 entries.domain_id
c.execute("UPDATE entries SET domain_id = NULL")
for t in tags:
    d = norm_domain(t)
    c.execute("UPDATE entries SET domain_id = (SELECT id FROM domains WHERE name=?) WHERE tag=?", (d, t))
# 6. entities.domain_id（可空：跨域桥实体保持 NULL）
if "domain_id" not in [r["name"] for r in c.execute("PRAGMA table_info(entities)").fetchall()]:
    c.execute("ALTER TABLE entities ADD COLUMN domain_id INTEGER REFERENCES domains(id)")
# 实体域 = 其出现条目的域（多数表决）；出现在多个域 -> NULL（跨域桥）
c.execute("""UPDATE entities SET domain_id = (
  SELECT d.id FROM (
    SELECT e2.id AS eid, en.domain_id AS did, COUNT(*) AS n
    FROM entities e2 JOIN entity_links el ON el.entity_id=e2.id
    JOIN entries en ON en.id=el.entry_id
    GROUP BY e2.id, en.domain_id
  ) t JOIN domains d ON d.id=t.did
  WHERE t.eid = entities.id
  ORDER BY t.n DESC LIMIT 1
)""")
# 出现在多个域的实体 -> NULL（跨域桥）
c.execute("""UPDATE entities SET domain_id = NULL WHERE id IN (
  SELECT eid FROM (
    SELECT e2.id AS eid, COUNT(DISTINCT en.domain_id) AS nd
    FROM entities e2 JOIN entity_links el ON el.entity_id=e2.id
    JOIN entries en ON en.id=el.entry_id
    WHERE en.domain_id IS NOT NULL
    GROUP BY e2.id HAVING nd > 1
  )
)""")
c.commit()
# 7. 报告
print("=== 工作域迁移结果 ===")
for r in c.execute("SELECT id, name, status FROM domains ORDER BY id"):
    n_entries = c.execute("SELECT COUNT(*) FROM entries WHERE domain_id=?", (r["id"],)).fetchone()[0]
    n_entities = c.execute("SELECT COUNT(*) FROM entities WHERE domain_id=?", (r["id"],)).fetchone()[0]
    print(f"  [{r['id']}] {r['name']}: entries={n_entries} entities={n_entities}")
n_bridge = c.execute("SELECT COUNT(*) FROM entities WHERE domain_id IS NULL").fetchone()[0]
n_null_entry = c.execute("SELECT COUNT(*) FROM entries WHERE domain_id IS NULL").fetchone()[0]
print(f"  跨域桥实体(domain_id=NULL): {n_bridge}")
print(f"  无域条目(domain_id=NULL): {n_null_entry}")
c.close()
print("迁移完成")
