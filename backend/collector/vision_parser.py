"""
T2 视觉智能体兜底：
  处理 collect_tasks 中 status='pending_vision' 的页面
  （image_only 图片型推文 / requires_interaction 需要点击的 SPA 页）

流程：
  打开网页 → 截图 → 多模态模型看图输出动作（click / scroll / extract / give_up）
  → Playwright 执行动作 → 循环（最多 6 步）
  → extract 后：规范化 → 查重 → 打分 → 入库（parse_tier='vision'）

用法（在 backend 目录下）：
  python -m collector.vision_parser --limit 5
"""
import argparse
import base64
import json
import random
import re
import time

from playwright.sync_api import sync_playwright

from database import get_conn
from tools.llm_client import chat_vision
from tools.jd_analyzer import jd_is_valid
from collector.source_rules import get_host
from collector.text_parser import (
    _get_profile, _score_job, _normalize_jobs,
    job_exists, save_job, upsert_task, _now,
)

MAX_STEPS = 6
MAX_JOBS = 10
VIEWPORT = {"width": 900, "height": 1200}

SYSTEM_PROMPT = """你是浏览器视觉智能体。给你当前网页的截图（视口 900x1200 像素），你需要找到并提取目标岗位：Agent 开发 / 全栈开发（开发语言 Java 或 Python）。

每次只输出一个动作，必须是合法 JSON：
{
  "action": "click | scroll | extract | give_up",
  "x": 0,
  "y": 0,
  "jobs": [{"title": "岗位名", "location": "地点", "jd": "职责/要求摘要", "url": "岗位链接", "publish_date": "发布日期 YYYY-MM-DD（没有就空）", "deadline": "截止日期 YYYY-MM-DD（没有就空）"}],
  "reason": "一句话说明"
}

动作规则：
- extract：当前截图里已经能看到岗位列表/岗位名称（包括招聘海报图片里的岗位文字）→ 提取最多 10 个相关岗位
- click：需要点击入口（如"校园招聘""职位""岗位""搜索"）才能看到岗位 → x,y 给出该元素中心的视口像素坐标
- scroll：岗位信息可能在下方（长图文/长列表）→ 向下滚动
- give_up：确认没有相关岗位、或需要登录/验证码、或多次尝试无进展

jobs 字段要求（目标岗位：Agent 开发 / 全栈开发，语言 Java 或 Python）：
【保留】
- Agent 开发 / 智能体开发 / Agentic 工程
- AI 应用开发（LLM、RAG、大模型应用、AIGC）
- 全栈开发（Java 或 Python 技术栈；JS + Java/Python 也算）
- Java 开发 / 后端、Python 开发 / 后端 / 服务端
- 校招 / 实习 / 应届均可；未限定语言的技术开发岗也保留
【排除】
- 非开发岗：产品、运营、销售、市场、职能、HR、财务、商务、非技术管培
- 方向不符的开发岗：测试/QA、运维/SRE、实施/技术支持/售前、数据标注/数据运营、
  嵌入式/硬件/芯片/驱动、纯前端/UI
- 纯算法研究：推荐算法、CV、搜广推、信号处理（除非明确 Agent / 大模型应用）
- 语言不符：明确要求 C++/C#/Go/PHP/Rust 等为主且不涉及 Java/Python
其他要求：
- 岗位名要具体（如"Java开发工程师"），不要把整段文字当岗位名
- jd 写职责/要求摘要（最多 500 字），没有就留空
- url 只有页面明确出现链接时才填，否则留空
- 没有符合条件的岗位时 jobs 返回 []
只输出 JSON，不要输出其他文字。"""


def _parse_json(reply: str) -> dict:
    """从模型回复里提取 JSON（容忍 ```json 包裹）。"""
    if not reply:
        return {}
    s = reply.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S)
    if m:
        s = m.group(1)
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
    return {}


