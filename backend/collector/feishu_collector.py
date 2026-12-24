"""
飞书招聘（*.jobs.feishu.cn）采集器（T0：平台化招聘系统）。

现状：飞书门户的岗位搜索接口带反爬签名（_signature / CSRF），直连 HTTP 会 405，
      必须让浏览器自己发请求。做法：用 Playwright 打开岗位列表页（带 current/limit 参数），
      拦截页面自己拿到的 200 JSON 响应（内含 title/description/requirement/city_list/publish_time），
      拿到后照北森的入库流程：关键词过滤 → 时间预筛 → 去重 → 打分 → 入库。

用法（在 backend 目录下）：
  python -m collector.feishu_collector --limit 3
  python -m collector.feishu_collector --dry-run
"""
import argparse
import json
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

from collector.keyword_rules import match_title

SOURCE_NAME = "飞书招聘"
PAGE_LIMIT = 100          # 每页条数（页面 URL 的 limit 参数）
MAX_PAGES = 3
MAX_JOBS_PER_SITE = 100
WAIT_SECONDS = 15         # 等页面自己拿到 200 响应的最长时间

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")


def _portal_info(url):
    """拆出门户地址、域名与岗位站点前缀（如 /581609）。"""
    raw = (url or "").strip()
    if "://" not in raw:
        raw = "https://" + raw
    p = urlparse(raw)
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    origin = f"{p.scheme or 'https'}://{host}"
    path = p.path or "/"
    if "/position" in path:
        prefix = path.split("/position")[0]
    else:
        prefix = path.rstrip("/")
    return origin, host, prefix or ""


