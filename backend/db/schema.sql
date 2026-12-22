-- =====================================================================
-- 校园消息检索 · 数据库结构
-- =====================================================================
-- 设计要点见 DESIGN.md 第 6 章。此处只记录实现层面的关键决策。
--
-- 为什么用 WAL 模式：
--     桌面应用里后台同步（写）与前端查询（读）会并发。
--     WAL 允许读写并行，避免"同步时界面卡住"。
--
-- 为什么全文索引用 trigram 而不是默认分词器：
--     SQLite 内置 unicode61 分词器不切分中文，会把整句当成一个词，
--     导致搜"奖学金"匹配不到任何内容（实测 0 命中）。
--     trigram 按三字符滑窗建索引，支持中文子串检索（实测可用），
--     且无需引入 jieba 等外部依赖。
--     ⚠️ 限制：查询词必须 >= 3 个字符，1~2 字查询会静默返回空。
--        因此检索层采用混合策略：>=3 字走 FTS5，<3 字回退 LIKE。
-- =====================================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------
-- 结构版本（供将来的迁移脚本使用）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    note        TEXT
);

-- ---------------------------------------------------------------------
-- 信息源配置
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sources (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT NOT NULL,
    url                 TEXT NOT NULL,
    -- 获取方式：playwright（WAF/登录站点）/ http（普通静态页）
    fetcher             TEXT NOT NULL DEFAULT 'playwright',
    -- 解析方式：boda_cms / generic_css
    parser              TEXT NOT NULL DEFAULT 'boda_cms',
    enabled             INTEGER NOT NULL DEFAULT 1,
    requires_login      INTEGER NOT NULL DEFAULT 0,
    sync_interval       INTEGER NOT NULL DEFAULT 120,   -- 分钟
    page_interval       REAL NOT NULL DEFAULT 2.5,      -- 秒

    -- 适配器专属配置（JSON 字符串），如 {"wbtreeid": 1029, "selectors": {...}}
    config              TEXT,

    -- 健康状态：unknown/healthy/degraded/failed/parse_suspect/login_required/waf_blocked
    health_status       TEXT NOT NULL DEFAULT 'unknown',
    health_detail       TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,

    last_sync_at        TIMESTAMP,
    last_success_at     TIMESTAMP,
    last_error          TEXT,

    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sources_enabled ON sources(enabled);

-- ---------------------------------------------------------------------
-- 通知主表
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS notices (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id           INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,

    -- 去重指纹：URL 指纹（u:xxx）或标题哈希（t:xxx）
    fingerprint         TEXT NOT NULL UNIQUE,

    title               TEXT NOT NULL,
    url                 TEXT,
    site_category       TEXT,           -- 站点自带栏目（如"科研"）
    department          TEXT,           -- 发布单位
    publish_date        DATE,
    has_attachment      INTEGER NOT NULL DEFAULT 0,

    -- 详情页内容（阶段 2 填充）
    content_html        TEXT,
    content_text        TEXT,
    content_fetched     INTEGER NOT NULL DEFAULT 0,
    -- 正文抓取失败次数。连续失败多次就不再重试，避免一直撞墙。
    content_attempts    INTEGER NOT NULL DEFAULT 0,
    -- 附件列表（JSON 数组，只存链接与文件名，不下载本体）
    attachments         TEXT,

    -- AI 分析结果（阶段 3 填充）
    ai_category         TEXT,
    ai_summary          TEXT,
    ai_deadline         DATE,
    ai_importance       INTEGER,
    ai_target_audience  TEXT,
    -- pending/processing/done/failed/skipped
    ai_status           TEXT NOT NULL DEFAULT 'pending',
    ai_model            TEXT,           -- 便于对比不同模型的效果
    ai_prompt_version   TEXT,           -- 便于对比不同提示词版本
    ai_error            TEXT,

    -- 用户状态
    user_status         TEXT NOT NULL DEFAULT 'unread',  -- unread/read/starred/ignored
    category_fixed      INTEGER NOT NULL DEFAULT 0,      -- 是否被用户手动修正过

    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_notices_source      ON notices(source_id);
CREATE INDEX IF NOT EXISTS idx_notices_pubdate     ON notices(publish_date DESC);
CREATE INDEX IF NOT EXISTS idx_notices_status      ON notices(user_status);
CREATE INDEX IF NOT EXISTS idx_notices_ai_status   ON notices(ai_status);
CREATE INDEX IF NOT EXISTS idx_notices_deadline    ON notices(ai_deadline);
CREATE INDEX IF NOT EXISTS idx_notices_category    ON notices(ai_category);

-- ---------------------------------------------------------------------
-- 全文检索（外部内容表，不重复存储正文）
-- ---------------------------------------------------------------------
CREATE VIRTUAL TABLE IF NOT EXISTS notices_fts USING fts5(
    title,
    content_text,
    department,
    content='notices',
    content_rowid='id',
    tokenize='trigram'
);

-- 触发器：让 FTS 索引跟随主表自动更新
CREATE TRIGGER IF NOT EXISTS notices_fts_ai AFTER INSERT ON notices BEGIN
    INSERT INTO notices_fts(rowid, title, content_text, department)
    VALUES (new.id, new.title, COALESCE(new.content_text, ''), COALESCE(new.department, ''));
END;

CREATE TRIGGER IF NOT EXISTS notices_fts_ad AFTER DELETE ON notices BEGIN
    INSERT INTO notices_fts(notices_fts, rowid, title, content_text, department)
    VALUES ('delete', old.id, old.title, COALESCE(old.content_text, ''), COALESCE(old.department, ''));
END;

CREATE TRIGGER IF NOT EXISTS notices_fts_au AFTER UPDATE ON notices BEGIN
    INSERT INTO notices_fts(notices_fts, rowid, title, content_text, department)
    VALUES ('delete', old.id, old.title, COALESCE(old.content_text, ''), COALESCE(old.department, ''));
    INSERT INTO notices_fts(rowid, title, content_text, department)
    VALUES (new.id, new.title, COALESCE(new.content_text, ''), COALESCE(new.department, ''));
END;

-- ---------------------------------------------------------------------
-- AI 任务队列（持久化）
-- ---------------------------------------------------------------------
-- 为什么必须持久化：桌面应用随时可能被关闭，内存队列一关就丢，
-- 违背「信息不遗漏」的核心定位。
CREATE TABLE IF NOT EXISTS ai_tasks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_id       INTEGER NOT NULL REFERENCES notices(id) ON DELETE CASCADE,
    task_type       TEXT NOT NULL DEFAULT 'classify',
    status          TEXT NOT NULL DEFAULT 'pending',   -- pending/running/done/failed
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    -- 退避重试的到点时间。worker 只取 scheduled_at <= now 的任务。
    scheduled_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    error           TEXT,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_ai_tasks_ready ON ai_tasks(status, scheduled_at);

-- ---------------------------------------------------------------------
-- 用户分类修正偏好（个性化学习）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS category_rules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       INTEGER REFERENCES sources(id) ON DELETE CASCADE,
    match_type      TEXT NOT NULL,      -- department / title_keyword
    match_value     TEXT NOT NULL,
    target_category TEXT NOT NULL,
    hit_count       INTEGER NOT NULL DEFAULT 0,
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source_id, match_type, match_value)
);

