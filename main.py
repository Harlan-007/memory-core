# memory-core v1 独立服务：四口 remember / recall / graph / status（深度模块化：main=路由壳+写入+召回）
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import sqlite3, os
from search import BM25
from embedding import embed, cosine
from semantic_gate import extract_entities, gate
from dream import dream as run_dream, ZOMBIE_ENERGY, char_similarity
import benchmark
import temporal_graph as tg
from core import domains as dom
from core import retriever
import numpy as np
import datetime
import threading
import time
import json

from core.app import app
from core.models import *
from core.db import (conn, current_energy, _importance, _confidence, _do_confidence, _entry_type,
                     _resolve_domain_ids, _zombie_candidates, _cold_decay, _archive_zombie,
                     _void_links_and_reconnect, _do_merge, _ensure_sync_state, _sync_tick,
                     DATA, DB, DECAY_PER_DAY, RECALL_BOOST, ENERGY_MAX,
                     _IMPORT_KEYWORDS, _RULE_KEYWORDS, _METHOD_KEYWORDS, _DECISION_KEYWORDS,
                     _MAINTAIN_INTERVAL, _maintain_lock, _auto_state)
from core.governance import *
from core.governance import _maintain_core, _do_auto_backup

MEMORY_TOKEN = os.environ.get("MEMORY_TOKEN", "")  # 跨软件共享鉴权：设置后所有写/读需带 Bearer token（空=不鉴权）


@app.middleware("http")
async def _token_auth(request: Request, call_next):
    """跨软件 token 鉴权：豁免健康检查/文档，其余校验 Authorization Bearer / X-API-Token / ?token="""
    if MEMORY_TOKEN:
        path = request.url.path
        exempt = path in ("/", "/status", "/health", "/openapi.json", "/docs", "/redoc") or path.startswith(("/docs", "/openapi.json"))
        if not exempt:
            token = (request.headers.get("authorization", "").replace("Bearer ", "").strip()
                     or request.headers.get("x-api-token", "").strip()
                     or request.query_params.get("token", ""))
            if token != MEMORY_TOKEN:
                return JSONResponse({"ok": False, "error": "unauthorized: 缺少有效 token"}, status_code=401)
    return await call_next(request)


# @app.post("/entries")
def add_entry(r: EntryIn):
    """新增一条 L1 条目（可改留痕），自动分类到工作域 + 挂出处 + 写时重复检测"""
    c = conn()
    v = None
    domain_id = None
    new_domain = None
    dsim = None
    # 自动分类：手动 tag 优先（tag 第一段 = 工作域），否则语义自动分类
    if r.tag:
        domain_id = dom.get_domain_id(c, r.tag)
    try:
        v = embed([r.content], prefix="passage")[0]
        if domain_id is None:
            domain_id, dsim, new_domain = dom.classify(c, r.content, v=v)
    except Exception:
        pass
    cur = c.execute("INSERT INTO entries(content, tag, status, importance, domain_id) VALUES(?,?,?,?,?)",
                    (r.content, r.tag, r.status, _importance(r.content, r.tag, 0), domain_id))
    eid = cur.lastrowid
    c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) VALUES(?,1,?,'init')", (eid, r.content))
    for mid in r.message_ids:
        c.execute("INSERT OR IGNORE INTO entry_sources(entry_id, message_id, document_id) VALUES(?,?,NULL)", (eid, mid))
    dup = None
    if v is not None:
        try:
            c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (eid, v.astype(np.float32).tobytes(), len(v)))
            best_sim = 0.0
            best_eid = None
            for oid, blob in c.execute("SELECT entry_id, vector FROM entry_vectors WHERE entry_id!=?", (eid,)).fetchall():
                sc = cosine(v, np.frombuffer(blob, dtype=np.float32))
                if sc > best_sim:
                    best_sim = sc
                    best_eid = oid
            if best_sim > 0.90 and best_eid is not None and char_similarity(r.content, c.execute("SELECT content FROM entries WHERE id=?", (best_eid,)).fetchone()[0]) > 0.5:
                dup = {"entry_id": best_eid, "sim": round(best_sim, 3)}
        except Exception:
            pass
    if domain_id:
        try:
            dom.promote_new_domains(c)
        except Exception:
            pass
    dom_name = None
    dom_status = None
    if domain_id:
        row = c.execute("SELECT name, status FROM domains WHERE id=?", (domain_id,)).fetchone()
        if row:
            dom_name = row["name"]
            dom_status = row["status"]
    c.commit()
    c.close()
    return {"ok": True, "entry_id": eid, "duplicate_warning": dup, "domain": dom_name, "domain_id": domain_id, "domain_status": dom_status, "new_domain": new_domain, "domain_sim": dsim}

@app.post("/memory")
def memory_unified(r: MemoryAction):
    """统一写入/管理端点：action=add|finalize|void|delete|import|reindex|retag|summarize|reimportance|confidence|consolidate|cluster|distill|gc（M4 接口收敛，14 端点合一）"""
    a = (r.action or "add").lower()
    if a == "add":
        if not r.content:
            return {"ok": False, "error": "action=add 需要 content 参数"}
        if r.preview:
            # 预览：只做工作域自动分类，不落地
            c = conn()
            v = None
            domain_id = None
            new_domain = None
            dsim = None
            if r.tag:
                domain_id = dom.get_domain_id(c, r.tag)
            try:
                v = embed([r.content], prefix="passage")[0]
                if domain_id is None:
                    domain_id, dsim, new_domain = dom.classify(c, r.content, v=v)
            except Exception:
                pass
            dom_name = None
            dom_status = None
            if domain_id:
                row = c.execute("SELECT name, status FROM domains WHERE id=?", (domain_id,)).fetchone()
                if row:
                    dom_name = row["name"]
                    dom_status = row["status"]
            c.close()
            return {"ok": True, "dry_run": True, "domain": dom_name, "domain_id": domain_id, "domain_status": dom_status, "new_domain": new_domain, "domain_sim": dsim}
        return add_entry(EntryIn(content=r.content, tag=r.tag, status=r.status, message_ids=r.message_ids))
    if a == "finalize":
        return finalize_entry(r.entry_id)
    if a == "void":
        return void_entry(r.entry_id)
    if a == "delete":
        return delete_entry(r.entry_id)
    if a == "reindex":
        return reindex()
    if a == "gc":
        return gc_endpoint(GCIn(dry_run=r.dry_run))
    if a == "import":
        return import_markdown(ImportIn(content=r.content, finalize=r.finalize))
    if a == "retag":
        return retag(RetagIn(dry_run=r.dry_run))
    if a == "summarize":
        return summarize(SummarizeIn(min_group=r.min_group, max_themes=r.max_themes, dry_run=r.dry_run))
    if a == "reimportance":
        return reimportance(r.dry_run)
    if a == "confidence":
        return confidence_recalc(r.dry_run)
    if a == "consolidate":
        return consolidate(ConsolidateIn(dry_run=r.dry_run, min_len=r.min_len, max_len=r.max_len))
    if a == "cluster":
        return cluster(r.min_sim, r.min_size)
    if a == "distill":
        return distill(r.dry_run, r.min_sim, r.min_size)
    if a == "remember":
        return remember(Remember(content=r.content, role=r.role, source=r.source))
    if a == "extract":
        return extract(ExtractIn(limit=r.limit or 20, sim_threshold=r.sim_threshold, merge_threshold=r.merge_threshold))
    if a == "build_graph":
        return graph_build()
    if a == "update":
        return patch_entry(r.entry_id, EntryPatch(content=r.content, reason=r.reason))
    if a == "history":
        return entry_history(r.entry_id)
    return {"ok": False, "error": "未知 action: " + a, "actions": ["add", "finalize", "void", "delete", "import", "reindex", "retag", "summarize", "reimportance", "confidence", "consolidate", "cluster", "distill", "gc", "remember", "extract", "build_graph", "history", "update"]}


