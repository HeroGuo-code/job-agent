"""岗位数据入库：采集结果写入 jobs 表，带去重。"""
import sqlite3
from database import get_conn

def save_jobs(jobs):
    """
    把采集到的岗位列表写入数据库。
    去重规则：同一个 (company, url) 已存在则跳过。
    返回：(新增条数, 跳过条数)
    """
    conn = get_conn()
    cur = conn.cursor()
    added = 0
    skipped = 0

    for j in jobs:
        # 查重
        cur.execute(
            "SELECT id FROM jobs WHERE company=? AND url=?",
            (j["company"], j["url"]),
        )
        if cur.fetchone():
            skipped += 1
            continue

        cur.execute(
            """INSERT INTO jobs
               (company, title, location, jd, url, source, publish_date, deadline, status)
               VALUES (?,?,?,?,?,?,?,?, '新推荐')""",
            (
                j["company"], j["title"], j["location"], j["jd"],
                j["url"], j["source"], j["publish_date"], j["deadline"],
            ),
        )
        added += 1

    conn.commit()
    conn.close()
    return added, skipped

def count_jobs():
    """统计库里现有岗位数。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM jobs")
    n = cur.fetchone()[0]
    conn.close()
    return n
