"""
LangChain 工具层：用 @tool 装饰器封装的原子能力。
这些工具会被 LangGraph create_react_agent 自主调用。
"""
import json
import re
from datetime import date, datetime, timedelta

from langchain_core.tools import tool
from database import get_conn

# 真实单岗位基础条件（Moka 官网 / 网页文本解析 / 视觉解析，且 JD 有效、已打分）
_REAL_BASE = ("(source LIKE '%Moka%' OR parse_tier IN ('text', 'vision', 't0')) "
              "AND match_score IS NOT NULL AND length(trim(COALESCE(jd, ''))) >= 30")

# 默认只保留最近 60 天发布的普通岗位；已进入投递流程（状态 != 新推荐）的岗位不受时间限制
RECENT_DAYS_DEFAULT = 60
# 兜底：页面没写发布日期（publish_date 为空）的岗位，入库半个月（15 天）内先放行，避免刚采到就消失
NO_DATE_GRACE_DAYS = 15


def _recent_condition(days: int = RECENT_DAYS_DEFAULT) -> str:
    days = int(days)
    if days <= 0:
        return "1=1"
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    grace_cutoff = (date.today() - timedelta(days=NO_DATE_GRACE_DAYS)).isoformat()
    return (
        f"((CASE WHEN length(trim(COALESCE(publish_date, ''))) >= 10 "
        f"THEN substr(trim(publish_date), 1, 10) ELSE '' END >= '{cutoff}') "
        f"OR COALESCE(status, '新推荐') != '新推荐' "
        f"OR (length(trim(COALESCE(publish_date, ''))) < 10 "
        f"AND length(trim(COALESCE(created_at, ''))) >= 10 "
        f"AND substr(trim(created_at), 1, 10) >= '{grace_cutoff}'))"
    )


def real_filter(days: int = RECENT_DAYS_DEFAULT) -> str:
    """普通真实岗位筛选（含近 N 天发布时间限制）。"""
    return f"{_REAL_BASE} AND COALESCE(is_low_quality, 0) = 0 AND {_recent_condition(days)}"


def low_quality_filter() -> str:
    """劣质岗位筛选（单独分类，不受近 N 天限制）。"""
    return f"{_REAL_BASE} AND COALESCE(is_low_quality, 0) = 1"

# 投递状态合法枚举
VALID_STATUSES = ["新推荐", "已投递", "笔试", "一面", "二面", "三面", "被拒", "Offer"]