@app.post("/feedback")
def feedback_unified(r: FeedbackAction):
    """统一反馈端点：action=mark|delete_mark|review（M4 接口收敛，3 端点合一）"""
    a = (r.action or "mark").lower()
    if a == "mark":
        return add_mark(MarkIn(target_type=r.target_type, target_id=r.target_id, mark_type=r.mark_type, reason=r.reason, correction=r.correction))
    if a == "delete_mark":
        return delete_mark(r.mark_id)
    if a == "review":
        return reviewed(r.entry_id)
    if a == "dream_apply":
        return dream_apply(DreamApplyIn(action=r.apply_action, dry_run=r.dry_run))
    return {"ok": False, "error": "未知 action: " + a, "actions": ["mark", "delete_mark", "review", "dream_apply"]}
@app.post("/runtime")
def runtime_unified(r: RuntimeAction):
    """runtime 热记忆：action=add|replace|remove|list（独立层，不参与业务召回）"""
    a = (r.action or "list").lower()
    c = conn()
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    if a == "add":
        if not r.content:
            c.close()
            return {"ok": False, "error": "action=add 需要 content 参数"}
        if r.target not in ("user", "memory"):
            c.close()
            return {"ok": False, "error": "target 必须是 user 或 memory"}
        cur = c.execute("INSERT INTO runtime_memory(target, content, importance, created_at, updated_at) VALUES(?,?,?,?,?)",
                        (r.target, r.content, r.importance or "normal", now, now))
        c.commit()
        rid = cur.lastrowid
        c.close()
        return {"ok": True, "id": rid, "target": r.target}
    if a == "replace":
        if not r.content or not r.old_text:
            c.close()
            return {"ok": False, "error": "action=replace 需要 old_text 和 content 参数"}
        row = c.execute("SELECT id FROM runtime_memory WHERE target=? AND content=?", (r.target, r.old_text)).fetchone()
        if not row:
            row = c.execute("SELECT id FROM runtime_memory WHERE target=? AND content LIKE ?", (r.target, "%" + r.old_text + "%")).fetchone()
        if not row:
            c.close()
            return {"ok": False, "error": "未找到匹配的旧条目（old_text 需全文或唯一子串匹配）"}
        c.execute("UPDATE runtime_memory SET content=?, importance=CASE WHEN ?='' THEN importance ELSE ? END, updated_at=? WHERE id=?", (r.content, r.importance, r.importance, now, row[0]))
        c.commit()
        c.close()
        return {"ok": True, "id": row[0], "updated": True}
    if a == "remove":
        if not r.old_text:
            c.close()
            return {"ok": False, "error": "action=remove 需要 old_text 参数"}
        row = c.execute("SELECT id FROM runtime_memory WHERE target=? AND content=?", (r.target, r.old_text)).fetchone()
        if not row:
            row = c.execute("SELECT id FROM runtime_memory WHERE target=? AND content LIKE ?", (r.target, "%" + r.old_text + "%")).fetchone()
        if not row:
            c.close()
            return {"ok": False, "error": "未找到匹配的旧条目（old_text 需全文或唯一子串匹配）"}
        c.execute("DELETE FROM runtime_memory WHERE id=?", (row[0],))
        c.commit()
        c.close()
        return {"ok": True, "id": row[0], "removed": True}
    rows = [dict(x) for x in c.execute("SELECT id, target, content, importance, created_at, updated_at FROM runtime_memory ORDER BY target, id").fetchall()]
    c.close()
    user_list = [x for x in rows if x["target"] == "user"]
    mem_list = [x for x in rows if x["target"] == "memory"]
    return {"ok": True, "count": len(rows), "user": user_list, "memory": mem_list}


@app.get("/runtime")
def runtime_list():
    """runtime 热记忆全量注入（会话开头调用）：返回 user + memory 两组"""
    c = conn()
    rows = [dict(x) for x in c.execute("SELECT id, target, content, importance, created_at, updated_at FROM runtime_memory ORDER BY target, id").fetchall()]
    c.close()
    user_list = [x for x in rows if x["target"] == "user"]
    mem_list = [x for x in rows if x["target"] == "memory"]
    return {"ok": True, "count": len(rows), "user": user_list, "memory": mem_list}


# @app.post("/remember")
def remember(r: Remember):
    """记一条原话 → 写 L0 messages（只增不改）+ 建原话向量（语义召回）"""
    c = conn()
    cur = c.execute("INSERT INTO messages(content, role, source) VALUES(?,?,?)", (r.content, r.role, r.source))
    mid = cur.lastrowid
    try:
        v = embed([r.content], prefix="passage")[0]
        c.execute("INSERT OR REPLACE INTO message_vectors(message_id, vector, dim) VALUES(?,?,?)", (mid, v.astype(np.float32).tobytes(), len(v)))
    except Exception:
        pass
    c.commit()
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    zids = _zombie_candidates(c)
    for z in zids:
        _archive_zombie(c, now, z["id"])
    c.close()
    return {"ok": True, "message_id": mid, "auto_archived": len(zids)}


# 查询扩展同义词表：口语词/简称 → 规范词（扩展词 LIKE 弱加分 0.15，不干扰语义主排序）

