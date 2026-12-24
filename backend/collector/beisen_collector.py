"""
北森（zhiye.com）招聘门户采集器（T0：平台化招聘系统）。

原理：北森门户前端通过公开 JSON 接口 POST /api/Jobad/GetJobAdPageList 拉岗位列表，
      返回里直接带岗位名、工作职责(Duty)、任职资格(Require)、地点、发布时间、学历等，
      不用打开浏览器，纯 HTTP 分页抓取即可（比 Moka 的 Playwright 方案更快更稳）。

用法（在 backend 目录下）：
  python -m collector.beisen_collector --limit 5          # 处理 5 个北森站点（入库 + 打分）
  python -m collector.beisen_collector --dry-run          # 只采集不入库
"""
import argparse
import gzip
import json
import re
import time
import urllib.request
from urllib.parse import urlparse

from collector.keyword_rules import match_title

API_PATH = "/api/Jobad/GetJobAdPageList"
PAGE_SIZE = 100
MAX_PAGES = 10          # 单类别最多翻多少页
MAX_JOBS_PER_SITE = 100  # 单站点最多取多少条命中岗位
SOURCE_NAME = "北森官网"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# 列表接口需要的展示字段（地点/发布时间/招聘类别等，不传会返回空）
DISPLAY_FIELDS = ["Category", "Kind", "LocId", "PostDate", "Degree", "WorkWeChatQrCode"]

# 岗位名末尾的编号，如「校招—车云系统工程师(J18637)」里的 (J18637)
_JOB_CODE_RE = re.compile(r"\s*[（(]\s*[A-Za-z]{1,4}[-_]?\d{2,}\s*[)）]\s*$")
_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")

# 北森招聘类别：1=社会招聘 2=校园招聘 3=实习生招聘
CATEGORY_DETAIL_PATH = {"1": "social/detail", "2": "campus/detail", "3": "campus/detail"}


def _parse_date(s):
    """北森空日期返回 0001-01-01T00:00:00，统一转成 YYYY-MM-DD 或空字符串。"""
    m = _DATE_RE.match(str(s or "").strip())
    if not m:
        return ""
    if int(m.group(1)) < 1990:
        return ""
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def _clean_title(title):
    return _JOB_CODE_RE.sub("", (title or "").strip()).strip()


def _parse_portal(url):
    """从线索链接里取门户根地址与域名。"""
    raw = (url or "").strip()
    if "://" not in raw:
        raw = "https://" + raw
    p = urlparse(raw)
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    origin = f"{p.scheme or 'https'}://{host}"
    if host.endswith("zhiye.com"):
        origin = f"https://{host}"
    return origin, host


def _guess_categories(url):
    """按链接路径猜测招聘类别；校园/实习类链接默认同时抓校招+实习。"""
    path = (urlparse(url if "://" in url else "https://" + url).path or "").lower()
    if "/social" in path:
        return ["1"]
    if "/intern" in path:
        return ["3"]
    return ["2", "3"]


def _fetch_page(origin, category, page_index, page_size=PAGE_SIZE, timeout=15):
    """调用北森岗位列表接口，拉一页数据。"""
    body = {
        "PageIndex": page_index,
        "PageSize": page_size,
        "Category": [str(category)],
        "KeyWords": "",
        "SpecialType": 0,
        "PortalId": "",
        "DisplayFields": DISPLAY_FIELDS,
    }
    req = urllib.request.Request(
        origin + API_PATH,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "User-Agent": UA,
            "Referer": origin + "/",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        # 部分站点会返回 gzip 压缩内容
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))


def _build_jd(duty, require, degree):
    """拼装 JD 正文：学历要求 + 工作职责 + 任职资格。"""
    parts = []
    if degree:
        parts.append(f"学历要求：{degree}")
    if duty:
        parts.append("【工作职责】\n" + str(duty).strip())
    if require:
        parts.append("【任职资格】\n" + str(require).strip())
    return "\n\n".join(parts)[:3000]


