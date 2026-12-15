# memory-core 开发指南

> 本地优先的智能记忆系统（替代 Mnemon）。语义检索 + 时间图 + 能量衰减 + 域隔离 + 热记忆层 + 治理自维护。
> 技术栈：Python 3.10 + FastAPI + SQLite + ONNX(embeddinggemma-300m) + 时间图。无 LLM 依赖。

## 1. 系统定位（三层结构）

| 层 | 存储 | 职责 |
|---|---|---|
| 热记忆层 | runtime_memory 表 | 用户画像 + 工作参考，每次会话全量注入，**不参与业务召回**（避免污染） |
| 业务知识层 | entries + entry_vectors | 语义检索的长期知识，按 domain 硬隔离 |
| 治理层 | 能量/梦境/重要度/可信度 | 自动维护记忆质量，自迭代 |

与 Mnemon 的对应关系：
| Mnemon | memory-core |
|---|---|
| Memory Space 多空间隔离 | domains 表 + parent_id 统称层级 + recall 硬过滤 |
| USER.md / MEMORY.md 热记忆 | runtime_memory 表（target=user / memory） |
| 技能自进化 | 无（本系统不做，交给 DSH skill 机制） |

## 2. 目录结构

```
memory-core/
├── main.py              路由壳（FastAPI 路由 + 21 写入/召回函数，970 行）
├── core/
│   ├── app.py           FastAPI 单例（6 行）
│   ├── models.py        Pydantic 模型（18 个）
│   ├── db.py            连库 + 常量 + 纯函数（能量/重要度/可信度）+ _resolve_domain_ids
│   ├── domains.py       域管理（create/update/delete/move）
│   ├── governance.py    79 个治理函数（最大模块，2329 行）
│   └── retriever.py     检索
├── embedding.py         向量化（embeddinggemma-300m ONNX，embed() -> L2 归一化向量）
├── temporal_graph.py    时间图（实体/关系）
├── dream.py             能量衰减「梦境」机制（ZOMBIE_ENERGY）
├── semantic_gate.py     语义门控
├── relation_extract.py  关系抽取
├── search.py            搜索
├── markdown_export.py   导出 markdown
├── three_d_export.py    导出 3D（cortex 大脑）
├── web_api.py           /v1/* 5 个端点
├── memory_mcp.py        stdio MCP 适配器（FastMCP，urllib 调 127.0.0.1:8765）
├── benchmark.py         检索基准自测（GET /benchmark）
├── init_db.py           读 schema_v2.sql 一键建表（幂等）
├── schema_v2.sql        权威建表脚本（20 张表）
├── start.bat / start.sh 启动脚本
├── migrations/          一次性迁移脚本（Mnemon 数据迁入的历史，不参与建表）
└── web/                 观测台（brain 大脑 3D + panel + chat-usage-view）
```

## 3. 依赖关系（单向，禁止反向 import）

```
main.py  →  core.governance  →  core.db  →  temporal_graph / dream
                ↓                ↓
           core.domains      embedding / relation_extract / semantic_gate / search
```

- **core/app.py 是 FastAPI 单例**，main.py 和 governance.py 都从它 import `app`，不要在别处新建 FastAPI 实例。
- 循环 import 是历史痛点：新增模块若需连库，统一走 `core.db` 的 `conn()`，不要在模块顶部 import main。

## 4. 核心数据模型（20 张表）

重点表：
| 表 | 作用 |
|---|---|
| entries | 知识条目（content/tag/status/energy/importance/confidence/domain_id） |
| entry_vectors | 向量索引（entry_id + vector blob） |
| domains | 域（name/description/parent_id，**父域=统称层级**） |
| entities / entity_links / relations | 时间图（实体 + 边 + 关系） |
| runtime_memory | 热记忆层（target CHECK IN (user,memory)） |
| messages | 消息日志（含 source='self-iteration-log' 迭代日志） |
| marks | 记忆纠错标记 |
| sync_state | 同步状态 |

## 5. 环境变量

| 变量 | 默认值 | 用途 |
|---|---|---|
| MEMORY_DATA_DIR | 包根/data/ | 数据目录（DB = DATA/memory.db） |
| EMBEDDING_MODEL_DIR | 包根/models/embeddinggemma-300m | 模型目录（tokenizer.json + onnx/model_quantized.onnx） |