SYNONYMS = {
    "镀锌": ["热浸镀锌", "热镀锌"],
    "焊接": ["对焊", "电渣压力焊", "闪光对焊"],
    "钢筋": ["螺纹钢", "盘螺"],
    "混凝土": ["砼"],
    "养护": ["养生"],
    "取样": ["抽样", "采样"],
    "抽样": ["抽取", "采样"],
    "漏浆": ["渗漏", "跑浆"],
    "蜘蛛": ["爬虫", "spider"],
    "帧率": ["fps", "刷新率"],
    "壁纸": ["桌面", "背景图"],
    "缓存": ["缓冲"],
}



def _detect_intent(q):
    """查询意图识别：rule=规范规则查询 / concept=概念解释查询 / entity=实体关系查询 / keyword=关键词查询"""
    if any(w in q for w in ["应", "不得", "必须", "要求", "标准", "规范", "验收", "合格", "不低于", "不大于", "不小于"]):
        return "rule"
    if any(w in q for w in ["什么", "如何", "为什么", "怎么", "哪些", "是否", "区别", "原理"]):
        return "concept"
    if ("的" in q or "与" in q or "和" in q or "连接" in q or "关系" in q):
        return "entity"
    return "keyword"


# @app.get("/related-queries")
def related_queries(q: str, limit: int = 5):
    """相关查询推荐：基于查询历史共现（其他查询也命中了相同记忆条目）"""
    from collections import Counter
    res = _do_recall(Recall(query=q, limit=3))
    top_ids = [e["id"] for e in res.get("entries", [])[:3]]
    if not top_ids:
        return {"ok": True, "query": q, "related_queries": []}
    c = conn()
    ph = ",".join("?" * len(top_ids))
    rows = [dict(x) for x in c.execute(
        "SELECT DISTINCT query FROM queries WHERE top1_id IN (" + ph + ") AND query != ? ORDER BY id DESC LIMIT 100",
        top_ids + [q]).fetchall()]
    c.close()
    cnt = Counter(r["query"] for r in rows)
    related = [{"query": k, "hits": v} for k, v in cnt.most_common(limit)]
    return {"ok": True, "query": q, "related_queries": related}



# @app.get("/answer")
def answer(q: str, limit: int = 5):
    """记忆问答：召回记忆组织成结构化回答（直接答案+同主题支撑+关系/标准证据+出处+置信度）"""
    import re
    res = _do_recall(Recall(query=q, limit=limit))
    if not res.get("entries"):
        return {"ok": True, "question": q, "direct_answer": None, "confidence": "none", "suggestion": "未找到相关记忆，可补充新记忆"}
    top = res["entries"][0]
    top_tag = top.get("tag") or ""
    supporting = []
    for e in res["entries"][1:]:
        et = e.get("tag") or ""
        if et == top_tag or (et and top_tag and et.split("-")[0] == top_tag.split("-")[0]):
            supporting.append({"id": e["id"], "content": (e.get("content") or "")[:80], "tag": et})
        if len(supporting) >= 3:
            break
    evidence = []
    seen_ev = set()
    for e in res["entries"][:3]:
        for rel in e.get("relations", []) or []:
            key = (rel.get("head"), rel.get("rel"), rel.get("tail"))
            if key not in seen_ev:
                seen_ev.add(key)
                evidence.append({"type": "relation", "head": rel.get("head"), "rel": rel.get("rel"), "tail": rel.get("tail")})
        for std in re.findall(r"(?:GB|JGJ|JC|JT|TB|CJJ|JTG|DL|SL|YB|SH)[/T-]?\s*\d+(?:[-/]\d+)?", e.get("content") or ""):
            key = ("std", std.replace(" ", ""))
            if key not in seen_ev:
                seen_ev.add(key)
                evidence.append({"type": "standard", "code": std.replace(" ", "")})
    sugg = None
    if res.get("confidence_level") in ("low", "none"):
        sugg = "可能没有精确记忆，可补充新记忆"
    return {"ok": True, "question": q, "direct_answer": top.get("content"), "confidence": res.get("confidence_level"), "supporting": supporting, "evidence": evidence[:5], "source_message_ids": top.get("source_message_ids", []), "expanded_terms": res.get("expanded_terms", []), "ambiguity": res.get("ambiguity", []), "suggestion": sugg}


