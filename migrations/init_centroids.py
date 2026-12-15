# init_centroids.py — 为现有工作域计算代表向量（迁移补丁，幂等）
import sqlite3, os, sys
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import domains as dom
DATA = os.environ.get("MEMORY_DATA_DIR", r"D:/C.H.I.N.A/Documents/memory-core-data")
DB = os.path.join(DATA, "memory.db")
c = sqlite3.connect(DB, timeout=30)
c.row_factory = sqlite3.Row
n = dom.init_centroids(c)
c.commit()
print(f"已初始化 {n} 个域的 centroid")
for r in c.execute("SELECT id, name, status FROM domains ORDER BY id"):
    has = c.execute("SELECT centroid IS NOT NULL AS h FROM domains WHERE id=?", (r["id"],)).fetchone()["h"]
    print(f"  [{r['id']}] {r['name']} ({r['status']}) centroid={'有' if has else '无'}")
c.close()
