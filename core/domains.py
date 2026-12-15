# -*- coding: utf-8 -*-
"""core/domains.py — 工作域一等公民：自动分类 + 自动发现 + 统称层级 + centroid 增量更新
为工作而生：一个工作域 = 一个独立工作单元（部门/项目/活动）。
新记忆写入时自动归类到最近工作域；相似度不足则自动发现新工作域。
分类策略（多信号融合，按优先级）：
  ①部门关键词强信号（规则兜底，中文部门名直接归域）
  ②英文项目名强信号（TVBox/EchoMusic 这类项目名直接归同名域或建新域，保留大小写）
  ③语义相似度（域内条目 max 相似度 kNN，避免 centroid 均值幻觉，高阈值防 baseline 虚高）
  ④自动建新域（new 状态，条目数>=2 自动转正）
"""
import sqlite3, os, re
import numpy as np

# 部门级工作域命名提示（强信号：内容明确提到某部门 -> 直接归该部门域）
_DOMAIN_HINTS = ["科技部", "技术部", "质量部", "工程部", "安质部", "试验室", "试验检测", "财务部", "办公室", "安全部"]

# 英文专有名词提取（保留大小写：TVBox/EchoMusic/YoutubeSpider 这类项目名不做小写归一）
_TECH_ORIG_RE = re.compile(r"[A-Z][A-Za-z0-9]{1,}")
# 通用名词停用（文档/方法名不是工作单元名，避免建出「模板/记录」这类域）
_GENERIC_NOUNS = {"模板", "记录", "规则", "流程", "方法", "标准", "要求", "报告",
                  "文件", "资料", "数据", "信息", "系统", "工具", "内容", "配置",
                  "参数", "字段", "接口", "函数", "脚本", "代码", "文档", "清单"}
# 技术/通用停用词（避免把 Windows/Python/Http 当项目域）
_TECH_STOP = {"http", "https", "json", "xml", "api", "html", "css", "home", "host",
              "main", "master", "node", "python", "windows", "linux", "mac", "github",
              "mysql", "redis", "docker", "nginx", "java", "php", "vue", "react",
              "url", "url", "cpu", "gpu", "ram", "disk", "file", "data", "test", "tech"}

def _norm_domain(tag):
    """tag -> 工作域名（第一段，剥离 summary:/distill: 聚合前缀）"""
    t = (tag or "").strip()
    if t.startswith("summary:"):
        t = t[len("summary:"):]
    elif t.startswith("distill:"):
        t = t[len("distill:"):]
    t = t.strip()
    if not t:
        return ""
    return t.split("-")[0].strip() or t

def _update_centroid(c, domain_id, v):
    """增量更新域 centroid：new = (old*n + v)/(n+1)，L2 归一化"""
    row = c.execute("SELECT centroid FROM domains WHERE id=?", (domain_id,)).fetchone()
    n = c.execute("SELECT COUNT(*) FROM entries WHERE domain_id=?", (domain_id,)).fetchone()[0]
    v = np.asarray(v, dtype=np.float32)
    v = v / (np.linalg.norm(v) + 1e-9)
    if row and row["centroid"]:
        old = np.frombuffer(row["centroid"], dtype=np.float32)
        new = (old * n + v) / (n + 1)
    else:
        new = v
    new = new / (np.linalg.norm(new) + 1e-9)
    c.execute("UPDATE domains SET centroid=?, updated_at=datetime('now','localtime') WHERE id=?",
              (new.astype(np.float32).tobytes(), domain_id))

def init_centroids(c):
    """为所有缺失 centroid 的工作域计算代表向量（域内 final 条目向量均值）。返回初始化域数。"""
    n = 0
    for d in c.execute("SELECT id FROM domains WHERE centroid IS NULL").fetchall():
        rows = c.execute("""
            SELECT ev.vector FROM entry_vectors ev
            JOIN entries e ON e.id = ev.entry_id
            WHERE e.domain_id=? AND e.status='final'
        """, (d["id"],)).fetchall()
        if not rows:
            rows = c.execute("""
                SELECT ev.vector FROM entry_vectors ev
                JOIN entries e ON e.id = ev.entry_id
                WHERE e.domain_id=?
            """, (d["id"],)).fetchall()
        if rows:
            vecs = [np.frombuffer(r["vector"], dtype=np.float32) for r in rows]
            centroid = np.mean(vecs, axis=0)
            centroid = centroid / (np.linalg.norm(centroid) + 1e-9)
            c.execute("UPDATE domains SET centroid=?, updated_at=datetime('now','localtime') WHERE id=?",
                      (centroid.astype(np.float32).tobytes(), d["id"]))
            n += 1
    return n

