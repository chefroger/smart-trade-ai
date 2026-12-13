"""
Trade AI Assistant — SQLite 数据库层。

提供独立的数据库 (data/trade.db) 用于 B2B 业务表：
libraries、customers、customer_libraries、conversations。

不干预 Hermes Agent 的会话数据库。
"""

import json
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path


# 数据库路径: ~/.trade/data/trade.db（macOS/Linux）或 %LOCALAPPDATA%\trade\data\trade.db（Windows）
def _get_db_path() -> Path:
    """解析用户 Trade 数据目录下的 trade.db 路径。

    优先级: TRADE_HOME 环境变量 → ~/.trade/（macOS/Linux）或 %LOCALAPPDATA%\\trade\\（Windows）。
    """
    trade_home = os.environ.get("TRADE_HOME", "").strip()
    # 如果 TRADE_HOME 环境变量未设置，则使用系统默认路径
    if not trade_home:
        # Windows: %LOCALAPPDATA%\trade, macOS/Linux: ~/.trade
        if os.name == "nt":
            trade_home = str(Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "trade")
        else:
            trade_home = str(Path.home() / ".trade")
    data_dir = Path(trade_home) / "data"
    # 确保 data 目录存在，不存在则创建
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "trade.db"


def get_connection() -> sqlite3.Connection:
    """返回 trade.db 的连接，启用 WAL 模式、外键约束和 Row 工厂。

    sqlite3.Row 使查询结果支持按列名访问（row["id"] 而非 row[0]），
    避免 schema 顺序变更导致的位置索引 bug。
    """
    db_path = _get_db_path()
    # timeout=30 (秒), busy_timeout=30000 (毫秒) — 两者等效 30s
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def get_setting(key: str, default: str = "") -> str:
    """读取全局设置项；不存在、表缺失或出错时返回默认值，绝不抛异常。

    设置缺失不能阻断任何功能（可用性优先），所以这里吞掉所有异常。
    """
    try:
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default
        finally:
            conn.close()
    except Exception:
        return default


def set_setting(key: str, value: str) -> None:
    """写入全局设置项（存在则覆盖）。"""
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) "
            "VALUES (?, ?, datetime('now','localtime')) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()


# ── Schema ──────────────────────────────────────────────────────────────────

