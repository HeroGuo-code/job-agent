"""
岗位相关接口：
  GET  /api/jobs            岗位列表（关键词搜索 + 匹配分排序 + 分页）
  GET  /api/jobs/{id}       岗位详情
  POST /api/jobs/{id}/status 更新投递状态（投递看板）
"""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from database import get_conn

router = APIRouter(prefix="/api/jobs", tags=["岗位"])

# 一页多少条
PAGE_SIZE = 50
# 兜底：页面没写发布日期（publish_date 为空）的岗位，入库半个月（15 天）内先放行，避免刚采到就消失
NO_DATE_GRACE_DAYS = 15


@router.get("")
def list_jobs(
    keyword: str = Query(default="", description="关键词：搜公司名/岗位/地点"),
    status: str = Query(default="", description="按投递状态过滤"),
    source: str = Query(default="", description="按数据来源过滤，如 Moka官网"),
    real: int = Query(default=0, description="1=只看真实单岗位（Moka / 网页解析）"),
    low_quality: int = Query(default=0, description="1=只看劣质岗位；默认排除劣质岗位"),
    recent_days: int = Query(default=60, ge=0, description="真实岗位只保留最近 N 天发布的（0=不限）"),
    page: int = Query(default=1, ge=1),
):
    """岗位列表。默认按匹配分降序，没有分数的排在后面。"""
    conn = get_conn()
    cur = conn.cursor()

    where = []
    params = []

    if keyword:
        where.append("(company LIKE ? OR title LIKE ? OR location LIKE ?)")
        like = f"%{keyword}%"
        params += [like, like, like]

    if status:
        where.append("status = ?")
        params.append(status)

    if source:
        where.append("source LIKE ?")
        params.append(f"%{source}%")

    if real:
        # 只要真实单岗位，且 JD 有效并已打分（空/占位 JD 与未打分的暂不展示）
        where.append("(source LIKE '%Moka%' OR parse_tier IN ('text', 'vision', 't0')) AND match_score IS NOT NULL AND length(trim(COALESCE(jd, ''))) >= 30")
        # 普通岗位只保留最近 N 天发布的（已进入投递流程的岗位不受时间限制；
        # 页面没写发布日期的，入库半个月（15 天）内先放行兜底）
        if not low_quality and recent_days > 0:
            cutoff = (date.today() - timedelta(days=recent_days)).isoformat()
            grace_cutoff = (date.today() - timedelta(days=NO_DATE_GRACE_DAYS)).isoformat()
            where.append(
                "((CASE WHEN length(trim(COALESCE(publish_date, ''))) >= 10 "
                "THEN substr(trim(publish_date), 1, 10) ELSE '' END >= ?) "
                "OR COALESCE(status, '新推荐') != '新推荐' "
                "OR (length(trim(COALESCE(publish_date, ''))) < 10 "
                "AND length(trim(COALESCE(created_at, ''))) >= 10 "
                "AND substr(trim(created_at), 1, 10) >= ?))"
            )
            params += [cutoff, grace_cutoff]

    # 劣质岗位（JD 过简且要求研究生及以上）单独归类：默认列表排除，low_quality=1 时只看它们
    if low_quality:
        where.append("COALESCE(is_low_quality, 0) = 1")
    else:
        where.append("COALESCE(is_low_quality, 0) = 0")

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    # 总数
    cur.execute(f"SELECT COUNT(*) FROM jobs {where_sql}", params)
    total = cur.fetchone()[0]

    # 分页查询，按匹配分降序（NULL 排最后）
    offset = (page - 1) * PAGE_SIZE
    cur.execute(
        f"""SELECT id, company, title, location, publish_date, deadline,
                   match_score, status, source, url, is_low_quality, low_quality_reason
            FROM jobs {where_sql}
            ORDER BY (match_score IS NULL), match_score DESC, id DESC
            LIMIT ? OFFSET ?""",
        params + [PAGE_SIZE, offset],
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()

    return {
        "total": total,
        "page": page,
        "page_size": PAGE_SIZE,
        "items": rows,
    }


@router.get("/{job_id}")
def job_detail(job_id: int):
    """岗位详情：返回完整 JD 和原链接。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return {"error": "岗位不存在"}
    return dict(row)


# 更新投递状态的请求体
class StatusUpdate(BaseModel):
    status: str  # 已投递/笔试/一面/二面/三面/被拒/Offer


@router.post("/{job_id}/status")
def update_status(job_id: int, body: StatusUpdate):
    """更新某个岗位的投递状态（投递看板用）。"""
    from datetime import datetime

    conn = get_conn()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()

    # 如果状态变成"已投递"，记录投递时间
    if body.status == "已投递":
        cur.execute(
            "UPDATE jobs SET status = ?, applied_at = ? WHERE id = ?",
            (body.status, now, job_id),
        )
    else:
        cur.execute(
            "UPDATE jobs SET status = ? WHERE id = ?", (body.status, job_id)
        )

    conn.commit()

    cur.execute("SELECT id, company, status FROM jobs WHERE id = ?", (job_id,))
    row = cur.fetchone()
    conn.close()
    return {"updated": dict(row) if row else None}
