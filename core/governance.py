# -*- coding: utf-8 -*-
"""memory-core 治理层：报告/图/维护/同步/备份/导入导出（从 main.py 机械切分）"""
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
import sqlite3, os, re, json, datetime, threading, time
import numpy as np
import temporal_graph as tg
from search import BM25
from embedding import embed, cosine
from semantic_gate import extract_entities, gate
from dream import dream as run_dream, ZOMBIE_ENERGY, char_similarity
import benchmark
from . import domains as dom
from . import retriever
from .app import app
from .models import *
from .db import (conn, current_energy, _importance, _confidence, _do_confidence, _entry_type,
                 _resolve_domain_ids, _zombie_candidates, _cold_decay, _archive_zombie,
                 _void_links_and_reconnect, _do_merge, _ensure_sync_state, _sync_tick,
                 DATA, DB, DECAY_PER_DAY, RECALL_BOOST, ENERGY_MAX,
                 _IMPORT_KEYWORDS, _RULE_KEYWORDS, _METHOD_KEYWORDS, _DECISION_KEYWORDS,
                 _MAINTAIN_INTERVAL, _maintain_lock, _auto_state)

def _extract_file_text(path: str) -> str:
    """从本地文件提取纯文本（.docx/.pdf/.xlsx/.xlsm/.pptx/.txt/.md/.csv）"""
    if not os.path.exists(path):
        raise HTTPException(status_code=400, detail=f"file not found: {path}")
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        from docx import Document
        doc = Document(path)
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells]
                parts.append(" | ".join(cells))
        return "\n\n".join(parts)
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(path)
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    if ext in (".txt", ".md", ".markdown", ".json", ".csv"):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    if ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=True, read_only=True)
        parts = []
        for ws in wb.worksheets:
            parts.append(f"# 工作表: {ws.title}")
            for row in ws.iter_rows(values_only=True):
                cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                if cells:
                    parts.append(" | ".join(cells))
        wb.close()
        return "\n\n".join(parts)
    if ext == ".pptx":
        from pptx import Presentation
        prs = Presentation(path)
        parts = []
        for i, slide in enumerate(prs.slides, 1):
            parts.append(f"# 幻灯片 {i}")
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        t = "".join(run.text for run in para.runs).strip()
                        if t:
                            parts.append(t)
                if shape.has_table:
                    for row in shape.table.rows:
                        cells = [cell.text.strip() for cell in row.cells]
                        parts.append(" | ".join(cells))
        return "\n\n".join(parts)
    raise HTTPException(status_code=400, detail=f"unsupported file type: {ext}")



def _do_extract(c, limit, sim_threshold, merge_threshold):
    """写时提取核心（Mem0 无 LLM 版）：原话 → 条目 + 向量 reconcile（ADD/MERGE/NOOP 三态）"""
    import re
    pending = [dict(x) for x in c.execute(
        "SELECT m.id, m.content FROM messages m WHERE m.id NOT IN (SELECT DISTINCT message_id FROM entry_sources) "
        "AND (m.source IS NULL OR m.source NOT LIKE '%iteration%') ORDER BY m.id LIMIT ?", (limit,)).fetchall()]
    existing = [(r["entry_id"], r["vector"]) for r in c.execute("SELECT entry_id, vector FROM entry_vectors").fetchall()]
    added = merged = noop = 0
    for p in pending:
        sentences = [x.strip() for x in re.split(r"[。！？；\n]", p["content"]) if len(x.strip()) >= 4]
        for sent in sentences:
            try:
                v = embed([sent], prefix="passage")[0]
            except Exception:
                continue
            best_sim = 0.0
            best_eid = None
            for eid, blob in existing:
                sc = cosine(v, np.frombuffer(blob, dtype=np.float32))
                if sc > best_sim:
                    best_sim = sc
                    best_eid = eid
            if best_sim > sim_threshold and best_eid is not None:
                c.execute("INSERT OR IGNORE INTO entry_sources(entry_id, message_id, document_id) VALUES(?,?,NULL)", (best_eid, p["id"]))
                noop += 1
                continue
            if best_sim > merge_threshold and best_eid is not None:
                c.execute("INSERT OR IGNORE INTO entry_sources(entry_id, message_id, document_id) VALUES(?,?,NULL)", (best_eid, p["id"]))
                merged += 1
                continue
            ents = extract_entities(sent)
            tag = ""  # tag 留空（实体 class material/process 非业务主题，后续 /retag 用实体聚类补）
            cur = c.execute("INSERT INTO entries(content, tag, status, importance) VALUES(?,?,?,?)", (sent, tag, "draft", _importance(sent, tag, 0)))
            eid = cur.lastrowid
            c.execute("INSERT OR IGNORE INTO entry_sources(entry_id, message_id, document_id) VALUES(?,?,NULL)", (eid, p["id"]))
            c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (eid, v.astype(np.float32).tobytes(), len(v)))
            existing.append((eid, v.astype(np.float32).tobytes()))
            added += 1
    return added, merged, noop



@app.post("/extract")
def extract(r: ExtractIn):
    """写时提取（Mem0 无 LLM 版）：原话 → 条目 + 向量 reconcile"""
    c = conn()
    added, merged, noop = _do_extract(c, r.limit, r.sim_threshold, r.merge_threshold)
    c.commit()
    c.close()
    return {"ok": True, "added": added, "merged": merged, "noop": noop}



@app.post("/documents/ingest")
def ingest_document(r: DocIn):
    """文档摄取：文件 → 纯文本 → 分块 → 条目（带出处链 + 块链）"""
    import re
    c = conn()
    content = r.content
    title = r.title
    if r.file_path and not content:
        content = _extract_file_text(r.file_path)
        title = title or os.path.basename(r.file_path)
    if not (content or "").strip():
        c.close()
        return {"ok": False, "error": "empty content"}
    cur = c.execute("INSERT INTO documents(content, status) VALUES(?,?)", (title + "\n" + content, "draft"))
    did = cur.lastrowid
    try:
        v = embed([content], prefix="passage")[0]
        c.execute("INSERT OR REPLACE INTO document_vectors(document_id, vector, dim) VALUES(?,?,?)", (did, v.astype(np.float32).tobytes(), len(v)))
    except Exception:
        pass
    paras = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    chunks = []
    for para in paras:
        if len(para) > r.chunk_size:
            for i in range(0, len(para), r.chunk_size):
                chunks.append(para[i:i + r.chunk_size])
        else:
            chunks.append(para)
    prev_eid = None
    n = 0
    for ch in chunks:
        if len(ch.strip()) < 8:
            continue
        cur2 = c.execute("INSERT INTO entries(content, tag, status, importance) VALUES(?,?,?,?)", (ch, title, "draft", _importance(ch, title, 0)))
        eid = cur2.lastrowid
        c.execute("INSERT OR IGNORE INTO entry_sources(entry_id, message_id, document_id) VALUES(?,NULL,?)", (eid, did))
        if prev_eid:
            c.execute("INSERT OR IGNORE INTO document_dependencies(document_id, depends_on_id) VALUES(?,?)", (did, prev_eid))
        prev_eid = eid
        try:
            v = embed([ch], prefix="passage")[0]
            c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (eid, v.astype(np.float32).tobytes(), len(v)))
        except Exception:
            pass
        n += 1
    c.commit()
    c.close()
    return {"ok": True, "document_id": did, "chunks": n}