SCHEMA_SQL = """
-- Companies (multi-tenancy root entity)
-- Spare columns: extra1/extra2/extra3 为 TEXT 类型，存储 JSON 字符串，
--                用于未来 schema 扩展，无需 ALTER TABLE
CREATE TABLE IF NOT EXISTS companies (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT    NOT NULL,
    slug         TEXT    NOT NULL UNIQUE,
    logo_url     TEXT    DEFAULT '',
    website      TEXT    DEFAULT '',
    contact_name TEXT    DEFAULT '',
    contact_email TEXT   DEFAULT '',
    address      TEXT    DEFAULT '',
    is_active    INTEGER DEFAULT 1,   -- 1=active, 0=inactive
    created_at   TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at   TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1       TEXT    DEFAULT '{}',  -- spare: {"industry":"", "country":"", ...}
    extra2       TEXT    DEFAULT '{}',  -- spare: {"employee_count":"", "annual_revenue":"", ...}
    extra3       TEXT    DEFAULT '{}'   -- spare: reserved for future use
);

-- Trade-level company config (links company to Trade system)
CREATE TABLE IF NOT EXISTS trade_companies (
    company_id        INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
    data_dir          TEXT    NOT NULL,   -- absolute path to ~/.trade/{slug}/
    agent_identity_md TEXT    DEFAULT '', -- inline agent identity, overrides data_dir file
    is_active         INTEGER DEFAULT 1,  -- 1=active session
    created_at        TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1            TEXT    DEFAULT '{}',  -- spare: {"max_iterations":90, "temperature":0.7, ...}
    extra2            TEXT    DEFAULT '{}',  -- spare: {"model":"", "provider":"", ...}
    extra3            TEXT    DEFAULT '{}',  -- spare: reserved for future use
    license_data      TEXT    DEFAULT '{}'   -- {"first_launch_at":"","activated":false,"expires_at":null}
);

CREATE TABLE IF NOT EXISTS libraries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id   INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    name         TEXT    NOT NULL,
    root_path    TEXT    NOT NULL,
    description  TEXT    DEFAULT '',
    created_at   TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at   TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1       TEXT    DEFAULT '{}',  -- spare: {"scan_depth":3, "file_count":0, "last_scan":""}
    extra2       TEXT    DEFAULT '{}',  -- spare: {"indexed":false, "index_version":1}
    extra3       TEXT    DEFAULT '{}'   -- spare: reserved for future use
);

CREATE TABLE IF NOT EXISTS customers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    name        TEXT    NOT NULL,
    contact     TEXT    DEFAULT '',
    note        TEXT    DEFAULT '',
    -- CRM 实列（S-01，2026-11-16）：阶段 / 下次跟进 / 标星。旧库由 _add_customer_crm_columns 补列。
    stage               TEXT    DEFAULT '询盘',  -- 询盘 / 报价 / 样品 / 订单
    next_follow_up_date TEXT    DEFAULT '',     -- YYYY-MM-DD；空串=未设
    is_starred          INTEGER DEFAULT 0,      -- 0/1 标星
    -- N4：手动阶段 override；NULL=按询盘自动推导。旧库由 _add_customer_crm_columns ADD COLUMN。
    stage_override      TEXT,
    created_at  TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1      TEXT    DEFAULT '{}',  -- spare: {"country":"","tier":"","linkedin_url":"","company_website":"","social_media":{},"buyer_type":"","main_category":"","match_score":0}
    extra2      TEXT    DEFAULT '{}',  -- spare: {"title":"","email":"","backup_email":"","phone":"","whatsapp":"","wechat":"","source":"","follow_up_note":""}
    extra3      TEXT    DEFAULT '{}'   -- spare: {"tags":[]} 客户标签（v1 前端过滤）
);

CREATE TABLE IF NOT EXISTS customer_libraries (
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    library_id  INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    extra1      TEXT    DEFAULT '{}',  -- spare: {"relevance_score":0.0, "notes":""}
    extra2      TEXT    DEFAULT '{}',  -- spare: reserved for future use
    extra3      TEXT    DEFAULT '{}',  -- spare: reserved for future use
    PRIMARY KEY (customer_id, library_id)
);

CREATE TABLE IF NOT EXISTS conversations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    -- 会话归属客户（老数据为 NULL）。历史上下文按客户过滤，避免 A 客户
    -- 的报价/承诺被注入到给 B 客户的回答里（2026-10-23 审计 P0）。
    customer_id INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    library_id  INTEGER REFERENCES libraries(id) ON DELETE SET NULL,
    query       TEXT    NOT NULL,
    response    TEXT    DEFAULT '',
    files_read  TEXT    DEFAULT '[]',  -- JSON array: [{"file":"...","pages":[1,2]}]
    context     TEXT    DEFAULT '',    -- chat context: daily|lead|platform|social|linkedin|customs|docs|docgen|osint
    -- CRM 卡片墙「重要对话」标记（S-01）。老库由 _add_context_column 补列，默认 0。
    is_important INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1      TEXT    DEFAULT '{}',  -- spare: {"tokens_used":0, "model":"", "duration_ms":0}
    extra2      TEXT    DEFAULT '{}',  -- spare: {"rating":null, "feedback":"", "rated_at":""}
    extra3      TEXT    DEFAULT '{}'   -- spare: {"skill":""} 对话匹配到的技能名（供质量统计聚合）
);

-- Orders (lightweight order tracking per customer)
CREATE TABLE IF NOT EXISTS orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id      INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    customer_id     INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    order_no        TEXT    DEFAULT '',     -- user-defined order number
    product_name    TEXT    NOT NULL,        -- e.g. "预绞丝 / ADSS光缆"
    quantity        REAL    DEFAULT 0,
    unit            TEXT    DEFAULT '',      -- 套 / 米 / 吨
    unit_price      REAL    DEFAULT 0,
    currency        TEXT    DEFAULT 'USD',
    total_amount    REAL    DEFAULT 0,
    status          TEXT    DEFAULT '报价中', -- 报价中 / 已下单 / 已出货 / 已完成
    delivery_date   TEXT    DEFAULT '',
    payment_terms   TEXT    DEFAULT '',
    notes           TEXT    DEFAULT '',
    -- 物流字段（W7 / migration 2；新库直接建齐，旧库靠迁移 ALTER）
    incoterm        TEXT    DEFAULT '',
    port_of_loading TEXT    DEFAULT '',
    container       TEXT    DEFAULT '',
    lead_time_text  TEXT    DEFAULT '',
    shipped_at      TEXT    DEFAULT '',
    created_at      TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at      TEXT    DEFAULT (datetime('now', 'localtime'))
);

-- 订单状态变更历史（W7）；旧库由 migration 2 建表
CREATE TABLE IF NOT EXISTS order_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    order_id    INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    from_status TEXT    NOT NULL DEFAULT '',
    to_status   TEXT    NOT NULL DEFAULT '',
    at          TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    note        TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_order_events_order_at ON order_events(order_id, at);

-- 订单明细行：一张订单可含多种商品（外贸 PI 常态）。
-- 这里是商品行的事实来源；orders 上的 product_name/quantity/... 是同表摘要列，
-- 由 trade/order.py 的 _sync_order_summary 统一重算，供客户简报/搜索/列表兼容读取。
CREATE TABLE IF NOT EXISTS order_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    position        INTEGER NOT NULL DEFAULT 0,   -- 展示顺序，小的在前
    product_name    TEXT    NOT NULL DEFAULT '',
    quantity        REAL,                         -- 可 NULL：待谈/未填 ≠ 0
    unit            TEXT    DEFAULT '',
    unit_price      REAL,                         -- 可 NULL：单价待谈
    currency        TEXT    DEFAULT 'USD',
    total_amount    REAL,                         -- 行总额；可 NULL
    notes           TEXT    DEFAULT '',
    created_at      TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at      TEXT    DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS order_libraries (
    order_id   INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    library_id INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    PRIMARY KEY (order_id, library_id)
);

CREATE TABLE IF NOT EXISTS usage_ledger (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    ts                REAL    NOT NULL,
    company_id        INTEGER NOT NULL DEFAULT 0,
    skill             TEXT    NOT NULL DEFAULT '',
    provider          TEXT    NOT NULL DEFAULT '',
    model             TEXT    NOT NULL DEFAULT '',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_miss_tokens INTEGER NOT NULL DEFAULT 0,
    price_window      TEXT    NOT NULL DEFAULT '',
    currency          TEXT    NOT NULL DEFAULT 'USD',
    cost_usd          REAL    NOT NULL DEFAULT 0,
    duration_ms       INTEGER NOT NULL DEFAULT 0,
    call_type         TEXT    NOT NULL DEFAULT 'chat',
    extra1            TEXT    NOT NULL DEFAULT '',
    extra2            TEXT    NOT NULL DEFAULT '',
    extra3            TEXT    NOT NULL DEFAULT ''
);

-- Hermes cron job 的公司归属映射（job_id 由 Hermes 生成）。由 Trade 插件钩子
-- 在创建成功后写入；Trade 的 cron UI 据此按公司过滤（审计 P1-17）。
CREATE TABLE IF NOT EXISTS cron_job_companies (
    job_id      TEXT PRIMARY KEY,
    company_id  INTEGER NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 试用期价值小结的轻量事件（审计：不新造估算口径，只记真实发生的事件）。
-- kind: draft / inquiry / product_lookup
CREATE TABLE IF NOT EXISTS trial_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL    NOT NULL,
    company_id  INTEGER NOT NULL DEFAULT 0,
    kind        TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trial_events_company ON trial_events(company_id, ts);

CREATE INDEX IF NOT EXISTS idx_libraries_company   ON libraries(company_id);
CREATE INDEX IF NOT EXISTS idx_customers_company    ON customers(company_id);
-- CRM 复合索引不放这里：旧库 CREATE TABLE IF NOT EXISTS 不会加 stage 等列，
-- executescript 建索引会先炸。索引改在 _add_customer_crm_columns 补列后再建。
CREATE INDEX IF NOT EXISTS idx_orders_company      ON orders(company_id);
CREATE INDEX IF NOT EXISTS idx_orders_customer     ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_order_items_order   ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_conversations_company ON conversations(company_id);
CREATE INDEX IF NOT EXISTS idx_conversations_library ON conversations(library_id);
CREATE INDEX IF NOT EXISTS idx_conversations_created  ON conversations(created_at);
CREATE INDEX IF NOT EXISTS idx_usage_ts    ON usage_ledger(ts);
CREATE INDEX IF NOT EXISTS idx_usage_skill ON usage_ledger(skill);

-- 文档提取缓存（缓存只服务概览/定位；具体事实仍须本次全文读取）
-- 唯一键 = (tenant_id, sha256, model, extractor_version)；tenant_id 存 company_id。
-- 只存"从文件里读到的事实"与摘要，不存原文、不存答案。
CREATE TABLE IF NOT EXISTS doc_extractions (
    tenant_id          TEXT    NOT NULL,
    sha256             TEXT    NOT NULL,
    model              TEXT    NOT NULL,
    extractor_version  TEXT    NOT NULL,
    extracted_at       TEXT    NOT NULL,
    extraction_status  TEXT    NOT NULL CHECK (extraction_status IN ('complete','unclassified','failed')),
    facts_json         TEXT    NOT NULL DEFAULT '{}',
    summary_text       TEXT    NOT NULL DEFAULT '',
    doc_kind           TEXT    NOT NULL DEFAULT 'unknown' CHECK (doc_kind IN ('money','info','unknown')),
    kind_reason        TEXT,
    attempts           INTEGER NOT NULL DEFAULT 1,
    error_code         TEXT,
    PRIMARY KEY (tenant_id, sha256, model, extractor_version)
);

-- 邮箱 IMAP 绑定：账号 / 邮件正文（两列挂客户；未匹配时 company_id/customer_id 可空）
CREATE TABLE IF NOT EXISTS mailboxes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL DEFAULT 'imap',
    preset TEXT NOT NULL,
    display_name TEXT DEFAULT '',
    email_address TEXT NOT NULL UNIQUE,
    host TEXT NOT NULL,
    port INTEGER NOT NULL DEFAULT 993,
    use_ssl INTEGER NOT NULL DEFAULT 1,
    username TEXT NOT NULL,
    last_uidvalidity INTEGER,
    last_uid INTEGER,
    last_sync_at TEXT,
    last_error TEXT,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mailbox_id INTEGER NOT NULL,
    message_id TEXT NOT NULL,
    uid TEXT,
    from_addr TEXT,
    to_addrs TEXT,
    subject TEXT,
    snippet TEXT,
    body_text TEXT,
    received_at TEXT,
    company_id INTEGER,
    customer_id INTEGER,
    is_backfill INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    UNIQUE(mailbox_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_emails_mailbox ON emails(mailbox_id);
CREATE INDEX IF NOT EXISTS idx_emails_received ON emails(received_at);
-- idx_emails_company_customer_time 不放这里：旧库 emails 表无 company_id/customer_id 列，
-- executescript 建索引会在补列前报错。该索引在 _ensure_emails_customer_columns 补列后创建。

-- 附加联系人（第 2 人起；主联系人仍在 customers.contact + extra2）
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '',
    function TEXT NOT NULL DEFAULT '其他',
    title TEXT NOT NULL DEFAULT '',
    responsibility TEXT NOT NULL DEFAULT '',
    is_primary INTEGER NOT NULL DEFAULT 0,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    whatsapp TEXT NOT NULL DEFAULT '',
    wechat TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_contacts_customer ON contacts(customer_id, is_primary);



-- 询盘实体（N4）
CREATE TABLE IF NOT EXISTS inquiries (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT '询盘',
    source TEXT NOT NULL DEFAULT 'manual',
    source_id INTEGER,
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_inquiries_customer ON inquiries(customer_id, stage);
CREATE INDEX IF NOT EXISTS idx_inquiries_company_customer ON inquiries(company_id, customer_id);

-- 客户画像事实登记（§1）
CREATE TABLE IF NOT EXISTS customer_facts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id    INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    customer_id   INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    attach_to     TEXT    NOT NULL DEFAULT 'none',
    contact_id    INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
    category      TEXT    NOT NULL,
    subject       TEXT    NOT NULL DEFAULT '',
    content       TEXT    NOT NULL,
    source_type   TEXT    NOT NULL DEFAULT 'manual',
    source_ref    INTEGER,
    source_quote  TEXT    NOT NULL DEFAULT '',
    status        TEXT    NOT NULL DEFAULT '待确认',
    ai_visible    INTEGER NOT NULL DEFAULT 0,
    fingerprint   TEXT    NOT NULL,
    created_at    TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at    TEXT DEFAULT (datetime('now', 'localtime')),
    confirmed_at  TEXT,
    -- 记忆进化第一轮（v11）：交易条款槽位、临时约束到期日与覆盖历史链
    slot          TEXT    NOT NULL DEFAULT '',
    expires_at    TEXT,
    supersedes    INTEGER,
    superseded_by INTEGER
);
CREATE INDEX IF NOT EXISTS idx_facts_customer ON customer_facts(company_id, customer_id, status);
-- uq_facts_fingerprint partial 索引移至 _ensure_facts_partial_unique_index 统一创建（先收敛脏数据再建，防砖启动 P3-8）

-- 客户礼物往来（§9）
CREATE TABLE IF NOT EXISTS customer_gifts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id    INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    customer_id   INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    attach_to     TEXT    NOT NULL DEFAULT 'none',
    contact_id    INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
    direction     TEXT    NOT NULL,
    item          TEXT    NOT NULL,
    approx_value  REAL,
    currency      TEXT    NOT NULL DEFAULT '',
    gift_date     TEXT    NOT NULL DEFAULT '',
    occasion      TEXT    NOT NULL DEFAULT '',
    note          TEXT    NOT NULL DEFAULT '',
    source_type   TEXT    NOT NULL DEFAULT 'manual',
    source_ref    INTEGER,
    source_quote  TEXT    NOT NULL DEFAULT '',
    status        TEXT    NOT NULL DEFAULT '待确认',
    ai_visible    INTEGER NOT NULL DEFAULT 0,
    fingerprint   TEXT    NOT NULL,
    created_at    TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at    TEXT DEFAULT (datetime('now', 'localtime')),
    confirmed_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_gifts_customer ON customer_gifts(company_id, customer_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS uq_gifts_fingerprint ON customer_gifts(customer_id, fingerprint);

-- 验厂计划（s5–s7）：一份来访计划，payload 存表单 JSON
CREATE TABLE IF NOT EXISTS visit_plans (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id   INTEGER NOT NULL,
    customer_id  INTEGER,
    title        TEXT    DEFAULT '',
    visit_date   TEXT    DEFAULT '',
    days         INTEGER DEFAULT 1,
    location     TEXT    DEFAULT '',
    payload      TEXT    DEFAULT '{}',
    status       TEXT    DEFAULT 'active',
    created_at   TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at   TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_visit_plans_company ON visit_plans(company_id, updated_at);

-- 全局设置键值表（用户开关等）。默认值由调用方给，不在这里写死业务语义。
CREATE TABLE IF NOT EXISTS app_settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 用户待办（P2-12）：公司内独立清单，与定时任务无关
CREATE TABLE IF NOT EXISTS todos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    title       TEXT    NOT NULL,
    due_date    TEXT    DEFAULT '',   -- YYYY-MM-DD；空=无期限（归入「今天」）
    customer_id INTEGER,              -- 可选关联客户；客户被删后保留原值，读取时 JOIN 不到即当作无关联
    done        INTEGER NOT NULL DEFAULT 0,
    done_at     TEXT,                 -- 完成时间（本地时间字符串）
    source      TEXT    NOT NULL DEFAULT 'manual',
    reason      TEXT    NOT NULL DEFAULT '',   -- 为什么记这条（P2）
    created_at  TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1      TEXT    DEFAULT '{}',
    extra2      TEXT    DEFAULT '{}',
    extra3      TEXT    DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_todos_company ON todos(company_id, done, due_date);

-- 背调后台任务（P1-1）：任务与事件持久化，SSE 可续传
CREATE TABLE IF NOT EXISTS osint_jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id   INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    target       TEXT    NOT NULL,
    target_type  TEXT    NOT NULL DEFAULT '',
    status       TEXT    NOT NULL DEFAULT 'queued',  -- queued|running|partial|done|failed|cancelled
    report_json  TEXT    NOT NULL DEFAULT '',
    created_at   TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at   TEXT    DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_osint_jobs_company ON osint_jobs(company_id, created_at);

CREATE TABLE IF NOT EXISTS osint_job_events (
    job_id       INTEGER NOT NULL REFERENCES osint_jobs(id) ON DELETE CASCADE,
    seq          INTEGER NOT NULL,
    ts           TEXT    DEFAULT (datetime('now', 'localtime')),
    type         TEXT    NOT NULL,
    payload_json TEXT    NOT NULL DEFAULT '{}',
    PRIMARY KEY (job_id, seq)
);

-- 背调事实库（2026-11-22）：模型查到的关键事实结构化落盘，供下次同目标复用。
-- 同一 (company, subject, field, value, source_url) 唯一 → 重复查到只更新查询时间；
-- 同一 subject 的同一 field 出现不同 value → 视为冲突（报告并列写出）。
CREATE TABLE IF NOT EXISTS osint_facts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    subject     TEXT    NOT NULL,   -- 归一化目标（去前缀；域名小写）
    subject_raw TEXT    NOT NULL DEFAULT '',
    field       TEXT    NOT NULL,   -- 字段名，如「注册资本」
    value       TEXT    NOT NULL,   -- 字段值
    source_url  TEXT    NOT NULL DEFAULT '',
    source_name TEXT    NOT NULL DEFAULT '',
    note        TEXT    NOT NULL DEFAULT '',
    -- 1 = 来源 URL 在本轮已完成工具证据里出现过；0 = 模型自报未核实（P1-D）
    verified    INTEGER NOT NULL DEFAULT 1,
    -- M8：found（已检索到）| not_found（已查询未检索到）| failed（查询失败）
    status      TEXT    NOT NULL DEFAULT 'found',
    observed_at TEXT    DEFAULT (datetime('now', 'localtime')),
    created_at  TEXT    DEFAULT (datetime('now', 'localtime')),
    UNIQUE (company_id, subject, field, value, source_url)
);
CREATE INDEX IF NOT EXISTS idx_osint_facts_subject ON osint_facts(company_id, subject);

-- 供应商主表（供应商管理一期 · 第一批）
CREATE TABLE IF NOT EXISTS suppliers (
    id              INTEGER PRIMARY KEY,
    company_id      INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    name            TEXT    NOT NULL,
    short_name      TEXT    DEFAULT '',
    supplier_type   TEXT    DEFAULT '',
    main_products   TEXT    DEFAULT '',
    province        TEXT    DEFAULT '',
    city            TEXT    DEFAULT '',
    address         TEXT    DEFAULT '',
    status          TEXT    DEFAULT '候选',
    rating          INTEGER,
    is_starred      INTEGER DEFAULT 0,
    can_issue_vat   INTEGER DEFAULT 2,
    tax_point       REAL,
    payment_terms   TEXT    DEFAULT '',
    lead_time_days  INTEGER,
    source          TEXT    DEFAULT '',
    note            TEXT    DEFAULT '',
    created_at      TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at      TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1          TEXT    DEFAULT '{}',
    extra2          TEXT    DEFAULT '{}',
    extra3          TEXT    DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_suppliers_company ON suppliers(company_id);
CREATE INDEX IF NOT EXISTS idx_suppliers_company_name ON suppliers(company_id, name);

-- 供应商联系人
CREATE TABLE IF NOT EXISTS supplier_contacts (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
    name        TEXT    NOT NULL DEFAULT '',
    role        TEXT    DEFAULT '其他',
    is_primary  INTEGER DEFAULT 0,
    phone       TEXT    DEFAULT '',
    wechat      TEXT    DEFAULT '',
    email       TEXT    DEFAULT '',
    qq          TEXT    DEFAULT '',
    note        TEXT    DEFAULT '',
    created_at  TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1      TEXT    DEFAULT '{}',
    extra2      TEXT    DEFAULT '{}',
    extra3      TEXT    DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_supplier_contacts_supplier ON supplier_contacts(supplier_id);

-- 供应商产品能力（每家供应商同一产品同一规格唯一一行）
CREATE TABLE IF NOT EXISTS supplier_products (
    id               INTEGER PRIMARY KEY,
    company_id       INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    supplier_id      INTEGER NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
    product_name     TEXT    NOT NULL,
    spec_model       TEXT    NOT NULL DEFAULT '',
    unit             TEXT    DEFAULT '',
    is_self_produced INTEGER DEFAULT 2,
    quality_note     TEXT    DEFAULT '',
    lead_time_days   INTEGER,
    lead_time_text   TEXT    DEFAULT '',
    moq              REAL,
    packing_info     TEXT    DEFAULT '',
    notes            TEXT    DEFAULT '',
    created_at       TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at       TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1           TEXT    DEFAULT '{}',
    extra2           TEXT    DEFAULT '{}',
    extra3           TEXT    DEFAULT '{}',
    UNIQUE(company_id, supplier_id, product_name, spec_model)
);
CREATE INDEX IF NOT EXISTS idx_supplier_products_company_product ON supplier_products(company_id, product_name);

-- 供应商报价历史（每次报价追加一行，不覆盖历史）
CREATE TABLE IF NOT EXISTS supplier_quotes (
    id                  INTEGER PRIMARY KEY,
    company_id          INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    supplier_id         INTEGER NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
    supplier_product_id INTEGER REFERENCES supplier_products(id) ON DELETE SET NULL,
    product_name        TEXT    NOT NULL,
    spec_model          TEXT    DEFAULT '',
    unit                TEXT    DEFAULT '',
    price_excl_tax      REAL,
    price_incl_tax      REAL,
    currency            TEXT    DEFAULT 'CNY',
    moq                 REAL,
    quoted_at           TEXT    DEFAULT '',
    valid_until         TEXT    DEFAULT '',
    source_customer_id  INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    rfq_id              INTEGER,
    source              TEXT    DEFAULT 'manual',
    source_ref          TEXT    DEFAULT '',
    notes               TEXT    DEFAULT '',
    created_at          TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at          TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1              TEXT    DEFAULT '{}',
    extra2              TEXT    DEFAULT '{}',
    extra3              TEXT    DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_supplier_quotes_company_product ON supplier_quotes(company_id, product_name);
CREATE INDEX IF NOT EXISTS idx_supplier_quotes_supplier ON supplier_quotes(supplier_id);
CREATE INDEX IF NOT EXISTS idx_supplier_quotes_customer ON supplier_quotes(company_id, source_customer_id);
CREATE INDEX IF NOT EXISTS idx_supplier_quotes_quoted_at ON supplier_quotes(company_id, quoted_at);

-- AI 抽取报价确认区草稿（未确认不进正式库，且不进导出包）
CREATE TABLE IF NOT EXISTS supplier_quote_drafts (
    id                INTEGER PRIMARY KEY,
    company_id        INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    supplier_id       INTEGER REFERENCES suppliers(id) ON DELETE SET NULL,
    supplier_name_raw TEXT    DEFAULT '',
    product_name      TEXT    DEFAULT '',
    spec_model        TEXT    DEFAULT '',
    unit              TEXT    DEFAULT '',
    price_excl_tax    REAL,
    price_incl_tax    REAL,
    currency          TEXT    DEFAULT 'CNY',
    moq               REAL,
    quoted_at         TEXT    DEFAULT '',
    valid_until       TEXT    DEFAULT '',
    source_file       TEXT    NOT NULL,
    raw_excerpt       TEXT    DEFAULT '',
    status            TEXT    DEFAULT 'pending',
    created_at        TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at        TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1            TEXT    DEFAULT '{}',
    extra2            TEXT    DEFAULT '{}',
    extra3            TEXT    DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_supplier_quote_drafts_company_status ON supplier_quote_drafts(company_id, status);

-- 采购询价单头（供应商管理一期 · 第二批；与客户询盘 inquiries 严格分开）
CREATE TABLE IF NOT EXISTS rfqs (
    id                   INTEGER PRIMARY KEY,
    company_id           INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    title                TEXT    DEFAULT '',
    product_name         TEXT    NOT NULL,
    spec_model           TEXT    DEFAULT '',
    quantity             REAL,
    unit                 TEXT    DEFAULT '',
    target_delivery_date TEXT    DEFAULT '',
    inquiry_id           INTEGER REFERENCES inquiries(id) ON DELETE SET NULL,
    customer_id          INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    status               TEXT    DEFAULT 'open',   -- open=待回复 / decided=已选厂（只此两态）
    note                 TEXT    DEFAULT '',
    created_at           TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at           TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1               TEXT    DEFAULT '{}',
    extra2               TEXT    DEFAULT '{}',
    extra3               TEXT    DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_rfqs_company_status   ON rfqs(company_id, status);
CREATE INDEX IF NOT EXISTS idx_rfqs_company_inquiry  ON rfqs(company_id, inquiry_id);
CREATE INDEX IF NOT EXISTS idx_rfqs_company_customer ON rfqs(company_id, customer_id);

-- 采购询价回复行（同一询价单内一家供应商只占一行）
CREATE TABLE IF NOT EXISTS rfq_responses (
    id             INTEGER PRIMARY KEY,
    company_id     INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    rfq_id         INTEGER NOT NULL REFERENCES rfqs(id) ON DELETE CASCADE,
    supplier_id    INTEGER NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
    responded      INTEGER DEFAULT 0,   -- 0 未回 / 1 已回
    responded_at   TEXT    DEFAULT '',  -- 首次置已回时打戳
    price_excl_tax REAL,
    price_incl_tax REAL,
    currency       TEXT    DEFAULT 'CNY',
    lead_time_days INTEGER,
    lead_time_text TEXT    DEFAULT '',
    moq            REAL,
    notes          TEXT    DEFAULT '',
    quote_id       INTEGER REFERENCES supplier_quotes(id) ON DELETE SET NULL,
    selected       INTEGER DEFAULT 0,
    created_at     TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at     TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1         TEXT    DEFAULT '{}',
    extra2         TEXT    DEFAULT '{}',
    extra3         TEXT    DEFAULT '{}',
    UNIQUE(rfq_id, supplier_id)
);
CREATE INDEX IF NOT EXISTS idx_rfq_responses_rfq              ON rfq_responses(rfq_id);
CREATE INDEX IF NOT EXISTS idx_rfq_responses_company_supplier ON rfq_responses(company_id, supplier_id);

-- 采购单（供应商管理一期 · 第三批；与客户订单 orders 严格分开）
CREATE TABLE IF NOT EXISTS purchase_orders (
    id            INTEGER PRIMARY KEY,
    company_id    INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    po_no         TEXT    DEFAULT '',
    supplier_id   INTEGER NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
    order_id      INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    rfq_id        INTEGER REFERENCES rfqs(id) ON DELETE SET NULL,
    product_name  TEXT    NOT NULL,
    spec_model    TEXT    DEFAULT '',
    quantity      REAL,
    unit          TEXT    DEFAULT '',
    amount        REAL,
    currency      TEXT    DEFAULT 'CNY',
    ordered_at    TEXT    DEFAULT '',
    promised_date TEXT    DEFAULT '',
    status        TEXT    DEFAULT '已下单',   -- 已下单 / 生产中 / 待出货 / 已出货 / 完成（只此五态）
    note          TEXT    DEFAULT '',
    created_at    TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at    TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1        TEXT    DEFAULT '{}',
    extra2        TEXT    DEFAULT '{}',
    extra3        TEXT    DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_po_company_supplier ON purchase_orders(company_id, supplier_id);
CREATE INDEX IF NOT EXISTS idx_po_company_order    ON purchase_orders(company_id, order_id);
CREATE INDEX IF NOT EXISTS idx_po_company_status   ON purchase_orders(company_id, status);
CREATE INDEX IF NOT EXISTS idx_po_company_promised ON purchase_orders(company_id, promised_date);

-- 拼柜轻表（供应商管理一期 · 第三批）
CREATE TABLE IF NOT EXISTS consolidations (
    id               INTEGER PRIMARY KEY,
    company_id       INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    code             TEXT    DEFAULT '',
    cutoff_date      TEXT    DEFAULT '',
    destination_port TEXT    DEFAULT '',
    carrier          TEXT    DEFAULT '',
    etd              TEXT    DEFAULT '',
    status           TEXT    DEFAULT '组货中',   -- 组货中 / 已截关 / 已发运（只此三态）
    note             TEXT    DEFAULT '',
    created_at       TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at       TEXT    DEFAULT (datetime('now', 'localtime')),
    extra1           TEXT    DEFAULT '{}',
    extra2           TEXT    DEFAULT '{}',
    extra3           TEXT    DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_cons_company_status ON consolidations(company_id, status);

-- 拼柜明细（同一拼柜内一张采购单只占一行）
CREATE TABLE IF NOT EXISTS consolidation_items (
    id                INTEGER PRIMARY KEY,
    company_id        INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    consolidation_id  INTEGER NOT NULL REFERENCES consolidations(id) ON DELETE CASCADE,
    purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    note              TEXT    DEFAULT '',
    created_at        TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at        TEXT    DEFAULT (datetime('now', 'localtime')),
    UNIQUE(consolidation_id, purchase_order_id)
);
CREATE INDEX IF NOT EXISTS idx_cons_items_cons ON consolidation_items(consolidation_id);
CREATE INDEX IF NOT EXISTS idx_cons_items_po   ON consolidation_items(purchase_order_id);

-- 记忆进化第一轮（v11）+ 第二轮（v13 邮件水位）：按公司记录后台识别水位
CREATE TABLE IF NOT EXISTS memory_curation_state (
    company_id           INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
    last_conversation_id INTEGER NOT NULL DEFAULT 0,
    last_email_id        INTEGER,
    updated_at           TEXT    DEFAULT (datetime('now', 'localtime'))
);

-- 记忆进化第二轮（v13）：L3 历史结论摘要（按客户沉淀明确业务结论，支持 LIKE 中文检索与导入导出）
CREATE TABLE IF NOT EXISTS memory_decisions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id   INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    customer_id  INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    source_type  TEXT    NOT NULL DEFAULT 'chat',   -- 'chat' | 'email' | 'manual'
    source_ref   INTEGER,                           -- conversation_id 或 email_id
    summary      TEXT    NOT NULL,                  -- ≤ 80 字明确业务结论
    source_quote TEXT    NOT NULL DEFAULT '',       -- 原话依据（≤ 300 字）
    happened_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    status       TEXT    NOT NULL DEFAULT '生效',   -- '生效' | '已作废'
    fingerprint  TEXT    NOT NULL,                  -- hash(company_id + customer_id + norm(summary))
    created_at   TEXT    DEFAULT (datetime('now', 'localtime')),
    updated_at   TEXT    DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_decisions_customer
    ON memory_decisions(company_id, customer_id, status, happened_at DESC);

-- 记忆进化第一轮（v11）：用户删除/作废的 AI 识别屏蔽指纹（防同对话重复生成）
CREATE TABLE IF NOT EXISTS memory_ai_suppressions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    kind        TEXT    NOT NULL,  -- 'todo' | 'fact'
    fingerprint TEXT    NOT NULL,  -- hash(company_id + conversation_id + 归一化原话)
    created_at  TEXT    DEFAULT (datetime('now', 'localtime'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_memory_ai_suppressions
    ON memory_ai_suppressions(company_id, kind, fingerprint);

-- 记忆进化第一轮（v11）：每日识别调用与失败计数（供 trade doctor 观测静默失败）
CREATE TABLE IF NOT EXISTS memory_curation_metrics (
    day      TEXT    PRIMARY KEY,  -- YYYY-MM-DD（本地日期）
    calls    INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0
);

-- Schema migrations tracking (for versioned upgrades)
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL,
    applied_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""

# Migration from v0 (single-company) schema — handled in Python, not SQL

def _add_spare_columns(conn: sqlite3.Connection) -> None:
    """向所有表中添加备用 TEXT 列（extra1/extra2/extra3）（如果缺少的话）。

    幂等操作 — 先查询已存在列再决定是否添加，避免 ALTER TABLE ADD COLUMN 重复报错。
    安全跳过尚未存在的表（如 v0→v1 迁移过程中）。
    """
    # 获取当前存在的所有表
    existing_tables = {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }

    for table, extras in [
        ("companies",        ["extra1", "extra2", "extra3"]),
        ("trade_companies",  ["extra1", "extra2", "extra3", "license_data"]),
        ("libraries",       ["extra1", "extra2", "extra3"]),
        ("customers",       ["extra1", "extra2", "extra3"]),
        ("customer_libraries", ["extra1", "extra2", "extra3"]),
        ("conversations",   ["extra1", "extra2", "extra3"]),
        ("usage_ledger",    ["extra1", "extra2", "extra3"]),
    ]:
        # 跳过还不存在的表（如 v0 schema 中没有 customer_libraries）
        if table not in existing_tables:
            continue
        existing_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col in extras:
            # 仅当列不存在时才添加，避免 ALTER TABLE 重复报错
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT DEFAULT '{{}}'")


def _add_context_column(conn: sqlite3.Connection) -> None:
    """为 conversations 表补齐 context / customer_id / is_important 列。

    幂等操作 — 先检查列是否存在，避免重复 ALTER TABLE 报错。
    新增安装和升级都会执行，兼容已有数据库。
    """
    if "conversations" not in {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }:
        return  # 表尚不存在，等待 CREATE TABLE 时自动包含 context 列
    cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
    if "context" not in cols:
        conn.execute("ALTER TABLE conversations ADD COLUMN context TEXT DEFAULT ''")
    if "customer_id" not in cols:
        conn.execute(
            "ALTER TABLE conversations ADD COLUMN customer_id INTEGER "
            "REFERENCES customers(id) ON DELETE SET NULL"
        )
    # CRM 卡片墙需要「重要」标记；旧行保持 0，不影响既有列表/历史注入
    if "is_important" not in cols:
        conn.execute(
            "ALTER TABLE conversations ADD COLUMN is_important INTEGER NOT NULL DEFAULT 0"
        )
    conn.commit()


def _add_customer_crm_columns(conn: sqlite3.Connection) -> None:
    """为 customers 表补齐 CRM 实列 + 索引（只加列，不动旧列）。

    幂等：列/索引已存在则跳过。旧行拿默认值（stage='询盘'、跟进日空、未标星）。
    """
    if "customers" not in {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }:
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(customers)").fetchall()}
    if "stage" not in cols:
        conn.execute("ALTER TABLE customers ADD COLUMN stage TEXT DEFAULT '询盘'")
    if "next_follow_up_date" not in cols:
        conn.execute(
            "ALTER TABLE customers ADD COLUMN next_follow_up_date TEXT DEFAULT ''"
        )
    if "is_starred" not in cols:
        conn.execute(
            "ALTER TABLE customers ADD COLUMN is_starred INTEGER DEFAULT 0"
        )
    # N4：手动阶段 override；旧非默认 stage 回填为 override，避免首询盘重算覆盖
    if "stage_override" not in cols:
        conn.execute("ALTER TABLE customers ADD COLUMN stage_override TEXT")
        conn.execute(
            "UPDATE customers SET stage_override = stage "
            "WHERE stage_override IS NULL AND stage IS NOT NULL AND stage <> '询盘'"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_customers_company_stage "
        "ON customers(company_id, stage)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_customers_company_follow_up "
        "ON customers(company_id, next_follow_up_date)"
    )
    conn.commit()


def _ensure_emails_customer_columns(conn: sqlite3.Connection) -> None:
    """幂等：emails 补 company_id / customer_id 与索引；空 email_matches 表可 DROP。

    分支开发机可能已有无两列的 emails / 有 email_matches。用户库若尚未发布
    本功能则不会有这些表。有数据的 email_matches 禁止静默删除。
    """
    tables = {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    # 尚无 emails 表时由 SCHEMA_SQL 建（含两列），此处无需处理
    if "emails" not in tables:
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(emails)")}
    if "company_id" not in cols:
        conn.execute("ALTER TABLE emails ADD COLUMN company_id INTEGER")
    if "customer_id" not in cols:
        conn.execute("ALTER TABLE emails ADD COLUMN customer_id INTEGER")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_emails_company_customer_time "
        "ON emails(company_id, customer_id, received_at)"
    )
    # 仅当旧 junction 表存在且无行时 DROP；有数据则报错让人工确认
    if "email_matches" in tables:
        n = conn.execute("SELECT COUNT(*) AS c FROM email_matches").fetchone()[0]
        if n == 0:
            conn.execute("DROP TABLE IF EXISTS email_matches")
        else:
            raise RuntimeError(
                "检测到 email_matches 表仍有数据，已改为 emails 两列形态，"
                "请人工确认后再删该表（禁止静默丢数据）"
            )
    conn.commit()


# v0→v1 需要补 company_id 的三张业务表
_V0_TABLES = ("libraries", "customers", "conversations")


def _migrate_from_v0(conn: sqlite3.Connection) -> bool:
    """将 v0（单公司）schema 迁移到 v1（多公司）。

    如果已执行迁移则返回 True，如果已是 v1 则返回 False。

    **2026-10-21 审计修复（P1）**：
    ① 判据原先只看 `libraries` 一张表 —— 迁移中途失败（`libraries` 列已加、
       `customers`/`conversations` 还没加）时，下次启动会误判「已是 v1」，
       剩余表的行 `company_id` 停在 NULL，被所有 `WHERE company_id=?` 静默过滤。
       现在**逐表检查**，缺哪张补哪张。
    ② 迁移体原先 `executescript`（隐式提交）+ ALTER/UPDATE 交替，没有事务 ——
       中途失败会留下"列已加、值没填"的半迁移。现在整段包在**一个显式事务**里，
       任何一步失败整体回滚（SQLite 的 DDL 也是事务性的）。
    """
    status = {
        table: "company_id" in {
            r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for table in _V0_TABLES
    }
    if all(status.values()):
        return False  # 已是 v1
    if any(status.values()):
        partial = [t for t, done in status.items() if not done]
        print(f"  检测到部分迁移的 v0 库 — 补齐缺失列：{', '.join(partial)}")
    else:
        print("  检测到 v0 schema — 正在迁移到多公司 v1 …")

    # executescript 会隐式提交未决事务；先收尾再显式开启，保证整段原子性
    if conn.in_transaction:
        conn.commit()
    begin_immediate(conn)
    try:
        # 先创建 companies + trade_companies 表
        conn.execute("""
            CREATE TABLE IF NOT EXISTS companies (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                name         TEXT    NOT NULL,
                slug         TEXT    NOT NULL UNIQUE,
                logo_url     TEXT    DEFAULT '',
                website      TEXT    DEFAULT '',
                contact_name TEXT    DEFAULT '',
                contact_email TEXT   DEFAULT '',
                address      TEXT    DEFAULT '',
                is_active    INTEGER DEFAULT 1,
                created_at   TEXT    DEFAULT (datetime('now', 'localtime')),
                updated_at   TEXT    DEFAULT (datetime('now', 'localtime')),
                extra1       TEXT    DEFAULT '{}',
                extra2       TEXT    DEFAULT '{}',
                extra3       TEXT    DEFAULT '{}'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trade_companies (
                company_id        INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
                data_dir          TEXT    NOT NULL,
                agent_identity_md TEXT    DEFAULT '',
                is_active         INTEGER DEFAULT 1,
                created_at        TEXT    DEFAULT (datetime('now', 'localtime')),
                extra1            TEXT    DEFAULT '{}',
                extra2            TEXT    DEFAULT '{}',
                extra3            TEXT    DEFAULT '{}'
            )
        """)
        conn.execute("""
            INSERT OR IGNORE INTO companies (name, slug, is_active)
            VALUES ('我的公司', 'default', 1)
        """)
        conn.execute("""
            INSERT OR IGNORE INTO trade_companies (company_id, data_dir, is_active)
            VALUES (1, '', 1)
        """)

        # 逐表补齐 company_id 列，并把现有记录关联到默认公司 (id=1)
        for table in _V0_TABLES:
            if status[table]:
                continue  # 上一轮已迁完的表，不动它的数据
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN company_id INTEGER "
                f"REFERENCES companies(id) ON DELETE CASCADE"
            )
            conn.execute(f"UPDATE {table} SET company_id = 1")

        # 新索引
        conn.execute("CREATE INDEX IF NOT EXISTS idx_libraries_company    ON libraries(company_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_customers_company     ON customers(company_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_conversations_company ON conversations(company_id)")

        # 备用列同属本次 schema 变更，放在同一事务里
        _add_spare_columns(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        print("  ❌ v0→v1 迁移失败，已整体回滚（数据库保持迁移前状态）")
        raise

    print("  迁移完成。已创建默认公司 '我的公司' (slug=default)。")
    return True


_EXPECTED_TABLES = frozenset({
    "companies", "trade_companies", "libraries", "customers",
    "customer_libraries", "conversations", "orders", "order_items",
    "order_events",
    "usage_ledger", "cron_job_companies", "trial_events", "doc_extractions",
    "mailboxes", "emails", "contacts",
    "customer_facts", "customer_gifts", "inquiries", "visit_plans",
    "app_settings", "todos",
    "osint_jobs", "osint_job_events", "osint_facts",
    "memory_curation_state", "memory_ai_suppressions", "memory_curation_metrics",
    "memory_decisions",
})

# 已知迁移版本集合；_needs_schema_work 与 _apply_pending_migrations 共用
_KNOWN_MIGRATION_VERSIONS = frozenset({1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14})


def _needs_schema_work(conn: sqlite3.Connection) -> bool:
    """只读判断：这次 init_db 是否真的会改动 schema。

    为什么要先判断再备份：`init_db()` **每次启动**都调用，而备份原先是无条件的 ——
    实测在一台开发机上累积到 **72,626 个备份文件 / 38 GB**（每个 573KB）。
    而这台机器的迁移列表是空的、schema 已是最新，那 7 万次备份没有一次是必要的。

    判据取"任何一项会触发写入"的条件，宁可多备一次也不要漏备。
    """
    try:
        existing = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        # 缺表（全新库或残缺库）→ 会建表
        if not _EXPECTED_TABLES <= existing:
            return True
        # 迁移表本身不存在 → 待建
        if "schema_migrations" not in existing:
            return True
        # 有未应用的迁移 → 会写入数据（如订单明细回填 / 物流列），先备份
        applied = {
            row[0] for row in conn.execute(
                "SELECT version FROM schema_migrations"
            ).fetchall()
        }
        # 任一已知版本未应用即需备份（勿再写死「if 1 not in applied」）
        if not _KNOWN_MIGRATION_VERSIONS <= applied:
            return True
        # 备用列缺失 → ALTER TABLE（清单必须与 _add_spare_columns 保持一致）
        for table in ("companies", "trade_companies", "libraries", "customers",
                      "customer_libraries", "conversations", "usage_ledger"):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if not {"extra1", "extra2", "extra3"} <= cols:
                return True
        # conversations 的 context / customer_id / is_important 缺失 → ALTER TABLE
        if "conversations" in existing:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)")}
            if "context" not in cols or "customer_id" not in cols or "is_important" not in cols:
                return True
        # customers CRM 实列缺失 → ALTER TABLE（含 N4 stage_override）
        if "customers" in existing:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(customers)")}
            if not {
                "stage", "next_follow_up_date", "is_starred", "stage_override"
            } <= cols:
                return True
        # emails 两列形态：缺 company_id/customer_id 或仍有空 email_matches → 需处理
        if "emails" in existing:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(emails)")}
            if "company_id" not in cols or "customer_id" not in cols:
                return True
        if "email_matches" in existing:
            return True
    except sqlite3.Error:
        # 读不出来（损坏/权限）→ 保守起见当作需要处理，让它照旧备份并报错
        return True
    return False


def _backup_db(db_path: Path) -> Path | None:
    """在 schema 变更前自动备份数据库。

    备份到 ~/.trade/backups/trade-YYYYMMDD-HHMMSS.db。
    如果数据库尚不存在（全新安装），则跳过备份。
    返回备份路径，无备份时返回 None。
    """
    if not db_path.is_file():
        return None  # 全新安装，无需备份

    # 磁盘空间检查：剩余不足 100MB 时跳过备份并告警，防止磁盘满导致后续操作失败
    backup_dir = db_path.parent.parent / "backups"
    try:
        usage = shutil.disk_usage(backup_dir.parent)
        if usage.free < 100 * 1024 * 1024:
            import logging
            logging.getLogger(__name__).warning(
                "磁盘空间不足（剩余 %.0f MB），跳过数据库备份", usage.free / 1024**2
            )
            return None
    except OSError:
        pass  # disk_usage 在某些文件系统上不可用，忽略

    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = backup_dir / f"trade-{ts}.db"
    # 必须用 SQLite 在线备份 API 而不是 copy2：数据库是 WAL 模式，直接拷主库
    # 会漏掉还在 -wal 里的已提交事务（与 post_install/backup.py 同一修法）。
    from trade.post_install.backup import snapshot_db

    snapshot_db(db_path, backup_path)
    prune_old_backups(backup_dir)
    return backup_path


# 保留最近多少份自动备份。备份是"schema 变更前的快照"，改坏了大不了回退一步，
# 攒多了只会占磁盘（实测一台机器上 7 万份 / 38 GB）。
_BACKUP_KEEP = 5


def prune_old_backups(backup_dir: Path, keep: int = _BACKUP_KEEP) -> list[Path]:
    """只保留最近 `keep` 份自动备份，其余删除。返回被删列表。

    只处理形如 `trade-YYYYMMDD-HHMMSS.db` 的自动备份；**手工备份
    （如 trade-before-restore-*.db）一律不动** —— 那是用户特意留的。
    """
    import re as _re

    pattern = _re.compile(r"^trade-\d{8}-\d{6}\.db$")
    try:
        candidates = sorted(
            (p for p in backup_dir.iterdir()
             if p.is_file() and pattern.match(p.name)),
            key=lambda p: p.name,  # 文件名含时间戳，字典序即时间序
        )
    except OSError:
        return []

    removed: list[Path] = []
    for old in candidates[:-keep] if keep > 0 else candidates:
        try:
            old.unlink()
            removed.append(old)
        except OSError:
            pass  # 删不掉就留着，不影响主流程
    return removed


def _apply_pending_migrations(conn: sqlite3.Connection) -> int:
    """执行未应用的 schema 迁移。

    在 schema_migrations 表中查询已应用的版本，
    只执行当前代码中定义但尚未应用的迁移。
    返回新执行的迁移数量。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     INTEGER PRIMARY KEY,
            name        TEXT    NOT NULL,
            applied_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)

    # 定义所有已知迁移: (version, name, sql)
    # 版本号同步进 _KNOWN_MIGRATION_VERSIONS
    migrations: list[tuple[int, str, str]] = [
        # v1：订单加明细行后，把每张历史订单的平铺字段回填成一行明细。
        # 只做一次（schema_migrations 记账）—— 做成每次启动都跑的幂等 SQL 会导致
        # 用户主动删光明细的单子在下次启动时被"复活"。
        (1, "backfill_order_items", """
            INSERT INTO order_items (
                order_id, position, product_name, quantity, unit,
                unit_price, currency, total_amount, notes
            )
            SELECT o.id, 0, o.product_name, o.quantity, o.unit,
                   o.unit_price, o.currency, o.total_amount, o.notes
            FROM orders o
            WHERE NOT EXISTS (
                SELECT 1 FROM order_items i WHERE i.order_id = o.id
            );
        """),
        # v2：订单物流字段 + 状态历史表（W7）。SQL 占位；实际走下方幂等逻辑
        # （新库 SCHEMA_SQL 已含列时 ALTER 会报 duplicate column，必须逐列吞掉）。
        (2, "order_logistics_and_events", ""),
        # v3：清洗验厂计划 payload 里的自动客户档案提醒块（含家庭等敏感原文），
        # 并把历史「家庭」事实的 AI 可见性归零。SQL 占位；实际走下方幂等逻辑。
        (3, "scrub_visit_plan_profile_reminders", ""),
        # v4：事实库 verified 列（P1-D）。SQL 占位；实际走幂等逻辑。
        (4, "osint_facts_verified", ""),
        # v5：待办 reason 列（P2）
        (5, "todos_reason", ""),
        # v6：usage_ledger 缓存命中/未命中、高峰闲时与币种列（工单 #8）
        (6, "usage_ledger_cache_and_window", ""),
        # v7：supplier_quote_drafts 补 moq 列（工单 #4）
        (7, "supplier_quote_drafts_moq", ""),
        # v8：usage_ledger 补 duration_ms 列（M7 长任务历史耗时预估）
        (8, "usage_ledger_duration_ms", ""),
        # v9：osint_facts 补 status 列（M8 否定事实缓存）
        (9, "osint_facts_status", ""),
        # v10：usage_ledger 补 call_type 列（区分对话与搜索/抓取工具记账）
        (10, "usage_ledger_call_type", ""),
        # v11：记忆进化第一轮（customer_facts 补槽位/到期/覆盖链列 + 识别水位/屏蔽/指标表）
        (11, "memory_evolution_round1", ""),
        # v12：指纹唯一索引改 partial（排除已作废，保留完整覆盖链）+ 恢复 v0.9.76 误过期非 slot 事实
        (12, "memory_partial_unique_and_recover_expired", ""),
        # v13：记忆进化第二轮（邮件识别水位 last_email_id + L3 历史结论摘要表 memory_decisions）
        (13, "memory_evolution_round2", ""),
        # v14：emails 补 is_backfill 标记（首拉历史邮件绝不进入自动识别回扫，P1-1）
        (14, "email_backfill_flag", ""),
    ]

    # 获取已应用的版本
    applied = {
        row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }

    applied_count = 0
    for version, name, sql in migrations:
        if version in applied:
            continue
        if version == 2:
            _migrate_order_logistics_v2(conn)
        elif version == 3:
            _migrate_scrub_visit_plan_payload_v3(conn)
        elif version == 4:
            _migrate_osint_facts_verified_v4(conn)
        elif version == 5:
            _migrate_todos_reason_v5(conn)
        elif version == 6:
            _migrate_usage_ledger_pricing_v6(conn)
        elif version == 7:
            _migrate_supplier_drafts_moq_v7(conn)
        elif version == 8:
            _migrate_usage_ledger_duration_v8(conn)
        elif version == 9:
            _migrate_osint_facts_status_v9(conn)
        elif version == 10:
            _migrate_usage_ledger_call_type_v10(conn)
        elif version == 11:
            _migrate_memory_round1_v11(conn)
        elif version == 12:
            _migrate_memory_partial_unique_v12(conn)
        elif version == 13:
            _migrate_memory_round2_v13(conn)
        elif version == 14:
            _migrate_email_backfill_flag_v14(conn)
        else:
            conn.executescript(sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
            (version, name),
        )
        applied_count += 1

    return applied_count


