# markdown_export.py：Markdown 双链导出（Obsidian 风格 [[链接]] + 反向链接，基于实体共现）
import sqlite3, os, re

DATA = os.environ.get("MEMORY_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
DB = os.path.join(DATA, "memory.db")

def slugify(s, maxlen=24):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', '', s)
    s = re.sub(r'\s+', '_', s).strip('_')
    return s[:maxlen] or "entry"

def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def export_markdown(out_dir=None):
    out = out_dir or os.path.join(DATA, "markdown")
    os.makedirs(out, exist_ok=True)
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT id, content, tag, status, created_at, updated_at FROM entries WHERE status='final' "
        "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated')) "
        "ORDER BY id").fetchall()]
    fname = {x["id"]: f"{x['id']:03d}-{slugify(x['tag'] or x['content'])}" for x in rows}
    # 双链：实体共现（共享至少一个实体 → 互链）
    el = c.execute("SELECT el.entry_id, en.name FROM entity_links el JOIN entities en ON en.id=el.entity_id").fetchall()
    by_entry = {}
    for entry_id, name in el:
        by_entry.setdefault(entry_id, []).append(name)
    shared = {}
    ids = [x["id"] for x in rows]
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = ids[i], ids[j]
            common = set(by_entry.get(a, [])) & set(by_entry.get(b, []))
            if common:
                shared.setdefault(a, []).append((b, sorted(common)))
                shared.setdefault(b, []).append((a, sorted(common)))
    written = []
    for x in rows:
        eid = x["id"]
        lines = [f"# {x['tag'] or '条目'}", "", x["content"], ""]
        if shared.get(eid):
            lines += ["## 关联条目", ""]
            for other, common in sorted(shared[eid], key=lambda t: -len(t[1])):
                lines.append(f"- [[{fname[other]}]]（共享：{'、'.join(common)}）")
        lines += ["", "## 元信息", "", f"- id: {eid}", f"- 状态: {x['status']}",
                  f"- 创建: {x['created_at']}", f"- 更新: {x['updated_at']}"]
        back = sorted({k for k in shared if any(o == eid for o, _ in shared[k])})
        if back:
            lines += ["", "## 反向链接", ""]
            for k in back:
                lines.append(f"- [[{fname[k]}]]")
        path = os.path.join(out, fname[eid] + ".md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        written.append(path)
    c.close()
    n_links = sum(len(v) for v in shared.values()) // 2
    return {"ok": True, "dir": out, "files": len(written), "bidirectional_links": n_links}
