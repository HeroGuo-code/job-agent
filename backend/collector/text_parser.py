"""
T1 文本解析管线：
  关键词线索 → Playwright 取正文 + DOM 可点击元素
             → LLM 判定 page_type 并提取岗位
             → 入库（parse_tier='text'）或标记 pending_vision / skipped

用法（在 backend 目录下）：
  python -m collector.text_parser --limit 10
  python -m collector.text_parser --limit 10 --force
"""
import argparse
import hashlib
import json
import random
import time
from datetime import datetime
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

from playwright.sync_api import sync_playwright

from database import get_conn
from tools.llm_client import chat
from tools.jd_analyzer import jd_is_valid
from collector.source_rules import classify_url, get_host, unwrap_url
from collector.keyword_rules import match_lead

MAX_TEXT = 9000      # 给 LLM 的正文最大字符数
MAX_JOBS = 10        # 单页最多提取岗位数
MAX_CONTROLS = 40    # 最多列出的可点击元素数

SYSTEM_PROMPT = """你是招聘网页解析助手。根据给定的网页正文、可点击元素和页面信息，判断页面类型并提取岗位。

输出必须是合法 JSON，格式：
{
  "page_type": "job_list | article_with_jobs | requires_interaction | no_jobs | login_wall",
  "jobs": [
    {"title": "岗位名", "location": "地点（没有就空字符串）", "jd": "岗位职责/要求（没有就空字符串）", "url": "岗位详情链接（没有就空字符串）", "publish_date": "发布日期 YYYY-MM-DD（没有就空字符串）", "deadline": "截止日期 YYYY-MM-DD（没有就空字符串）"}
  ],
  "reason": "一句话说明判断依据"
}

page_type 判定规则：
- job_list：页面直接列出了多个岗位（岗位名列表/卡片）
- article_with_jobs：文章正文中提到了招聘岗位
- requires_interaction：页面是导航/首页/空壳，需要点击"校园招聘/职位/搜索"等入口才能看到岗位
- no_jobs：纯公司介绍、宣讲会通知、问卷报名、无任何岗位信息
- login_wall：需要登录才能查看

jobs 提取规则（目标岗位：Agent 开发 / 全栈开发，语言 Java 或 Python）：
【保留】以下技术开发岗位，最多 10 个：
- Agent 开发 / 智能体开发 / Agentic 工程
- AI 应用开发（LLM、RAG、大模型应用、AIGC）
- 全栈开发（Java 或 Python 技术栈；JS + Java/Python 也算）
- Java 开发 / 后端、Python 开发 / 后端 / 服务端
- 校招 / 实习 / 应届均可；JD 未限定语言的技术开发岗也保留
【排除】以下岗位不要提取：
- 非开发岗：产品、运营、销售、市场、职能、HR、财务、商务、非技术管培
- 方向不符的开发岗：测试/QA、运维/SRE、实施/技术支持/售前、数据标注/数据运营、
  嵌入式/硬件/芯片/驱动、纯前端/UI
- 纯算法研究：推荐算法、CV、搜广推、信号处理（除非明确 Agent / 大模型应用）
- 语言不符：明确要求 C++/C#/Go/PHP/Rust 等为主且不涉及 Java/Python
其他要求：
- 岗位名要具体（如"Java开发工程师"），不要把整段文字当岗位名
- jd 字段写该岗位的职责/要求原文摘录（最多 600 字）；页面没有就留空
- url 用可点击元素里的真实链接；没有就留空
- publish_date / deadline 尽量从页面中「发布时间 / 发布于 / 发布日期 / 更新于 / 截止时间」等字段提取，统一成 YYYY-MM-DD；页面没有就留空
- 没有符合条件的岗位时 jobs 返回 []
只输出 JSON，不要输出解释文字。"""


def _now():
    return datetime.now().isoformat(timespec="seconds")