def _do_recall(r: Recall):
    """召回：向量语义 + BM25 关键词 + LIKE 兜底 + 记忆能量衰减（能量低沉底，命中回能）"""
    c = conn()
    q = "%" + r.query + "%"
    intent = _detect_intent(r.query)
    # query 预处理：全角转半角 + 去语气助词（提升口语查询鲁棒性）
    _tr = str.maketrans("０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ", "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
    r.query = r.query.translate(_tr)
    for _w in ("吗", "呢", "啊", "吧", "嘛", "呀"):
        r.query = r.query.replace(_w, "")
    # 否定查询：-词 或「不要/排除/除了/不含 词」提取排除词（用户主动消歧）
    import re
    neg_terms = []
    for _m in re.finditer(r"-([^\s，。；、\-]+)", r.query):
        neg_terms.append(_m.group(1))
    for _m in re.finditer(r"(?:不要|排除|除了|不含)\s*([^\s，。；、]{1,16})", r.query):
        neg_terms.append(_m.group(1))
    for _nt in neg_terms:
        r.query = r.query.replace("-" + _nt, "").replace(_nt, "")
    r.query = r.query.strip()
    # 模糊时间查询：自然语言时间词 → 自动时间过滤（今天/昨天/前天/最近N天/上周/上个月）
    if not r.from_date and not r.to_date:
        _m = re.search(r"最近\s*(\d+)\s*天", r.query)
        if _m:
            r.from_date = (datetime.datetime.now() - datetime.timedelta(days=int(_m.group(1)))).strftime("%Y-%m-%d")
            r.query = re.sub(r"最近\s*\d+\s*天", "", r.query)
        elif "今天" in r.query:
            r.from_date = r.to_date = datetime.datetime.now().strftime("%Y-%m-%d")
            r.query = r.query.replace("今天", "")
        elif "昨天" in r.query:
            r.from_date = r.to_date = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            r.query = r.query.replace("昨天", "")
        elif "前天" in r.query:
            r.from_date = r.to_date = (datetime.datetime.now() - datetime.timedelta(days=2)).strftime("%Y-%m-%d")
            r.query = r.query.replace("前天", "")
        elif "上周" in r.query:
            _n = datetime.datetime.now()
            r.from_date = (_n - datetime.timedelta(days=_n.weekday() + 7)).strftime("%Y-%m-%d")
            r.query = r.query.replace("上周", "")
        elif "上个月" in r.query:
            _n = datetime.datetime.now()
            _last = _n.replace(day=1) - datetime.timedelta(days=1)
            r.from_date = _last.replace(day=1).strftime("%Y-%m-%d")
            r.to_date = _last.strftime("%Y-%m-%d")
            r.query = r.query.replace("上个月", "")
        r.query = r.query.strip()
    q = "%" + r.query + "%"
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    # 1) 读全部活跃条目（排除作废与「错/过时」标记）
    rows = []
    eparams = []
    # 工作域过滤（硬隔离+统称）：domain=all 全库，否则该域及子域
    _dom_ids = _resolve_domain_ids(c, r.domain)
    esql = ("SELECT id, content, tag, status, created_at, updated_at, energy, last_access, importance, stability, confidence, domain_id FROM entries WHERE status!='void' "
            "AND id NOT IN (SELECT target_id FROM marks WHERE target_type='entry' AND mark_type IN ('wrong','outdated')) ")
    if _dom_ids is not None:
        if not _dom_ids:
            esql += "AND 1=0 "
        else:
            esql += "AND domain_id IN (%s) " % ",".join("?" * len(_dom_ids))
            eparams.extend(_dom_ids)
    if r.from_date:
        esql += "AND created_at >= ? "
        eparams.append(r.from_date + " 00:00:00")
    if r.to_date:
        esql += "AND created_at <= ? "
        eparams.append(r.to_date + " 23:59:59")
    esql += "ORDER BY id"
    rows = [dict(x) for x in c.execute(esql, eparams).fetchall()]
    live = {x["id"]: current_energy(x["energy"], x["last_access"], x["importance"], x["stability"]) for x in rows}
    # 软反馈（主动学习）：uncertain 标记降权、confirmed 标记升权（不排除，只调整置信度）
    unc_set = {x[0] for x in c.execute("SELECT target_id FROM marks WHERE target_type='entry' AND mark_type='uncertain'").fetchall()}
    con_set = {x[0] for x in c.execute("SELECT target_id FROM marks WHERE target_type='entry' AND mark_type='confirmed'").fetchall()}
    # 2) 向量语义相似度（embeddinggemma：query 前缀 + passage 前缀）
    sim = {}
    qv = None
    try:
        qv = embed([r.query], prefix="query")[0]
        sim = retriever.search(c, qv)
    except Exception:
        pass
    # 3) 查询扩展：仅当原 query 关键词召回不足(<3)时才用实体一跳邻居扩展 BM25，避免稀释精确排序
    qe = extract_entities(r.query)
    docs = [(x["id"], x["content"]) for x in rows]
    bm = BM25(docs) if docs else None
    bm_hits = bm.score(r.query, top_k=r.limit * 3) if bm else []
    if qe and len([s for s, _, _ in bm_hits if s > 0]) < 3:
        neighbors = []
        for qname in qe.keys():
            for (nname,) in c.execute(
                    "SELECT DISTINCT en2.name FROM entity_links el1 "
                    "JOIN entity_links el2 ON el2.entry_id = el1.entry_id AND el2.invalid_at IS NULL "
                    "JOIN entities en1 ON en1.id = el1.entity_id "
                    "JOIN entities en2 ON en2.id = el2.entity_id "
                    "WHERE el1.invalid_at IS NULL AND en1.name = ? AND en2.name != ? LIMIT 8",
                    (qname, qname)).fetchall():
                neighbors.append(nname)
        if neighbors:
            bm_hits = bm.score(r.query + " " + " ".join(neighbors[:10]), top_k=r.limit * 3) if bm else []
    bm_max = max([s for s, _, _ in bm_hits], default=0.0) or 1.0
    bm_norm = {eid: s / bm_max for s, eid, _ in bm_hits}
    # 4) LIKE 精确子串 + 同义词扩展
    like_hits = set(x["id"] for x in rows if r.query in x["content"])
    ext_terms = []
    for k, vs in SYNONYMS.items():
        if k in r.query:
            ext_terms.extend(vs)
    exp_hits = {}
    if ext_terms:
        for x in rows:
            cnt = sum(1 for t in ext_terms if t in x["content"])
            if cnt:
                exp_hits[x["id"]] = min(0.3, 0.15 * cnt)
    # 5) 融合：0.6 语义 + 0.4 关键词 + LIKE 加分 0.3，再乘当前能量；同类实体冲突降权（反矛盾准入）
    byid = {x["id"]: x for x in rows}
    final = {}
    bd = {}  # 分数分解（可解释性）：每个通道的贡献
    for x in rows:
        eid = x["id"]
        sw = 0.68 if intent == "concept" else (0.55 if intent == "rule" else 0.6)
        bw = 0.32 if intent == "concept" else (0.45 if intent == "rule" else 0.4)
        if r.sem_weight > 0.0:
            sw = min(1.0, max(0.0, r.sem_weight))
            bw = 1.0 - sw
        sem = sw * sim.get(eid, 0.0)
        bm = bw * bm_norm.get(eid, 0.0)
        like = 0.3 if eid in like_hits else 0.0
        exp = exp_hits.get(eid, 0.0)
        score = sem + bm + like + exp
        if eid in unc_set:
            score *= 0.85
        if eid in con_set:
            score *= 1.1
        conflict, _, _ = gate(qe, extract_entities(x["content"]))
        if conflict:
            score *= 0.3
        final[eid] = score * live[eid]
        if x["tag"] and (x["tag"].startswith("summary:") or x["tag"].startswith("distill:")):
            final[eid] *= 0.9  # 摘要层降权：主题概览让位具体条目
        bd[eid] = {"semantic": round(sem, 3), "bm25": round(bm, 3), "like": like, "synonym": round(exp, 3), "energy": round(live[eid], 3), "graph": 0.0, "relation": 0.0, "recency": 0.0, "conflict": bool(conflict), "aggregate": bool(x["tag"] and (x["tag"].startswith("summary:") or x["tag"].startswith("distill:")))}
    # 5.5) 实体图检索（Graphiti 时序边：query 实体 → 含该实体的条目召回，IDF 区分度 + 新鲜度指数衰减）
    if qe:
        qnames = list(qe.keys())
        n_active = len(rows) or 1
        idf = {}
        for qname in qnames:
            df = c.execute(
                "SELECT COUNT(DISTINCT el.entry_id) FROM entity_links el JOIN entities en ON en.id=el.entity_id WHERE en.name=? AND el.invalid_at IS NULL",
                (qname,)).fetchone()[0]
            idf[qname] = float(np.log(1.0 + n_active / (df + 1.0)))
        max_idf = max(idf.values()) if idf else 1.0
        idf_w = {k: v / max_idf for k, v in idf.items()}
        for qname in qnames:
            for rr in c.execute(
                    "SELECT el.entry_id, en.name, el.seen_at FROM entity_links el JOIN entities en ON en.id=el.entity_id WHERE en.name=? AND el.invalid_at IS NULL",
                    (qname,)).fetchall():
                eid = rr["entry_id"]
                if eid not in final:
                    continue
                x = byid[eid]
                if x["tag"] and (x["tag"].startswith("summary:") or x["tag"].startswith("distill:")):
                    continue
                freshness = 1.0
                try:
                    days = (datetime.datetime.now() - datetime.datetime.fromisoformat(rr["seen_at"])).total_seconds() / 86400
                    freshness = 0.5 ** (max(0.0, days) / 30.0)
                except Exception:
                    pass
                final[eid] += 0.2 * (0.2 + 0.8 * freshness) * idf_w.get(qname, 0.5)
                bd[eid]["graph"] += 0.2 * (0.2 + 0.8 * freshness) * idf_w.get(qname, 0.5)
                bd[eid].setdefault("matched_entities", []).append(qname)
    # 5.6) 关系三元组加分（query 实体 LIKE 命中关系头尾）
    if qe:
        for qname in qe.keys():
            pat = "%" + qname + "%"
            for rr in c.execute(
                    "SELECT DISTINCT entry_id FROM relations WHERE invalid_at IS NULL AND (head LIKE ? OR tail LIKE ?)",
                    (pat, pat)).fetchall():
                reid = rr["entry_id"]
                if reid in final:
                    x = byid[reid]
                    if not (x["tag"] and (x["tag"].startswith("summary:") or x["tag"].startswith("distill:"))):
                        final[reid] += 0.25 * idf_w.get(qname, 0.5)
                        bd[reid].setdefault("matched_relations", []).append(qname)
                        bd[reid]["relation"] += 0.25 * idf_w.get(qname, 0.5)
    # 5.6b) 关系头尾完整词命中 query：强加分锁定关系源条目（消歧）
    ql = r.query.lower()
    for rr in c.execute("SELECT entry_id, head, tail FROM relations WHERE invalid_at IS NULL").fetchall():
        reid = rr["entry_id"]
        if reid not in final:
            continue
        x = byid.get(reid)
        if x and x.get("tag") and (x["tag"].startswith("summary:") or x["tag"].startswith("distill:")):
            continue
        hl = (rr["head"] or "").lower()
        tl = (rr["tail"] or "").lower()
        if hl and (hl in ql or (len(ql) >= 4 and ql in hl)):
            final[reid] += 0.3
        if tl and (tl in ql or (len(ql) >= 4 and ql in tl)):
            final[reid] += 0.3
    # 5.7) recency 新鲜度注入：最近创建的记忆 tie-breaker 加分（30 天半衰期，最多 +0.05）
    if rows:
        now_dt = datetime.datetime.now()
        for x in rows:
            eid = x["id"]
            try:
                d = (now_dt - datetime.datetime.fromisoformat(x["created_at"])).days
            except Exception:
                d = 0.0
            final[eid] += 0.05 * (0.5 ** (max(0.0, d) / 30.0))
            bd[eid]["recency"] += 0.05 * (0.5 ** (max(0.0, d) / 30.0))
    # 5.8) 否定降权：含排除词的条目强降权（用户主动消歧，排除「不要」的记忆）
    if neg_terms:
        for eid in list(final.keys()):
            if any(nt in (byid[eid]["content"] or "") for nt in neg_terms):
                final[eid] *= 0.2
    # 6) 排序
    top_ids = sorted(final, key=lambda e: -final[e])[:r.limit]
    # 6.1) MMR 多样性重排：top-N 里高度相似的条目降权（第一命中不变，结果多样化）
    if len(top_ids) > 1:
        ev = {}
        sph = ",".join("?" * len(top_ids))
        for eid, blob in c.execute("SELECT entry_id, vector FROM entry_vectors WHERE entry_id IN (" + sph + ")", top_ids).fetchall():
            try:
                ev[eid] = np.frombuffer(blob, dtype=np.float32)
            except Exception:
                pass
        mmr = [top_ids[0]]
        remaining = top_ids[1:]
        while remaining:
            best, best_score = None, -1e9
            for eid in remaining:
                score = final[eid]
                max_sim = 0.0
                if eid in ev:
                    for sel in mmr:
                        if sel in ev:
                            max_sim = max(max_sim, float(cosine(ev[eid], ev[sel])))
                mmr_score = 0.7 * score - 0.3 * max_sim
                if mmr_score > best_score:
                    best_score, best = mmr_score, eid
            if best is None:
                break
            mmr.append(best)
            remaining.remove(best)
        top_ids = mmr
    # 6.5) 出处追溯 + 关系附带
    src_map = {}
    if top_ids:
        sph = ",".join("?" * len(top_ids))
        for eid, mid in c.execute(
                "SELECT entry_id, message_id FROM entry_sources WHERE entry_id IN (" + sph + ") AND message_id IS NOT NULL",
                top_ids).fetchall():
            src_map.setdefault(eid, []).append(mid)
    rel_map = {}
    if top_ids:
        sph = ",".join("?" * len(top_ids))
        for eid, hid, rel, tid in c.execute(
                "SELECT entry_id, head, rel, tail FROM relations WHERE entry_id IN (" + sph + ") AND invalid_at IS NULL",
                top_ids).fetchall():
            rel_map.setdefault(eid, []).append({"head": hid, "rel": rel, "tail": tid})
    hit_map = {}
    if top_ids:
        sph = ",".join("?" * len(top_ids))
        for eid, n in c.execute(
                "SELECT top1_id, COUNT(*) AS n FROM queries WHERE top1_id IN (" + sph + ") GROUP BY top1_id",
                top_ids).fetchall():
            hit_map[eid] = n
    ents = []
    for eid in top_ids:
        x = dict(byid[eid])
        x["energy"] = round(live[eid], 3)
        x["sim"] = round(sim.get(eid, 0.0), 3)
        x["source_message_ids"] = src_map.get(eid, [])
        x["confidence"] = byid[eid].get("confidence", 0.8)
        x["relations"] = rel_map.get(eid, [])
        x["hit_count"] = hit_map.get(eid, 0)
        _bd = bd.get(eid, {})
        _tot = sum(_bd.get(k, 0.0) for k in ("semantic", "bm25", "like", "synonym", "graph", "relation", "recency"))
        if _tot > 0:
            _bd["total"] = round(_tot, 3)
            _bd["contribution"] = {k: round(_bd.get(k, 0.0) / _tot, 3) for k in ("semantic", "bm25", "like", "synonym", "graph", "relation", "recency")}
        x["score_breakdown"] = _bd
        ents.append(x)
    # 6) 命中回能
    for eid in top_ids:
        new_energy = min(ENERGY_MAX, live[eid] + RECALL_BOOST)
        c.execute("UPDATE entries SET energy=?, last_access=?, stability=stability+1 WHERE id=?", (new_energy, now, eid))
    c.commit()
    # 6.6) 查询日志（热点/冷点/缺口分析数据源，含置信度）
    try:
        _q1 = top_ids[0] if top_ids else None
        _qconf = "none"
        if ents:
            _bd0 = ents[0].get("score_breakdown", {}) or {}
            _ts0 = _bd0.get("semantic", 0.0) + _bd0.get("bm25", 0.0) + _bd0.get("like", 0.0) + _bd0.get("synonym", 0.0) + _bd0.get("graph", 0.0) + _bd0.get("relation", 0.0) + _bd0.get("recency", 0.0)
            _qconf = "low" if _ts0 < 0.55 else ("medium" if _ts0 < 0.9 else "high")
        c.execute("INSERT INTO queries(query, top1_id, confidence, created_at) VALUES(?,?,?,datetime('now','localtime'))", (r.query, _q1, _qconf))
        c.commit()
    except Exception:
        pass
    # 7) 原话：向量语义 + LIKE 兜底（分层检索：原话层和条目层都能语义召回）
    msgs = []
    try:
        if qv is not None:
            m_scored = []
            for row in c.execute(
                    "SELECT m.id, m.content, m.role, m.source, m.created_at, mv.vector "
                    "FROM messages m LEFT JOIN message_vectors mv ON mv.message_id=m.id "
                    "WHERE m.source IS NULL OR m.source NOT LIKE '%iteration%'").fetchall():
                s = 0.0
                if row["vector"] is not None:
                    s = cosine(qv, np.frombuffer(row["vector"], dtype=np.float32))
                if r.query in (row["content"] or ""):
                    s += 0.3
                if s > 0:
                    m_scored.append((s, row))
            m_scored.sort(key=lambda x: -x[0])
            msgs = [{"id": x["id"], "content": x["content"], "role": x["role"],
                     "source": x["source"], "created_at": x["created_at"]} for _, x in m_scored[:r.limit]]
        else:
            raise RuntimeError("no query vector")
    except Exception:
        msgs = [dict(x) for x in c.execute(
            "SELECT id, content, role, source, created_at FROM messages WHERE content LIKE ? AND (source IS NULL OR source NOT LIKE '%iteration%') ORDER BY id DESC LIMIT ?",
            (q, r.limit)).fetchall()]
    marks = [dict(x) for x in c.execute(
        "SELECT id, target_type, target_id, mark_type, reason, correction, created_at FROM marks "
        "WHERE reason LIKE ? OR correction LIKE ? ORDER BY id DESC LIMIT ?", (q, q, r.limit)).fetchall()]
    # 7.5) 文档层召回：语义 + LIKE（文档是 chunk 的母体，让用户能直接找回整份文档）
    docs_out = []
    try:
        d_scored = []
        for row in c.execute(
                "SELECT d.id, d.content, d.status, d.created_at, dv.vector "
                "FROM documents d LEFT JOIN document_vectors dv ON dv.document_id=d.id "
                "WHERE d.status!='void'").fetchall():
            s = 0.0
            if row["vector"] is not None and qv is not None:
                s = cosine(qv, np.frombuffer(row["vector"], dtype=np.float32))
            if r.query in (row["content"] or ""):
                s += 0.3
            if s > 0:
                d_scored.append((s, row))
        d_scored.sort(key=lambda x: -x[0])
        docs_out = []
        for _, x in d_scored[:r.limit]:
            full = x["content"] or ""
            chunks = [{"id": eid, "content": (ec or "")[:60]} for eid, ec in c.execute(
                "SELECT e.id, e.content FROM entries e JOIN entry_sources es ON es.entry_id=e.id WHERE es.document_id=? ORDER BY e.id",
                (x["id"],)).fetchall()]
            docs_out.append({"id": x["id"], "content": full[:200], "total_chars": len(full),
                             "status": x["status"], "created_at": x["created_at"],
                             "matched_chunks": chunks[:10]})
    except Exception:
        docs_out = [dict(x) for x in c.execute(
            "SELECT id, content, status, created_at FROM documents WHERE status!='void' AND content LIKE ? ORDER BY id DESC LIMIT ?",
            (q, r.limit)).fetchall()]
    # 8) 图 RAG 邻居扩展（cognee：沿实体图从命中条目扩展到共现邻居，一跳）
    neighbors = []
    if top_ids:
        top_ph = ",".join("?" * len(top_ids))
        nrows = c.execute(
            "SELECT DISTINCT el2.entry_id FROM entity_links el1 "
            "JOIN entity_links el2 ON el2.entity_id = el1.entity_id "
            "WHERE el1.invalid_at IS NULL AND el2.invalid_at IS NULL "
            "AND el1.entry_id IN (" + top_ph + ") AND el2.entry_id NOT IN (" + top_ph + ") "
            "LIMIT ?", (*top_ids, *top_ids, r.limit)).fetchall()
        for row in nrows:
            eid = row["entry_id"]
            if eid in byid:
                x = dict(byid[eid])
                x["energy"] = round(live[eid], 3)
                x["sim"] = round(sim.get(eid, 0.0), 3)
                neighbors.append(x)
    # 8.5) 查询歧义检测：top1 之外几乎并列的候选（score >= top1 * 0.95），诚实标注同主题多答案
    ambiguity = []
    if len(top_ids) > 1:
        top_score = final.get(top_ids[0], 0.0)
        if top_score > 0:
            for eid in top_ids[1:]:
                if final.get(eid, 0.0) >= top_score * 0.95:
                    x = byid.get(eid)
                    if x:
                        ambiguity.append({"id": eid, "content": (x.get("content") or "")[:60], "score": round(final[eid], 3), "tag": x.get("tag")})
    c.close()
    # 8.6) 综合答案：top1 全文 + 歧义候选提示（诚实呈现并列答案）
    answer = ""
    if ents:
        answer = ents[0].get("content") or ""
        if ambiguity:
            answer += "\n\n（可能还有：" + "；".join(a["content"] for a in ambiguity[:3]) + "）"
    # 检索置信度：top1 分数低于阈值时诚实提示「可能没有精确记忆」
    conf_level = "none"
    if ents:
        _bd = ents[0].get("score_breakdown", {}) or {}
        _sem = _bd.get("semantic", 0.0)
        _bm = _bd.get("bm25", 0.0)
        _ts = _sem + _bm + _bd.get("like", 0.0) + _bd.get("synonym", 0.0) + _bd.get("graph", 0.0) + _bd.get("relation", 0.0) + _bd.get("recency", 0.0)
        if _ts < 0.55:
            conf_level = "low"
        elif _ts < 0.9:
            conf_level = "medium"
        else:
            conf_level = "high"
    # 互补答案：查询实体未在 top1 覆盖时，在 top-N 找补充条目（组合查询规则版分解）
    complementary = []
    if ents and qe:
        _tc = ((ents[0].get("content") or "") + " " + (ents[0].get("tag") or "")).lower()
        _missing = [w for w in qe if w.lower() not in _tc]
        for w in _missing[:3]:
            for e in ents[1:5]:
                if w.lower() in (((e.get("content") or "") + " " + (e.get("tag") or "")).lower()):
                    complementary.append({"keyword": w, "entry_id": e["id"], "content": (e.get("content") or "")[:60]})
                    break
    return {"ok": True, "messages": msgs, "entries": ents, "documents": docs_out, "marks": marks, "graph_neighbors": neighbors, "ambiguity": ambiguity, "answer": answer, "expanded_terms": ext_terms, "intent": intent, "confidence_level": conf_level, "complementary": complementary}



@app.post("/recall")
def recall_unified(r: RecallUnified):
    """统一召回：mode=recall|search|fuzzy|answer|similar|related|related_queries|traverse（M4 接口收敛，8 端点合一）"""
    m = (r.mode or "recall").lower()
    if m == "recall":
        if not r.query:
            return {"ok": False, "error": "mode=recall 需要 query 参数"}
        rr = Recall(query=r.query, limit=r.limit or 5, from_date=r.from_date, to_date=r.to_date, sem_weight=r.sem_weight, domain=r.domain)
        return _do_recall(rr)
    if m == "search":
        return search(r.query, r.limit or 20)
    if m == "fuzzy":
        return fuzzy_search(r.query, r.limit or 10, r.max_dist)
    if m == "answer":
        return answer(r.query, r.limit or 5)
    if m == "similar":
        return similar_entries(r.entry_id, r.limit or 5)
    if m == "related":
        return related_entries(r.entry_id, r.limit or 5)
    if m == "related_queries":
        return related_queries(r.query, r.limit or 5)
    if m == "traverse":
        return traverse(r.query, r.hops)
    return {"ok": False, "error": "未知 mode: " + m, "modes": ["recall", "search", "fuzzy", "answer", "similar", "related", "related_queries", "traverse"]}


# @app.patch("/entries/{eid}")
def patch_entry(eid: int, r: EntryPatch):
    """改一条条目：写新版本留痕，version+1，更新 updated_at"""
    c = conn()
    if not c.execute("SELECT 1 FROM entries WHERE id=?", (eid,)).fetchone():
        c.close()
        return {"ok": False, "error": f"条目 {eid} 不存在"}
    row = c.execute("SELECT version FROM entry_revisions WHERE entry_id=? ORDER BY version DESC LIMIT 1", (eid,)).fetchone()
    new_ver = (row[0] + 1) if row else 1
    c.execute("UPDATE entries SET content=?, updated_at=datetime('now','localtime') WHERE id=?", (r.content, eid))
    c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) VALUES(?,?,?,?)", (eid, new_ver, r.content, r.reason))
    try:
        v = embed([r.content], prefix="passage")[0]
        c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (eid, v.astype(np.float32).tobytes(), len(v)))
    except Exception:
        pass
    c.commit()
    c.close()
    return {"ok": True, "entry_id": eid, "version": new_ver}