@app.get("/documents")
def list_documents():
    """文档列表（含 chunk 数）"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT d.id, d.content, d.status, d.created_at, "
        "(SELECT COUNT(*) FROM entry_sources es WHERE es.document_id=d.id) AS n_chunks "
        "FROM documents d ORDER BY d.id DESC").fetchall()]
    c.close()
    return {"documents": rows}


# @app.post("/export/3d")
def export_3d_html():
    """导出 3D 记忆空间（Three.js 自包含 HTML）"""
    import three_d_export as td  # noqa
    return td.export_3d()


# @app.post("/export/markdown")
def export_md():
    """导出 Markdown 双链（Obsidian 风格 [[链接]] + 反向链接）"""
    import markdown_export
    return markdown_export.export_markdown()


# @app.get("/dream")
def dream_endpoint():
    """离线做梦：待归并原话 / 相似可合并 / salient / 僵尸记忆 报告"""
    return run_dream()


# @app.post("/gc")
def gc_endpoint(r: GCIn):
    """僵尸自动归档端点：dry_run 预览；实际执行 void + 边失效 + 留痕"""
    c = conn()
    zids = _zombie_candidates(c)
    if not r.dry_run:
        now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
        for z in zids:
            _archive_zombie(c, now, z["id"])
        c.commit()
    c.close()
    return {"ok": True, "dry_run": r.dry_run, "archived": zids, "count": len(zids)}



# @app.post("/dream/apply")
def dream_apply(r: DreamApplyIn):
    """记忆整理执行化：把 dream 报告变可执行（默认 dry_run 预览；实际执行 void/merge 留痕）"""
    rep = run_dream()
    actions = ("merge", "zombie") if r.action == "all" else (r.action,)
    ops = []
    c = conn()
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    try:
        if "merge" in actions:
            ops.extend(_do_merge(c, now, rep, r.dry_run))
        if "zombie" in actions:
            for z in rep["zombies"]:
                ops.append({"type": "zombie", "id": z["id"], "energy": z["energy"]})
                if not r.dry_run:
                    c.execute("UPDATE entries SET status='void', updated_at=? WHERE id=?", (now, z["id"]))
                    _void_links_and_reconnect(c, now, z["id"])
                    c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) "
                              "SELECT id, COALESCE((SELECT MAX(version) FROM entry_revisions r2 WHERE r2.entry_id=entries.id),0)+1, content, ? FROM entries WHERE id=?",
                              (f"auto-void zombie (energy={z['energy']})", z["id"]))
        c.commit()
    finally:
        c.close()
    return {"ok": True, "dry_run": r.dry_run, "applied": len(ops), "ops": ops, "report": rep}


# @app.post("/graph/build")
def graph_build():
    """重建实体时序图谱索引"""
    return tg.build_index()


# @app.get("/entities")
def entities_list(domain: str = ""):
    """实体索引列表；domain 过滤（all=全部/域名/域id）"""
    if domain and str(domain) != "all":
        c = conn()
        _ids = _resolve_domain_ids(c, domain)
        c.close()
        return tg.list_entities(domain_ids=_ids)
    return tg.list_entities()



# @app.get("/communities")
def communities(min_size: int = 2):
    """实体社区发现：标签传播在共现图上找「概念域」（图结构演化的社区视角）"""
    from collections import defaultdict
    c = conn()
    edges = defaultdict(set)
    for r in c.execute(
        "SELECT e1.name AS a, e2.name AS b FROM entity_links el1 "
        "JOIN entity_links el2 ON el1.entry_id = el2.entry_id AND el1.entity_id < el2.entity_id "
        "JOIN entities e1 ON el1.entity_id = e1.id "
        "JOIN entities e2 ON el2.entity_id = e2.id "
        "JOIN entries en ON en.id = el1.entry_id "
        "WHERE el1.invalid_at IS NULL AND el2.invalid_at IS NULL "
        "AND (en.tag IS NULL OR (en.tag NOT LIKE 'summary:%' AND en.tag NOT LIKE 'distill:%'))").fetchall():
        edges[r["a"]].add(r["b"])
        edges[r["b"]].add(r["a"])
    nodes = list(edges.keys())
    label = {n: i for i, n in enumerate(nodes)}
    for _ in range(30):
        changed = False
        for n in nodes:
            if not edges[n]:
                continue
            cnt = defaultdict(int)
            for nb in edges[n]:
                cnt[label[nb]] += 1
            best = max(cnt, key=cnt.get)
            if label[n] != best:
                label[n] = best
                changed = True
        if not changed:
            break
    groups = defaultdict(list)
    for n in nodes:
        groups[label[n]].append(n)
    comms = [{"id": i, "size": len(g), "entities": sorted(g)[:20]} for i, g in enumerate(groups.values()) if len(g) >= min_size]
    # 社区核心标注：每个社区 PageRank 最高的前 3 个实体（概念域的中心概念）
    name_to_id = {r["name"]: r["id"] for r in c.execute("SELECT id, name FROM entities").fetchall()}
    pr = tg.pagerank(c)
    for com in comms:
        com["core"] = sorted(com["entities"], key=lambda n: pr.get(name_to_id.get(n), 0.0), reverse=True)[:3]
    # 社区摘要：核心实体（PageRank top3）代表条目首句聚合（GraphRAG 式社区报告）
    import re as _re
    for com in comms:
        core_ids = [name_to_id.get(n) for n in com.get("core", []) if name_to_id.get(n)]
        if not core_ids:
            com["summary"] = ""
            continue
        ph = ",".join("?" * len(core_ids))
        reps = [dict(x) for x in c.execute(
            "SELECT DISTINCT en.content FROM entity_links el "
            "JOIN entries en ON en.id = el.entry_id "
            "WHERE el.entity_id IN (" + ph + ") AND el.invalid_at IS NULL "
            "AND en.status != 'void' "
            "AND (en.tag IS NULL OR (en.tag NOT LIKE 'summary:%' AND en.tag NOT LIKE 'distill:%')) "
            "ORDER BY en.updated_at DESC LIMIT 3", core_ids).fetchall()]
        heads = []
        for r in reps:
            t = (r["content"] or "").strip()
            heads.append(_re.split(r"[。；\n]", t)[0][:40])
        com["summary"] = " / ".join(heads)
    comms.sort(key=lambda x: -x["size"])
    c.close()
    return {"ok": True, "n_entities": len(nodes), "n_communities": len(comms), "communities": comms}



# @app.get("/entities/search")
def entity_search(q: str, limit: int = 10):
    """概念检索：query → 实体向量（关联条目向量均值）→ 相关实体 + 关联条目"""
    from collections import defaultdict
    c = conn()
    ent_entries = defaultdict(list)
    for r in c.execute(
        "SELECT e.name, el.entry_id FROM entities e "
        "LEFT JOIN entity_links el ON el.entity_id = e.id AND el.invalid_at IS NULL").fetchall():
        if r["entry_id"]:
            ent_entries[r["name"]].append(r["entry_id"])
    ev = {}
    for eid, blob in c.execute("SELECT entry_id, vector FROM entry_vectors").fetchall():
        try:
            ev[eid] = np.frombuffer(blob, dtype=np.float32)
        except Exception:
            pass
    ent_vec = {}
    for name, eids in ent_entries.items():
        vs = [ev[e] for e in eids if e in ev]
        if vs:
            ent_vec[name] = np.mean(vs, axis=0)
    qv = None
    try:
        qv = embed([q], prefix="query")[0]
    except Exception:
        pass
    scored = []
    if qv is not None:
        for name, v in ent_vec.items():
            scored.append((name, float(cosine(qv, v))))
        scored.sort(key=lambda x: -x[1])
    top = scored[:limit]
    out = []
    for name, sc in top:
        eids = ent_entries[name]
        entries = []
        for eid in eids[:5]:
            row = c.execute("SELECT id, content, tag, status FROM entries WHERE id=?", (eid,)).fetchone()
            if row:
                entries.append({"id": row["id"], "content": row["content"][:80], "tag": row["tag"], "status": row["status"]})
        out.append({"name": name, "sim": sc, "n_entries": len(eids), "entries": entries})
    c.close()
    return {"query": q, "entities": out}


# @app.get("/concept/{name}")
def concept_card(name: str):
    """概念全景卡片：实体画像 + 关系 + 共现 + 语义相似概念（一个概念的全景）"""
    c = conn()
    ent = c.execute("SELECT id, name, class, first_seen, last_seen FROM entities WHERE name=?", (name,)).fetchone()
    if not ent:
        c.close()
        return {"concept": name, "found": False}
    timeline = [dict(x) for x in c.execute(
        "SELECT e.id, e.content, e.tag, e.status, el.seen_at FROM entity_links el "
        "JOIN entries e ON e.id=el.entry_id WHERE el.entity_id=? AND el.invalid_at IS NULL ORDER BY el.seen_at DESC", (ent["id"],)).fetchall()]
    rels = [dict(x) for x in c.execute(
        "SELECT head, rel, tail, entry_id FROM relations WHERE invalid_at IS NULL AND (head LIKE ? OR tail LIKE ?) LIMIT 20",
        (f"%{name}%", f"%{name}%")).fetchall()]
    co = [dict(x) for x in c.execute(
        "SELECT e2.name, COUNT(DISTINCT el1.entry_id) AS n FROM entity_links el1 "
        "JOIN entity_links el2 ON el1.entry_id=el2.entry_id AND el2.invalid_at IS NULL "
        "JOIN entities e2 ON e2.id=el2.entity_id "
        "WHERE el1.entity_id=? AND el1.invalid_at IS NULL AND el2.entity_id!=? "
        "GROUP BY e2.name ORDER BY n DESC LIMIT 10", (ent["id"], ent["id"])).fetchall()]
    sim_ents = []
    try:
        ev = {}
        for eid, blob in c.execute("SELECT entry_id, vector FROM entry_vectors").fetchall():
            try:
                ev[eid] = np.frombuffer(blob, dtype=np.float32)
            except Exception:
                pass
        my_ids = [x["id"] for x in timeline]
        my_vecs = [ev[e] for e in my_ids if e in ev]
        if my_vecs:
            my_vec = np.mean(my_vecs, axis=0)
            for r2 in c.execute("SELECT id, name FROM entities WHERE id != ?", (ent["id"],)).fetchall():
                oids = [x[0] for x in c.execute("SELECT entry_id FROM entity_links WHERE entity_id=? AND invalid_at IS NULL", (r2["id"],)).fetchall()]
                ov = [ev[e] for e in oids if e in ev]
                if ov:
                    ovec = np.mean(ov, axis=0)
                    sim_ents.append({"name": r2["name"], "sim": round(float(cosine(my_vec, ovec)), 3)})
        sim_ents.sort(key=lambda x: -x["sim"])
        sim_ents = sim_ents[:10]
    except Exception:
        pass
    c.close()
    return {"concept": name, "found": True, "class": ent["class"], "first_seen": ent["first_seen"], "last_seen": ent["last_seen"],
            "n_entries": len(timeline), "timeline": [{"id": x["id"], "content": x["content"][:80]} for x in timeline],
            "relations": rels, "co_entities": co, "similar_concepts": sim_ents}



# @app.get("/entity/{name}/timeline")
def entity_timeline(name: str):
    """某实体出现的时间线（时序查询）"""
    return tg.entity_timeline(name)


# @app.get("/entity_graph")
def entity_graph():
    """实体共现图（边=共享条目的实体对）"""
    return tg.entity_graph()


# @app.get("/conflicts")
def conflicts_list():
    """潜在矛盾检测：同一关系头（实体）被不同条目给出不同关系尾（值/要求/标准）"""
    from collections import defaultdict
    c = conn()
    rels = [dict(x) for x in c.execute(
        "SELECT id, head, rel, tail, entry_id FROM relations WHERE invalid_at IS NULL").fetchall()]
    groups = defaultdict(list)
    for r in rels:
        h = (r["head"] or "").strip().lower()
        groups[h].append(r)
    conflicts = []
    for h, items in groups.items():
        if len(items) < 2:
            continue
        tails = [(x["tail"] or "").strip() for x in items]
        uniq = set(tails)
        if len(uniq) > 1:
            conflicts.append({
                "head": h,
                "rel": items[0]["rel"],
                "values": [{"tail": t, "entry_id": x["entry_id"]} for t, x in zip(tails, items)],
            })
    c.close()
    return {"ok": True, "n_conflicts": len(conflicts), "conflicts": conflicts}



# @app.get("/relations")
def relations_list(rel: str = "", entity: str = "", limit: int = 100):
    """关系三元组（head --rel--> tail）：可过滤关系类型/实体（Graphiti 式关系查询面）"""
    return tg.list_relations(rel=rel or None, entity=entity or None, limit=limit)


# @app.get("/similar/{entry_id}")
def similar_entries(entry_id: int, n: int = 5):
    """语义相似条目：纯向量 cosine 排序（排除聚合层），与 /related 的实体共现视角互补"""
    c = conn()
    row = c.execute("SELECT id, content FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        c.close()
        return {"ok": False, "error": "entry not found"}
    tv = c.execute("SELECT vector FROM entry_vectors WHERE entry_id=?", (entry_id,)).fetchone()
    if not tv:
        c.close()
        return {"ok": False, "error": "no vector"}
    tv = np.frombuffer(tv["vector"], dtype=np.float32)
    out = []
    for eid, blob, content, tag in c.execute(
        "SELECT ev.entry_id, ev.vector, e.content, e.tag FROM entry_vectors ev JOIN entries e ON e.id=ev.entry_id "
        "WHERE e.status != 'void' AND (e.tag IS NULL OR (e.tag NOT LIKE 'summary:%' AND e.tag NOT LIKE 'distill:%')) "
        "AND e.id != ?", (entry_id,)).fetchall():
        v = np.frombuffer(blob, dtype=np.float32)
        sc = cosine(tv, v)
        out.append({"id": eid, "sim": round(sc, 3), "content": content[:80], "tag": tag})
    out.sort(key=lambda x: -x["sim"])
    c.close()
    return {"ok": True, "entry_id": entry_id, "content": row["content"][:80], "similar": out[:n]}



# @app.get("/related/{entry_id}")
def related_entries(entry_id: int, n: int = 5):
    """条目级相关记忆推荐：共享实体（一跳共现）+ 语义相似综合排序"""
    c = conn()
    if c.execute("SELECT id FROM entries WHERE id=?", (entry_id,)).fetchone() is None:
        c.close()
        return {"ok": False, "error": "entry not found"}
    ents = [r["entity_id"] for r in c.execute(
        "SELECT DISTINCT entity_id FROM entity_links WHERE entry_id=? AND invalid_at IS NULL", (entry_id,)).fetchall()]
    co = {}
    if ents:
        ph = ",".join("?" * len(ents))
        for eid, cnt in c.execute(
                f"SELECT entry_id, COUNT(DISTINCT entity_id) AS n FROM entity_links WHERE entity_id IN ({ph}) AND entry_id!=? AND invalid_at IS NULL GROUP BY entry_id",
                (*ents, entry_id)).fetchall():
            co[eid] = cnt
    sim = {}
    try:
        tv = c.execute("SELECT vector FROM entry_vectors WHERE entry_id=?", (entry_id,)).fetchone()
        if tv is not None:
            tv_arr = np.frombuffer(tv["vector"], dtype=np.float32)
            sim = retriever.search(c, tv_arr, exclude_id=entry_id)
    except Exception:
        pass
    scored = {}
    for eid in set(list(co.keys()) + list(sim.keys())):
        scored[eid] = co.get(eid, 0) * 0.5 + sim.get(eid, 0.0)
    valid = {r["id"] for r in c.execute(
        "SELECT id FROM entries WHERE status!='void' AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall()}
    ranked = sorted([(eid, sc) for eid, sc in scored.items() if eid in valid], key=lambda x: -x[1])[:n]
    out = []
    for eid, sc in ranked:
        rr = c.execute("SELECT id, content, tag, status, energy, importance, stability FROM entries WHERE id=?", (eid,)).fetchone()
        if rr is None:
            continue
        out.append({"id": rr["id"], "content": rr["content"][:80], "tag": rr["tag"],
                    "status": rr["status"], "energy": round(rr["energy"], 3),
                    "shared_entities": co.get(eid, 0), "sim": round(sim.get(eid, 0.0), 3), "score": round(sc, 3)})
    c.close()
    return {"ok": True, "entry_id": entry_id, "related": out}


# @app.get("/entity-bridge")
def entity_bridge(a: str, b: str):
    """两个实体的连接路径：共享条目（一跳）+ 直接关系三元组 + 桥接实体（两跳，同时与两者共现的中间实体）"""
    c = conn()
    ea = c.execute("SELECT id FROM entities WHERE name=?", (a,)).fetchone()
    eb = c.execute("SELECT id FROM entities WHERE name=?", (b,)).fetchone()
    if ea is None or eb is None:
        c.close()
        return {"ok": False, "error": "entity not found", "a": a, "b": b}
    ea_id, eb_id = ea["id"], eb["id"]
    shared = [{"id": eid, "content": (ec or "")[:80]} for eid, ec in c.execute(
        "SELECT DISTINCT el1.entry_id, e.content FROM entity_links el1 JOIN entity_links el2 ON el2.entry_id=el1.entry_id JOIN entries e ON e.id=el1.entry_id WHERE el1.entity_id=? AND el2.entity_id=? AND el1.invalid_at IS NULL AND el2.invalid_at IS NULL AND e.status!='void'",
        (ea_id, eb_id)).fetchall()]
    rels = [{"head": r["head"], "rel": r["rel"], "tail": r["tail"]} for r in c.execute(
        "SELECT head, rel, tail FROM relations WHERE invalid_at IS NULL AND ((head LIKE ? AND tail LIKE ?) OR (head LIKE ? AND tail LIKE ?)) LIMIT 20",
        (f"%{a}%", f"%{b}%", f"%{b}%", f"%{a}%")).fetchall()]
    a_nb = {r["name"] for r in c.execute(
        "SELECT DISTINCT en.name FROM entity_links el1 JOIN entity_links el2 ON el2.entry_id=el1.entry_id JOIN entities en ON en.id=el2.entity_id WHERE el1.entity_id=? AND el1.invalid_at IS NULL AND el2.invalid_at IS NULL AND el2.entity_id!=?",
        (ea_id, ea_id)).fetchall()}
    b_nb = {r["name"] for r in c.execute(
        "SELECT DISTINCT en.name FROM entity_links el1 JOIN entity_links el2 ON el2.entry_id=el1.entry_id JOIN entities en ON en.id=el2.entity_id WHERE el1.entity_id=? AND el1.invalid_at IS NULL AND el2.invalid_at IS NULL AND el2.entity_id!=?",
        (eb_id, eb_id)).fetchall()}
    c.close()
    return {"ok": True, "a": a, "b": b, "shared_entries": shared,
            "direct_relations": rels, "bridge_entities": sorted(a_nb & b_nb)}



# @app.get("/entity-path")
def entity_path(a: str, b: str, max_depth: int = 4):
    """实体最短路径：BFS 在共现图上找 a→b 的最短连接路径，逐跳标注经由条目"""
    from collections import defaultdict, deque
    c = conn()
    adj = defaultdict(list)
    for r in c.execute(
        "SELECT e1.name AS a, e2.name AS b, el1.entry_id AS eid "
        "FROM entity_links el1 JOIN entity_links el2 ON el1.entry_id = el2.entry_id AND el1.entity_id < el2.entity_id "
        "JOIN entities e1 ON el1.entity_id = e1.id JOIN entities e2 ON el2.entity_id = e2.id "
        "JOIN entries en ON en.id = el1.entry_id "
        "WHERE el1.invalid_at IS NULL AND el2.invalid_at IS NULL "
        "AND (en.tag IS NULL OR en.tag NOT LIKE 'summary:%')").fetchall():
        adj[r["a"]].append((r["b"], r["eid"]))
        adj[r["b"]].append((r["a"], r["eid"]))
    if a not in adj or b not in adj:
        c.close()
        return {"ok": False, "error": "entity not found in graph", "a": a, "b": b}
    if a == b:
        c.close()
        return {"ok": True, "connected": True, "path": [], "depth": 0}
    q = deque([a])
    prev = {a: None}
    depth = {a: 0}
    found = False
    while q:
        u = q.popleft()
        if u == b:
            found = True
            break
        if depth[u] >= max_depth:
            continue
        for v, eid in adj[u]:
            if v not in prev:
                prev[v] = (u, eid)
                depth[v] = depth[u] + 1
                q.append(v)
    if not found:
        c.close()
        return {"ok": True, "connected": False, "a": a, "b": b, "max_depth": max_depth}
    path = []
    cur = b
    while prev[cur] is not None:
        u, eid = prev[cur]
        row = c.execute("SELECT content FROM entries WHERE id=?", (eid,)).fetchone()
        path.append({"from": u, "to": cur, "via_entry_id": eid, "via_content": (row["content"][:60] if row else "")})
        cur = u
    path.reverse()
    c.close()
    return {"ok": True, "connected": True, "a": a, "b": b, "path": path, "depth": len(path)}


# @app.get("/graph-stats")
def graph_stats():
    """图谱统计：实体/边数量 + 边生命周期（存活时长）+ 最近失效边 + 最稳定边"""
    c = conn()
    n_entities = c.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    n_active = c.execute("SELECT COUNT(*) FROM entity_links WHERE invalid_at IS NULL").fetchone()[0]
    n_invalid = c.execute("SELECT COUNT(*) FROM entity_links WHERE invalid_at IS NOT NULL").fetchone()[0]
    def _days(seen, invalid):
        if not seen:
            return None
        end = invalid or datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
        try:
            d = (datetime.datetime.fromisoformat(end) - datetime.datetime.fromisoformat(seen)).total_seconds() / 86400
            return round(max(0.0, d), 2)
        except Exception:
            return None
    recent_dead = [dict(x) for x in c.execute(
        "SELECT el.id, en.name, el.entry_id, el.seen_at, el.invalid_at FROM entity_links el "
        "JOIN entities en ON en.id = el.entity_id WHERE el.invalid_at IS NOT NULL ORDER BY el.invalid_at DESC LIMIT 5").fetchall()]
    stable = [dict(x) for x in c.execute(
        "SELECT el.id, en.name, el.entry_id, el.seen_at FROM entity_links el "
        "JOIN entities en ON en.id = el.entity_id WHERE el.invalid_at IS NULL ORDER BY el.seen_at ASC LIMIT 5").fetchall()]
    for r in recent_dead:
        r["lifespan_days"] = _days(r["seen_at"], r["invalid_at"])
    for r in stable:
        r["lifespan_days"] = _days(r["seen_at"], None)
    spans = [x for x in (_days(r["seen_at"], r["invalid_at"]) for r in c.execute("SELECT seen_at, invalid_at FROM entity_links").fetchall()) if x is not None]
    avg_lifespan = round(sum(spans) / len(spans), 2) if spans else 0
    c.close()
    return {"ok": True, "entities": n_entities, "active_links": n_active, "invalid_links": n_invalid, "avg_lifespan_days": avg_lifespan, "recent_invalidated": recent_dead, "most_stable": stable}



def _do_graph():
    """出处关系：派生←原话、派生←派生、条目←出处"""
    c = conn()
    out = {
        "document_sources": [dict(x) for x in c.execute("SELECT * FROM document_sources").fetchall()],
        "document_dependencies": [dict(x) for x in c.execute("SELECT * FROM document_dependencies").fetchall()],
        "entry_sources": [dict(x) for x in c.execute("SELECT * FROM entry_sources").fetchall()],
        "marks": [dict(x) for x in c.execute("SELECT * FROM marks").fetchall()],
        "entities": c.execute("SELECT COUNT(*) FROM entities").fetchone()[0],
        "entity_links": c.execute("SELECT COUNT(*) FROM entity_links").fetchone()[0],
    }
    c.close()
    return out


@app.get("/graph")
def graph_unified(view: str = "graph", name: str = "", q: str = "", a: str = "", b: str = "", entity: str = "", rel: str = "", max_depth: int = 0, min_size: int = 0, domain: str = "", entry_id: int = 0, limit: int = 0):
    """统一图端点：view=entities|communities|search|concept|timeline|entity_graph|conflicts|relations|bridge|path|stats|graph|core|trace|causal_chain（M4 接口收敛，15 端点合一）"""
    v = (view or "graph").lower()
    if v == "entities":
        return entities_list(domain)
    if v == "communities":
        return communities(min_size or 2)
    if v == "search":
        return entity_search(q, limit or 10)
    if v == "concept":
        return concept_card(name)
    if v == "timeline":
        return entity_timeline(name)
    if v == "entity_graph":
        return entity_graph()
    if v == "conflicts":
        return conflicts_list()
    if v == "relations":
        return relations_list(rel, entity, limit or 100)
    if v == "bridge":
        return entity_bridge(a, b)
    if v == "path":
        return entity_path(a, b, max_depth or 4)
    if v == "stats":
        return graph_stats()
    if v == "graph":
        return _do_graph()
    if v == "core":
        return core_memory()
    if v == "trace":
        return trace(entry_id)
    if v == "causal_chain":
        return causal_chain(entity, max_depth or 3)
    return {"ok": False, "error": "未知 view: " + v, "views": ["entities", "communities", "search", "concept", "timeline", "entity_graph", "conflicts", "relations", "bridge", "path", "stats", "graph", "core", "trace", "causal_chain"]}


# @app.get("/core")
def core_memory():
    """核心记忆块（MemGPT 分层：高能量 final 条目，始终注入的工作记忆）"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT e.id, e.content, e.tag, e.status, e.updated_at, e.energy, e.last_access, e.importance, e.stability, e.confidence, "
        "CASE WHEN q.top1_id IS NULL THEN 0 ELSE 1 END AS queried "
        "FROM entries e LEFT JOIN (SELECT DISTINCT top1_id FROM queries) q ON q.top1_id=e.id "
        "WHERE e.status='final' "
        "AND e.id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall()]
    for x in rows:
        x["energy"] = round(current_energy(x["energy"], x["last_access"], x["importance"], x["stability"]), 3)
    rows.sort(key=lambda x: -x["energy"])
    c.close()
    return {"core": rows[:10], "total_final": len(rows)}