def _migrate_order_logistics_v2(conn: sqlite3.Connection) -> None:
    """迁移 2：给 orders 补物流列 + 建 order_events（列已存在则跳过）。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(orders)")}
    for col in ("incoterm", "port_of_loading", "container", "lead_time_text", "shipped_at"):
        # 新库 SCHEMA_SQL 已建齐时跳过，旧库才 ALTER
        if col not in cols:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {col} TEXT DEFAULT ''")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS order_events (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            order_id    INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            from_status TEXT    NOT NULL DEFAULT '',
            to_status   TEXT    NOT NULL DEFAULT '',
            at          TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
            note        TEXT    NOT NULL DEFAULT ''
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_order_events_order_at ON order_events(order_id, at)"
    )


def _migrate_scrub_visit_plan_payload_v3(conn: sqlite3.Connection) -> None:
    """清洗验厂计划 payload 里的自动客户档案提醒块，并把历史「家庭」事实的 AI 可见性归零。

    旧版 suggest_draft 会把客户画像（含「家庭」等敏感类）原文写进 risks，
    前端再自动存进 visit_plans.payload —— 这些内容会随打印件/长图/导出包
    流出去。这里只删带标记的自动块，用户自己手写的风险原样保留。
    同时把升级前被打开过 ai_visible 的「家庭」事实归零（2026-11-20 审计 P0-1）。
    """
    marker = "【客户档案提醒 · 内部】"

    # 1) 清洗 visit_plans.payload
    try:
        rows = conn.execute(
            "SELECT id, payload FROM visit_plans "
            "WHERE payload IS NOT NULL AND payload != '{}' AND payload != ''"
        ).fetchall()
    except sqlite3.Error:
        # 老库还没有 visit_plans 表：跳过，不能阻断启动
        rows = []
    # 逐行处理：任何单行脏数据都不应中断整次迁移
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
        except (TypeError, ValueError):
            # 脏数据：解析不了就不动它，避免把用户内容改成意外值
            continue
        # 只处理 dict 形态的 payload（历史上有过数组/标量形态的脏数据）
        if not isinstance(payload, dict):
            continue
        changed = False
        risks = payload.get("risks")
        # 只有字符串里真带标记时才切分，保留标记之前用户自写的内容
        if isinstance(risks, str) and marker in risks:
            payload["risks"] = risks.split(marker)[0].rstrip()
            changed = True
        # profile_notes 全部由旧版自动生成，一律移除
        if payload.pop("profile_notes", None) is not None:
            changed = True
        # 没有任何改动就不写回，保证重复执行结果一致
        if not changed:
            continue
        conn.execute(
            "UPDATE visit_plans SET payload = ?, updated_at = datetime('now','localtime') "
            "WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False), row["id"]),
        )

    # 2) 历史「家庭」事实的 ai_visible 归零（家庭是硬红线，绝不进 AI 上下文）
    try:
        conn.execute(
            "UPDATE customer_facts SET ai_visible = 0 "
            "WHERE category = '家庭' AND ai_visible != 0"
        )
    except sqlite3.Error:
        # 老库还没有 customer_facts 表：跳过
        pass


def begin_immediate(
    conn: sqlite3.Connection, *, attempts: int = 3, delay: float = 0.05,
) -> None:
    """`BEGIN IMMEDIATE` + 争用重试（W15 O-26）。

    30s busy_timeout 之后仍可能抛 "database is locked"（长事务/多进程）。
    这里最多重试 3 次（0.05/0.1s），最后一次仍失败则原样抛出（fail-loud）。
    """
    import time as _time

    for attempt in range(attempts):
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == attempts - 1:
                raise
            _time.sleep(delay * (2 ** attempt))


def _migrate_osint_facts_verified_v4(conn: sqlite3.Connection) -> None:
    """迁移 4：事实库补 verified 列（P1-D / W15 O-6）。

    历史事实**默认 0（未核实）**：升级前没有「本轮工具证据」这一概念，
    不能凭空宣称已核实；新写入仍由本轮证据决定。
    """
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(osint_facts)")}
    except sqlite3.Error:
        return  # 表还没建：新库 SCHEMA_SQL 已含 verified
    if cols and "verified" not in cols:
        conn.execute(
            "ALTER TABLE osint_facts ADD COLUMN verified INTEGER NOT NULL DEFAULT 0"
        )


def _migrate_todos_reason_v5(conn: sqlite3.Connection) -> None:
    """迁移 5：待办补 reason 列（P2）。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(todos)")}
    except sqlite3.Error:
        return
    if cols and "reason" not in cols:
        conn.execute("ALTER TABLE todos ADD COLUMN reason TEXT NOT NULL DEFAULT ''")