# @app.post("/entries/{eid}/finalize")
def finalize_entry(eid: int):
    """定稿：draft → final"""
    c = conn()
    c.execute("UPDATE entries SET status='final', updated_at=datetime('now','localtime') WHERE id=?", (eid,))
    c.commit()
    c.close()
    return {"ok": True, "entry_id": eid, "status": "final"}


# @app.post("/entries/{eid}/void")
def void_entry(eid: int):
    """作废：→ void，不删除，留痕"""
    c = conn()
    now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    c.execute("UPDATE entries SET status='void', updated_at=? WHERE id=?", (now, eid))
    # graphiti 双时态边：条目作废 → 其参与的实体共现关系同时失效 + 重连受影响实体 last_seen
    _void_links_and_reconnect(c, now, eid)
    c.execute("INSERT INTO entry_revisions(entry_id, version, content, reason) "
              "SELECT id, COALESCE((SELECT MAX(version) FROM entry_revisions r2 WHERE r2.entry_id=entries.id),0)+1, content, ? FROM entries WHERE id=?",
              ("manual void", eid))
    c.commit()
    c.close()
    return {"ok": True, "entry_id": eid, "status": "void"}


# @app.delete("/entries/{eid}")
def delete_entry(eid: int):
    """彻底删除：级联删向量/出处/修订/图谱边/关系 + 条目本身（区别于 void 软删除）"""
    c = conn()
    if c.execute("SELECT id FROM entries WHERE id=?", (eid,)).fetchone() is None:
        c.close()
        return {"ok": False, "error": "entry not found"}
    c.execute("DELETE FROM entry_vectors WHERE entry_id=?", (eid,))
    c.execute("DELETE FROM entry_sources WHERE entry_id=?", (eid,))
    c.execute("DELETE FROM entry_revisions WHERE entry_id=?", (eid,))
    c.execute("DELETE FROM entity_links WHERE entry_id=?", (eid,))
    try:
        c.execute("DELETE FROM relations WHERE entry_id=?", (eid,))
    except Exception:
        pass
    c.execute("DELETE FROM entries WHERE id=?", (eid,))
    c.commit()
    c.close()
    return {"ok": True, "deleted": eid}