def _skip_domain_ids(c):
    """测试遗留域（test/tech）不参与自动分类"""
    return {r["id"] for r in c.execute("SELECT id FROM domains WHERE name IN ('test','tech')").fetchall()}

def _suggest_domain_name(content, ents):
    """从内容提取新工作域名：部门关键词 > 原文英文项目名 > 业务实体 > 首句截断"""
    text = content or ""
    for d in _DOMAIN_HINTS:
        if d in text:
            return d
    # 原文英文词（保留大小写，TVBox/EchoMusic 这类项目名）
    for m in _TECH_ORIG_RE.findall(text):
        if m.lower() not in _TECH_STOP:
            return m
    # 业务实体（material/struct/component/process，避免小写 tech 词与通用名词）
    for name, cls in sorted(ents.items(), key=lambda x: (x[1] == "tech", -len(x[0]))):
        if cls != "tech" and len(name) >= 2 and name not in _GENERIC_NOUNS:
            return name
    # 首句主题（去掉常见动词前缀，取前 8 字作工作单元名）
    s = re.split(r"[，。；\n]", text)[0].strip()
    for verb in ["需要", "进行", "建立", "包括", "涉及", "按照", "根据", "关于", "用于", "采用"]:
        if verb in s:
            s = s.split(verb)[0].strip()
    return (s[:8]) if len(s) > 8 else (s or "未分类")

def classify(c, content, v=None, ents=None, threshold=0.78):
    """自动分类：新内容 -> 工作域（多信号融合）。
    ①部门关键词强信号 ②英文项目名强信号 ③语义 kNN max ④自动建新域(new)。
    返回 (domain_id, sim, new_domain_name or None)。
    """
    if v is None:
        from embedding import embed
        v = embed([content], prefix="passage")[0]
    if ents is None:
        from semantic_gate import extract_entities
        ents = extract_entities(content)
    v = np.asarray(v, dtype=np.float32)
    v = v / (np.linalg.norm(v) + 1e-9)
    # ① 部门关键词强信号（规则兜底，避免 embedding baseline 虚高误归）
    for d in _DOMAIN_HINTS:
        if d in content:
            did = get_domain_id(c, d)
            if did:
                _update_centroid(c, did, v)
                return did, 1.0, None
    # ② 英文项目名强信号（TVBox/EchoMusic/YoutubeSpider，保留原文大小写）
    for m in _TECH_ORIG_RE.findall(content):
        if m.lower() in _TECH_STOP:
            continue
        row = c.execute("SELECT id FROM domains WHERE lower(name)=lower(?) AND status!='archived'", (m,)).fetchone()
        if row:
            _update_centroid(c, row["id"], v)
            return row["id"], 1.0, None
        cur = c.execute("INSERT INTO domains(name, centroid, status, description) VALUES(?,?, 'new', ?)",
                        (m, v.astype(np.float32).tobytes(), (content or "")[:80]))
        return cur.lastrowid, 1.0, m
    # ③ 语义兜底：域内条目 max 相似度（kNN 最近邻，避免 centroid 均值幻觉；排除测试遗留域）
    skip = _skip_domain_ids(c)
    rows = c.execute("""
        SELECT e.domain_id AS did, ev.vector FROM entry_vectors ev
        JOIN entries e ON e.id = ev.entry_id
        WHERE e.status IN ('final','draft') AND e.domain_id IS NOT NULL
    """).fetchall()
    dom_max = {}
    for r in rows:
        if r["did"] in skip:
            continue
        ev = np.frombuffer(r["vector"], dtype=np.float32)
        sim = float(np.dot(v, ev))
        if sim > dom_max.get(r["did"], -1):
            dom_max[r["did"]] = sim
    best_id, best_sim = None, -1.0
    if dom_max:
        best_id = max(dom_max, key=dom_max.get)
        best_sim = dom_max[best_id]
    if best_id is not None and best_sim >= threshold:
        _update_centroid(c, best_id, v)
        return best_id, round(best_sim, 3), None
    # ④ 疑似新工作域：自动建域（new 状态，参与后续 classify 相似度避免重复建）
    name = _suggest_domain_name(content, ents)
    row = c.execute("SELECT id FROM domains WHERE name=? AND status!='archived'", (name,)).fetchone()
    if row:
        _update_centroid(c, row["id"], v)
        return row["id"], 1.0, None
    cur = c.execute("INSERT INTO domains(name, centroid, status, description) VALUES(?,?, 'new', ?)",
                    (name, v.astype(np.float32).tobytes(), (content or "")[:80]))
    return cur.lastrowid, round(best_sim, 3), name