def _migrate_usage_ledger_pricing_v6(conn: sqlite3.Connection) -> None:
    """迁移 6：usage_ledger 补 cache_hit_tokens / cache_miss_tokens / price_window / currency。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(usage_ledger)")}
    except sqlite3.Error:
        return
    # 表尚未创建时跳过（新库 SCHEMA_SQL 已含全部列）
    if not cols:
        return
    additions = [
        ("cache_hit_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("cache_miss_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("price_window", "TEXT NOT NULL DEFAULT ''"),
        ("currency", "TEXT NOT NULL DEFAULT 'USD'"),
    ]
    for col, col_def in additions:
        # 仅当列缺失时执行 ALTER，保证老库幂等升级
        if col not in cols:
            conn.execute(f"ALTER TABLE usage_ledger ADD COLUMN {col} {col_def}")


def _migrate_supplier_drafts_moq_v7(conn: sqlite3.Connection) -> None:
    """迁移 7：supplier_quote_drafts 补 moq 列（工单 #4）。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(supplier_quote_drafts)")}
    except sqlite3.Error:
        return
    # 表尚未创建或已含 moq 列时跳过，保证幂等
    if cols and "moq" not in cols:
        conn.execute("ALTER TABLE supplier_quote_drafts ADD COLUMN moq REAL")