@tool
def read_profile() -> str:
    """读取用户当前的求职画像（v2 分层结构）。
    当你需要了解用户是谁、想找什么岗位、能投什么层级时调用。
    返回：主栈/常用框架/熟悉栈/期望方向/期望城市/经验层级/排除项/一句话总结。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT skills, directions, keywords, exclusions, summary, "
        "preferred_locations, experience_level, hard_exclusions, soft_exclusions "
        "FROM profiles ORDER BY id DESC LIMIT 1"
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        return "（用户还没有画像，请先用自然语言描述自己）"
    return json.dumps(
        {
            "技能(主+框架+熟悉)": row["skills"],
            "期望方向": row["directions"],
            "期望城市": row["preferred_locations"],
            "经验层级": row["experience_level"],
            "绝对不投": row["hard_exclusions"],
            "不优先": row["soft_exclusions"],
            "一句话总结": row["summary"],
        },
        ensure_ascii=False,
    )


@tool
def search_web(query: str, site: str = "") -> str:
    """用 DuckDuckGo 搜索网络信息（支持中文）。
    适用于：搜公司背景、岗位面经、岗位技术要求等。
    参数：
      - query: 搜索关键词（必填）
      - site: 可选，定向站点。常用值：
        nowcoder（牛客，搜校招面经）、zhihu（知乎）、xiaohongshu（小红书）
        不填则全网搜索。
    返回：最多 5 条结果（标题/摘要/链接）。"""
    try:
        from duckduckgo_search import DDGS

        q = query
        if site:
            q = f"{query} site:{site}.com"

        results = []
        with DDGS() as ddgs:
            for r in ddgs.text(q, max_results=5, region="cn-zh"):
                results.append({
                    "标题": r.get("title", ""),
                    "摘要": r.get("body", "")[:200],
                    "链接": r.get("href", ""),
                })
        if not results:
            # 中文搜不到时 fallback：去掉 site 限制再试一次
            if site:
                with DDGS() as ddgs:
                    for r in ddgs.text(query, max_results=5, region="cn-zh"):
                        results.append({
                            "标题": r.get("title", ""),
                            "摘要": r.get("body", "")[:200],
                            "链接": r.get("href", ""),
                        })
            if not results:
                return "没有搜到相关结果"
        return json.dumps(results, ensure_ascii=False, indent=2)
    except ImportError:
        return "（搜索工具未安装：pip install duckduckgo-search）"
    except Exception as e:
        return f"搜索出错: {e}"


@tool
def get_job_detail(job_id: int) -> str:
    """根据岗位 ID 读取岗位详情（公司、岗位名、JD 全文、地点、投递链接、来源、
    用户对该岗位的匹配分/评语、当前投递状态）。
    当需要针对某个具体岗位准备面试、或分析岗位要求时调用。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT company, title, location, jd, url, source, "
        "match_score, match_reason, status "
        "FROM jobs WHERE id=?",
        (job_id,),
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        return f"（找不到 ID={job_id} 的岗位）"
    return json.dumps(
        {
            "公司": row["company"],
            "岗位": row["title"],
            "地点": row["location"],
            "JD全文": row["jd"],
            "投递链接": row["url"],
            "来源": row["source"],
            "匹配分": row["match_score"],
            "匹配评语": row["match_reason"],
            "当前投递状态": row["status"],
        },
        ensure_ascii=False,
    )


@tool
def query_jobs(
    score_min: int = 0,
    score_max: int = 100,
    status: str = "",
    location: str = "",
    keyword: str = "",
    source: str = "",
    only_real: bool = True,
    low_quality: bool = False,
    recent_days: int = RECENT_DAYS_DEFAULT,
    limit: int = 10,
) -> str:
    """按条件查询岗位库（只读），按匹配分从高到低返回。
    参数：
      - score_min / score_max: 匹配分范围（0-100，默认不限）
      - status: 投递状态过滤，可选：新推荐 / 已投递 / 笔试 / 一面 / 二面 / 三面 / 被拒 / Offer；空字符串表示不限
      - location: 地点关键词，如 "杭州"
      - keyword: 公司名 / 岗位名 / 地点 模糊搜索关键词
      - source: 来源关键词，如 "Moka"、"vision"
      - only_real: 是否只看真实单岗位（默认 True；设为 False 会包含导航站公司级线索，噪音较大）
      - low_quality: 是否查询「劣质岗位」（JD 过简且要求研究生及以上学历）；默认 False 查询普通真实岗位
      - recent_days: 只返回最近 N 天发布的普通岗位（默认 60 天；传 0 表示不限；已投递等非「新推荐」岗位不受限）
      - limit: 最多返回条数（1-30，默认 10）
    返回 JSON：符合条件的总数 + 岗位列表（含 id、公司、岗位、地点、匹配分、投递状态、发布日期、评语）。"""
    where = []
    params = []

    if only_real:
        where.append(low_quality_filter() if low_quality else real_filter(recent_days))
    elif low_quality:
        where.append("COALESCE(is_low_quality, 0) = 1")
    else:
        where.append("COALESCE(is_low_quality, 0) = 0")
    where.append("match_score IS NOT NULL")
    where.append("match_score >= ?")
    params.append(int(score_min))
    where.append("match_score <= ?")
    params.append(int(score_max))

    if status:
        where.append("status = ?")
        params.append(status)
    if location:
        where.append("location LIKE ?")
        params.append(f"%{location}%")
    if keyword:
        where.append("(company LIKE ? OR title LIKE ? OR location LIKE ?)")
        like = f"%{keyword}%"
        params += [like, like, like]
    if source:
        where.append("source LIKE ?")
        params.append(f"%{source}%")

    limit = max(1, min(int(limit), 30))
    where_sql = " AND ".join(where)

    conn = get_conn()
    cur = conn.cursor()
    total = cur.execute(f"SELECT COUNT(*) FROM jobs WHERE {where_sql}", params).fetchone()[0]
    rows = cur.execute(
        f"""SELECT id, company, title, location, publish_date, match_score, match_reason,
                   status, deadline, source, is_low_quality, low_quality_reason
            FROM jobs WHERE {where_sql}
            ORDER BY match_score DESC, id DESC
            LIMIT ?""",
        params + [limit],
    ).fetchall()
    conn.close()

    items = []
    for r in rows:
        item = {
            "id": r["id"],
            "公司": r["company"],
            "岗位": r["title"],
            "地点": r["location"],
            "匹配分": r["match_score"],
            "投递状态": r["status"],
            "发布日期": r["publish_date"],
            "截止时间": r["deadline"],
            "来源": r["source"],
            "评语": r["match_reason"],
        }
        if r["is_low_quality"]:
            item["劣质原因"] = r["low_quality_reason"]
        items.append(item)
    result = {"总数": total, "返回条数": len(items), "岗位": items}
    if only_real and not low_quality and int(recent_days) > 0:
        result["时间筛选"] = (
            f"仅返回近 {recent_days} 天发布的岗位（已进入投递流程的岗位不受限；"
            f"无发布日期的岗位入库 {NO_DATE_GRACE_DAYS} 天内仍会展示）"
        )
    if total == 0:
        result["提示"] = "没有符合条件的岗位"
    return json.dumps(result, ensure_ascii=False)


