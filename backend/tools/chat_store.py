"""
聊天会话与长期记忆的 SQLite 存取层（模仿编程软件的记忆模式）：
  - 会话持久化：chat_sessions + chat_messages，后端重启后仍可恢复历史会话
  - 长期记忆：agent_memories，跨会话注入到聊天智能体的系统提示词中
"""
import json
import uuid
from datetime import datetime

from database import get_conn


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ── 会话 ──────────────────────────────────────────────
def create_session(title: str = "新对话", session_id: str = "") -> dict:
    """新建会话。session_id 可由调用方指定（兼容旧 thread_id），否则自动生成。"""
    sid = (session_id or "").strip() or uuid.uuid4().hex[:12]
    now = _now()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO chat_sessions (id, title, created_at, updated_at) VALUES (?,?,?,?)",
        (sid, title, now, now),
    )
    conn.commit()
    conn.close()
    return {"id": sid, "title": title, "created_at": now, "updated_at": now, "message_count": 0}


def ensure_session(session_id: str) -> None:
    """会话不存在时补建，保证消息有归属。"""
    conn = get_conn()
    cur = conn.cursor()
    now = _now()
    cur.execute(
        "INSERT OR IGNORE INTO chat_sessions (id, title, created_at, updated_at) VALUES (?,?,?,?)",
        (session_id, "新对话", now, now),
    )
    conn.commit()
    conn.close()


def list_sessions() -> list:
    """按最近更新时间倒序列出所有会话。"""
    conn = get_conn()
    cur = conn.cursor()
    rows = cur.execute(
        """SELECT s.id, s.title, s.created_at, s.updated_at,
                  (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS message_count
           FROM chat_sessions s
           ORDER BY s.updated_at DESC"""
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_messages(session_id: str, limit: int = 200) -> list:
    """读取某个会话的历史消息（按时间正序，最多 limit 条）。"""
    conn = get_conn()
    cur = conn.cursor()
    rows = cur.execute(
        """SELECT id, role, content, tools_used, created_at
           FROM chat_messages WHERE session_id = ?
           ORDER BY id ASC""",
        (session_id,),
    ).fetchall()
    conn.close()

    rows = rows[-limit:]
    out = []
    for r in rows:
        try:
            tools = json.loads(r["tools_used"]) if r["tools_used"] else []
        except Exception:
            tools = []
        out.append({
            "id": r["id"],
            "role": r["role"],
            "content": r["content"],
            "tools": tools,
            "created_at": r["created_at"],
        })
    return out


def append_message(session_id: str, role: str, content: str, tools_used=None) -> None:
    """追加一条消息；首条用户消息自动作为会话标题。"""
    ensure_session(session_id)
    now = _now()
    tools_json = json.dumps(tools_used, ensure_ascii=False) if tools_used else ""

    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO chat_messages (session_id, role, content, tools_used, created_at) VALUES (?,?,?,?,?)",
        (session_id, role, content, tools_json, now),
    )
    # 首条用户消息 → 自动生成会话标题
    if role == "user":
        row = cur.execute("SELECT title FROM chat_sessions WHERE id=?", (session_id,)).fetchone()
        if row and (row["title"] or "新对话") == "新对话":
            title = content.strip().replace("\n", " ")[:24] or "新对话"
            cur.execute("UPDATE chat_sessions SET title=? WHERE id=?", (title, session_id))
    cur.execute("UPDATE chat_sessions SET updated_at=? WHERE id=?", (now, session_id))
    conn.commit()
    conn.close()


def delete_session(session_id: str) -> None:
    """删除会话及其消息。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM chat_messages WHERE session_id=?", (session_id,))
    cur.execute("DELETE FROM chat_sessions WHERE id=?", (session_id,))
    conn.commit()
    conn.close()


# ── 长期记忆 ──────────────────────────────────────────
def add_memory(content: str) -> dict:
    content = (content or "").strip()
    now = _now()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO agent_memories (content, created_at, updated_at) VALUES (?,?,?)",
        (content, now, now),
    )
    conn.commit()
    mid = cur.lastrowid
    conn.close()
    return {"id": mid, "content": content, "created_at": now}


def list_memories(limit: int = 50) -> list:
    conn = get_conn()
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT id, content, created_at, updated_at FROM agent_memories ORDER BY id ASC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_memory(memory_id: int) -> int:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM agent_memories WHERE id=?", (memory_id,))
    affected = cur.rowcount
    conn.commit()
    conn.close()
    return affected
