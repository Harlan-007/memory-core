-- memory-core v2: 为工作而生的共享记忆服务
-- v2 核心：工作域(domains)一等公民 —— 自动分类/自动发现/统称层级/硬隔离
-- 保留 v1 全部表（检索算法依赖），新增域字段与同步状态

-- ===== 工作域（一等公民）=====
CREATE TABLE IF NOT EXISTS domains (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,               -- 工作域名（科技部/技术部/DIY编程/质量部/TVBox/EchoMusic…）
  parent_id INTEGER REFERENCES domains(id),-- 统称层级：DIY编程 ← TVBox/EchoMusic（NULL=顶层域）
  centroid BLOB,                           -- 域代表向量（768维 float32，自动分类依据，增量更新）
  description TEXT,                        -- 域说明（自动生成）
  status TEXT NOT NULL DEFAULT 'active',   -- active / new / archived
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_domains_name ON domains(name);
CREATE INDEX IF NOT EXISTS idx_domains_parent ON domains(parent_id);

-- ===== L0 原话档案（只增不改）=====
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT NOT NULL,
  role TEXT,
  source TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  energy REAL NOT NULL DEFAULT 1.0
);

CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  voided_at TEXT
);

CREATE TABLE IF NOT EXISTS document_sources (
  document_id INTEGER NOT NULL REFERENCES documents(id),
  message_id INTEGER NOT NULL REFERENCES messages(id),
  PRIMARY KEY (document_id, message_id)
);

CREATE TABLE IF NOT EXISTS document_dependencies (
  document_id INTEGER NOT NULL,
  depends_on_id INTEGER NOT NULL,
  PRIMARY KEY (document_id, depends_on_id)
);

-- ===== L1 条目判断（可改留痕）=====
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT NOT NULL,
  tag TEXT NOT NULL DEFAULT '',             -- 保留：细粒度标签（域内子标签），兼容旧数据
  domain_id INTEGER REFERENCES domains(id), -- v2：归属唯一工作域
  status TEXT NOT NULL DEFAULT 'draft',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  energy REAL NOT NULL DEFAULT 1.0,
  last_access TEXT,
  importance REAL NOT NULL DEFAULT 0.5,
  stability INTEGER NOT NULL DEFAULT 0,
  confidence REAL NOT NULL DEFAULT 0.8
);
CREATE INDEX IF NOT EXISTS idx_entries_domain ON entries(domain_id);

CREATE TABLE IF NOT EXISTS entry_sources (
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  message_id INTEGER,
  document_id INTEGER,
  PRIMARY KEY (entry_id, message_id, document_id)
);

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

CREATE TABLE IF NOT EXISTS marks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  target_type TEXT NOT NULL CHECK (target_type IN ('entry','message','document')),
  target_id INTEGER NOT NULL,
  mark_type TEXT NOT NULL CHECK (mark_type IN ('wrong','outdated','uncertain','confirmed')),
  reason TEXT,
  correction TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_marks_target ON marks(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_marks_type ON marks(mark_type);

-- ===== 向量索引 =====
CREATE TABLE IF NOT EXISTS entry_vectors (
  entry_id INTEGER PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE,
  vector BLOB NOT NULL,
  dim INTEGER NOT NULL DEFAULT 768,
  indexed_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS message_vectors (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
  vector BLOB NOT NULL,
  dim INTEGER NOT NULL DEFAULT 768,
  indexed_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS document_vectors (
  document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  vector BLOB NOT NULL,
  dim INTEGER NOT NULL DEFAULT 768,
  indexed_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ===== 时序图谱（实体索引 + 共现边）=====
CREATE TABLE IF NOT EXISTS entities (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  class TEXT,
  domain_id INTEGER REFERENCES domains(id), -- v2：域内实体归属；NULL=跨域桥实体
  first_seen TEXT,
  last_seen TEXT
);
CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);
CREATE INDEX IF NOT EXISTS idx_entities_domain ON entities(domain_id);

CREATE TABLE IF NOT EXISTS entity_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_id INTEGER NOT NULL REFERENCES entities(id),
  entry_id INTEGER NOT NULL REFERENCES entries(id),
  seen_at TEXT,
  invalid_at TEXT,
  cross_domain INTEGER NOT NULL DEFAULT 0  -- v2：1=跨域边（作为桥）
);
CREATE INDEX IF NOT EXISTS idx_el_entity ON entity_links(entity_id);
CREATE INDEX IF NOT EXISTS idx_el_entry ON entity_links(entry_id);
-- cross_domain 列未实现，暂不建 idx_el_cross

CREATE TABLE IF NOT EXISTS relations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  head TEXT NOT NULL,
  rel TEXT NOT NULL,
  tail TEXT NOT NULL,
  entry_id INTEGER,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_relations_head ON relations(head);

CREATE TABLE IF NOT EXISTS queries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  query TEXT NOT NULL,
  top1_id INTEGER,
  confidence TEXT,
  domain_id INTEGER,                        -- v2：查询所属工作域
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS maintains (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT,
  created_at TEXT
);

-- ===== v2 同步状态（跨设备跨软件）=====
CREATE TABLE IF NOT EXISTS sync_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),   -- 单行
  last_sync TEXT,                          -- 上次同步时间
  last_export TEXT,                        -- 上次全量快照
  revision INTEGER NOT NULL DEFAULT 0,     -- 单调递增的变更版本号（跨设备冲突检测）
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ===== v2 工作域/图/查询 高频索引（M6 性能补全）=====
CREATE INDEX IF NOT EXISTS idx_entries_domain_status ON entries(domain_id, status);
CREATE INDEX IF NOT EXISTS idx_el_invalid ON entity_links(invalid_at);
CREATE INDEX IF NOT EXISTS idx_queries_top1 ON queries(top1_id);
CREATE INDEX IF NOT EXISTS idx_entry_sources_message ON entry_sources(message_id);

-- ===== runtime 热记忆层：会话开头全量注入的贴身记忆（user=用户画像 / memory=工作参考）=====
-- 独立于业务知识层（entries），不参与业务召回——硬隔离，避免用户偏好污染业务检索
CREATE TABLE IF NOT EXISTS runtime_memory (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  target TEXT NOT NULL CHECK (target IN ('user','memory')),
  content TEXT NOT NULL,
  importance TEXT NOT NULL DEFAULT 'normal',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_runtime_target ON runtime_memory(target);