def collect_beisen(base_url, company_name, max_jobs=MAX_JOBS_PER_SITE,
                   categories=None, filter_keyword=True, page_size=PAGE_SIZE):
    """
    采集一个北森招聘门户的真实岗位（纯 HTTP，无浏览器）。
    base_url: 北森门户地址，如 https://cfit.zhiye.com/campus/jobs
    返回：岗位列表（字段对齐 jobs 表，另含 job_key / detail_url / parent_url）
    """
    from collector.text_parser import make_job_key

    origin, _host = _parse_portal(base_url)
    cats = categories or _guess_categories(base_url)
    jobs = []
    seen_ids = set()

    for cat in cats:
        for page_index in range(MAX_PAGES):
            try:
                data = _fetch_page(origin, cat, page_index, page_size)
            except Exception as e:
                print(f"  [{company_name}] category={cat} page={page_index} 请求失败: {e}")
                break
            rows = data.get("Data") or []
            if not rows:
                break

            for r in rows:
                jid = str(r.get("Id") or "").strip()
                raw_title = str(r.get("JobAdName") or "").strip()
                if not jid or not raw_title or jid in seen_ids:
                    continue
                title = _clean_title(raw_title)
                if not title:
                    continue
                if filter_keyword and not match_title(title):
                    continue
                seen_ids.add(jid)

                detail_url = f"{origin}/{CATEGORY_DETAIL_PATH.get(cat, 'campus/detail')}?jobAdId={jid}"
                locs = [str(x).strip() for x in (r.get("LocNames") or []) if str(x).strip()]
                jobs.append({
                    "company": company_name,
                    "title": title,
                    "location": " / ".join(locs),
                    "jd": _build_jd(r.get("Duty"), r.get("Require"), r.get("Degree")),
                    "url": detail_url,
                    "source": SOURCE_NAME,
                    "publish_date": _parse_date(r.get("PostDate")) or _parse_date(r.get("ChangeDate")),
                    "deadline": _parse_date(r.get("EndTime")),
                    "job_key": make_job_key(company_name, title, detail_url),
                    "detail_url": detail_url,
                    "parent_url": base_url,
                })
                if len(jobs) >= max_jobs:
                    print(f"  [{company_name}] 命中达到上限 {max_jobs}，停止")
                    return jobs

            if len(rows) < page_size:
                break
            time.sleep(0.5)

        time.sleep(0.5)

    return jobs


# ── 批量采集北森线索（入库 + 打分） ──────────────────────
def select_leads(limit=None):
    """从 jobs 表挑北森线索（导航站原始记录：parse_tier 为空），按关键词过滤 + 按站点去重。
    牛客跳转链接会先解开再判断是否北森域名。"""
    from database import get_conn
    from collector.keyword_rules import match_lead
    from collector.source_rules import unwrap_url

    conn = get_conn()
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT id, company, title, url FROM jobs "
        "WHERE parse_tier IS NULL ORDER BY id"
    ).fetchall()
    # 已处理过的站点记在 collect_tasks（status='t0_done'，url=站点根地址），跳过不重复抓
    done = set()
    try:
        done = {
            r["url"]
            for r in cur.execute("SELECT url FROM collect_tasks WHERE status='t0_done'").fetchall()
        }
    except Exception:
        pass
    conn.close()

    # 先用岗位方向关键词过滤线索（只匹配线索标题），P0 优先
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
        origin, host = _parse_portal(url)
        if not host or not host.endswith("zhiye.com") or "404" in url:
            continue
        if origin in done or host in sites:
            continue
        sites[host] = {
            "id": r["id"],
            "company": r["company"],
            "url": url,
            "title": r["title"],
        }
        if limit and len(sites) >= limit:
            break
    return list(sites.values())


def run_batch(limit=None, dry_run=False, max_jobs=MAX_JOBS_PER_SITE, recent_days=60):
    """对北森站点线索批量采集：命中岗位 → 时间预筛 → 去重 → 打分 → 入库（parse_tier='t0'）。
    recent_days: 只给近 N 天发布的岗位打分入库（0=不限）；发布时间为空的仍保留（入库后有兜底期）。"""
    from datetime import date, timedelta

    from database import get_conn
    from collector.text_parser import job_exists, save_job, upsert_task
    from tools.jd_analyzer import analyze_job, jd_is_valid

    cutoff = (date.today() - timedelta(days=int(recent_days))).isoformat() if recent_days and int(recent_days) > 0 else ""

    leads = select_leads(limit)
    print(f"\n[北森 T0] 选中 {len(leads)} 个北森站点")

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

    for i, lead in enumerate(leads, 1):
        print(f"\n[{i}/{len(leads)}] {lead['company']} | {lead['url'][:90]}")
        try:
            jobs = collect_beisen(lead["url"], lead["company"], max_jobs=max_jobs)
        except Exception as e:
            print(f"  ✗ 采集失败: {e}")
            continue
        print(f"  命中关键词岗位 {len(jobs)} 个")
        stats["matched"] += len(jobs)

        # 发布时间早于时间窗的岗位前端本来就不展示，直接跳过省打分成本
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
            # 分数与岗位一起入库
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
        # 标记该站点已处理，下次不重复抓
        try:
            origin, host = _parse_portal(lead["url"])
            upsert_task(cur, origin, host, lead["company"], "t0_done", "beisen")
            conn.commit()
        except Exception as e:
            print(f"  ⚠ 记录任务状态失败: {e}")
        time.sleep(0.8)

    if conn:
        conn.close()
    print(f"\n[北森 T0] 完成：{json.dumps(stats, ensure_ascii=False)}")
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="北森（zhiye.com）T0 采集器")
    ap.add_argument("--limit", type=int, default=None, help="本次处理多少个站点（默认全部）")
    ap.add_argument("--max-jobs", type=int, default=MAX_JOBS_PER_SITE, help="单站点最多取多少条")
    ap.add_argument("--recent-days", type=int, default=60, help="只入库近 N 天发布的岗位（0=不限）")
    ap.add_argument("--dry-run", action="store_true", help="只采集打印，不写数据库")
    args = ap.parse_args()
    run_batch(limit=args.limit, dry_run=args.dry_run, max_jobs=args.max_jobs, recent_days=args.recent_days)