# @app.get("/review")
def review_schedule(n: int = 10):
    """复习调度（spaced repetition）：返回「高价值但已衰减」的记忆，按遗忘风险排序"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT e.id, e.content, e.tag, e.status, e.updated_at, e.energy, e.last_access, e.importance, e.stability, "
        "CASE WHEN q.top1_id IS NULL THEN 0 ELSE 1 END AS queried "
        "FROM entries e LEFT JOIN (SELECT DISTINCT top1_id FROM queries) q ON q.top1_id=e.id "
        "WHERE e.status='final' "
        "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall()]
    for x in rows:
        ce = current_energy(x["energy"], x["last_access"], x["importance"], x["stability"])
        x["current_energy"] = round(ce, 3)
        x["decay_risk"] = round(1.0 - ce, 3)
        x["review_priority"] = round((1.0 - ce) * (x["importance"] or 0.5) + (0.01 if not x.get("queried") else 0.0), 3)
    rows.sort(key=lambda x: -x["review_priority"])
    c.close()
    return {"review": rows[:n], "total_final": len(rows)}



# @app.post("/reviewed/{entry_id}")
def reviewed(entry_id: int):
    """复习确认：用户主动复习一条记忆，能量回能 + 巩固次数+1（spaced repetition 主动复习路径）"""
    c = conn()
    row = c.execute("SELECT id, energy, stability FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        c.close()
        return {"ok": False, "error": "entry not found"}
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    new_energy = min(ENERGY_MAX, (row[1] or 0.0) + RECALL_BOOST)
    c.execute("UPDATE entries SET energy=?, last_access=?, stability=stability+1 WHERE id=?", (new_energy, now, entry_id))
    c.commit()
    c.close()
    return {"ok": True, "entry_id": entry_id, "energy": round(new_energy, 3), "stability": (row[2] or 0) + 1}


@app.get("/benchmark")
def benchmark_endpoint():
    """检索回归基准：recall@1/recall@5/MRR（跑基准=复习核心记忆）"""
    return benchmark.run_bench()

# @app.get("/changelog")
def changelog(limit: int = 100):
    """迭代历史：系统自身的演进记录（source=iteration 的日志）"""
    c = conn()
    items = [dict(x) for x in c.execute(
        "SELECT id, content, created_at FROM messages WHERE source LIKE '%iteration%' ORDER BY id ASC LIMIT ?", (limit,)).fetchall()]
    c.close()
    return {"ok": True, "total": len(items), "log": items}



# @app.get("/diff")
def diff(days: int = 7):
    """记忆演化对比：最近 N 天的业务记忆变更（新增/定稿/合并/作废/僵尸归档），记忆库的 git diff"""
    c = conn()
    cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(sep=" ", timespec="seconds")
    rows = [dict(x) for x in c.execute(
            "SELECT r.entry_id, r.version, r.content, r.changed_at, r.reason, e.tag FROM entry_revisions r LEFT JOIN entries e ON e.id=r.entry_id WHERE r.changed_at >= ? ORDER BY r.changed_at DESC", (cutoff,)).fetchall()]
    for x in rows:
        x["content"] = (x["content"] or "")[:60]
    added = [x for x in rows if x["version"] == 1 and "finalize" in (x["reason"] or "")]
    finalized = [x for x in rows if x["version"] > 1 and "finalize" in (x["reason"] or "")]
    merged = [x for x in rows if "merged" in (x["reason"] or "")]
    voided = [x for x in rows if "void" in (x["reason"] or "") and "zombie" not in (x["reason"] or "")]
    zombie = [x for x in rows if "zombie" in (x["reason"] or "")]
    c.close()
    return {"ok": True, "days": days, "total_changes": len(rows), "summary": {"added": len(added), "finalized": len(finalized), "merged": len(merged), "voided": len(voided), "zombie_archived": len(zombie)}, "changes": rows}


# @app.get("/drift")
def drift(limit: int = 20):
    """记忆漂移检测：同一条目多个版本内容演化的轨迹（规则改过几次、怎么改的）"""
    from collections import defaultdict
    c = conn()
    rows = [dict(x) for x in c.execute(
            "SELECT entry_id, version, content, changed_at, reason FROM entry_revisions ORDER BY entry_id, version").fetchall()]
    groups = defaultdict(list)
    for r in rows:
        groups[r["entry_id"]].append(r)
    drift_items = []
    for eid, vers in groups.items():
        if len(vers) < 2:
            continue
        first = (vers[0]["content"] or "").strip()
        last = (vers[-1]["content"] or "").strip()
        if first == last:
            continue
        drift_items.append({"entry_id": eid, "versions": len(vers), "first": first[:60], "last": last[:60], "changed_at": vers[-1]["changed_at"], "reason": vers[-1]["reason"]})
    drift_items.sort(key=lambda x: -x["versions"])
    c.close()
    return {"ok": True, "total": len(drift_items), "drifts": drift_items[:limit]}


# @app.get("/insight")
def insight(days: int = 7, forget_horizon: int = 30):
    """记忆周报：一站式洞察（本周新增/遗忘风险/热点查询/增长主题/待复习/潜在矛盾/健康），记忆系统的主动洞察"""
    import math
    c = conn()
    cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(sep=" ", timespec="seconds")
    # 1. 本周新增
    added = [dict(x) for x in c.execute(
            "SELECT e.id, e.content, e.tag, e.created_at FROM entries e WHERE e.created_at >= ? AND e.status='final' ORDER BY e.created_at DESC", (cutoff,)).fetchall()]
    for x in added:
        x["content"] = (x["content"] or "")[:60]
    # 2. 遗忘风险（未来 forget_horizon 天内会僵尸的 top5）
    at_risk = []
    for x in c.execute(
            "SELECT id, content, tag, energy, last_access, importance, stability, updated_at FROM entries WHERE status='final' AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall():
        ce = current_energy(x["energy"], x["last_access"], x["importance"], x["stability"], x["updated_at"])
        eff = max(0.1, min(1.0, (x["importance"] if x["importance"] is not None else 1.0) + 0.05 * (x["stability"] or 0)))
        dd = DECAY_PER_DAY ** (2.0 - eff)
        try:
            days_to_zombie = math.log(ZOMBIE_ENERGY / max(ce, 1e-9)) / math.log(dd)
        except Exception:
            days_to_zombie = 999999
        if 0 < days_to_zombie <= forget_horizon:
            at_risk.append({"id": x["id"], "content": (x["content"] or "")[:50], "tag": x["tag"], "days_to_zombie": round(days_to_zombie, 1)})
    at_risk.sort(key=lambda x: x["days_to_zombie"])
    at_risk = at_risk[:5]
    # 3. 热点查询（近 N 天 top5）
    hot_queries = [dict(x) for x in c.execute(
            "SELECT query, COUNT(*) AS n FROM queries WHERE created_at >= ? GROUP BY query ORDER BY n DESC LIMIT 5", (cutoff,)).fetchall()]
    # 4. 增长主题（近 N 天新条目按 tag 分组）
    tag_rows = [dict(x) for x in c.execute(
            "SELECT COALESCE(tag, '(无标签)') AS tg, COUNT(*) AS n FROM entries WHERE created_at >= ? AND status='final' GROUP BY tg ORDER BY n DESC LIMIT 8", (cutoff,)).fetchall()]
    # 5. 待复习 top3（高价值且已衰减）
    review_rows = [dict(x) for x in c.execute(
        "SELECT e.id, e.content, e.tag, e.updated_at, e.energy, e.last_access, e.importance, e.stability, "
        "CASE WHEN q.top1_id IS NULL THEN 0 ELSE 1 END AS queried "
        "FROM entries e LEFT JOIN (SELECT DISTINCT top1_id FROM queries) q ON q.top1_id=e.id "
        "WHERE e.status='final' AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall()]
    for x in review_rows:
        ce = current_energy(x["energy"], x["last_access"], x["importance"], x["stability"], x["updated_at"])
        x["priority"] = round((1 - ce) * (x["importance"] or 0.5) + (0.01 if not x["queried"] else 0.0), 4)
    review_rows.sort(key=lambda x: -x["priority"])
    due_review = [{"id": x["id"], "content": (x["content"] or "")[:50], "tag": x["tag"], "priority": x["priority"]} for x in review_rows[:3]]
    # 6. 潜在矛盾数
    n_conflicts = 0
    from collections import defaultdict
    groups = defaultdict(list)
    for r in c.execute("SELECT head, tail FROM relations WHERE invalid_at IS NULL").fetchall():
        groups[(r["head"] or "").strip().lower()].append((r["tail"] or "").strip())
    for h, items in groups.items():
        if len(items) >= 2 and len(set(items)) > 1:
            n_conflicts += 1
    # 7. 健康分
    h = health_summary(c) if "health_summary" in dir() else {"score": 100}
    c.close()
    return {"ok": True, "days": days, "added_this_week": added, "forget_risk": at_risk, "hot_queries": hot_queries, "growing_tags": tag_rows, "due_review": due_review, "n_conflicts": n_conflicts, "health_score": h.get("score", 100)}


@app.get("/timeline")
def timeline(days: int = 0, tag: str = "", limit: int = 50, include_summary: bool = False):
    """时间线浏览：按时间排序的业务记忆流（默认排除 summary 聚合层），支持时间范围/主题过滤"""
    c = conn()
    sql = ("SELECT id, content, tag, status, importance, stability, energy, last_access, created_at, updated_at "
           "FROM entries WHERE status != 'void'")
    if not include_summary:
        sql += " AND (tag IS NULL OR tag NOT LIKE 'summary:%')"
    params = []
    if days > 0:
        sql += " AND created_at >= datetime('now', 'localtime', ?)"
        params.append(f"-{days} days")
    if tag:
        sql += " AND tag = ?"
        params.append(tag)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(limit)
    rows = [dict(x) for x in c.execute(sql, params).fetchall()]
    c.close()
    return {"ok": True, "count": len(rows), "entries": rows}

# @app.get("/search")
def search(q: str, limit: int = 20):
    """精确全文搜索（grep 式）：LIKE 子串匹配，补充语义 recall 的精确查找兜底"""
    c = conn()
    pat = "%" + q + "%"
    ents = [dict(x) for x in c.execute(
        "SELECT id, content, tag, status FROM entries WHERE status!='void' AND content LIKE ? ORDER BY id DESC LIMIT ?", (pat, limit)).fetchall()]
    msgs = [dict(x) for x in c.execute(
        "SELECT id, content, role, source, created_at FROM messages WHERE content LIKE ? ORDER BY id DESC LIMIT ?", (pat, limit)).fetchall()]
    def _hl(text):
        return text.replace(q, "【" + q + "】") if (text and q) else text
    for x in ents:
        x["highlighted"] = _hl(x["content"])
        x["content"] = x["content"][:200]
    for x in msgs:
        x["highlighted"] = _hl(x["content"])
        x["content"] = x["content"][:200]
    c.close()
    return {"ok": True, "query": q, "entries": ents, "messages": msgs}



# @app.get("/fuzzy")
def fuzzy_search(q: str, limit: int = 10, max_dist: int = 1):
    """模糊检索：编辑距离容错（错别字/近似词也能命中，jieba 分词后逐词 Levenshtein）"""
    import jieba
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT id, content, tag, status, importance FROM entries WHERE status='final' AND (tag IS NULL OR tag NOT LIKE 'summary:%')").fetchall()]
    qwords = [w for w in jieba.cut(q) if len(w.strip()) >= 2]
    def lev(a, b):
        if len(a) < len(b):
            a, b = b, a
        prev = list(range(len(b) + 1))
        for i, ca in enumerate(a):
            cur = [i + 1]
            for j, cb in enumerate(b):
                cur.append(min(prev[j + 1] + 1, cur[j] + 1, prev[j] + (ca != cb)))
            prev = cur
        return prev[-1]
    scored = []
    for r in rows:
        words = [w for w in jieba.cut(r["content"]) if len(w.strip()) >= 2]
        hits = 0
        for qw in qwords:
            for w in words:
                if lev(qw, w) <= max_dist:
                    hits += 1
                    break
        if hits > 0 and hits * 2 > len(qwords):
            scored.append({**r, "fuzzy_hits": hits, "score": round(hits / len(qwords), 3)})
    scored.sort(key=lambda x: (-x["score"], -(x["importance"] or 0)))
    scored = scored[:limit]
    c.close()
    return {"ok": True, "query": q, "count": len(scored), "results": scored}


# @app.get("/suggest")
def suggest():
    """主动建议：聚合复习/冷点/孤儿/矛盾信号，给出系统维护建议（从被动应答到主动服务）"""
    c = conn()
    suggestions = []
    # 1) 复习建议（高价值且已衰减的条目 top3）
    rows = [dict(x) for x in c.execute(
        "SELECT e.id, e.content, e.energy, e.last_access, e.importance, e.stability FROM entries e WHERE e.status='final' "
        "AND e.id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall()]
    for x in rows:
        ce = current_energy(x["energy"], x["last_access"], x["importance"], x["stability"])
        x["priority"] = (1 - ce) * (x["importance"] or 1.0)
    rows.sort(key=lambda x: -x["priority"])
    for x in rows[:3]:
        if x["priority"] > 0.01:
            suggestions.append({"type": "review", "entry_id": x["id"], "reason": "记忆已衰减，建议复习巩固", "content": x["content"][:50], "priority": round(x["priority"], 3)})
    # 2) 冷点条目（从未被查询过）
    cold = [dict(x) for x in c.execute(
        "SELECT e.id, e.content FROM entries e LEFT JOIN (SELECT DISTINCT top1_id FROM queries) q ON q.top1_id=e.id "
        "WHERE e.status='final' AND q.top1_id IS NULL LIMIT 3").fetchall()]
    for x in cold:
        suggestions.append({"type": "cold", "entry_id": x["id"], "reason": "从未被查询过，可能是被遗忘的重要记忆", "content": x["content"][:50]})
    # 3) 孤儿原话（待提取）
    orphan = c.execute(
        "SELECT COUNT(*) FROM messages m WHERE m.id NOT IN (SELECT DISTINCT message_id FROM entry_sources) "
        "AND (m.source IS NULL OR m.source NOT LIKE '%iteration%')").fetchone()[0]
    if orphan > 0:
        suggestions.append({"type": "orphan", "count": orphan, "reason": str(orphan) + " 条原话尚未提取，建议跑 /extract"})
    c.close()
    return {"ok": True, "suggestions": suggestions}



# @app.get("/trace/{entry_id}")
def trace(entry_id: int):
    """规范追溯链：条目引用的标准号（GB/JGJ/JC 等）+ 该标准被哪些其他条目引用"""
    c = conn()
    row = c.execute("SELECT id, content FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        c.close()
        return {"ok": False, "error": "entry not found"}
    import re
    std_pat = re.compile(r"(GB|JGJ|JC|JT|TB|CJJ|JTG|DL|SL|YB|SH)[/T -]*\d{2,5}(?:\s*-\s*\d{2,4})?", re.IGNORECASE)
    stds = sorted(set(m.group(0).replace(" ", "").replace("/", "-") for m in std_pat.finditer(row["content"] or "")))
    # 每个标准号被哪些其他条目引用（去空格后子串匹配，容忍 GB/T vs GB-T vs GB T 变体）
    refs = []
    all_rows = [dict(x) for x in c.execute("SELECT id, content FROM entries WHERE status!='void' AND id!=?", (entry_id,)).fetchall()]
    for std in stds:
        std_nosp = std.replace(" ", "")
        others = []
        for rr in all_rows:
            if std_nosp in (rr["content"] or "").replace(" ", "").replace("/", "-"):
                others.append({"id": rr["id"], "content": (rr["content"] or "")[:80]})
        refs.append({"standard": std, "referenced_by": others})
    c.close()
    return {"ok": True, "entry_id": entry_id, "content": (row["content"] or "")[:120], "standards": refs}


# @app.get("/causal-chain")
def causal_chain(entity: str, max_depth: int = 3):
    """因果链：从实体 X 沿关系三元组（head--rel-->tail）BFS，构建「X 依赖什么」的依赖链（因果推理）"""
    c = conn()
    visited = set()
    frontier = [entity]
    chains = []
    for depth in range(1, max_depth + 1):
        nxt = []
        for f in frontier:
            if f in visited:
                continue
            visited.add(f)
            for (hid, rel, tid, eid) in c.execute(
                    "SELECT head, rel, tail, entry_id FROM relations WHERE invalid_at IS NULL AND (head LIKE ? OR head = ?)",
                    ("%" + f + "%", f)).fetchall():
                chains.append({"from": hid, "rel": rel, "to": tid, "depth": depth, "entry_id": eid})
                nxt.append(tid)
        if not nxt:
            break
        frontier = nxt
    c.close()
    return {"ok": True, "entity": entity, "chains": chains, "max_depth": max_depth}


# @app.get("/traverse")
def traverse(q: str, hops: int = 2):
    """多跳探索：query 实体 → 一跳条目 → 桥接实体 → 二跳条目（显式多跳推理，不改 recall 主流程）"""
    c = conn()
    qe = set(extract_entities(q))
    # 一跳：query 实体直接关联的条目
    hop1 = []
    for qname in qe:
        for rr in c.execute(
                "SELECT DISTINCT e.id, e.content, e.tag FROM entity_links el JOIN entries e ON e.id=el.entry_id JOIN entities en ON en.id=el.entity_id WHERE en.name=? AND el.invalid_at IS NULL AND e.status='final' LIMIT 10",
                (qname,)).fetchall():
            hop1.append({"id": rr["id"], "content": (rr["content"] or "")[:80], "tag": rr["tag"], "via_entity": qname})
    seen1 = {x["id"] for x in hop1}
    # 二跳：一跳条目里共现的其他实体 → 它们关联的条目
    bridge = []
    if hop1 and hops >= 2:
        ids1 = ",".join("?" * len(seen1))
        for (nname, cnt) in c.execute(
                "SELECT en.name, COUNT(DISTINCT el2.entry_id) AS n FROM entity_links el1 JOIN entity_links el2 ON el1.entry_id=el2.entry_id AND el1.entity_id<el2.entity_id JOIN entities en ON en.id=el2.entity_id WHERE el1.entry_id IN (" + ids1 + ") AND el1.invalid_at IS NULL AND el2.invalid_at IS NULL GROUP BY en.name ORDER BY n DESC LIMIT 10",
                tuple(seen1)).fetchall():
            if nname in qe:
                continue
            bridge.append({"name": nname, "n_entries": cnt})
    hop2 = []
    for b in bridge[:5]:
        for rr in c.execute(
                "SELECT DISTINCT e.id, e.content, e.tag FROM entity_links el JOIN entries e ON e.id=el.entry_id JOIN entities en ON en.id=el.entity_id WHERE en.name=? AND el.invalid_at IS NULL AND e.status='final' AND e.id NOT IN (" + ids1 + ") LIMIT 5",
                (b["name"],) + tuple(seen1)).fetchall():
            hop2.append({"id": rr["id"], "content": (rr["content"] or "")[:80], "tag": rr["tag"], "via_bridge": b["name"]})
    c.close()
    return {"ok": True, "query": q, "query_entities": sorted(qe), "hop1": hop1, "bridge_entities": bridge, "hop2": hop2}


# @app.get("/embed-quality")
def embed_quality():
    """嵌入质量诊断：类内紧凑度 vs 类间分散度（embedding 对这个记忆库的区分度）"""
    import numpy as np
    c = conn()
    rows = c.execute(
            "SELECT e.id, e.tag, v.vector FROM entries e JOIN entry_vectors v ON v.entry_id=e.id WHERE e.status='final' AND (e.tag IS NULL OR (e.tag NOT LIKE 'summary:%' AND e.tag NOT LIKE 'distill:%'))").fetchall()
    groups = {}
    for r in rows:
        groups.setdefault(r["tag"] or "无标签", []).append(np.frombuffer(r["vector"], dtype=np.float32))
    # 类内相似度（同 tag 条目对）
    intra = []
    for tag, vecs in groups.items():
        if len(vecs) < 2:
            continue
        for i in range(len(vecs)):
            for j in range(i + 1, len(vecs)):
                intra.append(float(cosine(vecs[i], vecs[j])))
    # 类间相似度（tag 代表向量 = 平均向量，避免 O(n^2)）
    reps = {tag: np.mean(vecs, axis=0) for tag, vecs in groups.items()}
    inter = []
    tags = list(reps.keys())
    for i in range(len(tags)):
        for j in range(i + 1, len(tags)):
            inter.append(float(cosine(reps[tags[i]], reps[tags[j]])))
    avg_intra = float(np.mean(intra)) if intra else 0.0
    avg_inter = float(np.mean(inter)) if inter else 0.0
    ratio = avg_intra / avg_inter if avg_inter > 0 else 0.0
    verdict = "区分度好（类内紧凑、类间分散）" if ratio > 1.5 else ("可接受" if ratio >= 1.0 else "区分度不足（类间太相似，建议换更强 embedding 模型）")
    c.close()
    return {"ok": True, "avg_intra_tag_sim": round(avg_intra, 4), "avg_inter_tag_sim": round(avg_inter, 4), "separation_ratio": round(ratio, 4), "n_tags": len(tags), "verdict": verdict}


# @app.get("/forget-predict")
def forget_predict(horizon: int = 30):
    """遗忘预测：未来 horizon 天内会衰减到僵尸阈值的记忆（死亡预告，与 /review 复习调度互补）"""
    import math
    c = conn()
    out = []
    for x in c.execute(
            "SELECT id, content, tag, energy, last_access, importance, stability, updated_at FROM entries WHERE status='final' AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall():
        ce = current_energy(x["energy"], x["last_access"], x["importance"], x["stability"], x["updated_at"])
        eff = max(0.1, min(1.0, (x["importance"] if x["importance"] is not None else 1.0) + 0.05 * (x["stability"] or 0)))
        dd = DECAY_PER_DAY ** (2.0 - eff)
        days_to_zombie = 0.0
        if ce > ZOMBIE_ENERGY and dd < 1.0:
            days_to_zombie = math.log(ZOMBIE_ENERGY / ce) / math.log(dd)
        if days_to_zombie <= horizon:
            out.append({"id": x["id"], "content": (x["content"] or "")[:60], "tag": x["tag"], "current_energy": round(ce, 4), "days_to_zombie": round(days_to_zombie, 1)})
    out.sort(key=lambda z: z["days_to_zombie"])
    c.close()
    return {"ok": True, "horizon_days": horizon, "at_risk": out, "count": len(out)}


# @app.get("/assess")
def assess():
    """系统自评：检索/记忆/图谱/一致性/健康五维打分 + 面向行动的优化建议（元认知）"""
    import benchmark as bm
    c = conn()
    # 1) 检索质量
    try:
        bench = bm.run_bench()
        mrr = bench["mrr"]
    except Exception:
        mrr = None
    # 2) 记忆质量（quality 分布，与 /quality 同规则）
    from semantic_gate import extract_entities
    qhigh = qmid = qlow = 0
    for x in c.execute("SELECT content, tag FROM entries WHERE status='final' AND (tag IS NULL OR (tag NOT LIKE 'summary:%' AND tag NOT LIKE 'distill:%'))").fetchall():
        n = len((x["content"] or "").strip())
        info = 1.0 if 20 <= n <= 200 else (0.6 if 10 <= n < 20 or 200 < n <= 400 else 0.3)
        nent = len(extract_entities(x["content"] or ""))
        edens = 1.0 if 1 <= nent <= 5 else (0.6 if nent == 0 else 0.4)
        q = 0.4 * info + 0.3 * edens + 0.15 * (1.0 if x["tag"] else 0.0) + 0.15
        if q >= 0.7: qhigh += 1
        elif q >= 0.45: qmid += 1
        else: qlow += 1
    # 3) 图谱质量（孤立实体占比）
    total_ent = c.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    orphan = c.execute("SELECT COUNT(*) FROM entities WHERE id NOT IN (SELECT DISTINCT entity_id FROM entity_links WHERE invalid_at IS NULL)").fetchone()[0]
    # 4) 一致性（潜在矛盾数，与 /conflicts 同规则）
    conflict_cnt = 0
    hmap = {}
    for hid, hrel, htail in c.execute("SELECT head, rel, tail FROM relations WHERE invalid_at IS NULL").fetchall():
        hmap.setdefault((hrel, hid), []).append(htail)
    for (rel, hid), tails in hmap.items():
        if len(tails) > 1 and len(set(tails)) > 1:
            conflict_cnt += 1
    # 5) 健康
    try:
        h = health()
        hs = h["health_score"]
    except Exception:
        hs = None
    # 建议
    sug = []
    if mrr is not None and mrr < 1.0:
        sug.append(f"检索基准 MRR={mrr} 未满分，跑 /benchmark 查看 miss 条目并消歧")
    if qlow > 0:
        sug.append(f"有 {qlow} 条低质量记忆（信息量/实体密度不足），建议 /quality 审查后补全或清理")
    if orphan > 0:
        sug.append(f"有 {orphan} 个孤立实体（无有效边），建议 /graph/build 清理")
    if conflict_cnt > 0:
        sug.append(f"检测到 {conflict_cnt} 对潜在矛盾关系，建议 /conflicts 审查")
    if not sug:
        sug.append("系统各维度均健康，可继续博采众长挖掘新优化点（如多跳推理/主动学习）")
    c.close()
    return {"ok": True, "scores": {"retrieval_mrr": mrr, "memory_high": qhigh, "memory_mid": qmid, "memory_low": qlow, "graph_orphan_ratio": round(orphan / total_ent, 3) if total_ent else 0.0, "conflicts": conflict_cnt, "health": hs}, "suggestions": sug}


def _do_report():
    """可导出的 Markdown 体检报告：概览 + 分层 + 图谱 + 做梦 + 复习 + 维护"""
    c = conn()
    L = ["# memory-core 体检报告", ""]
    L.append("## 1. 概览")
    for t in ["messages", "documents", "entries", "entry_revisions", "marks", "entities", "entity_links", "message_vectors"]:
        L.append("- " + t + ": " + str(c.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]))
    L.append("")
    L.append("## 2. 记忆分层")
    fin = c.execute("SELECT COUNT(*) FROM entries WHERE status='final'").fetchone()[0]
    dra = c.execute("SELECT COUNT(*) FROM entries WHERE status='draft'").fetchone()[0]
    voi = c.execute("SELECT COUNT(*) FROM entries WHERE status='void'").fetchone()[0]
    L.append("- final(定稿): " + str(fin) + " / draft(待定稿): " + str(dra) + " / void(作废): " + str(voi))
    imp = [r[0] for r in c.execute("SELECT ROUND(importance,1) FROM entries WHERE status!='void'").fetchall()]
    L.append("- importance 分布: " + ", ".join(str(v) + "x" + str(imp.count(v)) for v in sorted(set(imp), reverse=True)))
    stab = [r[0] for r in c.execute("SELECT stability FROM entries WHERE status!='void'").fetchall()]
    L.append("- stability 分布: 0x" + str(stab.count(0)) + " / 1x" + str(stab.count(1)) + " / 2x" + str(stab.count(2)) + " / 3+ x" + str(sum(1 for x in stab if x >= 3)))
    L.append("")
    L.append("## 3. 实体图谱")
    n_ent = c.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    n_link = c.execute("SELECT COUNT(*) FROM entity_links WHERE invalid_at IS NULL").fetchone()[0]
    n_rel = c.execute("SELECT COUNT(*) FROM relations WHERE invalid_at IS NULL").fetchone()[0]
    orphan = c.execute("SELECT COUNT(*) FROM entities WHERE id NOT IN (SELECT DISTINCT entity_id FROM entity_links)").fetchone()[0]
    L.append("- 实体: " + str(n_ent) + " / 有效链接: " + str(n_link) + " / 有效关系: " + str(n_rel) + " / 孤立实体: " + str(orphan))
    top = [r for r in c.execute("SELECT en.name, COUNT(el.entry_id) AS n FROM entities en JOIN entity_links el ON el.entity_id=en.id WHERE el.invalid_at IS NULL GROUP BY en.id ORDER BY n DESC LIMIT 10").fetchall()]
    L.append("- 高连通实体 top10: " + ", ".join(str(r["name"]) + "(" + str(r["n"]) + ")" for r in top))
    L.append("")
    L.append("## 4. 做梦报告")
    d = run_dream()
    L.append("- 孤儿原话: " + str(len(d.get("orphans", []))) + " / 疑似重复: " + str(len(d.get("merges", []))) + " / 弱关联: " + str(len(d.get("suspects", []))) + " / 高能记忆: " + str(len(d.get("salients", []))) + " / 僵尸: " + str(len(d.get("zombies", []))))
    L.append("")
    L.append("## 5. 复习调度 top5")
    rev = []
    for r in c.execute("SELECT id, content, energy, last_access, importance, stability FROM entries WHERE status='final' AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall():
        ce = current_energy(r["energy"], r["last_access"], r["importance"], r["stability"])
        rev.append((r["id"], (1 - ce) * r["importance"], (r["content"] or "")[:30]))
    rev.sort(key=lambda x: -x[1])
    for eid, prio, ct in rev[:5]:
        L.append("- #" + str(eid) + " (优先级 " + ("%.3f" % prio) + "): " + ct)
    L.append("")
    L.append("## 6. 使用情况")
    total_q = c.execute("SELECT COUNT(*) FROM queries").fetchone()[0]
    hot = [r for r in c.execute("SELECT top1_id, COUNT(*) AS n FROM queries WHERE top1_id IS NOT NULL GROUP BY top1_id ORDER BY n DESC LIMIT 5").fetchall()]
    L.append("- 查询总数: " + str(total_q) + " / 热点条目: " + (", ".join("#" + str(r["top1_id"]) + "(" + str(r["n"]) + ")" for r in hot) or "无"))
    L.append("")
    L.append("## 7. 自动维护")
    L.append("- enabled: " + str(_auto_state["enabled"]) + " / interval: " + str(_auto_state["interval_sec"]) + "s / last_run: " + str(_auto_state["last_run"]) + " / last_changed: " + str(_auto_state["last_changed"]))
    L.append("")
    L.append("## 8. 可信度（confidence）")
    confs = [r[0] for r in c.execute("SELECT ROUND(confidence,2) FROM entries WHERE status!='void'").fetchall()]
    L.append("- confidence 分布: " + ", ".join(str(v) + "x" + str(confs.count(v)) for v in sorted(set(confs), reverse=True)))
    L.append("")
    L.append("## 9. 关系与冲突")
    from collections import defaultdict
    rels = [dict(x) for x in c.execute("SELECT head, rel, tail, entry_id FROM relations WHERE invalid_at IS NULL").fetchall()]
    groups = defaultdict(list)
    for r in rels:
        groups[(r["head"] or "").strip().lower()].append(r)
    n_conf = 0
    for h, items in groups.items():
        if len(items) >= 2 and len(set((x["tail"] or "").strip() for x in items)) > 1:
            n_conf += 1
    L.append("- 关系三元组: " + str(len(rels)) + " / 潜在矛盾: " + str(n_conf))
    L.append("")
    L.append("## 10. 质量审计")
    qrows = [dict(x) for x in c.execute(
        "SELECT e.id, e.content, e.tag, (SELECT COUNT(*) FROM entry_sources es WHERE es.entry_id=e.id) AS n_src "
        "FROM entries e WHERE e.status='final' AND (e.tag IS NULL OR (e.tag NOT LIKE 'summary:%' AND e.tag NOT LIKE 'distill:%'))").fetchall()]
    qscores = []
    for r in qrows:
        ln = len(r["content"] or "")
        ents = extract_entities(r["content"] or "")
        info = 1.0 if 20 <= ln <= 200 else (0.7 if 8 <= ln < 20 or 200 < ln <= 500 else 0.4)
        den = min(1.0, len(ents) / 5.0) if ents else 0.2
        src = 1.0 if r["n_src"] > 0 else 0.6
        tag = 1.0 if (r["tag"] or "").strip() else 0.3
        qscores.append(round(0.4 * info + 0.3 * den + 0.15 * src + 0.15 * tag, 3))
    n_hi = sum(1 for x in qscores if x >= 0.7)
    n_mid = sum(1 for x in qscores if 0.45 <= x < 0.7)
    n_low = sum(1 for x in qscores if x < 0.45)
    L.append("- 质量分布: high x" + str(n_hi) + " / mid x" + str(n_mid) + " / low x" + str(n_low) + "（共 " + str(len(qscores)) + " 条业务记忆）")
    c.close()
    return {"ok": True, "report": "\n".join(L)}


def _backup_data():
    """JSON 全量备份数据（不含向量表），供 /backup 端点与自动备份复用"""
    c = conn()
    out = {"schema_version": 1, "exported_at": datetime.datetime.now().isoformat(sep=" ", timespec="seconds"), "tables": {}}
    for t in ["messages", "documents", "document_sources", "document_dependencies", "entries",
              "entry_sources", "entry_revisions", "marks", "entities", "entity_links", "relations"]:
        try:
            out["tables"][t] = [dict(r) for r in c.execute("SELECT * FROM " + t).fetchall()]
        except Exception:
            out["tables"][t] = []
    out["note"] = "向量表(entry_vectors/message_vectors/document_vectors)未导出，恢复后调用 /reindex 重建"
    c.close()
    return out



def _do_auto_backup():
    """自动备份：把 backup JSON 落盘到 DATA/backups/，滚动保留最近 10 份"""
    bdir = os.path.join(DATA, "backups")
    os.makedirs(bdir, exist_ok=True)
    data = _backup_data()
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(bdir, "memory-%s.json" % ts)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    files = sorted([os.path.join(bdir, x) for x in os.listdir(bdir) if x.startswith("memory-") and x.endswith(".json")])
    removed = 0
    while len(files) > 10:
        os.remove(files.pop(0))
        removed += 1
    return {"saved": True, "path": path, "kept": len(files), "removed": removed}



@app.get("/backup")
def backup():
    """JSON 全量备份：导出所有非向量表（向量可由 content 重建），用于数据迁移/备份"""
    return {"ok": True, "backup": _backup_data()}


@app.post("/restore")
def restore(backup: dict):
    """从 /backup JSON 合并导入（幂等，不覆盖现有数据）；向量表导入后调用 /reindex 重建"""
    c = conn()
    payload = backup.get("tables", {}) if isinstance(backup, dict) else {}
    order = ["messages", "documents", "entries", "document_sources", "document_dependencies",
             "entry_sources", "entry_revisions", "marks", "entities", "entity_links", "relations"]
    imported = {}
    for t in order:
        rows = payload.get(t, [])
        if not rows:
            imported[t] = 0
            continue
        cols = [r[1] for r in c.execute("PRAGMA table_info(" + t + ")").fetchall()]
        n = 0
        for row in rows:
            keys = [k for k in cols if k in row]
            if not keys:
                continue
            ph = ",".join("?" * len(keys))
            col_s = ",".join(keys)
            try:
                cur = c.execute("INSERT OR IGNORE INTO " + t + " (" + col_s + ") VALUES (" + ph + ")", [row[k] for k in keys])
                n += cur.rowcount
            except Exception:
                pass
        imported[t] = n
    c.commit()
    c.close()
    return {"ok": True, "imported": imported, "note": "向量表未恢复，调用 /reindex 重建"}


@app.get("/report")
def report_unified(view: str = "report", q: str = "", entry_id: int = 0, days: int = 0, forget_horizon: int = 0, horizon: int = 0, n: int = 0, limit: int = 0):
    """统一报告端点：view=report|assess|quality|compare|insight|diff|drift|changelog|gaps|queries|maintains|suggest|dream|review|forget|embed|lineage|lifecycle|energy（M4 接口收敛，19 端点合一）"""
    v = (view or "report").lower()
    if v == "report":
        return _do_report()
    if v == "assess":
        return assess()
    if v == "quality":
        return quality_audit(limit or 50)
    if v == "compare":
        return compare(q, limit or 5)
    if v == "insight":
        return insight(days or 7, forget_horizon or 30)
    if v == "diff":
        return diff(days or 7)
    if v == "drift":
        return drift(limit or 20)
    if v == "changelog":
        return changelog(limit or 100)
    if v == "gaps":
        return gaps(limit or 20)
    if v == "queries":
        return queries_stats(limit or 10)
    if v == "maintains":
        return maintains_list(limit or 20)
    if v == "suggest":
        return suggest()
    if v == "dream":
        return dream_endpoint()
    if v == "review":
        return review_schedule(n or 10)
    if v == "forget":
        return forget_predict(horizon or 30)
    if v == "embed":
        return embed_quality()
    if v == "lineage":
        return lineage(entry_id)
    if v == "lifecycle":
        return lifecycle(entry_id)
    if v == "energy":
        return energy_curve(entry_id, days or 30)
    if v == "status":
        return status()
    if v == "benchmark":
        return benchmark_endpoint()
    if v == "health":
        return health()
    return {"ok": False, "error": "未知 view: " + v, "views": ["report", "assess", "quality", "compare", "insight", "diff", "drift", "changelog", "gaps", "queries", "maintains", "suggest", "dream", "review", "forget", "embed", "lineage", "lifecycle", "energy", "status", "benchmark", "health"]}


# @app.get("/gaps")
def gaps(limit: int = 20):
    """记忆缺口检测：用户问过但系统低置信/无答案的查询（应引导补充记忆）"""
    c = conn()
    rows = [dict(x) for x in c.execute(
            "SELECT query, confidence, COUNT(*) AS n FROM queries WHERE confidence IN ('low','none') GROUP BY query ORDER BY n DESC LIMIT ?", (limit,)).fetchall()]
    total = c.execute("SELECT COUNT(*) FROM queries").fetchone()[0]
    low_cnt = c.execute("SELECT COUNT(*) FROM queries WHERE confidence IN ('low','none')").fetchone()[0]
    c.close()
    return {"ok": True, "total_queries": total, "low_confidence_queries": low_cnt, "gaps": rows}


# @app.get("/queries/stats")
def queries_stats(limit: int = 10):
    """查询统计：热点条目（被命中最多）/ 高频查询词 / 冷点条目（从未被命中）"""
    c = conn()
    total = c.execute("SELECT COUNT(*) FROM queries").fetchone()[0]
    top_entries = [dict(r) for r in c.execute(
        "SELECT top1_id, COUNT(*) AS n FROM queries WHERE top1_id IS NOT NULL GROUP BY top1_id ORDER BY n DESC LIMIT ?", (limit,)).fetchall()]
    top_queries = [dict(r) for r in c.execute(
        "SELECT query, COUNT(*) AS n FROM queries GROUP BY query ORDER BY n DESC LIMIT ?", (limit,)).fetchall()]
    cold = [dict(r) for r in c.execute(
        "SELECT e.id, substr(e.content,1,40) AS content FROM entries e LEFT JOIN queries q ON q.top1_id=e.id WHERE e.status='final' AND q.top1_id IS NULL ORDER BY e.id LIMIT ?", (limit,)).fetchall()]
    c.close()
    return {"ok": True, "total_queries": total, "top_entries": top_entries, "top_queries": top_queries, "cold_entries": cold}


@app.get("/domains")
def domains_list():
    """工作域列表：列出所有域（工作单元）及其条目数、状态"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT d.id, d.name, d.parent_id, d.status, d.description, "
        "(SELECT COUNT(*) FROM entries e WHERE e.domain_id = d.id AND e.status != 'void') AS n_entries "
        "FROM domains d ORDER BY n_entries DESC, d.id").fetchall()]
    c.close()
    return {"ok": True, "count": len(rows), "domains": rows}