def _migrate_usage_ledger_duration_v8(conn: sqlite3.Connection) -> None:
    """迁移 8：usage_ledger 补 duration_ms 列（M7 长任务历史耗时预估）。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(usage_ledger)")}
    except sqlite3.Error:
        return
    # 表尚未创建或已含 duration_ms 列时跳过，保证幂等
    if cols and "duration_ms" not in cols:
        conn.execute("ALTER TABLE usage_ledger ADD COLUMN duration_ms INTEGER NOT NULL DEFAULT 0")


def _migrate_osint_facts_status_v9(conn: sqlite3.Connection) -> None:
    """迁移 9：osint_facts 补 status 列（默认 'found'，兼容所有历史已存事实，M8）。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(osint_facts)")}
    except sqlite3.Error:
        return
    # 表尚未创建或已含 status 列时跳过，保证幂等
    if cols and "status" not in cols:
        conn.execute("ALTER TABLE osint_facts ADD COLUMN status TEXT NOT NULL DEFAULT 'found'")


def _migrate_usage_ledger_call_type_v10(conn: sqlite3.Connection) -> None:
    """迁移 10：usage_ledger 补 call_type 列（区分对话与搜索/抓取记账）。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(usage_ledger)")}
    except sqlite3.Error:
        return
    # 表尚未创建或已含 call_type 列时跳过，保证幂等
    if cols and "call_type" not in cols:
        conn.execute("ALTER TABLE usage_ledger ADD COLUMN call_type TEXT NOT NULL DEFAULT 'chat'")


def _migrate_memory_round1_v11(conn: sqlite3.Connection) -> None:
    """迁移 11：记忆进化第一轮（只做加法，不改写任何旧数据，可重复执行）。

    - customer_facts 逐列补齐 slot / expires_at / supersedes / superseded_by，
      并创建槽位查询索引（不在 SCHEMA_SQL 建，避免旧库未补列时报错）。
    - 兜底创建 memory_curation_state / memory_ai_suppressions / memory_curation_metrics。
    """
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(customer_facts)")}
    except sqlite3.Error:
        cols = set()

    # 表已存在时逐列幂等补齐新列，不触碰任何历史行数据
    if cols:
        new_columns = (
            ("slot", "TEXT NOT NULL DEFAULT ''"),
            ("expires_at", "TEXT"),
            ("supersedes", "INTEGER"),
            ("superseded_by", "INTEGER"),
        )
        for col_name, col_def in new_columns:
            # 仅在缺列时追加，避免重复迁移报 duplicate column
            if col_name not in cols:
                conn.execute(f"ALTER TABLE customer_facts ADD COLUMN {col_name} {col_def}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_facts_slot "
            "ON customer_facts(company_id, customer_id, slot, status)"
        )

    # 兜底建三张新表（逐条 execute 避免 executescript 隐式提交事务）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_curation_state (
            company_id           INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
            last_conversation_id INTEGER NOT NULL DEFAULT 0,
            updated_at           TEXT    DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_ai_suppressions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id  INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            kind        TEXT    NOT NULL,
            fingerprint TEXT    NOT NULL,
            created_at  TEXT    DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_memory_ai_suppressions "
        "ON memory_ai_suppressions(company_id, kind, fingerprint)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_curation_metrics (
            day      TEXT    PRIMARY KEY,
            calls    INTEGER NOT NULL DEFAULT 0,
            failures INTEGER NOT NULL DEFAULT 0
        )
    """)


