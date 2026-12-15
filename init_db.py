# -*- coding: utf-8 -*-
"""init_db.py — 一键初始化数据库（幂等，可重复执行）。运行：python init_db.py"""
import sqlite3, os, sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("MEMORY_DATA_DIR", os.path.join(BASE, "data"))
DB = os.path.join(DATA, "memory.db")
SCHEMA = os.path.join(BASE, "schema_v2.sql")


def init():
    os.makedirs(DATA, exist_ok=True)
    c = sqlite3.connect(DB)
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    with open(SCHEMA, encoding="utf-8") as f:
        c.executescript(f.read())
    c.commit()
    tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    c.close()
    print("数据库已初始化:", DB)
    print("数据表:", ", ".join(tables))


if __name__ == "__main__":
    init()