def _ms_to_date(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _build_jd(desc, req):
    parts = []
    if desc:
        parts.append("【职位描述】\n" + str(desc).strip())
    if req:
        parts.append("【职位要求】\n" + str(req).strip())
    return "\n\n".join(parts)[:3000]


def _parse_item(j, origin, prefix, company_name, detail_base):
    from collector.text_parser import make_job_key

    jid = str(j.get("id") or "").strip()
    title = str(j.get("title") or "").strip()
    if not jid or not title:
        return None
    locs = []
    for c in (j.get("city_list") or []):
        name = c.get("name") if isinstance(c, dict) else str(c)
        if name:
            locs.append(str(name).strip())
    detail_url = f"{origin}{prefix}/position/{jid}/detail"
    job = {
        "company": company_name,
        "title": title,
        "location": " / ".join(locs),
        "jd": _build_jd(j.get("description"), j.get("requirement")),
        "url": detail_url,
        "source": SOURCE_NAME,
        "publish_date": _ms_to_date(j.get("publish_time")),
        "deadline": "",
        "job_key": make_job_key(company_name, title, detail_url),
        "detail_url": detail_url,
        "parent_url": detail_base,
    }
    return job


def collect_feishu(base_url, company_name, max_jobs=MAX_JOBS_PER_SITE,
                   filter_keyword=True, browser=None):
    """
    采集一个飞书招聘门户的真实岗位。
    base_url: 飞书门户岗位页地址，如 https://xxx.jobs.feishu.cn/581609/position/list
    browser: 可选，外部传入的 Playwright browser 以复用（不传则内部启停）
    返回：岗位列表（字段对齐 jobs 表）
    """
    from playwright.sync_api import sync_playwright

    origin, _host, prefix = _portal_info(base_url)
    path = (urlparse(base_url if "://" in base_url else "https://" + base_url).path or "/")
    # 列表页路径：线索给的路径可能就是列表页；若是门户首页/站点前缀，再试补 /position/list
    paths = [path if path and path != "/" else "/position/list"]
    if "/position" not in paths[0]:
        alt = (paths[0].rstrip("/") + "/position/list")
        if alt not in paths:
            paths.append(alt)

    own = browser is None
    if own:
        pw = sync_playwright().start()
        browser = pw.chromium.launch(channel="msedge", headless=True)

    jobs, seen_ids = [], set()
    context = None
    try:
        context = browser.new_context(user_agent=UA, locale="zh-CN")
        page = context.new_page()

        captured = []   # [(list, count)]

        def on_response(resp):
            if "/api/" not in resp.url or resp.status != 200:
                return
            try:
                body = resp.text()
                if "job_post_list" not in body:
                    return
                d = json.loads(body)
            except Exception:
                return
            data = d.get("data") if isinstance(d, dict) else None
            if isinstance(data, dict) and isinstance(data.get("job_post_list"), list):
                captured.append((data["job_post_list"], int(data.get("count") or len(data["job_post_list"]))))

        page.on("response", on_response)

        got_any = False
        for list_path in paths:
            if got_any:
                break
            for page_no in range(1, MAX_PAGES + 1):
                before = len(captured)
                list_url = f"{origin}{list_path}?current={page_no}&limit={PAGE_LIMIT}"
                try:
                    page.goto(list_url, wait_until="domcontentloaded", timeout=45000)
                except Exception as e:
                    print(f"  [{company_name}] 打开失败: {str(e)[:80]}")
                    break
                deadline = time.time() + WAIT_SECONDS
                while time.time() < deadline and len(captured) == before:
                    page.wait_for_timeout(800)
                if len(captured) == before:
                    break
                got_any = True

                rows, count = captured[-1]
                total_count = count
                for r in rows:
                    jid = str(r.get("id") or "").strip()
                    if not jid or jid in seen_ids:
                        continue
                    seen_ids.add(jid)
                    title = str(r.get("title") or "").strip()
                    if filter_keyword and not match_title(title):
                        continue
                    job = _parse_item(r, origin, prefix, company_name, base_url)
                    if job:
                        jobs.append(job)
                        if len(jobs) >= max_jobs:
                            return jobs
                if len(rows) < PAGE_LIMIT or (total_count is not None and len(seen_ids) >= total_count):
                    break
        if not got_any:
            print(f"  [{company_name}] 未捕获到岗位列表响应（可能无岗位或被反爬拦截）")
        return jobs
    finally:
        if context:
            try:
                context.close()
            except Exception:
                pass
        if own:
            browser.close()
            pw.stop()


# ── 批量采集飞书线索（入库 + 打分） ──────────────────────
def select_leads(limit=None):
    """从 jobs 表挑飞书线索（导航站原始记录：parse_tier 为空），关键词过滤 + 按站点去重。"""
    from database import get_conn
    from collector.keyword_rules import match_lead
    from collector.source_rules import unwrap_url

    conn = get_conn()
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT id, company, title, url FROM jobs WHERE parse_tier IS NULL ORDER BY id"
    ).fetchall()
    done = set()
    try:
        done = {
            r["url"]
            for r in cur.execute("SELECT url FROM collect_tasks WHERE status='t0_done'").fetchall()
        }
    except Exception:
        pass
    conn.close()

    candidates = []
    for r in rows:
        ok, pri = match_lead(r["title"] or "")
        if not ok:
            continue
        candidates.append((pri, r))
    candidates.sort(key=lambda x: (x[0], x[1]["id"]))

    sites = {}
    for _pri, r in candidates:
        url = unwrap_url(r["url"] or "")
        origin, host, prefix = _portal_info(url)
        if not host.endswith("jobs.feishu.cn"):
            continue
        site_key = origin + prefix
        if site_key in done or site_key in sites:
            continue
        sites[site_key] = {
            "id": r["id"],
            "company": r["company"],
            "url": url,
            "title": r["title"],
            "site_key": site_key,
        }
        if limit and len(sites) >= limit:
            break
    return list(sites.values())