CREATE INDEX IF NOT EXISTS idx_rules_lookup ON category_rules(source_id, match_type, enabled);

-- ---------------------------------------------------------------------
-- 源健康日志
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS health_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    -- sync_start/sync_ok/sync_fail/parse_empty/login_required/waf_blocked/login_success
    event       TEXT NOT NULL,
    status      TEXT,
    message     TEXT,
    item_count  INTEGER DEFAULT 0,
    new_count   INTEGER DEFAULT 0,
    duration_ms INTEGER,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_health_log_source ON health_log(source_id, created_at DESC);

-- ---------------------------------------------------------------------
-- 应用设置
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ---------------------------------------------------------------------
-- 初始数据
-- ---------------------------------------------------------------------
INSERT OR IGNORE INTO schema_version(version, note)
VALUES (1, '初始结构：sources / notices / FTS5(trigram) / ai_tasks / category_rules / health_log / settings');

INSERT OR IGNORE INTO schema_version(version, note)
VALUES (2, 'notices 增加 content_attempts（正文抓取失败计数）与 attachments（附件链接 JSON）');

-- ---------------------------------------------------------------------
-- 信息截取与待分配任务池（剪贴板文字 / 截图 OCR / 自由合并）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS captured_tasks (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    title               TEXT NOT NULL,
    content             TEXT NOT NULL DEFAULT '',
    source_type         TEXT NOT NULL DEFAULT 'clipboard_text',  -- clipboard_text/clipboard_image/manual_text/manual_image/merged
    source_label        TEXT NOT NULL DEFAULT '剪贴板文本',
    deadline            DATE,
    due_time            TEXT NOT NULL DEFAULT '',
    suggested_category  TEXT NOT NULL DEFAULT '其他',
    image_paths         TEXT NOT NULL DEFAULT '[]',              -- JSON 数组：相对 captures_dir 的截图文件名
    content_hash        TEXT NOT NULL DEFAULT '',
    batch_id            TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL DEFAULT 'pending',         -- pending/assigned/retracted/merged
    merged_from         TEXT NOT NULL DEFAULT '[]',              -- JSON 数组：被合并的原任务 ID
    assigned_calendar_id INTEGER,
    assigned_notice_id  INTEGER,
    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_captured_tasks_status ON captured_tasks(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_captured_tasks_hash   ON captured_tasks(content_hash, created_at DESC);

-- ---------------------------------------------------------------------
-- 日历任务表（支持在具体日期下写任务、分配截取任务）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS calendar_tasks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT NOT NULL,
    description     TEXT NOT NULL DEFAULT '',
    task_date       DATE NOT NULL,
    due_time        TEXT NOT NULL DEFAULT '',
    category        TEXT NOT NULL DEFAULT '个人',
    priority        TEXT NOT NULL DEFAULT 'normal',              -- normal/high
    status          TEXT NOT NULL DEFAULT 'todo',                -- todo/done
    source_type     TEXT NOT NULL DEFAULT 'manual',              -- manual/capture/notice
    capture_id      INTEGER REFERENCES captured_tasks(id) ON DELETE SET NULL,
    notice_id       INTEGER REFERENCES notices(id) ON DELETE SET NULL,
    image_paths     TEXT NOT NULL DEFAULT '[]',
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_calendar_tasks_date ON calendar_tasks(task_date, status);

INSERT OR IGNORE INTO schema_version(version, note)
VALUES (3, '新增 captured_tasks（托盘截取待分配任务池）与 calendar_tasks（日历按日期任务表）');

-- 内置源：深圳技术大学公文通
-- 注意：wbtreeid=1029 是聚合页，已汇总全部子栏目，
--       因此只需 1 个源即可覆盖全校通知（实测结论，见 DESIGN.md 3.5）
INSERT OR IGNORE INTO sources
    (id, name, url, fetcher, parser, enabled, requires_login, sync_interval, page_interval, config)
VALUES (
    1,
    '公文通',
    'https://nbw.sztu.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1029',
    'playwright',
    'boda_cms',
    1,
    1,
    120,
    2.5,
    '{"wbtreeid": 1029, "base_url": "https://nbw.sztu.edu.cn/", "initial_backfill_pages": 10}'
);