def normalize_url(u: str) -> str:
    """URL 规范化：去掉常见追踪参数和 fragment，用于去重。"""
    u = (u or "").strip()
    if not u:
        return ""
    try:
        p = urlparse(u)
        drop = {"sourcetoken", "from", "isappinstalled", "share_token", "share_from", "scene", "subscene"}
        qs = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() not in drop and not k.lower().startswith("utm_")]
        netloc = p.netloc.lower()
        path = p.path.rstrip("/") or "/"
        return urlunparse((p.scheme.lower(), netloc, path, "", urlencode(qs), ""))
    except Exception:
        return u


def make_job_key(company: str, title: str, url: str) -> str:
    raw = f"{(company or '').strip().lower()}|{(title or '').strip().lower()}|{normalize_url(url)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _keyword_hit(title: str) -> bool:
    """线索标题是否命中岗位方向关键词（只匹配 title，不匹配 jd）。"""
    return match_lead(title)[0]


# ── 页面抓取 ──────────────────────────────────────────
def fetch_page(page, url: str) -> dict:
    """打开网页，提取正文 + 可点击元素 + 登录墙信号。"""
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except Exception:
        pass
    page.wait_for_timeout(1500)

    try:
        text = page.inner_text("body")
    except Exception:
        text = ""

    controls = []
    try:
        controls = page.eval_on_selector_all(
            "a, button, [role=button], input[type=submit]",
            """els => els.slice(0, 80).map(e => ({
                  tag: e.tagName.toLowerCase(),
                  text: (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().slice(0, 40),
                  href: e.getAttribute('href') || ''
                })).filter(x => x.text)""",
        )
    except Exception:
        pass

    has_password = False
    try:
        has_password = page.query_selector("input[type=password]") is not None
    except Exception:
        pass

    img_count = 0
    try:
        img_count = page.evaluate("document.images ? document.images.length : 0")
    except Exception:
        pass

    return {
        "text": (text or "").strip(),
        "controls": controls or [],
        "has_password": has_password,
        "img_count": img_count,
        "title": page.title(),
        "final_url": page.url,
    }


# ── LLM 判定 + 提取 ───────────────────────────────────
def classify_and_extract(info: dict, company_hint: str) -> dict:
    """让 LLM 判断 page_type 并提取岗位。返回 {page_type, jobs, reason}。"""
    controls_text = "\n".join(
        f"{i}. [{c.get('tag', '')}] {c.get('text', '')}"
        + (f" -> {c.get('href')}" if c.get("href") else "")
        for i, c in enumerate(info["controls"][:MAX_CONTROLS])
    )
    user_msg = (
        f"网页地址: {info['final_url']}\n"
        f"网页标题: {info['title']}\n"
        f"公司线索: {company_hint}\n"
        f"是否检测到密码输入框: {'是' if info['has_password'] else '否'}\n\n"
        f"【可点击元素】\n{controls_text}\n\n"
        f"【页面正文（截断）】\n{info['text'][:MAX_TEXT]}"
    )

    reply = chat(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_msg},
        ],
        temperature=0.1,
        response_json=True,
    )
    try:
        return json.loads(reply)
    except Exception:
        # 重试一次：要求只输出 JSON
        retry = chat(
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg + "\n\n注意：只输出合法 JSON，不要任何其他文字。"},
            ],
            temperature=0.0,
            response_json=True,
        )
        try:
            return json.loads(retry)
        except Exception:
            return {"page_type": "no_jobs", "jobs": [], "reason": "LLM 返回无法解析"}


def _normalize_jobs(raw_jobs, lead: dict, page_url: str, source_prefix: str = "网页解析") -> list:
    """把 LLM 返回的岗位整理成入库结构。"""
    out = []
    seen = set()
    for r in (raw_jobs or [])[:MAX_JOBS]:
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or "").strip()
        if not title:
            continue
        key = title.lower()
        if key in seen:
            continue
        seen.add(key)

        loc = str(r.get("location") or "").strip()
        jd = str(r.get("jd") or "").strip()[:1000]
        u = str(r.get("url") or "").strip()
        if not u.startswith("http"):
            u = page_url

        out.append({
            "company": lead.get("company") or "",
            "title": title,
            "location": loc,
            "jd": jd,
            "url": u,
            "source": f"{source_prefix}-{get_host(page_url)}",
            "publish_date": str(r.get("publish_date") or "").strip()[:20],
            "deadline": str(r.get("deadline") or "").strip()[:20],
            "parent_url": lead.get("url") or "",
            "detail_url": u,
            "job_key": make_job_key(lead.get("company") or "", title, u),
        })
    return out