@app.post("/domains")
def domains_create(body: DomainCreate):
    """创建工作域（手动，active）"""
    c = conn()
    try:
        did = dom.create_domain(c, body.name, body.description, body.parent_id)
        if did is None:
            return {"ok": False, "error": "domain_exists_or_empty"}
        c.commit()
        return {"ok": True, "domain_id": did}
    finally:
        c.close()


@app.put("/domains/{domain_id}")
def domains_update(domain_id: int, body: DomainUpdate):
    """更新工作域元数据"""
    c = conn()
    try:
        n = dom.update_domain(c, domain_id, name=body.name, description=body.description, status=body.status, parent_id=body.parent_id)
        c.commit()
        return {"ok": True, "updated": n}
    finally:
        c.close()


@app.delete("/domains/{domain_id}")
def domains_delete(domain_id: int):
    """删除工作域（仅当域内无条目）"""
    c = conn()
    try:
        n = dom.delete_domain(c, domain_id)
        if n < 0:
            cnt = c.execute("SELECT COUNT(*) FROM entries WHERE domain_id=?", (domain_id,)).fetchone()[0]
            return {"ok": False, "error": "has_entries", "entries": cnt}
        c.commit()
        return {"ok": True, "deleted": n}
    finally:
        c.close()


@app.post("/domains/{domain_id}/move")
def domains_move(domain_id: int, body: DomainMove):
    """把域内全部条目（含实体）迁到目标域"""
    c = conn()
    try:
        n = dom.move_entries(c, domain_id, body.to_domain_id)
        c.commit()
        return {"ok": True, "moved": n}
    finally:
        c.close()



