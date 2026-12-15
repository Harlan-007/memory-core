# memory-core

为工作而生的本地记忆服务：把散落的「原话 / 判断 / 规则 / 决策」沉淀成可检索、可衰减、可治理的共享记忆，供 AI 智能体（DSH / WorkBuddy / 任何 HTTP 客户端）跨会话复用。

## 特性

- **本地运行，数据不外发**：ONNX 嵌入模型本地推理，不调云端 API、不按 token 计费
- **三层记忆**：L0 原话档案（只增不改）→ L1 条目判断（可改留痕）→ 治理层（梦/维护/纠错/合并/冷点衰减）
- **工作域一等公民**：自动分类 / 自动发现 / 统称层级（父域覆盖子域）/ 硬隔离召回
- **runtime 热记忆层**：会话开头全量注入的用户画像 + 工作参考，与业务知识硬隔离，互不污染
- **混合检索**：向量（L2 归一化余弦）+ BM25 + 语义门控 + 实体时序图谱
- **网页观测台**：大脑 3D 可视化 + 记忆面板

## 快速开始

### 1. 安装依赖（Python 3.10+）

    pip install -r requirements.txt

### 2. 下载嵌入模型（约 300MB，只需一次）

    pip install -U "huggingface_hub[cli]"
    huggingface-cli download onnx-community/embeddinggemma-300m-ONNX --local-dir models/embeddinggemma-300m

下载到其它位置时，把环境变量 EMBEDDING_MODEL_DIR 指向该目录（需含 tokenizer.json 和 onnx/model_quantized.onnx）。

### 3. 初始化数据库

    python init_db.py

### 4. 启动服务

Windows 双击 start.bat；Linux/macOS 运行 bash start.sh；或手动：

    python -m uvicorn main:app --host 127.0.0.1 --port 8765

打开 http://127.0.0.1:8765/docs 查看完整 API，http://127.0.0.1:8765 进入网页观测台。

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| MEMORY_DATA_DIR | ./data | 数据库目录（memory.db 所在） |
| EMBEDDING_MODEL_DIR | ./models/embeddinggemma-300m | ONNX 模型目录 |
| MEMORY_TOKEN | 空 | 设置后所有读写需 Bearer token / X-API-Token / ?token= |
| MEMORY_MAINTAIN_INTERVAL | 21600 | 后台维护间隔（秒） |

## 核心 API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /status | 服务状态（条数/实体/关系/查询数） |
| GET | /health | 健康检查 |
| POST | /memory | 统一写入/治理：action=add/update/void/build_graph/cluster/distill/summarize/consolidate/retag/reimportance/confidence/gc 等 |
| POST | /recall | 统一召回：mode=answer/traverse/search/fuzzy/similar/related/related_queries |
| POST | /feedback | 反馈纠错 |
| GET | /domains | 列出工作域；POST/PUT/DELETE 管理域 |
| POST | /runtime | 热记忆增删改（add/replace/remove/list） |
| GET | /runtime | 热记忆全量注入（user + memory 两组） |
| GET | /benchmark | 检索基准自测 |
| GET | /graph | 时序图谱视图 |

写入示例：

    curl -X POST http://127.0.0.1:8765/memory -H "Content-Type: application/json" -d '{"action":"add","content":"验收必须核对见证取样三条件","tag":"质量部-见证取样","status":"final"}'

召回示例：

    curl -X POST http://127.0.0.1:8765/recall -H "Content-Type: application/json" -d '{"query":"见证取样怎么判定","mode":"answer","domain":"质量部"}'

## 目录结构

    memory-core/
    ├── main.py               # FastAPI 路由壳 + 写入/召回
    ├── core/                 # 核心层
    │   ├── app.py            # FastAPI 单例
    │   ├── db.py             # 连库 + 常量 + 纯函数
    │   ├── domains.py        # 工作域自动分类/发现/层级
    │   ├── governance.py     # 治理层（报告/图/维护/同步/备份）
    │   ├── models.py         # Pydantic 模型
    │   └── retriever.py      # 检索器
    ├── embedding.py          # ONNX 向量嵌入
    ├── search.py             # BM25
    ├── semantic_gate.py      # 实体抽取 + 语义门控
    ├── temporal_graph.py     # 时序图谱
    ├── dream.py              # 梦（夜间合并/清洗）
    ├── benchmark.py          # 检索基准
    ├── web_api.py            # 网页观测台 API
    ├── memory_mcp.py         # MCP 适配器（stdio）
    ├── schema_v2.sql         # 建表脚本（含 runtime 热记忆层）
    ├── init_db.py            # 一键初始化数据库
    ├── start.bat / start.sh  # 启动脚本
    └── web/                  # 网页观测台前端

## MCP 接入（可选）

先 pip install fastmcp，然后以 stdio 方式把 memory_mcp.py 挂到支持 MCP 的客户端：

    python memory_mcp.py

环境变量 MEMORY_BASE 指向中心服务（默认 http://127.0.0.1:8765），MEMORY_TOKEN 与服务端保持一致即可跨设备复用同一份记忆。
