# migrate_mnemon_runtime.py — 把 Mnemon runtime 热记忆迁入 runtime_memory 表（幂等）
import sqlite3, os, json, datetime

DATA = os.environ.get("MEMORY_DATA_DIR", r"D:\C.H.I.N.A\Documents\memory-core-data")
DB = os.path.join(DATA, "memory.db")
SRC = "C:/Users/C.H.I.N.A/.mnemon/runtime/memories.json"
TZ = datetime.timezone(datetime.timedelta(hours=8))

def to_local(ts):
    try:
        dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

with open(SRC, encoding="utf-8") as f:
    data = json.load(f)

c = sqlite3.connect(DB)
c.execute("DELETE FROM runtime_memory")
n = 0
for e in data.get("entries", []):
    tgt = e.get("target")
    if tgt not in ("user", "memory"):
        continue
    c.execute("INSERT INTO runtime_memory(target, content, importance, created_at, updated_at) VALUES(?,?,?,?,?)",
              (tgt, e.get("content", ""), e.get("importance", "normal"), to_local(e.get("created_at", "")), to_local(e.get("updated_at", ""))))
    n += 1
c.commit()
dist = dict(c.execute("SELECT target, COUNT(*) FROM runtime_memory GROUP BY target").fetchall())
print("migrated:", n)
print("by target:", dist)
c.close()
print("MIGRATE_DONE")