## 6. 统一分发机制（接手必读）

**51 个治理端点不注册 HTTP 路由**（源码里是注释掉的 @app 装饰器），全部通过 4 个统一入口分发：

| 入口 | 分发维度 | 例子 |
|---|---|---|
| POST /recall | mode | answer / traverse / search / fuzzy / similar / related / related_queries |
| GET /graph（或 /recall 内 graph 视图） | view | concept / trace / causal_chain / stats / communities / entities / path / bridge 等 |
| GET /report（或 /recall 内 report 视图） | view | assess / quality / dream 等 |
| POST /memory | action | add / cluster / distill / summarize / consolidate / retag / reimportance / confidence / gc / build_graph 等 |

主要 REST 端点：`POST /memory`（写入+治理 action）、`POST /feedback`、`POST|GET /runtime`（热记忆）、`POST /recall`（检索）、`GET /marks/{type}/{id}`、`GET/POST/PUT/DELETE /domains`、`GET /benchmark`、`GET /status`、`/v1/*`（web_api）。

- `/graph` 和 `/benchmark` 是 **GET**（POST 报 Method Not Allowed）。
- 重建图索引用 `POST /memory {action:build_graph}` 或 `/maintain` 流水线，不是 /graph。

## 7. 数据流

**写入**：`POST /memory {action:add, content, tag}` → 规则式重要度(_importance) + 来源可信度(_confidence) → embed() 向量化 → 写 entries + entry_vectors → 写时去重(duplicate sim>0.90 则 void 新条目) → 自动 domain 分类。

**召回**：`POST /recall {query, mode, domain}` → embed(query) → entry_vectors 余弦 top-N → domain 硬过滤(_resolve_domain_ids 父域递归展开) → 图邻居补充 → 能量回能(RECALL_BOOST)。返回结构字段是 `entries`（非 results）：`{ok, messages, entries, documents, marks, graph_neighbors, ambiguity, answer, expanded_terms, intent, confidence_level, complementary}`。

**治理**：能量衰减(current_energy，DECAY_PER_DAY=0.9，按 importance 放缓) + 梦境(dream.py ZOMBIE_ENERGY 清理) + 维护(/maintain 流水线)。

## 8. 扩展点（怎么加功能）

**加一个新端点/治理函数**（推荐，避免在 970 行 main.py 里 splice）：
1. 在 `core/governance.py` 加函数（连库用 `core.db.conn()`）。
2. 在 `main.py` 或对应路由模块加一行 @app 路由，调用该函数。
3. `python -m py_compile` 校验 → 重启 → `GET /benchmark` + `GET /status` 回归。

**加一张表**：改 `schema_v2.sql`（权威脚本）+ `init_db.py` 幂等建表。

## 9. 开发流程（固定 5 步）

1. 改代码。
2. `python -m py_compile main.py core/*.py <改动文件>` 编译校验。
3. 重启服务：`netstat -ano | findstr :8765` 找 PID → `taskkill /F /PID <pid>` → `start.bat`（或 `.venv/Scripts/python.exe -m uvicorn main:app --port 8765`）。
4. 回归：`GET /benchmark`（recall@1/recall@5/MRR，目标 20/20 1.0）+ `GET /status`（health）。
5. 记迭代日志：`INSERT INTO messages(source='self-iteration-log', role='assistant', content=...)`。

## 10. 已知注意事项（坑）

- **行尾是 CRLF**（源码历史如此），Windows 下编辑保持一致。
- **中文输出 GBK 报错**：独立脚本开头加 `sys.stdout.reconfigure(encoding='utf-8')`。
- **venv 在 .venv**（非 venv）：本机开发用 `.venv/Scripts/python.exe`，发行包用系统 `python`。
- **embedding 模型需下载**（300MB，不入库）：`huggingface-cli download onnx-community/embeddinggemma-300m-ONNX --local-dir models/embeddinggemma-300m`。
- **conn() 只连库不建表**：建表走 `init_db.py`（或 `schema_v2.sql`）。
- **migrations/db.py 是坏脚本**（SCHEMA 指向不存在的 migrations/schema.sql），别用；建表只用 init_db.py。
- 服务日志出现 `ERROR` 要排查；验证标准是「零 ERROR + benchmark 20/20 + health healthy」。
