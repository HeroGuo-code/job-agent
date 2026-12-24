"""
数据库连接（Python 内置 sqlite3，无第三方二进制扩展）。
SQLite 单文件 jobs.db，免安装、不被系统策略拦截。
"""
import sqlite3
import os

# 数据库文件放在 backend 目录下
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobs.db")

def get_conn():
    """获取一个数据库连接。row_factory 让查询结果能按列名取值。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # 查询结果可用字典方式访问列
    return conn

def _ensure_column(cur, table, column, ddl):
    """旧库迁移：列不存在就 ALTER TABLE 补上。"""
    cur.execute(f"PRAGMA table_info({table})")
    cols = {row[1] for row in cur.fetchall()}
    if column not in cols:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def init_db():
    """建表（如果不存在）。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company TEXT, title TEXT, location TEXT,
        jd TEXT, url TEXT, source TEXT,
        publish_date TEXT, deadline TEXT,
        match_score INTEGER, match_reason TEXT,
        status TEXT DEFAULT '新推荐',
        applied_at TEXT, created_at TEXT
    )
    """)
    # 迁移：v3 采集管线新增字段
    for col, ddl in [
        ("job_key", "job_key TEXT"),
        ("source_type", "source_type TEXT"),
        ("parse_tier", "parse_tier TEXT"),
        ("detail_url", "detail_url TEXT"),
        ("parent_url", "parent_url TEXT"),
        ("is_low_quality", "is_low_quality INTEGER DEFAULT 0"),
        ("low_quality_reason", "low_quality_reason TEXT DEFAULT ''"),
    ]:
        _ensure_column(cur, "jobs", col, ddl)
    cur.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_job_key "
        "ON jobs(job_key) WHERE job_key IS NOT NULL"
    )

    cur.execute("""
    CREATE TABLE IF NOT EXISTS profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        raw_input TEXT, skills TEXT, directions TEXT,
        keywords TEXT, exclusions TEXT, summary TEXT,
        updated_at TEXT
    )
    """)
    # 画像结构 v2 迁移：分层 / 地点 / 经验 / 排除分级
    for col, ddl in [
        ("preferred_locations", "preferred_locations TEXT DEFAULT ''"),
        ("experience_level", "experience_level TEXT DEFAULT ''"),
        ("hard_exclusions", "hard_exclusions TEXT DEFAULT ''"),
        ("soft_exclusions", "soft_exclusions TEXT DEFAULT ''"),
    ]:
        _ensure_column(cur, "profiles", col, ddl)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS collect_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        url TEXT UNIQUE,
        host TEXT,
        company TEXT,
        status TEXT DEFAULT 'pending',
        page_type TEXT,
        attempts INTEGER DEFAULT 0,
        last_error TEXT,
        created_at TEXT,
        updated_at TEXT
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS collect_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at TEXT, finished_at TEXT,
        total INTEGER DEFAULT 0, processed INTEGER DEFAULT 0,
        added INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0, failed INTEGER DEFAULT 0,
        note TEXT
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS interview_notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER,
        round TEXT,
        content TEXT,
        created_at TEXT
    )
    """)
    # 聊天会话持久化（模仿编程软件的会话历史）
    cur.execute("""
    CREATE TABLE IF NOT EXISTS chat_sessions (
        id TEXT PRIMARY KEY,
        title TEXT,
        created_at TEXT,
        updated_at TEXT
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS chat_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT,
        role TEXT,
        content TEXT,
        tools_used TEXT,
        created_at TEXT
    )
    """)
    # 长期记忆（跨会话保存的偏好/事实，注入聊天智能体系统提示词）
    cur.execute("""
    CREATE TABLE IF NOT EXISTS agent_memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content TEXT,
        created_at TEXT,
        updated_at TEXT
    )
    """)
    conn.commit()
    conn.close()
    print(f"数据库已初始化: {DB_PATH}")

# 启动时自动建表
init_db()