def _ensure_facts_partial_unique_index(conn: sqlite3.Connection) -> None:
    """幂等收敛 customer_facts 极端脏库重复活跃指纹行，再创建 partial 唯一索引（P3-8 防砖启动）。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(customer_facts)")}
    except sqlite3.Error:
        return
    if not cols:
        return
    # 若已有同名旧全表索引或缺失索引，先收敛重复活跃行再重建 partial 唯一索引
    idx_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_facts_fingerprint'"
    ).fetchone()
    idx_sql = str(idx_row[0] or "") if idx_row else ""
    if "WHERE" in idx_sql.upper() and "已作废·过期" in idx_sql:
        return
    conn.execute("DROP INDEX IF EXISTS uq_facts_fingerprint")
    conn.execute(
        "UPDATE customer_facts SET status = '已作废' "
        "WHERE status NOT IN ('已作废', '已作废·过期') "
        "AND id NOT IN ("
        "  SELECT MAX(id) FROM customer_facts "
        "  WHERE status NOT IN ('已作废', '已作废·过期') "
        "  GROUP BY customer_id, fingerprint"
        ")"
    )
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_facts_fingerprint "
            "ON customer_facts(customer_id, fingerprint) "
            "WHERE status NOT IN ('已作废', '已作废·过期')"
        )
    except sqlite3.IntegrityError:
        import logging

        logging.getLogger(__name__).warning(
            "创建 uq_facts_fingerprint partial 索引遇到脏数据冲突，降级放行不阻塞启动",
            exc_info=True,
        )


def _migrate_memory_partial_unique_v12(conn: sqlite3.Connection) -> None:
    """迁移 12：指纹唯一索引改 partial + 恢复 v0.9.76 误过期的非槽位待确认事实。

    1) uq_facts_fingerprint 改为 partial unique index（排除已作废/已作废·过期），
       让「30%→50%→30%」可以插入新行而不是原地复活，完整保留历史任期且绝不成环。
    2) v0.9.76 曾对所有待确认事实执行 30 天过期（正确范围仅限带 slot 的交易条款）；
       「已作废·过期」状态仅由该清理逻辑产生，因此非槽位的「已作废·过期」行必为误伤，
       在 init_db 迁移前自动备份后一次性安全恢复为「待确认」（跳过已有同指纹活跃行）。
    """
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(customer_facts)")}
    except sqlite3.Error:
        return
    # 表尚不存在时跳过
    if not cols:
        return

    # 1) 幂等收敛脏数据并重建 partial unique index
    _ensure_facts_partial_unique_index(conn)

    # 2) 一次性恢复被 v0.9.76 越界清理误标为「已作废·过期」的非槽位事实
    #    只恢复没有同指纹活跃行的记录，防止与用户后续手工重录的记录冲突
    if "slot" in cols:
        conn.execute(
            "UPDATE customer_facts "
            "SET status = '待确认', updated_at = datetime('now', 'localtime') "
            "WHERE status = '已作废·过期' "
            "AND (category <> '交易条款' OR COALESCE(slot, '') = '') "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM customer_facts AS active "
            "  WHERE active.customer_id = customer_facts.customer_id "
            "    AND active.fingerprint = customer_facts.fingerprint "
            "    AND active.status NOT IN ('已作废', '已作废·过期')"
            ")"
        )
    else:
        conn.execute(
            "UPDATE customer_facts "
            "SET status = '待确认', updated_at = datetime('now', 'localtime') "
            "WHERE status = '已作废·过期' "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM customer_facts AS active "
            "  WHERE active.customer_id = customer_facts.customer_id "
            "    AND active.fingerprint = customer_facts.fingerprint "
            "    AND active.status NOT IN ('已作废', '已作废·过期')"
            ")"
        )


def _ensure_decisions_partial_unique_index(conn: sqlite3.Connection) -> None:
    """幂等收敛 memory_decisions 极端脏库重复生效指纹行，再创建 partial 唯一索引（防砖启动）。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(memory_decisions)")}
    except sqlite3.Error:
        return
    if not cols:
        return
    idx_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_decisions_fingerprint'"
    ).fetchone()
    idx_sql = str(idx_row[0] or "") if idx_row else ""
    if "WHERE" in idx_sql.upper() and "已作废" in idx_sql:
        return
    conn.execute("DROP INDEX IF EXISTS uq_decisions_fingerprint")
    conn.execute(
        "UPDATE memory_decisions SET status = '已作废' "
        "WHERE status <> '已作废' "
        "AND id NOT IN ("
        "  SELECT MAX(id) FROM memory_decisions "
        "  WHERE status <> '已作废' "
        "  GROUP BY customer_id, fingerprint"
        ")"
    )
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_decisions_fingerprint "
            "ON memory_decisions(customer_id, fingerprint) "
            "WHERE status <> '已作废'"
        )
    except sqlite3.IntegrityError:
        import logging

        logging.getLogger(__name__).warning(
            "创建 uq_decisions_fingerprint partial 索引遇到脏数据冲突，降级放行不阻塞启动",
            exc_info=True,
        )