@app.get("/facts")
def facts_list(type: str = "", tag: str = "", limit: int = 50, domain: str = ""):
    """规则/事实清单：按类型列出记忆条目（rule=规范规则/method=方法/decision=决策/fact=事实），默认全部"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT id, content, tag, status, importance, stability, energy, created_at, domain_id "
        "FROM entries WHERE status != 'void' AND (tag IS NULL OR tag NOT LIKE 'summary:%')").fetchall()]
    type_dist = {}
    for r in rows:
        t = _entry_type(r["content"], r["tag"])
        type_dist[t] = type_dist.get(t, 0) + 1
    _dom_ids = _resolve_domain_ids(c, domain)
    out = []
    for r in rows:
        if _dom_ids is not None and r["domain_id"] not in _dom_ids:
            continue
        t = _entry_type(r["content"], r["tag"])
        if type and t != type:
            continue
        if tag and r["tag"] != tag:
            continue
        out.append({**r, "type": t})
    out.sort(key=lambda x: (-(x["importance"] or 0), -(x["energy"] or 0)))
    out = out[:limit]
    c.close()
    return {"ok": True, "type": type or "all", "count": len(out), "type_distribution": type_dist, "facts": out}



# @app.get("/cluster")
def cluster(min_sim: float = 0.75, min_size: int = 2):
    """主题聚类：基于语义相似度 + 标签传播（无 LLM 图聚类），把记忆条目聚成主题簇"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT id, content, tag FROM entries WHERE status != 'void' AND (tag IS NULL OR tag NOT LIKE 'summary:%')").fetchall()]
    vecs = {}
    for eid, blob in c.execute("SELECT entry_id, vector FROM entry_vectors").fetchall():
        try:
            vecs[eid] = np.frombuffer(blob, dtype=np.float32)
        except Exception:
            pass
    n = len(rows)
    ids = [r["id"] for r in rows]
    adj = [[] for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if ids[i] in vecs and ids[j] in vecs:
                sc = float(cosine(vecs[ids[i]], vecs[ids[j]]))
                if sc >= min_sim:
                    adj[i].append(j)
                    adj[j].append(i)
    labels = list(range(n))
    for _ in range(20):
        changed = False
        order = list(range(n))
        order.sort(key=lambda i: -len(adj[i]))
        for i in order:
            if not adj[i]:
                continue
            cnt = {}
            for j in adj[i]:
                cnt[labels[j]] = cnt.get(labels[j], 0) + 1
            best = max(cnt, key=cnt.get)
            if best != labels[i]:
                labels[i] = best
                changed = True
        if not changed:
            break
    groups = {}
    for i, lab in enumerate(labels):
        groups.setdefault(lab, []).append(i)
    clusters = []
    for lab, members in groups.items():
        if len(members) >= min_size:
            rep = max(members, key=lambda i: len(adj[i]))
            clusters.append({
                "id": lab,
                "size": len(members),
                "representative_id": ids[rep],
                "representative": rows[rep]["content"][:80],
                "entries": [{"id": ids[i], "content": rows[i]["content"][:60], "tag": rows[i]["tag"]} for i in members]
            })
    clusters.sort(key=lambda x: -x["size"])
    c.close()
    return {"ok": True, "min_sim": min_sim, "n_clusters": len(clusters), "clusters": clusters}



def _do_distill(c, min_sim=0.75, min_size=3, dry_run=True):
    """记忆蒸馏核心：语义簇 → 精华条目（幂等 UPDATE，返回 distilled 列表）"""
    import re
    rows = [dict(x) for x in c.execute(
        "SELECT id, content, tag FROM entries WHERE status='final' AND (tag IS NULL OR tag NOT LIKE 'summary:%') "
        "AND (tag IS NULL OR tag NOT LIKE 'distill:%')").fetchall()]
    vecs = {}
    for eid, blob in c.execute("SELECT entry_id, vector FROM entry_vectors").fetchall():
        try:
            vecs[eid] = np.frombuffer(blob, dtype=np.float32)
        except Exception:
            pass
    n = len(rows)
    ids = [r["id"] for r in rows]
    adj = [[] for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if ids[i] in vecs and ids[j] in vecs:
                sc = float(cosine(vecs[ids[i]], vecs[ids[j]]))
                if sc >= min_sim:
                    adj[i].append(j)
                    adj[j].append(i)
    labels = list(range(n))
    for _ in range(20):
        changed = False
        order = list(range(n))
        order.sort(key=lambda i: -len(adj[i]))
        for i in order:
            if not adj[i]:
                continue
            cnt = {}
            for j in adj[i]:
                cnt[labels[j]] = cnt.get(labels[j], 0) + 1
            best = max(cnt, key=cnt.get)
            if best != labels[i]:
                labels[i] = best
                changed = True
        if not changed:
            break
    groups = {}
    for i, lab in enumerate(labels):
        groups.setdefault(lab, []).append(i)
    distilled = []
    for lab, members in groups.items():
        if len(members) < min_size:
            continue
        rep = max(members, key=lambda i: len(adj[i]))
        tags = [rows[i]["tag"] for i in members if rows[i]["tag"]]
        main_tag = max(set(tags), key=tags.count) if tags else "general"
        firsts = []
        for i in members:
            first = re.split(r"[。；\n]", rows[i]["content"])[0].strip()
            if first and first not in firsts:
                firsts.append(first)
        if not firsts:
            continue
        content = f"主题簇精华（{len(members)} 条记忆）｜核心：{firsts[0][:60]}｜关联：{'；'.join(f[:40] for f in firsts[1:4])}"
        summary_tag = "distill:" + main_tag
        distilled.append({"tag": summary_tag, "size": len(members), "content": content, "members": [ids[i] for i in members]})
        if not dry_run:
            existing = c.execute("SELECT id FROM entries WHERE tag=? AND status='final'", (summary_tag,)).fetchone()
            if existing:
                c.execute("UPDATE entries SET content=?, updated_at=datetime('now','localtime') WHERE id=?", (content, existing["id"]))
                did = existing["id"]
            else:
                cur = c.execute("INSERT INTO entries(content, tag, status, importance) VALUES(?,?,?,?)", (content, summary_tag, "final", 0.9))
                did = cur.lastrowid
            try:
                v = embed([content], prefix="passage")[0]
                c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (did, v.astype(np.float32).tobytes(), len(v)))
            except Exception:
                pass

    return distilled



# @app.get("/distill")
def distill(dry_run: bool = True, min_sim: float = 0.75, min_size: int = 3):
    """记忆蒸馏：语义簇 → 精华条目（跨 tag 的簇提炼，Mem0 式主动整理）"""
    c = conn()
    distilled = _do_distill(c, min_sim, min_size, dry_run)
    if not dry_run:
        c.commit()
    c.close()
    return {"ok": True, "dry_run": dry_run, "n_distilled": len(distilled), "distilled": distilled}



# @app.get("/lineage/{entry_id}")
def lineage(entry_id: int):
    """记忆血缘：一条记忆的完整来源链（原话/文档来源 + 版本演化 + merge 去向）"""
    import re
    c = conn()
    e = c.execute("SELECT id, content, tag, status, importance, stability, confidence, created_at, updated_at FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not e:
        c.close()
        return {"ok": False, "error": "entry not found"}
    entry = dict(e)
    srcs = []
    for s in c.execute("SELECT message_id, document_id FROM entry_sources WHERE entry_id=?", (entry_id,)).fetchall():
        if s[0]:
            m = c.execute("SELECT id, content FROM messages WHERE id=?", (s[0],)).fetchone()
            if m:
                srcs.append({"type": "message", "id": m[0], "content": (m[1] or "")[:80]})
        if s[1]:
            d = c.execute("SELECT id, content FROM documents WHERE id=?", (s[1],)).fetchone()
            if d:
                srcs.append({"type": "document", "id": d[0], "content": (d[1] or "")[:80]})
    revs = [dict(x) for x in c.execute("SELECT version, reason, changed_at FROM entry_revisions WHERE entry_id=? ORDER BY version", (entry_id,)).fetchall()]
    merged_into = []
    for r in revs:
        m = re.search(r"auto-merged into entry (\d+)", r.get("reason") or "")
        if m and int(m.group(1)) != entry_id:
            t = c.execute("SELECT id, content, tag FROM entries WHERE id=?", (int(m.group(1)),)).fetchone()
            if t:
                merged_into.append({"target_id": t[0], "content": (t[1] or "")[:80], "tag": t[2], "reason": r.get("reason")})
    merged_from = []
    seen_fr = set()
    for r in revs:
        m = re.search(r"merged in entry (\d+)", r.get("reason") or "")
        if m and int(m.group(1)) != entry_id and int(m.group(1)) not in seen_fr:
            src = c.execute("SELECT id, content, tag FROM entries WHERE id=?", (int(m.group(1)),)).fetchone()
            if src:
                seen_fr.add(int(m.group(1)))
                merged_from.append({"source_id": src[0], "content": (src[1] or "")[:80], "tag": src[2], "reason": r.get("reason")})
    for fr in c.execute("SELECT entry_id, reason, changed_at FROM entry_revisions WHERE reason LIKE ?", ("%auto-merged into entry " + str(entry_id) + "%",)).fetchall():
        if fr[0] != entry_id and fr[0] not in seen_fr:
            src = c.execute("SELECT id, content, tag FROM entries WHERE id=?", (fr[0],)).fetchone()
            if src:
                seen_fr.add(fr[0])
                merged_from.append({"source_id": src[0], "content": (src[1] or "")[:80], "tag": src[2], "reason": fr[1]})
    c.close()
    return {"ok": True, "entry": entry, "sources": srcs, "revisions": revs, "merged_into": merged_into, "merged_from": merged_from}


# @app.get("/lifecycle/{entry_id}")
def lifecycle(entry_id: int):
    """记忆生命周期：创建→定稿→召回巩固→衰减→预测僵尸 的完整轨迹"""
    c = conn()
    row = c.execute(
        "SELECT id, content, tag, status, created_at, updated_at, energy, last_access, importance, stability, confidence FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        c.close()
        return {"ok": False, "error": "entry not found"}
    revs = [dict(x) for x in c.execute(
        "SELECT version, changed_at, reason FROM entry_revisions WHERE entry_id=? ORDER BY version", (entry_id,)).fetchall()]
    hits = [dict(x) for x in c.execute(
        "SELECT query, created_at FROM queries WHERE top1_id=? ORDER BY created_at", (entry_id,)).fetchall()]
    srcs = [dict(x) for x in c.execute(
        "SELECT message_id, document_id FROM entry_sources WHERE entry_id=?", (entry_id,)).fetchall()]
    ce = current_energy(row["energy"], row["last_access"], row["importance"], row["stability"])
    eff = (row["importance"] or 1.0) + 0.05 * (row["stability"] or 0)
    eff = max(0.1, min(1.0, eff))
    day_decay = 0.9 ** (2 - eff)
    zombie_day = None
    for d in range(1, 90):
        if ce * (day_decay ** d) < 0.05:
            zombie_day = d
            break
    c.close()
    return {
        "ok": True, "entry_id": entry_id,
        "content": row["content"][:80], "tag": row["tag"], "status": row["status"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "importance": row["importance"], "stability": row["stability"], "confidence": row["confidence"],
        "current_energy": round(ce, 4), "zombie_in_days": zombie_day,
        "revisions": revs, "recall_hits": len(hits), "recent_queries": [x["query"] for x in hits[-5:]],
        "sources": srcs,
    }



# @app.get("/energy-curve/{entry_id}")
def energy_curve(entry_id: int, days: int = 30):
    """遗忘曲线：预测某条记忆未来 N 天的能量衰减（何时降到僵尸阈值 0.05 以下）"""
    c = conn()
    row = c.execute(
        "SELECT id, content, energy, last_access, importance, stability, status FROM entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        c.close()
        return {"ok": False, "error": "entry not found"}
    ce = current_energy(row["energy"], row["last_access"], row["importance"], row["stability"])
    eff = (row["importance"] or 1.0) + 0.05 * (row["stability"] or 0)
    eff = max(0.1, min(1.0, eff))
    day_decay = 0.9 ** (2 - eff)
    curve = []
    zombie_day = None
    for d in range(days + 1):
        e = ce if d == 0 else ce * (day_decay ** d)
        curve.append({"day": d, "energy": round(e, 4)})
        if zombie_day is None and e < 0.05:
            zombie_day = d
    c.close()
    return {"ok": True, "entry_id": entry_id, "content": row["content"][:80], "current_energy": round(ce, 4), "importance": row["importance"], "stability": row["stability"], "day_decay": round(day_decay, 4), "zombie_in_days": zombie_day, "curve": curve}



# @app.post("/import")
def import_markdown(r: ImportIn):
    """Markdown 导入：解析 /export 格式，按「## 主题」分组导入条目（含向量）"""
    import re
    c = conn()
    current_tag = ""
    imported = []
    for line in (r.content or "").split("\n"):
        line = line.strip()
        if line.startswith("## ") and not line.startswith("## 1"):
            current_tag = line[3:].split("（")[0].strip()
        elif line.startswith("- [") and "（#" in line:
            m = re.match(r"- \[(\w+)\] (.+?)（#\d+，重要度 ([\d.]+)）", line)
            if m:
                text = m.group(2).strip()
                imp = float(m.group(3))
                cur = c.execute("INSERT INTO entries(content, tag, status, importance) VALUES(?,?,?,?)",
                                (text, current_tag or "", "final" if r.finalize else "draft", imp))
                eid = cur.lastrowid
                try:
                    v = embed([text], prefix="passage")[0]
                    c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (eid, v.astype(np.float32).tobytes(), len(v)))
                except Exception:
                    pass
                imported.append({"id": eid, "tag": current_tag, "content": text[:40]})
    c.commit()
    c.close()
    return {"ok": True, "imported": len(imported), "entries": imported}



@app.get("/export")
def export_markdown(tag: str = "", limit: int = 200, view: str = "md"):
    if view.lower() == "3d":
        return export_3d_html()
    """导出记忆为 Markdown 知识库（按 tag 分组，含类型/重要度标注）"""
    c = conn()
    sql = ("SELECT id, content, tag, status, importance, stability, created_at "
           "FROM entries WHERE status='final' AND (tag IS NULL OR tag NOT LIKE 'summary:%')")
    params = []
    if tag:
        sql += " AND tag = ?"
        params.append(tag)
    sql += " ORDER BY tag, importance DESC, id"
    rows = [dict(x) for x in c.execute(sql, params).fetchall()]
    c.close()
    groups = {}
    for r in rows:
        t = r["tag"] or "未分类"
        groups.setdefault(t, []).append(r)
    lines = ["# Memory-Core 知识库", "", f"> 导出：{len(rows)} 条记忆、{len(groups)} 个主题", ""]
    for t, items in groups.items():
        lines.append(f"## {t}（{len(items)} 条）")
        lines.append("")
        for it in items:
            typ = _entry_type(it["content"], it["tag"])
            imp = it["importance"] or 0
            lines.append(f"- [{typ}] {it['content']}（#{it['id']}，重要度 {imp}）")
        lines.append("")
    return {"ok": True, "n_entries": len(rows), "n_themes": len(groups), "markdown": "\n".join(lines)}


# @app.get("/quality")
def quality_audit(limit: int = 50):
    """记忆质量审计：信息量/实体密度/出处/标签 4 维评分，识别低质量条目"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT e.id, e.content, e.tag, e.status, e.importance, e.confidence, "
        "(SELECT COUNT(*) FROM entry_sources es WHERE es.entry_id=e.id) AS n_src "
        "FROM entries e WHERE e.status='final' AND (e.tag IS NULL OR (e.tag NOT LIKE 'summary:%' AND e.tag NOT LIKE 'distill:%'))").fetchall()]
    out = []
    for r in rows:
        ln = len(r["content"] or "")
        ents = extract_entities(r["content"] or "")
        info = 1.0 if 20 <= ln <= 200 else (0.7 if 8 <= ln < 20 or 200 < ln <= 500 else 0.4)
        den = min(1.0, len(ents) / 5.0) if ents else 0.2
        src = 1.0 if r["n_src"] > 0 else 0.6
        tag = 1.0 if (r["tag"] or "").strip() else 0.3
        score = round(0.4 * info + 0.3 * den + 0.15 * src + 0.15 * tag, 3)
        out.append({"id": r["id"], "content": (r["content"] or "")[:60], "tag": r["tag"], "score": score, "info": round(info,2), "entities": len(ents), "src": r["n_src"], "level": "high" if score >= 0.7 else ("mid" if score >= 0.45 else "low")})
    out.sort(key=lambda x: x["score"])
    dist = {"high": sum(1 for x in out if x["level"] == "high"), "mid": sum(1 for x in out if x["level"] == "mid"), "low": sum(1 for x in out if x["level"] == "low")}
    c.close()
    return {"ok": True, "count": len(out), "distribution": dist, "low_quality": [x for x in out if x["level"] == "low"], "entries": out[:limit]}


# @app.get("/compare")
def compare(q: str, limit: int = 5):
    """检索通道对比：纯语义 / 纯 BM25 / 融合 三个视角的 top-N（检索消歧的显微镜）"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT id, content, tag FROM entries WHERE status!='void' "
        "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated'))").fetchall()]
    sim = {}
    try:
        qv = embed([q], prefix="query")[0]
        for eid, blob in c.execute("SELECT entry_id, vector FROM entry_vectors").fetchall():
            sim[eid] = cosine(qv, np.frombuffer(blob, dtype=np.float32))
    except Exception:
        pass
    semantic_top = sorted(rows, key=lambda x: -sim.get(x["id"], 0.0))[:limit]
    docs = [(x["id"], x["content"]) for x in rows]
    bm = BM25(docs) if docs else None
    bm_hits = bm.score(q, top_k=limit) if bm else []
    bm_max = max([sc for sc, _, _ in bm_hits], default=0.0) or 1.0
    bm_norm = {eid: sc / bm_max for sc, eid, _ in bm_hits}
    fused = sorted(rows, key=lambda x: -(0.6 * sim.get(x["id"], 0.0) + 0.4 * bm_norm.get(x["id"], 0.0)))[:limit]
    byid = {x["id"]: x for x in rows}
    def brief(lst):
        return [{"id": x["id"], "content": (x["content"] or "")[:60], "tag": x["tag"]} for x in lst]
    bm_top = [byid[eid] for eid in [e for _, e, _ in bm_hits] if eid in byid]
    c.close()
    return {"ok": True, "query": q, "semantic": brief(semantic_top), "bm25": brief(bm_top), "fused": brief(fused)}



# @app.get("/maintains")
def maintains_list(limit: int = 20):
    """维护历史：每次 /maintain 实际执行的 12 步结果摘要（维护趋势可观测）"""
    c = conn()
    try:
        rows = [dict(x) for x in c.execute("SELECT id, content, created_at FROM maintains ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
    except Exception:
        rows = []
    c.close()
    out = []
    for x in rows:
        try:
            x["summary"] = json.loads(x.pop("content") or "{}")
        except Exception:
            x["summary"] = {}
        out.append(x)
    return {"ok": True, "total": len(out), "maintains": out}


@app.get("/sync")
def sync_pull(since: str = ""):
    """跨设备增量同步（拉取侧）：since 之后变更的业务数据；主设备=数据源，从设备 POST /sync 回放"""
    c = conn()
    _ensure_sync_state(c)
    if not since:
        since = "1970-01-01 00:00:00"
    changes = {
        "domains": [dict(x) for x in c.execute("SELECT id, name, parent_id, description, status, created_at, updated_at FROM domains ORDER BY id").fetchall()],
        "entries": [dict(x) for x in c.execute("SELECT * FROM entries WHERE updated_at >= ? ORDER BY id", (since,)).fetchall()],
        "entry_revisions": [dict(x) for x in c.execute("SELECT * FROM entry_revisions WHERE changed_at >= ? ORDER BY id", (since,)).fetchall()],
        "messages": [dict(x) for x in c.execute("SELECT * FROM messages WHERE created_at >= ? ORDER BY id", (since,)).fetchall()],
    }
    state = c.execute("SELECT revision, last_sync FROM sync_state WHERE id = 1").fetchone()
    cursor = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    c.execute("UPDATE sync_state SET last_sync = ? WHERE id = 1", (cursor,))
    c.commit()
    c.close()
    return {"ok": True, "since": since, "cursor": cursor, "revision": state["revision"] if state else 0,
            "counts": {k: len(v) for k, v in changes.items()}, "changes": changes}



@app.post("/sync")
def sync_merge(r: SyncIn):
    """跨设备增量同步（回放侧）：幂等 UPSERT by id（单主模型：主设备 id 权威）；导入后建议 reindex+build_graph 重建派生索引"""
    c = conn()
    _ensure_sync_state(c)
    ch = r.changes or {}
    n = {"domains": 0, "entries": 0, "entry_revisions": 0, "messages": 0}
    for d in ch.get("domains", []):
        if not d.get("id"):
            continue
        c.execute("INSERT INTO domains(id, name, parent_id, description, status, created_at, updated_at) "
                  "VALUES(?,?,?,?,?,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET name=excluded.name, parent_id=excluded.parent_id, description=excluded.description, status=excluded.status, updated_at=excluded.updated_at",
                  (d["id"], d.get("name"), d.get("parent_id"), d.get("description"),
                   d.get("status", "active"), d.get("created_at"), d.get("updated_at")))
        n["domains"] += 1
    for e in ch.get("entries", []):
        if not e.get("id"):
            continue
        c.execute("INSERT INTO entries(id, content, tag, status, created_at, updated_at, energy, last_access, importance, stability, confidence, domain_id) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET content=excluded.content, tag=excluded.tag, status=excluded.status, updated_at=excluded.updated_at, energy=excluded.energy, last_access=excluded.last_access, importance=excluded.importance, stability=excluded.stability, confidence=excluded.confidence, domain_id=excluded.domain_id",
                  (e["id"], e.get("content", ""), e.get("tag", ""), e.get("status", "draft"),
                   e.get("created_at"), e.get("updated_at"), e.get("energy", 1.0), e.get("last_access"),
                   e.get("importance", 0.5), e.get("stability", 0), e.get("confidence", 0.8), e.get("domain_id")))
        n["entries"] += 1
    for rev in ch.get("entry_revisions", []):
        eid, ver = rev.get("entry_id"), rev.get("version")
        if not eid or ver is None:
            continue
        if not c.execute("SELECT 1 FROM entry_revisions WHERE entry_id=? AND version=?", (eid, ver)).fetchone():
            c.execute("INSERT INTO entry_revisions(entry_id, version, content, changed_at, reason) VALUES(?,?,?,?,?)",
                      (eid, ver, rev.get("content", ""), rev.get("changed_at"), rev.get("reason")))
            n["entry_revisions"] += 1
    for m in ch.get("messages", []):
        if not m.get("id"):
            continue
        c.execute("INSERT INTO messages(id, content, role, source, created_at, energy) VALUES(?,?,?,?,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET content=excluded.content, role=excluded.role, source=excluded.source, energy=excluded.energy",
                  (m["id"], m.get("content", ""), m.get("role"), m.get("source"), m.get("created_at"), m.get("energy", 1.0)))
        n["messages"] += 1
    _sync_tick(c)
    c.commit()
    c.close()
    return {"ok": True, "source": r.source, "merged": n, "note": "建议随后 reindex（重建向量）+ build_graph（重建实体图）使派生索引生效"}



@app.get("/sync/state")
def sync_state():
    """跨设备同步状态：revision（单调版本）+ last_sync（上次拉取时间）"""
    c = conn()
    _ensure_sync_state(c)
    c.commit()
    row = c.execute("SELECT revision, last_sync, updated_at FROM sync_state WHERE id = 1").fetchone()
    c.close()
    return {"ok": True, "revision": row["revision"], "last_sync": row["last_sync"], "updated_at": row["updated_at"]}



@app.get("/status")
def status():
    """库状态：各表行数"""
    c = conn()
    out = {}
    for t in ["messages", "documents", "entries", "entry_revisions", "marks", "entities", "entity_links", "message_vectors", "relations", "queries"]:
        try:
            out[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except Exception:
            out[t] = 0
    out["entries_by_status"] = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) AS n FROM entries GROUP BY status").fetchall()}
    out["recent_queries"] = [dict(x) for x in c.execute("SELECT query, top1_id, created_at FROM queries ORDER BY id DESC LIMIT 5").fetchall()]
    out["recent_revisions"] = [dict(x) for x in c.execute("SELECT entry_id, reason, changed_at FROM entry_revisions ORDER BY id DESC LIMIT 5").fetchall()]
    try:
        bdir = os.path.join(DATA, "backups")
        backups = sorted([x for x in os.listdir(bdir) if x.startswith("memory-") and x.endswith(".json")]) if os.path.isdir(bdir) else []
        out["backups"] = {"count": len(backups), "last_backup": _auto_state.get("last_backup")}
    except Exception:
        out["backups"] = {"count": 0, "last_backup": None}
    c.close()
    return out



# @app.post("/consolidate")
def consolidate(r: ConsolidateIn):
    """draft 自动定稿：有出处、内容足够实质、未被纠错的 draft → final（留痕）"""
    c = conn()
    rows = c.execute("SELECT e.id, e.content, e.tag, (SELECT COUNT(*) FROM entry_sources es WHERE es.entry_id=e.id) AS sc "
                     "FROM entries e WHERE e.status='draft' AND NOT EXISTS "
                     "(SELECT 1 FROM marks m WHERE m.target_type='entry' AND m.target_id=e.id AND m.mark_type IN ('wrong','outdated'))").fetchall()
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    items = []
    finalized = kept = 0
    for row in rows:
        content = row["content"] or ""
        ln = len(content)
        sc = row["sc"]
        ok = (r.min_len <= ln <= r.max_len and sc >= 1)
        decision = "finalize" if ok else "keep_draft"
        if ok:
            finalized += 1
        else:
            kept += 1
        items.append({"id": row["id"], "len": ln, "source_count": sc, "decision": decision, "preview": content[:40]})
        if ok and not r.dry_run:
            c.execute("UPDATE entries SET status='final', updated_at=? WHERE id=?", (now, row["id"]))
            c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) "
                      "SELECT id, COALESCE((SELECT MAX(version) FROM entry_revisions r2 WHERE r2.entry_id=entries.id),0)+1, content, ? FROM entries WHERE id=?",
                      ("auto-finalize (consolidate)", row["id"]))
            # 定稿后即时建实体边 + 关系三元组（单条索引，不需等全量 build）
            try:
                tg.index_entry(c, row["id"])
            except Exception:
                pass
    refreshed = []
    if finalized > 0 and not r.dry_run:
        refreshed = _build_summaries(c, 3, 5, False)
    c.commit()
    c.close()
    return {"ok": True, "dry_run": r.dry_run, "finalized": finalized, "kept_draft": kept, "items": items, "refreshed_summaries": len(refreshed)}



# @app.post("/retag")
def retag(r: RetagIn):
    """给无 tag 的 final 条目重新推断 tag（基于扩展后的实体词典）"""
    c = conn()
    rows = c.execute("SELECT id, content, tag FROM entries WHERE status='final' AND (tag='' OR tag IS NULL)").fetchall()
    updated = []
    for row in rows:
        ents = extract_entities(row["content"] or "")
        tag = ""
        if ents:
            classes = [cls for cls in ents.values() if cls]
            if classes:
                tag = max(set(classes), key=classes.count)
        if tag and tag != row["tag"]:
            if not r.dry_run:
                c.execute("UPDATE entries SET tag=?, updated_at=datetime('now','localtime') WHERE id=?", (tag, row["id"]))
            updated.append({"id": row["id"], "tag": tag, "preview": (row["content"] or "")[:40]})
    c.commit()
    c.close()
    return {"ok": True, "dry_run": r.dry_run, "retagged": len(updated), "updated": updated}



def _build_summaries(c, min_group, max_themes, dry_run):
    """主题摘要层核心（Letta/Zep 分层记忆）：按 tag 聚合同域条目成主题概览，只存统计+主题句，不拼原文"""
    import re
    rows = c.execute(
        "SELECT id, content, tag, energy FROM entries WHERE status='final' AND tag!='' "
        "AND tag NOT LIKE 'summary:%' "
        "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated')) "
        "ORDER BY tag, energy DESC").fetchall()
    groups = {}
    for row in rows:
        groups.setdefault(row["tag"], []).append(dict(row))
    summaries = []
    for tag, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(items) < min_group:
            continue
        heads = []
        for it in items:
            first = re.split(r"[。！？；\n]", it["content"])[0].strip()
            if len(first) > 48:
                cut = first[:48]
                idx = max(cut.rfind(" "), cut.rfind("，"), cut.rfind("、"), cut.rfind(":"), cut.rfind("："), cut.rfind("("), cut.rfind("（"), cut.rfind("\\"), cut.rfind("/"))
                if idx > 24:
                    first = cut[:idx]
                else:
                    first = cut
                first = re.sub(r"[A-Za-z0-9_\\/\-.]+$", "", first)
            heads.append(first)
        eids = [it["id"] for it in items]
        ph = ",".join("?" * len(eids))
        ents = c.execute(
            f"SELECT en.name, COUNT(*) n FROM entity_links el JOIN entities en ON en.id=el.entity_id "
            f"WHERE el.invalid_at IS NULL AND el.entry_id IN ({ph}) GROUP BY en.name ORDER BY n DESC LIMIT 5",
            eids).fetchall()
        core_entities = [e["name"] for e in ents]
        summary_content = f"{tag} 主题概览（{len(items)} 条记忆）｜核心实体：{'、'.join(core_entities) or '无'}｜主题：{'；'.join(heads[:max_themes])}"
        summaries.append({"tag": tag, "n_entries": len(items), "core_entities": core_entities, "content": summary_content})
        if not dry_run:
            old = c.execute("SELECT id FROM entries WHERE tag=? AND status='final'", (f"summary:{tag}",)).fetchone()
            if old:
                c.execute("UPDATE entries SET content=?, updated_at=datetime('now','localtime') WHERE id=?", (summary_content, old["id"]))
                sid = old["id"]
            else:
                cur = c.execute("INSERT INTO entries(content, tag, status, importance) VALUES(?,?,?,?)", (summary_content, f"summary:{tag}", "final", 0.9))
                sid = cur.lastrowid
            try:
                v = embed([summary_content], prefix="passage")[0]
                c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (sid, v.astype(np.float32).tobytes(), len(v)))
            except Exception:
                pass
    return summaries



# @app.post("/summarize")
def summarize(r: SummarizeIn):
    """主题摘要层：按 tag 聚合同域条目成主题概览（dry_run 预览 / 实际写入，幂等 UPDATE）"""
    c = conn()
    summaries = _build_summaries(c, r.min_group, r.max_themes, r.dry_run)
    c.commit()
    c.close()
    return {"ok": True, "dry_run": r.dry_run, "n_summaries": len(summaries), "summaries": summaries}



def _maintain_core(dry_run=True, extract_limit=20, sim_threshold=0.85, merge_threshold=0.65):
    """一键记忆维护流水线核心（7 步），供 /maintain 端点与自动维护线程复用：
    1. extract 2. retag 3. consolidate 4. reimportance 5. merge 6. gc 7. summarize 8. build"""
    c = conn()
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    report = {}
    added, merged, noop = _do_extract(c, extract_limit, sim_threshold, merge_threshold)
    report["extract"] = {"added": added, "merged": merged, "noop": noop}
    retagged = 0
    for row in c.execute("SELECT id, content, tag FROM entries WHERE status='final' AND (tag='' OR tag IS NULL)").fetchall():
        ents = extract_entities(row["content"] or "")
        tag = ""
        if ents:
            classes = [cls for cls in ents.values() if cls]
            if classes:
                tag = max(set(classes), key=classes.count)
        if tag and tag != row["tag"]:
            if not dry_run:
                c.execute("UPDATE entries SET tag=?, updated_at=datetime('now','localtime') WHERE id=?", (tag, row["id"]))
            retagged += 1
    report["retag"] = {"retagged": retagged}
    finalized = kept = 0
    for row in c.execute(
            "SELECT e.id, e.content, (SELECT COUNT(*) FROM entry_sources es WHERE es.entry_id=e.id) AS sc "
            "FROM entries e WHERE e.status='draft' AND NOT EXISTS "
            "(SELECT 1 FROM marks m WHERE m.target_type='entry' AND m.target_id=e.id AND m.mark_type IN ('wrong','outdated'))").fetchall():
        ln = len(row["content"] or "")
        if 20 <= ln <= 2000 and row["sc"] >= 1:
            finalized += 1
            if not dry_run:
                c.execute("UPDATE entries SET status='final', updated_at=? WHERE id=?", (now, row["id"]))
                c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) "
                          "SELECT id, COALESCE((SELECT MAX(version) FROM entry_revisions r2 WHERE r2.entry_id=entries.id),0)+1, content, ? FROM entries WHERE id=?",
                          ("auto-finalize (consolidate)", row["id"]))
        else:
            kept += 1
    report["consolidate"] = {"finalized": finalized, "kept_draft": kept}
    reimp = 0
    for row in c.execute(
            "SELECT e.id, e.content, e.tag, COUNT(es.entry_id) AS sc FROM entries e "
            "LEFT JOIN entry_sources es ON es.entry_id = e.id WHERE e.status != 'void' GROUP BY e.id").fetchall():
        imp = _importance(row["content"], row["tag"], row["sc"])
        if not dry_run:
            c.execute("UPDATE entries SET importance=? WHERE id=?", (imp, row["id"]))
        reimp += 1
    report["reimportance"] = {"recomputed": reimp}
    conf_upd, conf_dist = _do_confidence(c, dry_run)
    report["confidence"] = {"recomputed": conf_upd}
    rep = run_dream()
    merge_ops = _do_merge(c, now, rep, dry_run)
    report["merge"] = {"merges": len(merge_ops)}
    cold_decayed = _cold_decay(c, dry_run)
    report["cold_decay"] = {"decayed": cold_decayed}
    zids = _zombie_candidates(c)
    if not dry_run:
        for z in zids:
            _archive_zombie(c, now, z["id"])
    report["gc"] = {"archived": len(zids)}
    summaries = _build_summaries(c, 3, 5, dry_run)
    report["summarize"] = {"refreshed": len(summaries)}
    distilled = _do_distill(c, 0.75, 3, dry_run)
    report["distill"] = {"distilled": len(distilled)}
    c.commit()
    c.close()
    built = None
    if not dry_run:
        built = tg.build_index()
    report["build"] = built
    bench = None
    if not dry_run:
        bench = benchmark.run_bench()
    report["benchmark"] = bench
    return report



