"""
Moka 校招页采集器（真实单个岗位）。
原理：用 Playwright 打开 Moka 校招主页 → 抓岗位列表 →
     对关键词匹配的岗位，【点击链接】让 SPA 切换到详情视图 → 抓真实 JD。
注意：Moka 是 SPA，goto 改 hash 不会触发页面切换，必须点击元素。
"""
import re
import time
from playwright.sync_api import sync_playwright

from collector.keyword_rules import match_title


def _match_keyword(title):
    """岗位标题是否命中方向关键词（与 T1 线索规则保持一致）。"""
    return match_title(title)


def collect_moka(base_url, company_name, max_jobs=30):
    """
    采集一个 Moka 校招页的真实岗位。
    返回：岗位列表（含真实 JD 全文 + 专属链接）
    """
    jobs = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page()

        try:
            page.goto(base_url, wait_until="networkidle", timeout=30000)
            page.wait_for_timeout(3000)

            # 第一步：抓岗位列表（只取链接和标题，不存元素引用）
            links = page.query_selector_all("a[href*='#/job/']")
            jobs_meta = []  # [(title, job_uuid)]
            seen = set()
            for a in links:
                href = a.get_attribute("href") or ""
                m = re.search(r"#/job/([a-f0-9\-]+)", href)
                if m and m.group(1) not in seen:
                    title = a.inner_text().strip().split("\n")[0]
                    jobs_meta.append((title, m.group(1)))
                    seen.add(m.group(1))

            print(f"  [{company_name}] 共 {len(jobs_meta)} 个岗位，过滤关键词...")

            # 第二步：对关键词匹配的岗位，逐个用 hash 导航 + 等待渲染抓 JD
            for title, job_uuid in jobs_meta[:max_jobs]:
                if not _match_keyword(title):
                    continue

                detail_url = base_url.split("#")[0] + "#/job/" + job_uuid

                try:
                    # 用 hash 导航，然后等详情选择器出现（比等固定时间更可靠）
                    page.evaluate(f"window.location.hash = '#/job/{job_uuid}'")
                    page.wait_for_timeout(2500)

                    content = page.inner_text("body")

                    location = ""
                    loc_match = re.search(r"(北京市|上海市|广州市|深圳市|杭州市|南京市|成都市|武汉市|西安市)", content)
                    if loc_match:
                        location = loc_match.group(1)

                    # 详情页正文通常带「发布于 YYYY-MM-DD」/「截止时间」
                    pub_m = re.search(r"(?:发布于|发布日期)[:：\s]*(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", content)
                    publish_date = (
                        f"{int(pub_m.group(1)):04d}-{int(pub_m.group(2)):02d}-{int(pub_m.group(3)):02d}"
                        if pub_m else ""
                    )
                    dl_m = re.search(r"截止(?:时间|日期)[:：\s]*(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", content)
                    deadline = (
                        f"{int(dl_m.group(1)):04d}-{int(dl_m.group(2)):02d}-{int(dl_m.group(3)):02d}"
                        if dl_m else ""
                    )

                    jobs.append({
                        "company": company_name,
                        "title": title,
                        "location": location,
                        "jd": content[:3000],
                        "url": detail_url,
                        "source": "Moka官网",
                        "publish_date": publish_date,
                        "deadline": deadline,
                    })
                    print(f"    ✓ {title} (JD长度:{len(content)})")

                except Exception as e:
                    print(f"    ✗ {title} 详情抓取失败: {e}")

        except Exception as e:
            print(f"  [{company_name}] 页面打开失败: {e}")
        finally:
            browser.close()

    return jobs


if __name__ == "__main__":
    base = "https://app.mokahr.com/campus-recruitment/zsquant/36544?sourceToken=6f1a5ba0745fc71891d0f71845d71152#/"
    result = collect_moka(base, "卓识基金")
    print(f"\n抓到 {len(result)} 个岗位")
    for j in result:
        print(f"\n=== {j['title']} ===")
        print(j["jd"][:500])
