# memory_mcp.py — memory-core 的 MCP 适配器（stdio）
# 把独立服务 memory-core(HTTP:8765) 暴露成 DSH 可调用的 MCP 工具
# M4 接口收敛：72 工具 → 11 核心工具（统一 mode/view/action 参数替代散端点）
import json, urllib.request, urllib.parse, os
from fastmcp import FastMCP

BASE = os.environ.get("MEMORY_BASE", "http://127.0.0.1:8765")  # 跨软件：其他客户端指向中心服务 IP:端口
TOKEN = os.environ.get("MEMORY_TOKEN", "")  # 跨软件鉴权：与中心服务 MEMORY_TOKEN 一致
mcp = FastMCP("memory-core", instructions="独立记忆系统 memory-core 的 MCP 入口。11 个核心工具：memory(统一写入/管理17动作)、recall(统一召回8模式)、facts(规则/事实清单)、graph(统一图15视图)、report(统一报告22视图)、maintain(一键维护)、timeline(时间线)、domains(工作域)、feedback(统一反馈4动作)、documents(文档摄取)、data(导出/备份/恢复)。")

def _auth_headers():
    return {"Authorization": "Bearer " + TOKEN} if TOKEN else {}

def _post(path, payload):
    h = {"Content-Type": "application/json"}
    h.update(_auth_headers())
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode(), headers=h)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())

def _get(path):
    req = urllib.request.Request(BASE + path, headers=_auth_headers())
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())

def _delete(path):
    req = urllib.request.Request(BASE + path, method="DELETE", headers=_auth_headers())
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

# ---- 1. memory：统一写入/管理 ----
@mcp.tool()
def memory(action: str = "add", content: str = "", tag: str = "", status: str = "draft", entry_id: int = 0, dry_run: bool = False, min_sim: float = 0.75, min_size: int = 2, finalize: bool = True, limit: int = 20, sim_threshold: float = 0.85, merge_threshold: float = 0.65, role: str = "manual", source: str = "manual") -> dict:
    """统一写入/管理。action 取值：add=新增记忆条目(自动工作域分类)|finalize=定稿|void=作废|delete=删除|import=Markdown批量导入|reindex=重建向量索引|retag=重新打标签|summarize=主题摘要|reimportance=重算重要度|confidence=重算可信度|consolidate=草稿整合|cluster=主题聚类|distill=语义蒸馏|gc=僵尸归档|remember=记一条原话|extract=从原话提取条目|build_graph=重建实体图谱|history=查条目版本历史(entry_id)|update=修改条目内容写新版本留痕(entry_id+content)。content=内容,tag=标签,status=draft/final,entry_id=目标条目。add/remember 默认落地；批量维护动作(gc/retag/summarize/reimportance/confidence/consolidate/distill)建议先传 dry_run=True 预览再落地。"""
    return _post("/memory", {"action": action, "content": content, "tag": tag, "status": status, "entry_id": entry_id, "dry_run": dry_run, "min_sim": min_sim, "min_size": min_size, "finalize": finalize, "limit": limit, "sim_threshold": sim_threshold, "merge_threshold": merge_threshold, "role": role, "source": source, "preview": dry_run})

# ---- 2. recall：统一召回 ----
@mcp.tool()
def recall(mode: str = "recall", query: str = "", entry_id: int = 0, limit: int = 0, max_dist: int = 1, hops: int = 2, domain: str = "all") -> dict:
    """统一召回（检索）。mode 取值：recall=语义+BM25融合召回(默认,推荐)|search=精确全文搜索|fuzzy=编辑距离容错检索|answer=结构化问答(直接答案+依据+证据)|similar=找与某条目语义相似的条目|related=找相关记忆(共享实体+语义)|related_queries=相关查询推荐|traverse=多跳探索。query=查询词,entry_id=条目id(相似/相关用),domain=工作域(默认all全部,传域名字符串则硬隔离)。"""
    return _post("/recall", {"mode": mode, "query": query, "entry_id": entry_id, "limit": limit, "max_dist": max_dist, "hops": hops, "domain": domain})

