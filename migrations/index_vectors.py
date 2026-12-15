# -*- coding: utf-8 -*-
"""对现有 entries 建向量索引：embed passage + 存 entry_vectors（可重复跑，INSERT OR REPLACE）"""
import sqlite3, sys
sys.stdout.reconfigure(encoding="utf-8")
import numpy as np
from embedding import embed

DB = r"D:\C.H.I.N.A\Documents\memory-core-data\memory.db"

def main():
    c = sqlite3.connect(DB)
    c.execute("CREATE TABLE IF NOT EXISTS entry_vectors (entry_id INTEGER PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE, vector BLOB NOT NULL, dim INTEGER NOT NULL DEFAULT 768, indexed_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")
    rows = c.execute("SELECT id, content FROM entries WHERE status!='void'").fetchall()
    for eid, content in rows:
        v = embed([content], prefix="passage")[0]
        blob = v.astype(np.float32).tobytes()
        c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (eid, blob, len(v)))
    c.commit()
    n = c.execute("SELECT COUNT(*) FROM entry_vectors").fetchone()[0]
    c.close()
    print("indexed", len(rows), "entries; entry_vectors rows =", n)

if __name__ == "__main__":
    main()