# @app.get("/entries/{eid}/history")
def entry_history(eid: int):
    """修改历史：按版本倒序"""
    c = conn()
    rows = [dict(x) for x in c.execute("SELECT version, content, changed_at, reason FROM entry_revisions WHERE entry_id=? ORDER BY version DESC", (eid,)).fetchall()]
    c.close()
    return {"entry_id": eid, "history": rows}


# @app.post("/marks")
def add_mark(r: MarkIn):
    """给某条记忆打标记：记忆不删，标「错/过时/存疑/已确认」"""
    c = conn()
    table = {"entry": "entries", "message": "messages", "document": "documents"}.get(r.target_type)
    if not table:
        c.close()
        return {"ok": False, "error": "target_type 必须是 entry/message/document"}
    if not c.execute(f"SELECT id FROM {table} WHERE id=?", (r.target_id,)).fetchone():
        c.close()
        return {"ok": False, "error": f"{r.target_type} {r.target_id} 不存在"}
    cur = c.execute("INSERT INTO marks(target_type, target_id, mark_type, reason, correction) VALUES(?,?,?,?,?)",
                    (r.target_type, r.target_id, r.mark_type, r.reason, r.correction))
    # graphiti 双时态边：条目标错/过时 → 其参与的实体关系失效（实体图/图检索不再使用）
    if r.target_type == "entry" and r.mark_type in ("wrong", "outdated"):
        now = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
        _void_links_and_reconnect(c, now, r.target_id)
    c.commit()
    mid = cur.lastrowid
    c.close()
    return {"ok": True, "mark_id": mid}