# ── 任务表读写 ────────────────────────────────────────
def upsert_task(cur, url, host, company, status, page_type=None, error=None):
    cur.execute(
        """INSERT INTO collect_tasks (url, host, company, status, page_type, attempts, last_error, created_at, updated_at)
           VALUES (?,?,?,?,?,1,?,?,?)
           ON CONFLICT(url) DO UPDATE SET
               host=excluded.host,
               company=excluded.company,
               status=excluded.status,
               page_type=excluded.page_type,
               attempts=collect_tasks.attempts + 1,
               last_error=excluded.last_error,
               updated_at=excluded.updated_at""",
        (url, host, company, status, page_type, error, _now(), _now()),
    )


def job_exists(cur, job: dict) -> bool:
    """判断岗位是否已存在（job_key 或 同公司同链接同岗位名）。"""
    cur.execute(
        "SELECT id FROM jobs WHERE job_key=? OR (company=? AND url=? AND title=?)",
        (job["job_key"], job["company"], job["url"], job["title"]),
    )
    return cur.fetchone() is not None


def _norm_title(title) -> str:
    return re.sub(r"[\s\-—_/·|（）()]+", "", str(title or "")).lower()


def _norm_jd(jd) -> str:
    return re.sub(r"[\s，。；、：:,.;!！?？【】\[\]（）()\-—_/]+", "", str(jd or ""))


def find_similar_job(cur, job: dict):
    """找「同公司 + 同岗位名 + JD 高度相似」的已有岗位。
    用于合并同一岗位在多城市重复发布的情况；同名但 JD 不同的（不同组同名岗）不算重复。"""
    from difflib import SequenceMatcher

    company = (job.get("company") or "").strip()
    title = _norm_title(job.get("title"))
    jd = _norm_jd(job.get("jd"))
    if not company or not title or len(jd) < 30:
        return None
    rows = cur.execute(
        "SELECT id, title, jd, location FROM jobs WHERE company=? AND parse_tier IS NOT NULL",
        (company,),
    ).fetchall()
    for r in rows:
        if _norm_title(r["title"]) != title:
            continue
        other = _norm_jd(r["jd"])
        if len(other) < 30:
            continue
        if SequenceMatcher(None, jd[:800], other[:800]).ratio() >= 0.85:
            return r
    return None