def run_batch(limit=None, dry_run=False, max_jobs=MAX_JOBS_PER_SITE, recent_days=60):
    """对飞书站点线索批量采集：捕获岗位列表 → 时间预筛 → 去重 → 打分 → 入库（parse_tier='t0'）。"""
    from database import get_conn
    from collector.text_parser import job_exists, save_job, upsert_task
    from tools.jd_analyzer import analyze_job, jd_is_valid
    from playwright.sync_api import sync_playwright

    cutoff = (date.today() - timedelta(days=int(recent_days))).isoformat() if recent_days and int(recent_days) > 0 else ""

    leads = select_leads(limit)
    print(f"\n[飞书 T0] 选中 {len(leads)} 个飞书站点")

    profile = None
    conn = None
    cur = None
    if not dry_run:
        conn = get_conn()
        cur = conn.cursor()
        row = cur.execute("SELECT * FROM profiles ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            profile = dict(row)
        if not profile:
            print("  ⚠ 还没有画像，新岗位将不带分数入库（之后可补打分）")

    stats = {"sites": len(leads), "matched": 0, "old_skipped": 0, "added": 0, "dup": 0,
             "no_jd": 0, "scored": 0, "score_failed": 0}

    pw = sync_playwright().start()
    browser = pw.chromium.launch(channel="msedge", headless=True)
    try:
        for i, lead in enumerate(leads, 1):
            print(f"\n[{i}/{len(leads)}] {lead['company']} | {lead['url'][:90]}")
            try:
                jobs = collect_feishu(lead["url"], lead["company"], max_jobs=max_jobs, browser=browser)
            except Exception as e:
                print(f"  ✗ 采集失败: {e}")
                continue
            print(f"  命中关键词岗位 {len(jobs)} 个")
            stats["matched"] += len(jobs)

            if cutoff:
                kept = [j for j in jobs if not j.get("publish_date") or j["publish_date"] >= cutoff]
                old_skipped = len(jobs) - len(kept)
                jobs = kept
            else:
                old_skipped = 0
            stats["old_skipped"] += old_skipped
            if old_skipped:
                print(f"  其中 {old_skipped} 个发布时间早于近 {recent_days} 天，跳过；保留 {len(jobs)} 个")

            if dry_run:
                for j in jobs[:5]:
                    print(f"    · {j['title']} | {j['location']} | {j['publish_date']} | JD:{len(j['jd'])}")
                if len(jobs) > 5:
                    print(f"    ... 共 {len(jobs)} 个")
                continue

            added = dup = no_jd = scored = score_failed = 0
            for j in jobs:
                if not jd_is_valid(j.get("jd")):
                    no_jd += 1
                    continue
                if job_exists(cur, j):
                    dup += 1
                    continue
                score, reason = None, ""
                if profile:
                    try:
                        r = analyze_job(j, profile)
                        if r.get("score") is not None:
                            score, reason = r["score"], r.get("reason", "")
                            scored += 1
                        else:
                            score_failed += 1
                    except Exception as e:
                        score_failed += 1
                        print(f"    ✗ 打分失败 {j['title'][:20]}: {e}")
                if save_job(cur, j, score, reason, parse_tier="t0"):
                    added += 1
                else:
                    dup += 1
            conn.commit()
            stats["added"] += added
            stats["dup"] += dup
            stats["no_jd"] += no_jd
            stats["scored"] += scored
            stats["score_failed"] += score_failed
            print(f"  → 新增 {added}（重复 {dup}，无JD跳过 {no_jd}），打分 {scored}（失败 {score_failed}）")
            try:
                _origin, host, _prefix = _portal_info(lead["url"])
                upsert_task(cur, lead["site_key"], host, lead["company"], "t0_done", "feishu")
                conn.commit()
            except Exception as e:
                print(f"  ⚠ 记录任务状态失败: {e}")
            time.sleep(0.8)
    finally:
        browser.close()
        pw.stop()
        if conn:
            conn.close()

    print(f"\n[飞书 T0] 完成：{json.dumps(stats, ensure_ascii=False)}")
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="飞书招聘（jobs.feishu.cn）T0 采集器")
    ap.add_argument("--limit", type=int, default=None, help="本次处理多少个站点（默认全部）")
    ap.add_argument("--max-jobs", type=int, default=MAX_JOBS_PER_SITE, help="单站点最多取多少条")
    ap.add_argument("--recent-days", type=int, default=60, help="只入库近 N 天发布的岗位（0=不限）")
    ap.add_argument("--dry-run", action="store_true", help="只采集打印，不写数据库")
    args = ap.parse_args()
    run_batch(limit=args.limit, dry_run=args.dry_run, max_jobs=args.max_jobs, recent_days=args.recent_days)