# ---- 3. facts：规则/事实清单 ----
@mcp.tool()
def facts(type: str = "", tag: str = "", limit: int = 50, domain: str = "") -> dict:
    """规则/事实清单：按类型和 tag 列出系统记住的条目。type=rule(规则)/method(方法)/decision(决策)/fact(事实),tag=主题标签,domain=工作域。返回 type_distribution 类型分布 + facts 条目列表。"""
    q = []
    if type: q.append("type=" + urllib.parse.quote(type))
    if tag: q.append("tag=" + urllib.parse.quote(tag))
    if limit != 50: q.append("limit=" + str(limit))
    if domain: q.append("domain=" + urllib.parse.quote(domain))
    return _get("/facts" + ("?" + "&".join(q) if q else ""))

# ---- 4. graph：统一图 ----
@mcp.tool()
def graph(view: str = "graph", name: str = "", q: str = "", a: str = "", b: str = "", entity: str = "", rel: str = "", max_depth: int = 0, min_size: int = 0, domain: str = "", entry_id: int = 0, limit: int = 0) -> dict:
    """统一图（知识图谱）。view 取值：graph=实体出处关系图|entities=实体列表(含PageRank中心度/bridge跨域度)|communities=实体社区(含核心+摘要)|search=实体检索|concept=概念全景卡片(name=概念名)|timeline=实体时间线(entity=实体名)|entity_graph=实体共现图|conflicts=潜在矛盾|relations=关系三元组列表|bridge=共享条目|path=多跳最短路径(a,b=两端实体)|stats=图谱统计|core=核心记忆块|trace=规范追溯链(entry_id)|causal_chain=因果链(entity=起点实体,max_depth=深度)。"""
    params = {"view": view, "name": name, "q": q, "a": a, "b": b, "entity": entity, "rel": rel, "max_depth": max_depth, "min_size": min_size, "domain": domain, "entry_id": entry_id, "limit": limit}
    return _get("/graph?" + urllib.parse.urlencode(params))

# ---- 5. report：统一报告 ----
@mcp.tool()
def report(view: str = "report", q: str = "", entry_id: int = 0, days: int = 0, forget_horizon: int = 0, horizon: int = 0, n: int = 0, limit: int = 0) -> dict:
    """统一报告（治理/诊断）。view 取值：report=完整体检报告|assess=系统自评|quality=记忆质量审计|compare=记忆对比|insight=记忆周报(days=天数)|diff=记忆演化|drift=记忆漂移|changelog=变更日志|gaps=缺口|queries=查询统计|maintains=维护历史|suggest=可操作建议|dream=做梦报告|review=复习调度|forget=遗忘预测(horizon=天数)|embed=嵌入质量诊断|lineage=来源链|lifecycle=生命周期|energy=能量曲线|status=库状态|benchmark=检索基准|health=健康评分。"""
    params = {"view": view, "q": q, "entry_id": entry_id, "days": days, "forget_horizon": forget_horizon, "horizon": horizon, "n": n, "limit": limit}
    return _get("/report?" + urllib.parse.urlencode(params))

# ---- 6. maintain：一键维护 ----
@mcp.tool()
def maintain(dry_run: bool = True, extract_limit: int = 20, sim_threshold: float = 0.85, merge_threshold: float = 0.65) -> dict:
    """一键维护流水线：extract→retag→consolidate→reimportance→merge→gc→summarize→build→benchmark。dry_run=True 只预览不落地。"""
    return _post("/maintain", {"dry_run": dry_run, "extract_limit": extract_limit, "sim_threshold": sim_threshold, "merge_threshold": merge_threshold})

# ---- 7. timeline：时间线 ----
@mcp.tool()
def timeline(domain: str = "", limit: int = 50) -> dict:
    """时间线浏览：按时间列出条目（默认排除 summary 聚合层）。domain=工作域过滤。"""
    q = []
    if domain: q.append("domain=" + urllib.parse.quote(domain))
    if limit != 50: q.append("limit=" + str(limit))
    return _get("/timeline" + ("?" + "&".join(q) if q else ""))

# ---- 8. domains：工作域 ----
@mcp.tool()
def domains() -> dict:
    """工作域列表：所有业务域（含条目数、状态 active/new、父域 parent_id 统称层级）。"""
    return _get("/domains")

