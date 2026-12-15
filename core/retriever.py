"""向量检索器抽象层。

当前实现：LinearRetriever（全量余弦扫描，O(N)），适合 <= 10 万向量。
预留扩展：HNSWRetriever——数据量超过阈值后，用 hnswlib/faiss 构建近似最近邻索引，
把 search() 内部替换为索引查询即可，调用方（recall/similar/related/entities_search）零改动。

统一接口：
    search(c, qv, entry_ids=None, exclude_id=None) -> dict[entry_id, sim]
    - c: sqlite3 连接（读 entry_vectors 表）
    - qv: 查询向量 np.ndarray(float32)
    - entry_ids: 仅在给定条目集合内检索（None=全量；空列表=返回空 dict）
    - exclude_id: 排除某条目（条目自身相似度场景）
"""
import numpy as np
from embedding import cosine


def search(c, qv, entry_ids=None, exclude_id=None):
    """LinearRetriever：全量余弦扫描，返回 {entry_id: sim}。

    HNSW 预留：未来数据量大时，将此函数内部实现替换为 HNSWIndex.search，
    保持签名不变，调用方无需改动。
    """
    sql = "SELECT entry_id, vector FROM entry_vectors"
    conds = []
    params = []
    if entry_ids is not None:
        if not entry_ids:
            return {}
        conds.append("entry_id IN (%s)" % ",".join("?" * len(entry_ids)))
        params.extend(entry_ids)
    if exclude_id is not None:
        conds.append("entry_id != ?")
        params.append(exclude_id)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    out = {}
    for eid, blob in c.execute(sql, params).fetchall():
        out[eid] = float(cosine(qv, np.frombuffer(blob, dtype=np.float32)))
    return out


class HNSWIndex:
    """近似最近邻索引（预留，暂未启用）。

    接入点：数据量超过 LINEAR_SCALE 阈值后，在 reindex/build_index 时构建索引，
    search() 改为索引 knn_query。依赖 hnswlib（可 pip 安装）或 faiss。
    接口契约：build(items) / add(entry_id, vector) / search(qv, k)。
    """
    LINEAR_SCALE = 100_000  # 向量数超过此值时建议切 HNSW

    def __init__(self, space="cosine"):
        self.space = space
        self._idx = None

    def build(self, items):
        """items: iterable[(entry_id, np.ndarray)]。构建索引（TODO：接入 hnswlib/faiss）。"""
        raise NotImplementedError("HNSW 预留：数据量超过阈值后接入 hnswlib/faiss")

    def search(self, qv, k=10):
        """近似检索 top-k（TODO：接入索引实现）。"""
        raise NotImplementedError("HNSW 预留")
