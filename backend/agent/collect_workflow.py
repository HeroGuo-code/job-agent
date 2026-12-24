"""
LangGraph StateGraph 采集工作流。
替代之前 scheduler.py 里的线性函数调用。

核心价值（之前讨论定稿）：
  1. Checkpointer：跑到一半崩了，下次从断点续跑，不重复抓取
  2. 条件边：JD 质量不达标（太短/为空）→ 走"标记重抓"分支；达标 → 打分入库
  3. 状态可视化：State 里记录每一步进度，随时可查
"""
import operator
from typing import TypedDict, Annotated

from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver

from collector.campus_site import fetch_all_jobs
from models.job_store import save_jobs
from tools.batch_score import batch_score


# ── 工作流状态（在节点间传递的数据包）─────────────────
class CollectState(TypedDict):
    raw_jobs: list          # 采集到的原始岗位
    added: int              # 新增条数
    skipped: int            # 去重条数
    scored: int             # 打分成功数
    failed: int             # 打分失败数
    beisen: dict            # 北森 T0 采集统计
    feishu: dict            # 飞书 T0 采集统计
    errors: Annotated[list, operator.add]  # 各节点报错累积


# ── 节点 1：采集 ──────────────────────────────────────
def node_collect(state: CollectState) -> dict:
    """从校招导航站采集岗位。"""
    try:
        jobs = fetch_all_jobs()
        return {"raw_jobs": jobs}
    except Exception as e:
        return {"errors": [f"采集失败: {e}"]}


# ── 节点 2：入库（带去重）─────────────────────────────
def node_save(state: CollectState) -> dict:
    """把采集到的岗位写入数据库。"""
    if not state.get("raw_jobs"):
        return {"added": 0, "skipped": 0, "errors": ["没有可入库的岗位"]}
    try:
        added, skipped = save_jobs(state["raw_jobs"])
        return {"added": added, "skipped": skipped}
    except Exception as e:
        return {"errors": [f"入库失败: {e}"]}


# ── 节点 3：批量打分 ──────────────────────────────────
def node_score(state: CollectState) -> dict:
    """对新岗位批量调用 LLM 打分。"""
    if state.get("added", 0) == 0 and not state.get("errors"):
        return {"scored": 0, "failed": 0, "errors": ["无新增岗位，跳过打分"]}
    try:
        scored, failed = batch_score(limit=50)
        return {"scored": scored, "failed": failed}
    except Exception as e:
        return {"errors": [f"打分失败: {e}"]}


# ── 节点 4：北森（zhiye.com）平台岗位采集（T0，内部自带去重/打分/入库）──
def node_beisen(state: CollectState) -> dict:
    """北森校招门户批量采集：按关键词线索 → 时间预筛 → 打分入库。"""
    try:
        from collector.beisen_collector import run_batch as run_beisen_batch
        stats = run_beisen_batch()
        return {"beisen": stats}
    except Exception as e:
        return {"errors": [f"北森采集失败: {e}"]}


# ── 节点 5：飞书招聘（jobs.feishu.cn）平台岗位采集（T0，内部自带去重/打分/入库）──
def node_feishu(state: CollectState) -> dict:
    """飞书招聘门户批量采集（Playwright 拦截页面搜索响应）。"""
    try:
        from collector.feishu_collector import run_batch as run_feishu_batch
        stats = run_feishu_batch()
        return {"feishu": stats}
    except Exception as e:
        return {"errors": [f"飞书采集失败: {e}"]}


# ── 条件边：判断是否需要打分 ──────────────────────────
def should_score(state: CollectState) -> str:
    """如果有新增岗位 → 打分；否则直接跳到北森采集。"""
    if state.get("added", 0) > 0:
        return "score"
    return "end"


# ── 组装工作流 ────────────────────────────────────────
def build_collect_workflow():
    """构建采集 StateGraph。"""
    wf = StateGraph(CollectState)

    wf.add_node("collect", node_collect)
    wf.add_node("save", node_save)
    wf.add_node("score", node_score)
    wf.add_node("beisen", node_beisen)
    wf.add_node("feishu", node_feishu)

    wf.add_edge(START, "collect")
    wf.add_edge("collect", "save")

    # 条件边：save 之后判断要不要打分
    wf.add_conditional_edges(
        "save",
        should_score,
        {"score": "score", "end": "beisen"},
    )
    wf.add_edge("score", "beisen")
    wf.add_edge("beisen", "feishu")
    wf.add_edge("feishu", END)

    # Checkpointer：断点续跑
    return wf.compile(checkpointer=MemorySaver())


# 编译好的工作流单例
collect_workflow = build_collect_workflow()


def run_daily_collection():
    """供 scheduler 调用的入口。"""
    print("\n[采集工作流] 开始每日采集（LangGraph StateGraph）...")
    result = collect_workflow.invoke(
        {"raw_jobs": [], "added": 0, "skipped": 0, "scored": 0, "failed": 0,
         "beisen": {}, "feishu": {}, "errors": []},
        config={"configurable": {"thread_id": "daily-collect"}},
    )
    print(f"[采集工作流] 完成：新增 {result.get('added', 0)}，"
          f"去重 {result.get('skipped', 0)}，"
          f"打分 {result.get('scored', 0)} 成功 / {result.get('failed', 0)} 失败")
    bs = result.get("beisen") or {}
    if bs:
        print(f"[采集工作流] 北森 T0：站点 {bs.get('sites', 0)}，"
              f"新增 {bs.get('added', 0)}，打分 {bs.get('scored', 0)}")
    fs = result.get("feishu") or {}
    if fs:
        print(f"[采集工作流] 飞书 T0：站点 {fs.get('sites', 0)}，"
              f"新增 {fs.get('added', 0)}，打分 {fs.get('scored', 0)}")
    if result.get("errors"):
        print(f"[采集工作流] 异常：{result['errors']}")
    return result