# ---- 9. feedback：统一反馈 ----
@mcp.tool()
def feedback(action: str = "mark", target_type: str = "", target_id: int = 0, mark_type: str = "", reason: str = "", correction: str = "", mark_id: int = 0, entry_id: int = 0, dry_run: bool = True, apply_action: str = "merge") -> dict:
    """统一反馈（纠错/复习）。action 取值：mark=打纠错标记(target_type=entry/message/document,target_id,mark_type=wrong/outdated/uncertain/confirmed,reason,correction)|delete_mark=撤销标记(mark_id)|review=复习确认(entry_id,能量回能+巩固)|dream_apply=执行做梦结论(apply_action=merge/zombie/all,dry_run=True只预览)。"""
    return _post("/feedback", {"action": action, "target_type": target_type, "target_id": target_id, "mark_type": mark_type, "reason": reason, "correction": correction, "mark_id": mark_id, "entry_id": entry_id, "dry_run": dry_run, "apply_action": apply_action})

# ---- 10. documents：文档 ----
@mcp.tool()
def documents(action: str = "list", title: str = "", content: str = "", file_path: str = "", source: str = "manual", sim_threshold: float = 0.85, merge_threshold: float = 0.65, limit: int = 20) -> dict:
    """统一文档。action 取值：list=文档列表|ingest=摄取文档为条目(docx/pdf/xlsx/pptx/txt 走 file_path,纯文本走 content+title)|extract=从原话自动提取条目(sim_threshold=去重阈值,merge_threshold=合并阈值)。"""
    if action == "list":
        return _get("/documents")
    if action == "ingest":
        return _post("/documents/ingest", {"title": title, "content": content, "file_path": file_path, "source": source})
    if action == "extract":
        return _post("/extract", {"sim_threshold": sim_threshold, "merge_threshold": merge_threshold, "limit": limit})
    return {"ok": False, "error": "未知 action: " + action}

# ---- 11. data：数据导出/备份/恢复 ----
@mcp.tool()
def data(action: str = "export", tag: str = "", limit: int = 200, payload: dict = {}) -> dict:
    """统一数据。action 取值：export=导出Markdown知识库(tag=主题过滤)|backup=全量JSON备份|restore=备份恢复(payload=备份数据dict)。"""
    if action == "export":
        q = f"/export?limit={limit}"
        if tag:
            q += f"&tag={urllib.parse.quote(tag)}"
        return _get(q)
    if action == "backup":
        return _get("/backup")
    if action == "restore":
        return _post("/restore", payload)
    return {"ok": False, "error": "未知 action: " + action}

# ---- 12. sync：跨设备同步 ----
@mcp.tool()
def sync(action: str = "state", since: str = "", changes: dict = {}, source: str = "") -> dict:
    """跨设备同步。action 取值：state=查看同步状态(revision/last_sync)|pull=增量拉取(since=ISO时间戳,空=全量)|merge=增量回放(changes=pull返回的changes dict,source=来源标识)。"""
    if action == "state":
        return _get("/sync/state")
    if action == "pull":
        return _get("/sync" + ("?since=" + urllib.parse.quote(since) if since else ""))
    if action == "merge":
        return _post("/sync", {"changes": changes, "source": source})
    return {"ok": False, "error": "未知 action: " + action}


# ---- 13. config：连接配置 ----
@mcp.tool()
def config() -> dict:
    """连接配置：展示本 MCP 连接的中心服务地址与鉴权状态（BASE 来自 MEMORY_BASE，token 来自 MEMORY_TOKEN）。"""
    return {"ok": True, "base": BASE, "token_set": bool(TOKEN), "note": "配置方法：环境变量 MEMORY_BASE=中心服务地址 MEMORY_TOKEN=共享token"}
# ---- 14. runtime：热记忆 ----
@mcp.tool()
def runtime(action: str = "list", target: str = "user", content: str = "", old_text: str = "", importance: str = "normal") -> dict:
    """热记忆（贴身记忆，会话开头全量注入，不参与业务召回）。action 取值：list=列出全部(user+memory两组)|add=新增(target=user用户画像/memory工作参考,content=内容,importance=critical/normal/low)|replace=修正(target+old_text全文或唯一子串匹配,content=新内容)|remove=删除(target+old_text)。与业务记忆(recall)硬隔离，存这里不会被业务检索污染。"""
    return _post("/runtime", {"action": action, "target": target, "content": content, "old_text": old_text, "importance": importance})