@app.get("/marks/{target_type}/{target_id}")
def get_marks(target_type: str, target_id: int):
    """查某条记忆的所有标记"""
    c = conn()
    rows = [dict(x) for x in c.execute(
        "SELECT id, mark_type, reason, correction, created_at FROM marks WHERE target_type=? AND target_id=? ORDER BY id DESC",
        (target_type, target_id)).fetchall()]
    c.close()
    return {"target_type": target_type, "target_id": target_id, "marks": rows}


# @app.delete("/marks/{mid}")
def delete_mark(mid: int):
    """撤销标记（记忆本体不删，标注可撤销）"""
    c = conn()
    cur = c.execute("DELETE FROM marks WHERE id=?", (mid,))
    c.commit()
    c.close()
    return {"ok": True, "deleted": cur.rowcount}


# @app.post("/reindex")
def reindex():
    """重建全部向量索引（条目 + 原话，迁移/模型更换后调用）"""
    c = conn()
    n = 0
    for eid, content in c.execute("SELECT id, content FROM entries WHERE status!='void'").fetchall():
        try:
            v = embed([content], prefix="passage")[0]
            c.execute("INSERT OR REPLACE INTO entry_vectors(entry_id, vector, dim) VALUES(?,?,?)", (eid, v.astype(np.float32).tobytes(), len(v)))
            n += 1
        except Exception:
            pass
    m = 0
    for mid, content in c.execute("SELECT id, content FROM messages").fetchall():
        try:
            v = embed([content], prefix="passage")[0]
            c.execute("INSERT OR REPLACE INTO message_vectors(message_id, vector, dim) VALUES(?,?,?)", (mid, v.astype(np.float32).tobytes(), len(v)))
            m += 1
        except Exception:
            pass
    d = 0
    for did, content in c.execute("SELECT id, content FROM documents WHERE status!='void'").fetchall():
        try:
            v = embed([content], prefix="passage")[0]
            c.execute("INSERT OR REPLACE INTO document_vectors(document_id, vector, dim) VALUES(?,?,?)", (did, v.astype(np.float32).tobytes(), len(v)))
            d += 1
        except Exception:
            pass
    c.commit()
    c.close()
    return {"ok": True, "indexed": n, "messages_indexed": m, "documents_indexed": d}