def promote_new_domains(c):
    """new 域条目数 >= 2 -> 自动转正 active（证明该工作域有持续性）"""
    rows = c.execute("""
        SELECT d.id, COUNT(e.id) AS n FROM domains d
        LEFT JOIN entries e ON e.domain_id=d.id
        WHERE d.status='new' GROUP BY d.id HAVING n >= 2""").fetchall()
    for r in rows:
        c.execute("UPDATE domains SET status='active', updated_at=datetime('now','localtime') WHERE id=?", (r["id"],))
    return len(rows)

def get_domain_id(c, tag_or_name):
    """按 tag 或名找到工作域，无则建（active）。返回 domain_id 或 None"""
    d = _norm_domain(tag_or_name)
    if not d:
        return None
    row = c.execute("SELECT id FROM domains WHERE name=?", (d,)).fetchone()
    if row:
        return row["id"]
    cur = c.execute("INSERT INTO domains(name, status) VALUES(?, 'active')", (d,))
    return cur.lastrowid

def list_domains(c):
    """工作域清单（含统计 + 层级）"""
    out = []
    for r in c.execute("SELECT * FROM domains ORDER BY id"):
        n_entries = c.execute("SELECT COUNT(*) FROM entries WHERE domain_id=?", (r["id"],)).fetchone()[0]
        n_final = c.execute("SELECT COUNT(*) FROM entries WHERE domain_id=? AND status='final'", (r["id"],)).fetchone()[0]
        n_entities = c.execute("SELECT COUNT(*) FROM entities WHERE domain_id=?", (r["id"],)).fetchone()[0]
        out.append({
            "id": r["id"], "name": r["name"], "parent_id": r["parent_id"],
            "status": r["status"], "description": r["description"],
            "entries": n_entries, "final": n_final, "entities": n_entities,
            "created_at": r["created_at"],
        })
    return out


def create_domain(c, name, description="", parent_id=None):
    """手动创建工作域（active）。重名（含 archived）或空名返回 None。"""
    name = (name or "").strip()
    if not name:
        return None
    row = c.execute("SELECT id FROM domains WHERE name=? AND status!='archived'", (name,)).fetchone()
    if row:
        return None
    cur = c.execute("INSERT INTO domains(name, status, description, parent_id) VALUES(?, 'active', ?, ?)",
                    (name, description or "", parent_id))
    return cur.lastrowid


def update_domain(c, domain_id, name=None, description=None, status=None, parent_id=None):
    """更新工作域元数据（name/description/status/parent_id）。返回受影响行数。"""
    sets, args = [], []
    if name is not None:
        sets.append("name=?"); args.append((name or "").strip())
    if description is not None:
        sets.append("description=?"); args.append(description or "")
    if status is not None:
        sets.append("status=?"); args.append(status)
    if parent_id is not None:
        sets.append("parent_id=?"); args.append(parent_id)
    if not sets:
        return 0
    sets.append("updated_at=datetime('now','localtime')")
    args.append(domain_id)
    cur = c.execute("UPDATE domains SET %s WHERE id=?" % ", ".join(sets), args)
    return cur.rowcount


def delete_domain(c, domain_id):
    """删除工作域：域内有条目返回 -1（拒绝）；不存在返回 0；成功返回 1（子域 parent_id 置空）。"""
    n = c.execute("SELECT COUNT(*) FROM entries WHERE domain_id=?", (domain_id,)).fetchone()[0]
    if n > 0:
        return -1
    row = c.execute("SELECT id FROM domains WHERE id=?", (domain_id,)).fetchone()
    if not row:
        return 0
    c.execute("UPDATE domains SET parent_id=NULL WHERE parent_id=?", (domain_id,))
    c.execute("DELETE FROM domains WHERE id=?", (domain_id,))
    return 1


def move_entries(c, from_domain_id, to_domain_id):
    """把 from 域全部条目（含实体）迁到 to 域。返回迁移条目数；目标域不存在返回 -1。"""
    row = c.execute("SELECT id FROM domains WHERE id=?", (to_domain_id,)).fetchone()
    if not row:
        return -1
    n = c.execute("SELECT COUNT(*) FROM entries WHERE domain_id=?", (from_domain_id,)).fetchone()[0]
    c.execute("UPDATE entries SET domain_id=? WHERE domain_id=?", (to_domain_id, from_domain_id))
    c.execute("UPDATE entities SET domain_id=? WHERE domain_id=?", (to_domain_id, from_domain_id))
    return n