def _migrate_memory_round2_v13(conn: sqlite3.Connection) -> None:
    """迁移 13：记忆进化第二轮（只做加法、幂等安全）。

    1) memory_curation_state 补 last_email_id 列（默认 NULL 表示未初始化，绝不回扫老邮件）。
    2) 兜底创建 memory_decisions 表与 partial 唯一索引 uq_decisions_fingerprint。
    """
    try:
        state_cols = {row[1] for row in conn.execute("PRAGMA table_info(memory_curation_state)")}
    except sqlite3.Error:
        state_cols = set()
    if state_cols and "last_email_id" not in state_cols:
        conn.execute("ALTER TABLE memory_curation_state ADD COLUMN last_email_id INTEGER")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_decisions (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id   INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            customer_id  INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
            source_type  TEXT    NOT NULL DEFAULT 'chat',
            source_ref   INTEGER,
            summary      TEXT    NOT NULL,
            source_quote TEXT    NOT NULL DEFAULT '',
            happened_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
            status       TEXT    NOT NULL DEFAULT '生效',
            fingerprint  TEXT    NOT NULL,
            created_at   TEXT    DEFAULT (datetime('now', 'localtime')),
            updated_at   TEXT    DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_decisions_customer "
        "ON memory_decisions(company_id, customer_id, status, happened_at DESC)"
    )
    _ensure_decisions_partial_unique_index(conn)