# ===== Memory Brain 风格 3D 观测台挂载 =====
from web_api import router as web_router  # noqa: E402
app.include_router(web_router)

from fastapi.staticfiles import StaticFiles  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402


_WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


@app.get("/brain", include_in_schema=False)
def _brain_redirect():
    return RedirectResponse("/brain.html")


@app.get("/panel", include_in_schema=False)
def _panel_redirect():
    return RedirectResponse("/panel.html")


app.mount("/static", StaticFiles(directory=_WEB_DIR), name="static")

app.mount("/", StaticFiles(directory=_WEB_DIR, html=True), name="web")


# ===== 自动维护：后台 daemon 线程周期性跑一次维护流水线（记忆系统自主演化） =====

def _auto_maintain_loop():
    """daemon 线程：每隔 _MAINTAIN_INTERVAL 秒执行一次非 dry_run 维护，try/except 兜底不崩服务"""
    while True:
        _auto_state["next_run"] = (datetime.datetime.now() + datetime.timedelta(seconds=_MAINTAIN_INTERVAL)).isoformat(sep=" ", timespec="seconds")
        time.sleep(_MAINTAIN_INTERVAL)
        if _maintain_lock.acquire(blocking=False):
            _auto_state["running"] = True
            changed = False
            try:
                rep = _maintain_core(dry_run=False)
                _auto_state["last_run"] = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
                changed = any([
                    rep.get("extract", {}).get("added") or rep.get("extract", {}).get("merged"),
                    rep.get("retag", {}).get("retagged") or rep.get("consolidate", {}).get("finalized"),
                    rep.get("merge", {}).get("merges") or rep.get("gc", {}).get("archived")])
                _auto_state["last_changed"] = changed
                try:
                    _auto_state["last_backup"] = _do_auto_backup()
                except Exception as _e:
                    print("[auto-backup] error:", _e, flush=True)
                bench = rep.get("benchmark")
                if bench:
                    _auto_state["last_bench"] = {"mrr": bench.get("mrr"), "recall_at_1": bench.get("recall_at_1")}
                    prev = _auto_state.get("last_bench_mrr")
                    if prev is not None and bench.get("mrr", 0) < prev - 0.1:
                        c2 = conn()
                        c2.execute("INSERT INTO messages(content, role, source, created_at) VALUES(?,?,?,datetime('now','localtime'))",
                                   ("检索基准退化告警：MRR %.3f -> %.3f" % (prev, bench.get("mrr", 0)), "assistant", "self-iteration-log"))
                        c2.commit()
                        c2.close()
                    _auto_state["last_bench_mrr"] = bench.get("mrr", 0)
                if changed:
                    _log = json.dumps(rep, ensure_ascii=False)
                    c2 = conn()
                    c2.execute("INSERT INTO messages(content, role, source, created_at) VALUES(?,?,?,datetime('now','localtime'))",
                               ("自动维护完成：" + _log, "assistant", "self-iteration-log"))
                    c2.commit()
                    c2.close()
            except Exception as e:
                print("[auto-maintain] error:", e, flush=True)
                import traceback
                traceback.print_exc()
            finally:
                _auto_state["running"] = False
                _maintain_lock.release()
                print("[auto-maintain] cycle done, changed=" + str(changed), flush=True)



_auto_thread = threading.Thread(target=_auto_maintain_loop, name="memory-auto-maintain", daemon=True)
_auto_thread.start()
