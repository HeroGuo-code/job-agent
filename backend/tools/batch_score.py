"""
批量打分：给"还没打分"的岗位批量调用 LLM 打分，结果写回 jobs 表。
设计：只打最近发布的、还没打过的，控制数量避免烧 token。
"""
from database import get_conn
from tools.jd_analyzer import analyze_job

# 每次最多打多少条（防止一次烧太多 token）
BATCH_LIMIT = 50


def _get_profile():
    """读取最新画像，没有则返回一个默认画像。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM profiles ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    conn.close()
    if row:
        return dict(row)
    # 默认画像（用户还没设置时用这个兜底）
    return {
        "skills": "Java, Python, Spring Boot, RAG, 向量数据库",
        "directions": "AI应用开发, 后端开发",
        "keywords": "Agent, Python, Java后端, 大模型应用",
        "exclusions": "不想倒班，不想纯销售",
    }


def batch_score(limit=BATCH_LIMIT):
    """
    给一批"还没打分"的岗位打分。
    返回：(已打分条数, 跳过条数)
    """
    profile = _get_profile()

    conn = get_conn()
    cur = conn.cursor()
    # 取还没打分的岗位，优先最近发布的
    cur.execute(
        """SELECT * FROM jobs
           WHERE match_score IS NULL
             AND length(trim(COALESCE(jd, ''))) >= 30
           ORDER BY publish_date DESC
           LIMIT ?""",
        (limit,),
    )
    jobs = [dict(r) for r in cur.fetchall()]

    scored = 0
    for job in jobs:
        try:
            result = analyze_job(job, profile)
            if result.get("score") is None:
                print(f"  岗位 {job['id']} 跳过打分：{result.get('reason', '')}")
                continue
            cur.execute(
                "UPDATE jobs SET match_score = ?, match_reason = ? WHERE id = ?",
                (result["score"], result["reason"], job["id"]),
            )
            scored += 1
            print(f"  [{scored}/{len(jobs)}] {job['company'][:20]} -> {result['score']}分")
        except Exception as e:
            print(f"  岗位 {job['id']} 打分失败: {e}")

    conn.commit()
    conn.close()
    return scored, len(jobs) - scored


if __name__ == "__main__":
    print("开始批量打分...")
    scored, skipped = batch_score()
    print(f"\n完成：打分 {scored} 条，失败 {skipped} 条")
