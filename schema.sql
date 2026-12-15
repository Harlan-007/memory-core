-- memory-core v1: L0 原话档案 + L1 条目判断（最小闭环）
-- 设计原则：L0 append-only 不可改；L1 可改留痕（entry_revisions 存每次改动）

-- ===== L0 原话档案（只增不改）=====
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT NOT NULL,                    -- 原话全文
  role TEXT,                                -- user / assistant / tool / manual
  source TEXT,                              -- 来源：会话ID / 工具名 / 手动录入
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  energy REAL NOT NULL DEFAULT 1.0          -- 衰减能量（抄忆核大脑，后置使用）
);

-- 派生文档（从原话抽出的草稿，作废不删，留痕）
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft',     -- draft / void
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  voided_at TEXT
);

-- 出处链：派生 ← 原话
CREATE TABLE IF NOT EXISTS document_sources (
  document_id INTEGER NOT NULL REFERENCES documents(id),
  message_id INTEGER NOT NULL REFERENCES messages(id),
  PRIMARY KEY (document_id, message_id)
);

-- 派生链：派生 ← 派生
CREATE TABLE IF NOT EXISTS document_dependencies (
  document_id INTEGER NOT NULL,
  depends_on_id INTEGER NOT NULL,
  PRIMARY KEY (document_id, depends_on_id)
);

-- ===== L1 条目判断（可改留痕）=====
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT NOT NULL,
  tag TEXT NOT NULL DEFAULT '',              -- 工作域标签（质量部/EchoMusic/TVBox/科技部/技术部）
  status TEXT NOT NULL DEFAULT 'draft',     -- draft / final / void
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  energy REAL NOT NULL DEFAULT 1.0,          -- 记忆能量（衰减：0.9/天）
  last_access TEXT,                           -- 最近召回回能时间
  importance REAL NOT NULL DEFAULT 0.5,      -- 重要度（0.1-1.0，衰减速率调节）
  stability INTEGER NOT NULL DEFAULT 0       -- 稳定度（被回忆次数，spaced repetition）
  confidence REAL NOT NULL DEFAULT 0.8       -- 可信度（来源加权：manual/verify>doc>extract>无来源）
);

-- 条目 ← 出处（指回原话或派生）
CREATE TABLE IF NOT EXISTS entry_sources (
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  message_id INTEGER,                       -- 指回原话
  document_id INTEGER,                      -- 或指回派生
  PRIMARY KEY (entry_id, message_id, document_id)
);

-- 条目修改历史（每次改动留痕）
CREATE TABLE IF NOT EXISTS entry_revisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  version INTEGER NOT NULL,
  content TEXT NOT NULL,
  changed_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);
CREATE INDEX IF NOT EXISTS idx_entries_status ON entries(status);
CREATE INDEX IF NOT EXISTS idx_entries_tag ON entries(tag);
CREATE INDEX IF NOT EXISTS idx_revisions_entry ON entry_revisions(entry_id);

-- ===== 纠错标记 marks：记忆不删，可标「错/过时/存疑/已确认」=====
CREATE TABLE IF NOT EXISTS marks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  target_type TEXT NOT NULL CHECK (target_type IN ('entry','message','document')),
  target_id INTEGER NOT NULL,
  mark_type TEXT NOT NULL CHECK (mark_type IN ('wrong','outdated','uncertain','confirmed')),
  reason TEXT,                    -- 为什么这么标（叙事，可检索）
  correction TEXT,                -- 正确的是什么
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_marks_target ON marks(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_marks_type ON marks(mark_type);

-- ===== 向量索引（embeddinggemma-300m 768 维 float32，L2 归一化，余弦检索）=====
CREATE TABLE IF NOT EXISTS entry_vectors (
  entry_id INTEGER PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE,
  vector BLOB NOT NULL,
  dim INTEGER NOT NULL DEFAULT 768,
  indexed_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ===== 原话向量索引（分层检索：原话层也能语义召回，MemGPT 档案记忆基础）=====
CREATE TABLE IF NOT EXISTS message_vectors (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
  vector BLOB NOT NULL,
  dim INTEGER NOT NULL DEFAULT 768,
  indexed_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ===== 文档向量索引（文档层也能语义召回，文档是 chunk 的母体）=====
CREATE TABLE IF NOT EXISTS document_vectors (
  document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  vector BLOB NOT NULL,
  dim INTEGER NOT NULL DEFAULT 768,
  indexed_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ===== 时序图谱（graphiti 双时态边的简化版：实体索引 + 共现边 + 出现时间线）=====
CREATE TABLE IF NOT EXISTS entities (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,       -- 实体名（止浆带/续播桶/钢筋/炉号…）
  class TEXT,                      -- 实体类（material/struct/component…）
  first_seen TEXT,                 -- 首次出现时间
  last_seen TEXT                   -- 最近出现时间
);
CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);

CREATE TABLE IF NOT EXISTS entity_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER NOT NULL REFERENCES entities(id),
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  seen_at TEXT,                    -- 该实体在这条条目出现的时间（条目 updated_at）
  invalid_at TEXT                  -- 关系失效时间（graphiti 双时态边）：条目 void/标错时置 now，NULL=有效
);
CREATE INDEX IF NOT EXISTS idx_el_entity ON entity_links(entity_id);
CREATE INDEX IF NOT EXISTS idx_el_entry ON entity_links(entry_id);


CREATE TABLE IF NOT EXISTS queries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  query TEXT NOT NULL,
  top1_id INTEGER,
  confidence TEXT,
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS maintains (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT,                   -- 维护报告摘要 JSON（12 步结果）
  created_at TEXT
);
-- ===== runtime 热记忆层：会话开头全量注入的贴身记忆（user=用户画像 / memory=工作参考）=====
-- 独立于业务知识层（entries），不参与业务召回——硬隔离，避免用户偏好污染业务检索
CREATE TABLE IF NOT EXISTS runtime_memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  target TEXT NOT NULL CHECK (target IN ('user','memory')),
  content TEXT NOT NULL,
  importance TEXT NOT NULL DEFAULT 'normal',   -- critical/normal/low
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_runtime_target ON runtime_memory(target);