def _migrate_email_backfill_flag_v14(conn: sqlite3.Connection) -> None:
    """迁移 14：emails 表补 is_backfill 列（首拉历史标记，默认 0，只做加法、幂等安全）。"""
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(emails)")}
    except sqlite3.Error:
        return
    # 仅当表已存在且缺列时追加，避免新库重复 ADD COLUMN 报错
    if cols and "is_backfill" not in cols:
        conn.execute(
            "ALTER TABLE emails ADD COLUMN is_backfill INTEGER NOT NULL DEFAULT 0"
        )


def init_db() -> Path:
    """如果表不存在则创建它们。处理 v0→v1 迁移。

    同时向所有现有表添加备用列，无论版本如何。
    在 schema 变更前自动备份数据库。
    返回数据库路径。
    """
    db_path = _get_db_path()

    # 先只读判断是否真会改 schema，再决定要不要备份。
    # 历史 bug：这里原先无条件备份，而 init_db 每次启动都跑 —— 实测累积到
    # 7 万多个备份文件 / 38 GB，且没有一次是必要的（schema 已是最新时
    # 这次调用什么都不改）。
    _needs_backup = False
    if db_path.is_file():
        try:
            _probe = get_connection()
            try:
                _needs_backup = _needs_schema_work(_probe)
            finally:
                _probe.close()
        except Exception:
            _needs_backup = True  # 判断不了就照旧备份，宁可多备

    if _needs_backup:
        backup_path = _backup_db(db_path)
        if backup_path:
            print(f"  📦 Database backed up → {backup_path}")

    conn = get_connection()
    try:
        conn.executescript(SCHEMA_SQL)
        _ensure_facts_partial_unique_index(conn)
        _ensure_decisions_partial_unique_index(conn)
        migrated = _migrate_from_v0(conn)
        # 如果未发生迁移（已是 v1 或全新安装），仍然确保备用列存在
        if not migrated:
            # 已是 v1（或全新安装）— 仍然确保备用列存在
            _add_spare_columns(conn)
            conn.commit()
        # 检查并添加 conversations 表的 context 列（向后兼容）
        _add_context_column(conn)
        # customers CRM 实列（stage / 跟进日 / 标星）
        _add_customer_crm_columns(conn)
        # emails 两列挂客户 + 清理空的 email_matches
        _ensure_emails_customer_columns(conn)
        # 执行增量迁移（从 schema_migrations 表驱动）
        new_migrations = _apply_pending_migrations(conn)
        conn.commit()
        if new_migrations > 0:
            print(f"  📋 Applied {new_migrations} new schema migration(s)")
    finally:
        conn.close()
    # 建表后清画像探表缓存，避免升级后仍以为缺表
    try:
        from trade.profile import invalidate_table_cache
        invalidate_table_cache()
    except Exception:
        pass
    return _get_db_path()


# ── Quick CLI test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    path = init_db()
    print(f"数据库已初始化: {path}")

    # 打印表列表
    conn = get_connection()
    try:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        print(f"表 ({len(tables)}):")
        for (name,) in tables:
            print(f"  • {name}")
    finally:
        conn.close()