def merge_locations(cur, job_id: int, new_location):
    """把重复岗位的新城市合并到已有岗位的 location 里（去重）。"""
    loc = str(new_location or "").strip()
    if not loc:
        return
    row = cur.execute("SELECT location FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        return
    old = str(row["location"] or "").strip()
    parts = [x.strip() for x in re.split(r"\s*/\s*", old) if x.strip()]
    if loc in parts:
        return
    merged = " / ".join(parts + [loc]) if parts else loc
    cur.execute("UPDATE jobs SET location=? WHERE id=?", (merged, job_id))


def save_job(cur, job: dict, score=None, reason: str = "", parse_tier: str = "text") -> bool:
    """写入一条岗位（带匹配分一起入库）；已存在或 JD 无效返回 False。"""
    from tools.jd_analyzer import jd_is_valid
    # 入库前校验：JD 为空/过短/占位文案的岗位不落库（列表页只拿到标题的情况）
    if not jd_is_valid(job.get("jd")):
        return False
    if job_exists(cur, job):
        return False
    # 同公司同岗位名且 JD 几乎一致的跨城市重发岗位：合并地点，不重复入库
    dup = find_similar_job(cur, job)
    if dup:
        merge_locations(cur, dup["id"], job.get("location"))
        return False
    from tools.job_quality import classify_low_quality
    is_low, low_reason = classify_low_quality(job.get("jd"))
    cur.execute(
        """INSERT INTO jobs
           (company, title, location, jd, url, source, publish_date, deadline, status,
            match_score, match_reason,
            job_key, source_type, parse_tier, detail_url, parent_url, created_at,
            is_low_quality, low_quality_reason)
           VALUES (?,?,?,?,?,?,?,?, '新推荐', ?, ?, ?, 'web', ?, ?, ?, ?, ?, ?)""",
        (
            job["company"], job["title"], job["location"], job["jd"], job["url"],
            job["source"], job["publish_date"], job["deadline"],
            score, reason,
            job["job_key"], parse_tier, job["detail_url"], job["parent_url"], _now(),
            int(is_low), low_reason,
        ),
    )
    return True


def _get_profile():
    """读最新画像；没有返回 None。"""
    conn = get_conn()
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM profiles ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    return dict(row) if row else None


def _score_job(job: dict, profile: dict) -> dict:
    """调用 jd_analyzer 给单个岗位打分。返回 {score, reason}，失败或 JD 无效时 score=None。"""
    try:
        from tools.jd_analyzer import analyze_job
        r = analyze_job(job, profile)
        if r.get("score") is None:
            return {"score": None, "reason": r.get("reason", "")}
        return {"score": int(r["score"]), "reason": r.get("reason", "")}
    except Exception as e:
        return {"score": None, "reason": "", "error": str(e)[:120]}


# ── 线索选择 ──────────────────────────────────────────
def select_leads(limit: int, force: bool = False) -> list:
    """从 jobs 表里挑关键词线索（T1 通道、按 URL 去重、跳过已处理的）。"""
    conn = get_conn()
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT id, company, title, url, jd FROM jobs WHERE url IS NOT NULL AND url != ''"
    ).fetchall()

    done_urls = set()
    if not force:
        for r in cur.execute("SELECT url FROM collect_tasks WHERE status != 'failed'").fetchall():
            done_urls.add(r["url"])

    # 先按关键词筛出候选（只匹配 title），P0 优先于 P1
    candidates = []
    for r in rows:
        ok, pri = match_lead(r["title"] or "")
        if ok:
            candidates.append((pri, r))
    candidates.sort(key=lambda x: (x[0], x[1]["id"]))

    leads = []
    seen_norm = set()
    for pri, r in candidates:
        url = unwrap_url((r["url"] or "").strip())
        tier, _ = classify_url(url)
        if tier != "T1":
            continue
        if url in done_urls:
            continue
        norm = normalize_url(url)
        if norm in seen_norm:
            continue
        seen_norm.add(norm)
        leads.append({
            "id": r["id"], "company": r["company"], "title": r["title"],
            "url": url, "priority": pri,
        })
        if len(leads) >= limit:
            break

    conn.close()
    return leads


