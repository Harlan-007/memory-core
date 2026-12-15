# -*- coding: utf-8 -*-
"""memory-core Pydantic 数据契约（从 main.py 机械切分）"""
from pydantic import BaseModel

class Remember(BaseModel):
    content: str
    role: str = "manual"
    source: str = "manual"


class Recall(BaseModel):
    query: str
    limit: int = 5
    from_date: str = ""   # 时间旅行检索起点 YYYY-MM-DD（可选）
    to_date: str = ""     # 终点 YYYY-MM-DD（可选）
    sem_weight: float = 0.0   # 语义权重覆盖（0=用意图自动 0.55-0.68，>0 覆盖语义权重，BM25=1-语义）
    domain: str = "all"   # 工作域过滤：all=全库 / 域名 / 域id（硬隔离）


class RecallUnified(BaseModel):
    """统一召回请求：mode 分发到 8 种检索模式（M4 接口收敛）"""
    mode: str = "recall"     # recall|search|fuzzy|answer|similar|related|related_queries|traverse
    query: str = ""          # recall/search/fuzzy/answer/related_queries/traverse 用
    entry_id: int = 0        # similar/related 用
    limit: int = 0           # 0=各模式默认
    max_dist: int = 1        # fuzzy 用
    hops: int = 2            # traverse 用
    from_date: str = ""      # recall 用
    to_date: str = ""        # recall 用
    sem_weight: float = 0.0  # recall 用
    domain: str = "all"      # recall 域过滤


class MemoryAction(BaseModel):
    """统一写入/管理请求：action 分发（M4 接口收敛）"""
    action: str = "add"          # add|finalize|void|delete|import|reindex|retag|summarize|reimportance|confidence|consolidate|cluster|distill|gc
    content: str = ""            # add/import 用
    tag: str = ""                # add 用
    status: str = "draft"        # add 用
    message_ids: list[int] = []  # add 用
    entry_id: int = 0            # finalize/void/delete 用
    dry_run: bool = True         # gc/retag/summarize/reimportance/confidence/consolidate/distill 用
    min_sim: float = 0.75        # cluster/distill 用
    min_size: int = 2            # cluster 用
    min_len: int = 20            # consolidate 用
    max_len: int = 2000          # consolidate 用
    min_group: int = 3           # summarize 用
    max_themes: int = 5          # summarize 用
    finalize: bool = True        # import 用
    role: str = "manual"        # remember 用
    source: str = "manual"      # remember 用
    sim_threshold: float = 0.85  # extract 用
    merge_threshold: float = 0.65  # extract 用
    limit: int = 0               # extract 用（0=默认20）
    reason: str = "manual edit"  # update 用
    preview: bool = False       # add 用（默认落地，preview=true 只预览分类不落地）


class FeedbackAction(BaseModel):
    """统一反馈请求：action 分发（M4 接口收敛）"""
    action: str = "mark"         # mark|delete_mark|review
    target_type: str = ""        # mark 用
    target_id: int = 0           # mark 用
    mark_type: str = ""          # mark 用
    reason: str = ""             # mark 用
    correction: str = ""         # mark 用
    mark_id: int = 0             # delete_mark 用
    entry_id: int = 0            # review 用
    dry_run: bool = True         # dream_apply 用
    apply_action: str = "merge"  # dream_apply 用（merge/zombie/all）


class EntryIn(BaseModel):
    content: str
    tag: str = ""
    status: str = "draft"
    message_ids: list[int] = []


class MarkIn(BaseModel):
    target_type: str
    target_id: int
    mark_type: str
    reason: str = ""
    correction: str = ""


class ExtractIn(BaseModel):
    limit: int = 20
    sim_threshold: float = 0.85
    merge_threshold: float = 0.65


class DocIn(BaseModel):
    title: str = ""
    content: str = ""
    file_path: str = ""
    source: str = "manual"
    chunk_size: int = 500


class ImportIn(BaseModel):
    content: str = ""            # Markdown 文本（/export 格式）
    finalize: bool = True        # True=导入即 final，False=导入为 draft


class DreamApplyIn(BaseModel):
    action: str = "merge"   # merge / zombie / all
    dry_run: bool = True



class EntryPatch(BaseModel):
    content: str
    reason: str = "manual edit"


class GCIn(BaseModel):
    dry_run: bool = True



class SyncIn(BaseModel):
    """跨设备同步合并请求：changes 为四张业务表的完整行增量（主设备 GET /sync 导出的原样回放）"""
    changes: dict = {}
    source: str = ""



class ConsolidateIn(BaseModel):
    dry_run: bool = True
    min_len: int = 20
    max_len: int = 2000



class RetagIn(BaseModel):
    dry_run: bool = True



class SummarizeIn(BaseModel):
    min_group: int = 3
    max_themes: int = 5
    dry_run: bool = True



class MaintainIn(BaseModel):
    dry_run: bool = True
    extract_limit: int = 20
    sim_threshold: float = 0.85
    merge_threshold: float = 0.65


class RuntimeAction(BaseModel):
    """runtime 热记忆请求：action 分发（user=用户画像 / memory=工作参考，独立层不参与业务召回）"""
    action: str = "list"        # add|replace|remove|list
    target: str = "user"        # user|memory
    content: str = ""           # add/replace 用
    old_text: str = ""          # replace/remove 用（全文或唯一子串）
    importance: str = ""         # critical/normal/low（空=未传；add 空→normal，replace 空→保留原值）


class DomainCreate(BaseModel):
    """创建工作域请求"""
    name: str
    description: str = ""
    parent_id: int = None


class DomainUpdate(BaseModel):
    """更新工作域请求（字段为 None 表示不更新）"""
    name: str = None
    description: str = None
    status: str = None
    parent_id: int = None


class DomainMove(BaseModel):
    """条目迁移请求"""
    to_domain_id: int