def _record_maintain(report):
    """把维护报告摘要落盘 maintains 表（维护历史/趋势可观测）"""
    try:
        c = conn()
        summary = {
            "extract_added": report.get("extract", {}).get("added", 0),
            "extract_merged": report.get("extract", {}).get("merged", 0),
            "retagged": report.get("retag", {}).get("retagged", 0),
            "finalized": report.get("consolidate", {}).get("finalized", 0),
            "reimportance": report.get("reimportance", {}).get("recomputed", 0),
            "confidence": report.get("confidence", {}).get("recomputed", 0),
            "merges": report.get("merge", {}).get("merges", 0),
            "cold_decayed": report.get("cold_decay", {}).get("decayed", 0),
            "archived": report.get("gc", {}).get("archived", 0),
            "summaries": report.get("summarize", {}).get("refreshed", 0),
            "distilled": report.get("distill", {}).get("distilled", 0),
            "mrr": (report.get("benchmark") or {}).get("mrr"),
        }
        c.execute("INSERT INTO maintains(content, created_at) VALUES(?, datetime('now','localtime'))", (json.dumps(summary, ensure_ascii=False),))
        c.commit()
        c.close()
    except Exception as e:
        print("record maintain failed:", e)


@app.post("/maintain")
def maintain(r: MaintainIn):
    """一键记忆维护流水线（9 步），实际逻辑在 _maintain_core"""
    report = _maintain_core(r.dry_run, r.extract_limit, r.sim_threshold, r.merge_threshold)
    if not r.dry_run:
        _record_maintain(report)
    return {"ok": True, "dry_run": r.dry_run, "report": report}