def _select_tasks(limit: int) -> list:
    conn = get_conn()
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT * FROM collect_tasks WHERE status='pending_vision' ORDER BY id LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _run_one(page, context, task: dict, profile, stats: dict):
    """处理单个 pending_vision 任务。"""
    url = task["url"]
    company = task.get("company") or ""
    host = task.get("host") or get_host(url)
    conn = get_conn()
    cur = conn.cursor()

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        page.wait_for_timeout(2000)

        extracted = None
        last_reason = ""
        last_action = None
        repeat_count = 0
        for step in range(1, MAX_STEPS + 1):
            png = page.screenshot(type="png")
            b64 = base64.b64encode(png).decode()
            try:
                visible = (page.inner_text("body") or "")[:600]
            except Exception:
                visible = ""

            user_content = [
                {"type": "text", "text": (
                    f"网页地址: {page.url}\n公司线索: {company}\n当前步骤: {step}/{MAX_STEPS}\n"
                    f"当前页面可见文字（可能不完整）: {visible[:400]}\n\n"
                    f"请根据截图决定下一步动作，只输出 JSON。"
                )},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
            ]
            reply = chat_vision([
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ])
            res = _parse_json(reply)
            action = str(res.get("action") or "").strip().lower()
            last_reason = str(res.get("reason") or "")[:100]
            print(f"     step {step}: {action or '?'} | {last_reason}")

            # 连续相同动作且页面没变化 → 提前放弃，避免死循环烧 token
            sig = (action, res.get("x"), res.get("y"))
            if sig == last_action:
                repeat_count += 1
                if repeat_count >= 3:
                    print("     ⚠ 连续相同动作无进展，提前结束")
                    break
            else:
                repeat_count = 0
                last_action = sig

            if action == "extract":
                extracted = res.get("jobs") or []
                break
            elif action == "click":
                try:
                    x = int(float(res.get("x", 0)))
                    y = int(float(res.get("y", 0)))
                except Exception:
                    x = y = 0
                x = max(0, min(x, VIEWPORT["width"] - 1))
                y = max(0, min(y, VIEWPORT["height"] - 1))
                before_pages = len(context.pages)
                old_url = page.url
                page.mouse.click(x, y)
                page.wait_for_timeout(2500)
                # 点击可能打开新标签页：切换到新页面
                if len(context.pages) > before_pages:
                    new_page = context.pages[-1]
                    try:
                        new_page.wait_for_load_state("domcontentloaded", timeout=15000)
                    except Exception:
                        pass
                    new_page.wait_for_timeout(1500)
                    page = new_page
                    print(f"     ↪ 切换到新标签页: {page.url[:80]}")
                elif page.url != old_url:
                    print(f"     ↪ 页面跳转: {page.url[:80]}")
            elif action == "scroll":
                page.mouse.wheel(0, 900)
                page.wait_for_timeout(1500)
            elif action == "give_up":
                break
            else:
                # 无法识别动作，尝试滚动一次
                page.mouse.wheel(0, 900)
                page.wait_for_timeout(1500)

        if extracted:
            jobs = _normalize_jobs(extracted, {"company": company, "url": url}, page.url, "视觉解析")
            added = dup = scored = score_failed = no_jd = 0
            for j in jobs:
                # 入库前校验：没有有效 JD 的岗位不入库、不打分
                if not jd_is_valid(j.get("jd")):
                    no_jd += 1
                    continue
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
                if save_job(cur, j, score, reason, parse_tier="vision"):
                    added += 1
                else:
                    dup += 1
            conn.commit()
            stats["jobs_added"] += added
            stats["jobs_dup"] += dup
            stats["jobs_no_jd"] = stats.get("jobs_no_jd", 0) + no_jd
            stats["scored"] += scored
            stats["score_failed"] += score_failed
            stats["vision_done"] += 1
            upsert_task(cur, url, host, company, "vision_done", "vision_extract")
            print(f"   → 提取 {len(jobs)} 个岗位，新增 {added}（重复 {dup}，无JD跳过 {no_jd}），打分 {scored}（失败 {score_failed}）")
        else:
            stats["skipped"] += 1
            upsert_task(cur, url, host, company, "skipped", "vision_give_up", last_reason)
            print(f"   → 未提取到岗位（{last_reason}）")
        conn.commit()

    except Exception as e:
        stats["failed"] += 1
        try:
            upsert_task(cur, url, host, company, "failed", "vision_error", str(e)[:300])
            conn.commit()
        except Exception:
            pass
        print(f"   ✗ 失败: {str(e)[:120]}")
    finally:
        conn.close()


def run_vision_batch(limit: int = 5, headless: bool = True) -> dict:
    tasks = _select_tasks(limit)
    print(f"\n[T2 视觉兜底] 选中 {len(tasks)} 条 pending_vision 任务")
    if not tasks:
        print("没有待处理任务。")
        return {"total": 0}

    profile = _get_profile()
    if not profile:
        print("  ⚠ 还没有画像，新岗位将不带分数入库")

    stats = {"total": len(tasks), "vision_done": 0, "skipped": 0, "failed": 0,
             "jobs_added": 0, "jobs_dup": 0, "jobs_no_jd": 0, "scored": 0, "score_failed": 0}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=headless)
        context = browser.new_context(
            viewport=VIEWPORT,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        )
        page = context.new_page()
        for i, task in enumerate(tasks, 1):
            print(f"\n[{i}/{len(tasks)}] {task.get('company')} | {task['url'][:90]}  ({task.get('page_type')})")
            _run_one(page, context, task, profile, stats)
            # 清理任务过程中打开的多余标签页，回到主页面
            while len(context.pages) > 1:
                try:
                    context.pages[-1].close()
                except Exception:
                    break
            page = context.pages[0]
            time.sleep(random.uniform(1.5, 3.0))
        browser.close()

    print(f"\n[T2 视觉兜底] 完成：{json.dumps(stats, ensure_ascii=False)}")
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="T2 视觉智能体兜底")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    run_vision_batch(limit=args.limit, headless=not args.headed)
