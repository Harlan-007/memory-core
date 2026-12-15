# migrate_runtime_memory.py — 建 runtime 热记忆表（幂等）
import sqlite3, os
DATA = os.environ.get("MEMORY_DATA_DIR", r"D:\C.H.I.N.A\Documents\memory-core-data")
DB = os.path.join(DATA, "memory.db")
c = sqlite3.connect(DB)
c.execute("""CREATE TABLE IF NOT EXISTS runtime_memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  target TEXT NOT NULL CHECK (target IN ('user','memory')),
  content TEXT NOT NULL,
  importance TEXT NOT NULL DEFAULT 'normal',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
)""")
c.execute("CREATE INDEX IF NOT EXISTS idx_runtime_target ON runtime_memory(target)")
c.commit()
n = c.execute("SELECT COUNT(*) FROM runtime_memory").fetchone()[0]
print("runtime_memory rows:", n)
print("MIGRATE_OK")
c.close()