# @app.post("/reimportance")
def reimportance(dry_run: bool = True):
    # 重算所有非作废条目的规则式重要度
    c = conn()
    rows = c.execute(
        "SELECT e.id, e.content, e.tag, COUNT(es.entry_id) AS sc FROM entries e "
        "LEFT JOIN entry_sources es ON es.entry_id = e.id WHERE e.status != 'void' GROUP BY e.id").fetchall()
    updates = []
    for r in rows:
        imp = _importance(r["content"], r["tag"], r["sc"])
        updates.append({"id": r["id"], "new": imp})
        if not dry_run:
            c.execute("UPDATE entries SET importance=? WHERE id=?", (imp, r["id"]))
    c.commit()
    c.close()
    return {"ok": True, "dry_run": dry_run, "updated": len(updates), "items": updates}


# @app.post("/confidence")
def confidence_recalc(dry_run: bool = True):
    """重算所有非作废条目的来源加权可信度（manual/verify>doc>extract>无来源）"""
    c = conn()
    updated, dist = _do_confidence(c, dry_run)
    if not dry_run:
        c.commit()
    c.close()
    return {"ok": True, "dry_run": dry_run, "updated": updated, "distribution": dist}



@app.get("/health")
def health():
    """记忆系统自我诊断：能量分布 / draft 堆积 / 孤儿原话 / 向量与实体覆盖率 + 行动建议"""
    c = conn()
    h = {}
    h["messages"] = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    h["entries"] = c.execute("SELECT COUNT(*) FROM entries WHERE status!='void'").fetchone()[0]
    h["draft"] = c.execute("SELECT COUNT(*) FROM entries WHERE status='draft'").fetchone()[0]
    h["final"] = c.execute("SELECT COUNT(*) FROM entries WHERE status='final'").fetchone()[0]
    h["void"] = c.execute("SELECT COUNT(*) FROM entries WHERE status='void'").fetchone()[0]
    h["documents"] = c.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    h["orphan_messages"] = c.execute("SELECT COUNT(*) FROM messages m WHERE NOT EXISTS (SELECT 1 FROM entry_sources es WHERE es.message_id=m.id) AND (m.source IS NULL OR m.source NOT LIKE '%iteration%')").fetchone()[0]
    h["entries_with_vector"] = c.execute("SELECT COUNT(*) FROM entry_vectors").fetchone()[0]
    h["vector_coverage"] = round(h["entries_with_vector"] / max(1, h["entries"]), 3)
    h["entries_with_entity"] = c.execute(
        "SELECT COUNT(DISTINCT el.entry_id) FROM entity_links el JOIN entries e ON e.id=el.entry_id "
        "WHERE e.tag IS NULL OR (e.tag NOT LIKE 'summary:%' AND e.tag NOT LIKE 'distill:%')").fetchone()[0]
    h["final_entity_eligible"] = c.execute(
        "SELECT COUNT(*) FROM entries WHERE status='final' AND (tag IS NULL OR (tag NOT LIKE 'summary:%' AND tag NOT LIKE 'distill:%'))").fetchone()[0]
    h["entity_coverage"] = round(h["entries_with_entity"] / max(1, h["final_entity_eligible"]), 3)
    h["final_without_tag"] = c.execute("SELECT COUNT(*) FROM entries WHERE status='final' AND (tag='' OR tag IS NULL)").fetchone()[0]
    h["high_energy"] = c.execute("SELECT COUNT(*) FROM entries WHERE status='final' AND energy > 0.7").fetchone()[0]
    h["mid_energy"] = c.execute("SELECT COUNT(*) FROM entries WHERE status='final' AND energy BETWEEN 0.3 AND 0.7").fetchone()[0]
    h["low_energy"] = c.execute("SELECT COUNT(*) FROM entries WHERE status='final' AND energy < 0.3").fetchone()[0]
    h["marks"] = c.execute("SELECT COUNT(*) FROM marks").fetchone()[0]
    h["integrity"] = []
    for label, sql in [
        ("orphan entry_sources.entry", "SELECT COUNT(*) FROM entry_sources es LEFT JOIN entries e ON e.id=es.entry_id WHERE e.id IS NULL"),
        ("orphan entry_sources.message", "SELECT COUNT(*) FROM entry_sources es WHERE es.message_id IS NOT NULL AND es.message_id NOT IN (SELECT id FROM messages)"),
        ("orphan entry_sources.document", "SELECT COUNT(*) FROM entry_sources es WHERE es.document_id IS NOT NULL AND es.document_id NOT IN (SELECT id FROM documents)"),
        ("orphan entity_links.entity", "SELECT COUNT(*) FROM entity_links el LEFT JOIN entities en ON en.id=el.entity_id WHERE en.id IS NULL"),
        ("orphan entity_links.entry", "SELECT COUNT(*) FROM entity_links el LEFT JOIN entries e ON e.id=el.entry_id WHERE e.id IS NULL"),
        ("orphan entry_revisions.entry", "SELECT COUNT(*) FROM entry_revisions er LEFT JOIN entries e ON e.id=er.entry_id WHERE e.id IS NULL"),
    ]:
        n = c.execute(sql).fetchone()[0]
        if n > 0:
            h["integrity"].append(label + ":" + str(n))
    # 关系覆盖检查：含关系触发词但无关系三元组的 final 条目（关系提取遗漏）
    h["relation_uncovered"] = 0
    try:
        rel_triggers = ["应满足", "应符合", "不得低于", "不得大于", "不得小于", "不大于", "不小于", "应达到", "养护龄期", "不应小于", "适用于", "用来", "依据", "按照", "执行"]
        for eid, content in c.execute("SELECT id, content FROM entries WHERE status='final'").fetchall():
            if any(t in (content or "") for t in rel_triggers):
                if c.execute("SELECT 1 FROM relations WHERE entry_id=? AND invalid_at IS NULL LIMIT 1", (eid,)).fetchone() is None:
                    h["relation_uncovered"] += 1
    except Exception:
        pass
    # 数据新鲜度：final 条目 created_at 按时间分桶
    age = {"today": 0, "within_7d": 0, "within_30d": 0, "within_90d": 0, "older": 0}
    _now = datetime.datetime.now()
    for (created,) in c.execute("SELECT created_at FROM entries WHERE status='final'").fetchall():
        if not created:
            continue
        try:
            _dt = datetime.datetime.strptime(created, "%Y-%m-%d %H:%M:%S")
            _days = (_now - _dt).days
            if _days < 1: age["today"] += 1
            elif _days < 7: age["within_7d"] += 1
            elif _days < 30: age["within_30d"] += 1
            elif _days < 90: age["within_90d"] += 1
            else: age["older"] += 1
        except Exception:
            age["older"] += 1
    h["age_distribution"] = age
    c.close()
    issues = []
    if h["orphan_messages"] > 0:
        issues.append(str(h["orphan_messages"]) + " 条原话待提取（跑 POST /extract）")
    if h["draft"] > 5:
        issues.append(str(h["draft"]) + " 条 draft 待定稿（审阅后 finalize）")
    if h["vector_coverage"] < 1.0:
        issues.append(str(h["entries"] - h["entries_with_vector"]) + " 条条目缺向量（跑 POST /reindex）")
    if h["integrity"]:
        issues.append("数据完整性告警：" + ", ".join(h["integrity"]))
    if h["final_without_tag"] > 0:
        issues.append(str(h["final_without_tag"]) + " 条 final 无 tag")
    h["issues"] = issues
    h["health"] = "healthy" if not issues else "needs_attention"
    # 健康评分（0-100）：向量覆盖 25 + 实体覆盖 25 + 完整性 20 + 原话提取 10 + 低能量 10 + 检索基准 10
    _low_ratio = h["low_energy"] / max(1, h["final"])
    _score = (
        min(1.0, h["vector_coverage"]) * 25 +
        min(1.0, h["entity_coverage"]) * 25 +
        max(0, 20 - len(h["integrity"]) * 4) +
        max(0, 10 - h["orphan_messages"]) +
        max(0, 10 - _low_ratio * 20)
    )
    _mrr = _auto_state.get("last_bench_mrr")
    _score += (_mrr * 10) if (_mrr is not None and 0 < _mrr <= 1) else 10
    h["health_score"] = round(min(100.0, _score), 1)
    h["health_grade"] = "A" if _score >= 90 else "B" if _score >= 75 else "C" if _score >= 60 else "D"
    h["auto_maintain"] = dict(_auto_state)
    return h