@tool
def job_stats() -> str:
    """统计岗位库与投递进度（只读）：真实岗位总数（默认只统计近 60 天发布的普通岗位）、各投递状态数量、
    分数档分布（80分以上 / 60-79 / 40-59 / 40分以下 / 未打分）、80分以上未投数量、平均分。"""
    rf = real_filter()
    lqf = low_quality_filter()
    conn = get_conn()
    cur = conn.cursor()
    total = cur.execute(f"SELECT COUNT(*) FROM jobs WHERE {rf}").fetchone()[0]
    status_rows = cur.execute(
        f"SELECT status, COUNT(*) n FROM jobs WHERE {rf} GROUP BY status ORDER BY n DESC"
    ).fetchall()
    bucket_rows = cur.execute(
        f"""SELECT CASE WHEN match_score IS NULL THEN '未打分'
                        WHEN match_score >= 80 THEN '80分以上'
                        WHEN match_score >= 60 THEN '60-79分'
                        WHEN match_score >= 40 THEN '40-59分'
                        ELSE '40分以下' END AS bucket, COUNT(*) n
            FROM jobs WHERE {rf} GROUP BY bucket"""
    ).fetchall()
    high_unapplied = cur.execute(
        f"SELECT COUNT(*) FROM jobs WHERE {rf} AND match_score >= 80 AND status = '新推荐'"
    ).fetchone()[0]
    avg = cur.execute(
        f"SELECT ROUND(AVG(match_score), 1) FROM jobs WHERE {rf} AND match_score IS NOT NULL"
    ).fetchone()[0]
    low_quality_total = cur.execute(
        f"SELECT COUNT(*) FROM jobs WHERE {lqf}"
    ).fetchone()[0]
    conn.close()
    return json.dumps(
        {
            "真实岗位总数": total,
            "劣质岗位数量": low_quality_total,
            "时间筛选": (
                f"普通岗位仅统计近 {RECENT_DAYS_DEFAULT} 天发布（已进入投递流程的岗位不受限；"
                f"无发布日期的岗位入库 {NO_DATE_GRACE_DAYS} 天内仍会统计）"
            ),
            "投递状态分布": {r["status"]: r["n"] for r in status_rows},
            "分数档分布": {r["bucket"]: r["n"] for r in bucket_rows},
            "80分以上且未投递数量": high_unapplied,
            "平均匹配分": avg,
        },
        ensure_ascii=False,
        indent=2,
    )


