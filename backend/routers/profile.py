"""
画像相关接口：
  GET /api/profile        读我的画像
  PUT /api/profile        更新画像（技能/方向/关键词/排除项）
"""
from fastapi import APIRouter
from pydantic import BaseModel
from database import get_conn

router = APIRouter(prefix="/api/profile", tags=["画像"])


@router.get("")
def get_profile():
    """读取当前画像（只存最新一份）。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM profiles ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else {
        "id": None,
        "skills": "",
        "directions": "",
        "keywords": "",
        "exclusions": "",
        "summary": "",
    }


class ProfileUpdate(BaseModel):
    skills: str = ""
    directions: str = ""
    keywords: str = ""
    exclusions: str = ""
    summary: str = ""


@router.put("")
def update_profile(body: ProfileUpdate):
    """更新画像。为简单起见：每次覆盖最新一条（第一版只维护一份画像）。"""
    from datetime import datetime

    conn = get_conn()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()

    cur.execute(
        """INSERT INTO profiles
           (skills, directions, keywords, exclusions, summary, updated_at)
           VALUES (?,?,?,?,?,?)""",
        (body.skills, body.directions, body.keywords, body.exclusions, body.summary, now),
    )
    conn.commit()

    cur.execute("SELECT * FROM profiles ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    conn.close()
    return {"updated": dict(row) if row else None}
