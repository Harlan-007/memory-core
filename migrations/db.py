# db.py — 建库/连库入口。运行：python db.py init
import sqlite3, sys, os
DATA = os.environ.get("MEMORY_DATA_DIR", r"D:\C.H.I.N.A\Documents\memory-core-data")
DB = os.path.join(DATA, "memory.db")
SCHEMA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")

def connect():
    conn = sqlite3.connect(DB)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn

def init():
    os.makedirs(DATA, exist_ok=True)
    conn = connect()
    with open(SCHEMA, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    conn.close()
    print("DB:", DB)
    print("tables:", tables)

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "init":
        init()
    else:
        print("usage: python db.py init")