def _parse_deadline(s: str):
    """解析截止日期：支持 'YYYY-MM-DD' 和 'MM.DD' / 'MM月DD日' 两种格式。"""
    s = (s or "").strip()
    if not s:
        return None
    today = date.today()
    m = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.search(r"(\d{1,2})[./月](\d{1,2})", s)
        if m:
            d = date(today.year, int(m.group(1)), int(m.group(2)))
            # 如果这个日期已经过去超过半年，认为是明年的
            if (today - d).days > 180:
                d = date(today.year + 1, int(m.group(1)), int(m.group(2)))
            return d
    except ValueError:
        return None
    return None


@tool
def list_deadlines(days: int = 7, only_real: bool = False) -> str:
    """查询未来 N 天内截止的岗位（按截止日期从近到远，只读）。
    参数：
      - days: 未来多少天，默认 7（范围 1-60）
      - only_real: 是否只看真实单岗位（默认 False，因为目前截止时间多记录在导航站线索上）
    返回 JSON：命中数量 + 岗位列表（含 id、公司、岗位、截止日期、匹配分、状态）。"""
    days = max(1, min(int(days), 60))
    today = date.today()
    end = today + timedelta(days=days)

    conn = get_conn()
    cur = conn.cursor()
    sql = (
        "SELECT id, company, title, location, deadline, status, match_score, source "
        "FROM jobs WHERE deadline IS NOT NULL AND deadline != ''"
    )
    if only_real:
        sql += f" AND {real_filter()}"
    rows = cur.execute(sql).fetchall()
    conn.close()

    hits = []
    for r in rows:
        d = _parse_deadline(r["deadline"])
        if d and today <= d <= end:
            hits.append((d, r))
    hits.sort(key=lambda x: x[0])

    if not hits:
        return f"未来 {days} 天内没有检索到截止的岗位（截止时间字段可能为空或已过期）。"

    items = [
        {
            "id": r["id"],
            "公司": r["company"],
            "岗位": r["title"],
            "地点": r["location"],
            "截止时间": d.isoformat(),
            "匹配分": r["match_score"],
            "投递状态": r["status"],
            "来源": r["source"],
        }
        for d, r in hits[:15]
    ]
    return json.dumps(
        {"未来天数": days, "命中数量": len(hits), "岗位": items},
        ensure_ascii=False,
        indent=2,
    )


@tool
def update_job_status(job_id: int, status: str) -> str:
    """更新某个岗位的投递状态（写操作）。调用前必须先向用户复述修改内容并获得确认。
    参数：
      - job_id: 岗位 id（整数）
      - status: 新状态，必须是以下之一：新推荐 / 已投递 / 笔试 / 一面 / 二面 / 三面 / 被拒 / Offer
    返回 JSON：更新结果（原状态 → 新状态）；失败时返回原因，不修改数据。"""
    if status not in VALID_STATUSES:
        return f"状态不合法：{status}。可选值：{' / '.join(VALID_STATUSES)}"

    conn = get_conn()
    cur = conn.cursor()
    row = cur.execute(
        "SELECT id, company, title, status FROM jobs WHERE id=?", (job_id,)
    ).fetchone()
    if not row:
        conn.close()
        return f"找不到 id={job_id} 的岗位，未做修改。"

    old_status = row["status"]
    if status == "已投递":
        cur.execute(
            "UPDATE jobs SET status=?, applied_at=? WHERE id=?",
            (status, datetime.now().isoformat(timespec="seconds"), job_id),
        )
    else:
        cur.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
    conn.commit()
    conn.close()

    return json.dumps(
        {
            "结果": "已更新",
            "id": job_id,
            "公司": row["company"],
            "岗位": row["title"],
            "原状态": old_status,
            "新状态": status,
        },
        ensure_ascii=False,
    )