# ── 批量执行 ──────────────────────────────────────────
def run_batch(limit: int = 10, force: bool = False, headless: bool = True) -> dict:
    leads = select_leads(limit, force)
    print(f"\n[T1 文本解析] 选中 {len(leads)} 条线索")
    if not leads:
        print("没有需要处理的线索。")
        return {"total": 0}

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("INSERT INTO collect_runs (started_at, total) VALUES (?, ?)", (_now(), len(leads)))
    run_id = cur.lastrowid
    conn.commit()

    stats = {"total": len(leads), "text_done": 0, "pending_vision": 0,
             "skipped": 0, "failed": 0, "jobs_added": 0, "jobs_dup": 0,
             "jobs_no_jd": 0, "scored": 0, "score_failed": 0}

    # 先读画像：有画像才能给新岗位打分（分数和岗位一起入库）
    profile = _get_profile()
    if not profile:
        print("  ⚠ 还没有画像，新岗位将不带分数入库（之后可补打分）")

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=headless)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
        )
        page = context.new_page()

        for i, lead in enumerate(leads, 1):
            url = lead["url"]
            host = get_host(url)
            print(f"\n[{i}/{len(leads)}] {lead['company']} | {url[:90]}")

            try:
                info = fetch_page(page, url)

                # 登录墙 / 图片型页面直接判定，省一次 LLM 调用
                text_head = info["text"][:500]
                if info["has_password"] or "扫码登录" in text_head or "登录后查看" in text_head:
                    page_type, res = "login_wall", {"jobs": [], "reason": "检测到登录墙"}
                elif len(info["text"]) < 400 and info.get("img_count", 0) >= 5:
                    page_type, res = "image_only", {"jobs": [], "reason": "正文以图片为主，需视觉/OCR"}
                else:
                    res = classify_and_extract(info, lead["company"])
                    page_type = str(res.get("page_type") or "no_jobs").strip()

                jobs = _normalize_jobs(res.get("jobs"), lead, info["final_url"])

                if page_type in ("job_list", "article_with_jobs") and jobs:
                    added = dup = scored = score_failed = no_jd = 0
                    for j in jobs:
                        # 入库前校验：没有有效 JD 的岗位（列表页只有标题）不入库、不打分
                        if not jd_is_valid(j.get("jd")):
                            no_jd += 1
                            continue
                        # 先查重：已存在的岗位不再浪费 LLM 打分
                        if job_exists(cur, j):
                            dup += 1
                            continue
                        score, reason = None, ""
                        if profile:
                            r = _score_job(j, profile)
                            if r.get("score") is not None:
                                score, reason = r["score"], r.get("reason", "")
                                scored += 1
                            else:
                                score_failed += 1
                        # 分数与岗位一起入库
                        if save_job(cur, j, score, reason):
                            added += 1
                        else:
                            dup += 1
                    conn.commit()
                    stats["jobs_added"] += added
                    stats["jobs_dup"] += dup
                    stats["jobs_no_jd"] += no_jd
                    stats["scored"] += scored
                    stats["score_failed"] += score_failed
                    stats["text_done"] += 1
                    upsert_task(cur, url, host, lead["company"], "text_done", page_type)
                    print(f"   → {page_type}，提取 {len(jobs)} 个岗位，新增 {added}（重复 {dup}，无JD跳过 {no_jd}），打分 {scored}（失败 {score_failed}）")
                elif page_type in ("requires_interaction", "image_only"):
                    stats["pending_vision"] += 1
                    upsert_task(cur, url, host, lead["company"], "pending_vision", page_type)
                    print(f"   → {page_type}，进入视觉兜底队列")
                elif page_type == "login_wall":
                    stats["skipped"] += 1
                    upsert_task(cur, url, host, lead["company"], "skipped", page_type)
                    print(f"   → login_wall，跳过")
                else:
                    stats["skipped"] += 1
                    upsert_task(cur, url, host, lead["company"], "skipped", page_type)
                    print(f"   → {page_type}，无岗位，跳过（{res.get('reason', '')[:40]}）")
                conn.commit()

            except Exception as e:
                stats["failed"] += 1
                try:
                    upsert_task(cur, url, host, lead["company"], "failed", None, str(e)[:300])
                    conn.commit()
                except Exception:
                    pass
                print(f"   ✗ 失败: {str(e)[:120]}")

            # 慢速拟人：随机间隔
            time.sleep(random.uniform(1.5, 3.0))

        browser.close()

    cur.execute(
        """UPDATE collect_runs SET finished_at=?, processed=?, added=?, skipped=?, failed=?
           WHERE id=?""",
        (_now(), stats["text_done"] + stats["pending_vision"] + stats["skipped"] + stats["failed"],
         stats["jobs_added"], stats["skipped"], stats["failed"], run_id),
    )
    conn.commit()
    conn.close()

    print(f"\n[T1 文本解析] 完成：{json.dumps(stats, ensure_ascii=False)}")
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="T1 文本解析管线")
    ap.add_argument("--limit", type=int, default=10, help="本次处理多少条线索")
    ap.add_argument("--force", action="store_true", help="忽略已完成任务，强制重跑")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口（调试用）")
    args = ap.parse_args()
    run_batch(limit=args.limit, force=args.force, headless=not args.headed)
