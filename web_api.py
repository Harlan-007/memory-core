# web_api.py — Memory Brain 风格 3D 观测台的数据适配层
# 把 memory-core 的 entries/messages/entities/marks 映射成观测台 JSON
# 只读 DB，不加载 embedding 模型，不写库，不调用检索
from fastapi import APIRouter
import sqlite3, os, datetime

router = APIRouter(prefix="/v1")

DATA = os.environ.get("MEMORY_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
DB = os.path.join(DATA, "memory.db")

def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def now_unix():
    return int(datetime.datetime.now().timestamp())

def to_unix(s):
    if not s:
        return 0
    try:
        s = str(s).replace("T", " ")
        return int(datetime.datetime.fromisoformat(s).timestamp())
    except Exception:
        try:
            return int(s)
        except Exception:
            return 0

def preview(text, n=220):
    t = (text or "").strip()
    return t if len(t) <= n else t[:n] + "…"

@router.get("/observatory")
def observatory():
    c = conn()
    def cnt(t):
        return c.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
    n_messages = cnt("messages")
    n_entries = cnt("entries")
    n_active = c.execute("SELECT COUNT(*) FROM entries WHERE status!='void'").fetchone()[0]
    n_draft = c.execute("SELECT COUNT(*) FROM entries WHERE status='draft'").fetchone()[0]
    n_final = c.execute("SELECT COUNT(*) FROM entries WHERE status='final'").fetchone()[0]
    n_void = c.execute("SELECT COUNT(*) FROM entries WHERE status='void'").fetchone()[0]
    n_vectors = cnt("entry_vectors")
    n_entities = cnt("entities")
    n_docs = cnt("documents")
    n_marks = cnt("marks")
    n_tags = c.execute("SELECT COUNT(DISTINCT tag) FROM entries WHERE tag!='' AND tag IS NOT NULL").fetchone()[0]
    try:
        n_relations = c.execute("SELECT COUNT(*) FROM relations WHERE invalid_at IS NULL").fetchone()[0]
    except Exception:
        n_relations = 0
    domain_rows = []
    try:
        domain_rows = [dict(x) for x in c.execute(
            "SELECT d.id, d.name, d.parent_id, d.status, d.description, "
            " (SELECT COUNT(*) FROM entries e WHERE e.domain_id=d.id AND e.status!='void') AS cnt "
            "FROM domains d ORDER BY d.id")]
    except Exception:
        pass
    bridge_edges = []
    try:
        _brows = c.execute(
            "SELECT el.entity_id, en.name, COUNT(DISTINCT e.domain_id) AS nd "
            "FROM entity_links el JOIN entities en ON en.id=el.entity_id "
            "JOIN entries e ON e.id=el.entry_id "
            "WHERE el.invalid_at IS NULL AND e.domain_id IS NOT NULL AND e.status!='void' "
            "  AND e.tag NOT LIKE 'summary:%' AND e.tag NOT LIKE 'distill:%' "
            "GROUP BY el.entity_id, en.name HAVING nd>=2").fetchall()
        for _eid, _bname, _nd in _brows:
            _dset = sorted(set(x[0] for x in c.execute(
                "SELECT DISTINCT e.domain_id FROM entity_links el2 JOIN entries e ON e.id=el2.entry_id "
                "WHERE el2.entity_id=? AND el2.invalid_at IS NULL AND e.domain_id IS NOT NULL", (_eid,))))
            for _i in range(len(_dset)):
                for _j in range(_i + 1, len(_dset)):
                    bridge_edges.append({"source": "dom%d" % _dset[_i], "target": "dom%d" % _dset[_j], "bridge": _bname})
        _seen = set(); _dedup = []
        for _ed in bridge_edges:
            _k = (_ed["source"], _ed["target"])
            if _k in _seen:
                continue
            _seen.add(_k); _dedup.append(_ed)
        bridge_edges = _dedup
    except Exception:
        pass
    c.close()

    nodes = []
    for _d in domain_rows:
        _did = _d["id"] or 0
        nodes.append({
            "id": "dom%d" % _did,
            "label": _d["name"] or ("域%d" % _did),
            "count": _d["cnt"] or 0,
            "unit": "条",
            "enabled": True,
            "panel_page": "memories",
            "panel_kind": "fact",
            "domain_status": _d["status"] or "active",
            "parent_id": _d["parent_id"],
            "description": (_d["description"] or "") or ("工作域：%s" % (_d["name"] or "")),
        })
    data = {
        "schema_version": 1,
        "observed_at": now_unix(),
        "brand": {"en": "Memory Core", "zh": "记忆核心"},
        "service": {"version": "0.1.0", "build_id": "memory-core"},
        "storage": {
            "original_messages": n_messages,
            "messages": n_messages,
            "documents": n_docs,
            "memories": n_entries,
            "vectors": n_vectors,
            "relations": n_relations,
            "by_kind": {"fact": n_active, "summary": 0, "raw": n_messages},
            "by_status": {"active": n_active, "archived": 0, "deleted": n_void},
        },
        "scene": {
            "metaphor": "work_domains",
            "anatomy": "illustrative_not_medical",
            "layout": "illustrative_not_semantic",
            "particles": "decorative_not_one_per_memory",
            "activity": "decorative_not_neural_activity",
            "nodes": nodes,
            "edges": bridge_edges,
        },
        "activity": {
            "kind": "memory_task_activity",
            "observed_at": now_unix(),
            "window_seconds": 6,
            "state": "idle",
            "running": {"derive": 0, "embed": 0},
            "recent": {"recalls": 0, "completed_jobs": 0},
            "waiting": 0,
            "expired_running": 0,
            "last_event_at": None,
            "chat_model_state": "unobserved",
            "representation": "decorative_work_signal",
        },
        "pipeline": {
            "features": {"capture_enabled": True, "recall_enabled": True},
            "embedding": {"configured": n_vectors > 0, "model": "embeddinggemma-300m", "last_error": None},
            "derivation": {"configured": False, "model": None, "last_error": None, "metering_paused": False},
            "jobs": {"total": 0, "by_status": {"pending":0,"running":0,"retry":0,"waiting_provider":0,"blocked_policy":0,"done":0,"failed":0}, "by_type": {}},
            "policy": {
                "token_budget": 1200,
                "derive_batch_messages": 12,
                "derive_max_wait_seconds": 3600,
                "derive_interval": 300,
                "life_interval_seconds": 300,
            },
        },
        "usage": {
            "input_tokens": None, "output_tokens": None,
            "cache_hit_tokens": None, "cache_miss_tokens": None,
            "total_tokens": None, "cache_hit_ratio": None,
            "attempts": 0, "reported_responses": 0, "unknown_usage_attempts": 0,
        },
        "life": {"enabled": False, "context_enabled": False, "timezone": "local",
                 "rhythm": {"phase": "awake"}, "needs": None, "needs_kind": "rule_simulation",
                 "last_tick_at": None, "next_tick_at": None, "error": "生活层未启用", "counts": None, "status": "unavailable"},
        "pad": {"enabled": False, "pleasure": None, "arousal": None, "dominance": None, "signal_only": True},
        "self": {"enabled": False, "notes_count": 0, "style_configured": False},
    }
    return {"ok": True, "data": data}

@router.get("/memory-map")
def memory_map(days: str = "all", kind: str = "memories", limit: int = 200, offset: int = 0, until=None, domain: str = ""):
    c = conn()
    _dids = None
    if domain:
        try:
            _root = None
            if domain.startswith("dom") and domain[3:].isdigit():
                _root = int(domain[3:])
            elif domain.isdigit():
                _root = int(domain)
            else:
                _r = c.execute("SELECT id FROM domains WHERE name=?", (domain,)).fetchone()
                _root = _r[0] if _r else None
            if _root:
                _dids = [x[0] for x in c.execute(
                    "WITH RECURSIVE d(id) AS (SELECT ? UNION ALL SELECT domains.id FROM domains JOIN d ON domains.parent_id=d.id) "
                    "SELECT id FROM d", (_root,)).fetchall()]
        except Exception:
            _dids = None
    items = []
    if kind in ("memories", "fact", "all"):
        _q = "SELECT e.*, (SELECT COUNT(*) FROM entry_sources es WHERE es.entry_id=e.id) AS sc FROM entries e WHERE e.status!='void'"
        _params = []
        if _dids is not None:
            _q += " AND e.domain_id IN (%s)" % ",".join("?" * len(_dids))
            _params.extend(_dids)
        _q += " ORDER BY e.id"
        rows = c.execute(_q, _params).fetchall()
        for r in rows:
            d = dict(r)
            sids = [x[0] for x in c.execute(
                "SELECT message_id FROM entry_sources WHERE entry_id=? ORDER BY message_id LIMIT 8", (d["id"],)).fetchall()]
            items.append({
                "id": "e%d" % d["id"],
                "kind": "fact",
                "recorded_at": to_unix(d.get("updated_at")),
                "preview": preview(d.get("content")),
                "restricted": False,
                "pinned": False,
                "importance": round(min(1.0, d.get("energy") or 0.5), 3),
                "source_ids": sids,
                "source_count": d.get("sc") or len(sids),
                "role": None,
                "source_kind": "derived",
            })
    if kind in ("raw", "all") and _dids is None:
        rows = c.execute("SELECT id, content, role, created_at FROM messages ORDER BY id").fetchall()
        for r in rows:
            items.append({
                "id": "m%d" % r["id"],
                "kind": "raw",
                "recorded_at": to_unix(r["created_at"]),
                "preview": preview(r["content"]),
                "restricted": False,
                "pinned": False,
                "importance": 0.5,
                "source_ids": [],
                "source_count": 0,
                "role": r["role"],
                "source_kind": "original",
            })
    c.close()
    total = len(items)
    page = items[offset:offset + max(1, min(300, limit))]
    data = {
        "schema_version": 1,
        "observed_at": now_unix(),
        "until": int(until) if until else now_unix(),
        "days": days,
        "kind": kind,
        "total": total,
        "items": page,
        "offset": offset,
        "next_offset": (offset + len(page)) if offset + len(page) < total else None,
        "has_more": offset + len(page) < total,
        "layout": "illustrative_cortical_placement",
        "timestamp_basis": "recorded_at",
    }
    return {"ok": True, "data": data}

@router.get("/memory-map/{document_id}")
def memory_map_detail(document_id: str):
    c = conn()
    if document_id.startswith("e"):
        eid = int(document_id[1:])
        r = c.execute("SELECT * FROM entries WHERE id=?", (eid,)).fetchone()
        if not r:
            c.close()
            return {"ok": False, "error": "not found"}
        sids = [x[0] for x in c.execute("SELECT message_id FROM entry_sources WHERE entry_id=?", (eid,)).fetchall()]
        sources = []
        for mid in sids:
            m = c.execute("SELECT id, content, role, created_at FROM messages WHERE id=?", (mid,)).fetchone()
            if m:
                sources.append({"message_id": m["id"], "role": m["role"],
                                "recorded_at": to_unix(m["created_at"]), "source_kind": "original",
                                "text": m["content"]})
        data = {
            "id": document_id, "kind": "fact",
            "recorded_at": to_unix(r["updated_at"]),
            "preview": preview(r["content"]),
            "restricted": False, "pinned": False,
            "importance": round(min(1.0, r["energy"] or 0.5), 3),
            "source_ids": sids, "source_count": len(sids),
            "full_text": r["content"], "sources": sources,
        }
    elif document_id.startswith("m"):
        mid = int(document_id[1:])
        m = c.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
        if not m:
            c.close()
            return {"ok": False, "error": "not found"}
        data = {
            "id": document_id, "kind": "raw",
            "recorded_at": to_unix(m["created_at"]),
            "preview": preview(m["content"]),
            "restricted": False, "pinned": False,
            "importance": 0.5,
            "source_ids": [], "source_count": 0,
            "full_text": m["content"], "sources": [],
            "role": m["role"], "source_kind": "original",
        }
    else:
        c.close()
        return {"ok": False, "error": "bad id"}
    c.close()
    return {"ok": True, "data": data}

@router.get("/activity")
def activity():
    return {"ok": True, "data": {
        "kind": "memory_task_activity",
        "observed_at": now_unix(),
        "window_seconds": 6,
        "state": "idle",
        "running": {"derive": 0, "embed": 0},
        "recent": {"recalls": 0, "completed_jobs": 0},
        "waiting": 0, "expired_running": 0,
        "last_event_at": None,
        "chat_model_state": "unobserved",
        "representation": "decorative_work_signal",
    }}