@tool
def get_interview_advice(job_id: int) -> str:
    """触发「面试准备 Skill」，为指定岗位生成五段式面试准备建议：
    技术深挖 / 项目包装 / 面经预测 / 公司背景 / 反向提问。
    内部会自动读取岗位 JD、用户画像、该岗位的历史面试记录，并联网搜索面经。
    注意：耗时较长（约 10-30 秒）。用户只给出公司名/岗位名时，先用 query_jobs 找到 job_id 再调用。"""
    try:
        from agent.langgraph_agent import generate_interview_advice
        return generate_interview_advice(int(job_id))
    except Exception as e:
        return f"生成面试建议失败: {e}"


@tool
def save_interview_note(job_id: int, content: str, round: str = "") -> str:
    """保存一条面试记录/复盘笔记（写操作）。
    参数：
      - job_id: 岗位 id（整数）
      - content: 面试记录内容（如被问到的问题、自己的表现、需要改进的地方）
      - round: 面试轮次，如 "一面" / "二面" / "HR面"，可不填
    返回 JSON：保存结果。"""
    conn = get_conn()
    cur = conn.cursor()
    row = cur.execute(
        "SELECT id, company, title FROM jobs WHERE id=?", (job_id,)
    ).fetchone()
    if not row:
        conn.close()
        return f"找不到 id={job_id} 的岗位，未保存。"

    now = datetime.now().isoformat(timespec="seconds")
    cur.execute(
        "INSERT INTO interview_notes (job_id, round, content, created_at) VALUES (?,?,?,?)",
        (job_id, round, content, now),
    )
    conn.commit()
    note_id = cur.lastrowid
    conn.close()
    return json.dumps(
        {
            "结果": "已保存",
            "笔记id": note_id,
            "岗位id": job_id,
            "公司": row["company"],
            "岗位": row["title"],
            "轮次": round or "未标注",
        },
        ensure_ascii=False,
    )


@tool
def get_interview_notes(job_id: int = 0) -> str:
    """读取面试记录/复盘笔记（只读）。
    参数：
      - job_id: 岗位 id；传 0 表示查看所有岗位的面试记录
    返回 JSON：笔记列表（id、岗位id、公司、岗位、轮次、内容、时间）。"""
    conn = get_conn()
    cur = conn.cursor()
    base_sql = (
        "SELECT n.id, n.job_id, n.round, n.content, n.created_at, j.company, j.title "
        "FROM interview_notes n LEFT JOIN jobs j ON j.id = n.job_id "
    )
    if job_id:
        rows = cur.execute(
            base_sql + "WHERE n.job_id = ? ORDER BY n.created_at DESC LIMIT 20",
            (job_id,),
        ).fetchall()
    else:
        rows = cur.execute(
            base_sql + "ORDER BY n.created_at DESC LIMIT 20"
        ).fetchall()
    conn.close()

    if not rows:
        return "还没有面试记录。"

    items = [
        {
            "id": r["id"],
            "岗位id": r["job_id"],
            "公司": r["company"],
            "岗位": r["title"],
            "轮次": r["round"],
            "内容": r["content"],
            "时间": r["created_at"],
        }
        for r in rows
    ]
    return json.dumps({"数量": len(items), "面试记录": items}, ensure_ascii=False)


@tool
def update_profile(
    skills: str = "",
    directions: str = "",
    keywords: str = "",
    summary: str = "",
    preferred_locations: str = "",
    experience_level: str = "",
    hard_exclusions: str = "",
    soft_exclusions: str = "",
) -> str:
    """更新用户求职画像（覆盖式单条画像；只修改传入的非空字段，其余字段保留原值）。
    当用户明确要求修改画像时调用，例如「我现在会 Go 了」「加投杭州」「不想投测试了」。
    参数（只传需要修改的字段，不修改的留空字符串）：
      - skills: 技能描述
      - directions: 期望方向
      - keywords: 搜索关键词
      - summary: 一句话总结
      - preferred_locations: 期望城市
      - experience_level: 经验层级
      - hard_exclusions: 绝对不投
      - soft_exclusions: 不优先
    返回 JSON：更新后的画像。"""
    updates = {
        "skills": skills.strip(),
        "directions": directions.strip(),
        "keywords": keywords.strip(),
        "summary": summary.strip(),
        "preferred_locations": preferred_locations.strip(),
        "experience_level": experience_level.strip(),
        "hard_exclusions": hard_exclusions.strip(),
        "soft_exclusions": soft_exclusions.strip(),
    }
    updates = {k: v for k, v in updates.items() if v}
    if not updates:
        return "没有传入任何要修改的字段，画像未变化。"

    conn = get_conn()
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM profiles ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        conn.close()
        return "用户还没有画像，请先让用户描述背景或上传简历生成画像。"

    base = dict(row)
    fields = [
        "skills", "directions", "keywords", "exclusions", "summary",
        "preferred_locations", "experience_level",
        "hard_exclusions", "soft_exclusions",
    ]
    merged = {k: (base.get(k) or "") for k in fields}
    for k, v in updates.items():
        merged[k] = v

    # 排除项分级字段变化时，同步旧字段 exclusions
    if "hard_exclusions" in updates or "soft_exclusions" in updates:
        merged["exclusions"] = ", ".join(
            x for x in [merged["hard_exclusions"], merged["soft_exclusions"]] if x
        )

    now = datetime.now().isoformat(timespec="seconds")
    cur.execute("DELETE FROM profiles")
    cur.execute(
        """INSERT INTO profiles
           (raw_input, skills, directions, keywords, exclusions, summary,
            preferred_locations, experience_level, hard_exclusions, soft_exclusions,
            updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            (base.get("raw_input") or "") + " | 聊天更新: " + ", ".join(updates.keys()),
            merged["skills"], merged["directions"], merged["keywords"],
            merged["exclusions"], merged["summary"],
            merged["preferred_locations"], merged["experience_level"],
            merged["hard_exclusions"], merged["soft_exclusions"], now,
        ),
    )
    conn.commit()
    conn.close()

    return json.dumps(
        {
            "结果": "已更新",
            "修改字段": list(updates.keys()),
            "当前画像": {
                "技能": merged["skills"],
                "期望方向": merged["directions"],
                "期望城市": merged["preferred_locations"],
                "经验层级": merged["experience_level"],
                "绝对不投": merged["hard_exclusions"],
                "不优先": merged["soft_exclusions"],
                "一句话总结": merged["summary"],
            },
        },
        ensure_ascii=False,
    )


@tool
def remember(content: str) -> str:
    """把值得跨会话长期记住的信息写入长期记忆（写操作）。
    适用于：用户的长期偏好、求职时间线、重要安排、明确说「记住……」的事实。
    不要记录一次性的琐碎问答。写入后会在之后的每次对话中自动注入系统提示词。"""
    from tools.chat_store import add_memory

    text = (content or "").strip()
    if not text:
        return "记忆内容为空，未保存。"
    m = add_memory(text)
    return json.dumps(
        {"结果": "已记住", "记忆id": m["id"], "内容": m["content"]},
        ensure_ascii=False,
    )


@tool
def list_memories() -> str:
    """查看当前长期记忆（只读）。当用户问「你记住了什么 / 我的长期记忆有哪些」时调用。"""
    from tools.chat_store import list_memories as _list_memories

    mems = _list_memories()
    if not mems:
        return "目前还没有长期记忆。"
    items = [
        {"id": m["id"], "内容": m["content"], "时间": m["created_at"]}
        for m in mems
    ]
    return json.dumps({"数量": len(items), "长期记忆": items}, ensure_ascii=False)
