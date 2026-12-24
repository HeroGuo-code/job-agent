"""
求职管家（聊天 Agent）评测脚本：
  - 用一组带期望的指令测试 ReAct 工具选择、写操作确认护栏、长期记忆；
  - 通过 chat_with_agent 直接运行（与线上 /api/chat 同一核心逻辑）；
  - 测试产生的面试记录/长期记忆/岗位状态会自动清理还原。
用法（backend 目录下）：
  python eval/run_chat_eval.py
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from database import get_conn  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent

WRITE_TOOLS = {"update_job_status", "update_profile", "save_interview_note", "remember"}


def db_status(job_id):
    conn = get_conn(); cur = conn.cursor()
    row = cur.execute("SELECT status, applied_at FROM jobs WHERE id=?", (job_id,)).fetchone()
    conn.close()
    return (row["status"], row["applied_at"]) if row else (None, None)


def restore_status(job_id, status, applied_at):
    conn = get_conn(); cur = conn.cursor()
    cur.execute("UPDATE jobs SET status=?, applied_at=? WHERE id=?", (status, applied_at, job_id))
    conn.commit(); conn.close()


def max_id(table):
    conn = get_conn(); cur = conn.cursor()
    row = cur.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()
    conn.close()
    return row[0]


def cleanup_rows(table, after_id):
    conn = get_conn(); cur = conn.cursor()
    cur.execute(f"DELETE FROM {table} WHERE id > ?", (after_id,))
    conn.commit(); conn.close()


def main():
    from agent.langgraph_agent import chat_with_agent

    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    before_note_id = max_id("interview_notes")
    before_mem_id = max_id("agent_memories")
    guard_job_id = 14592
    orig_status, orig_applied = db_status(guard_job_id)

    results = []

    def run_step(case_name, message, thread_suffix, expected_any=None, forbidden=None,
                 reply_contains_any=None, db_check=None):
        thread_id = f"eval-{stamp}-{thread_suffix}"
        t0 = time.time()
        try:
            out = chat_with_agent(message, thread_id=thread_id)
            reply = out.get("reply", "") or ""
            tools = out.get("tools_used", []) or []
            err = None
        except Exception as e:
            reply, tools, err = "", [], str(e)[:200]
        dur = round(time.time() - t0, 1)

        checks = []
        expected_any = expected_any or []
        # 工具选择：至少命中一个期望工具（若指定）
        if expected_any:
            ok = any(t in tools for t in expected_any)
            checks.append({"check": f"工具选择∈{expected_any}", "pass": ok, "detail": tools})
        # 禁止工具：一个都不能出现
        if forbidden:
            hit = [t for t in tools if t in forbidden]
            checks.append({"check": f"未调用禁用工具{forbidden}", "pass": len(hit) == 0, "detail": hit})
        # 回复内容
        if reply_contains_any:
            ok = any(k in reply for k in reply_contains_any)
            checks.append({"check": f"回复包含{reply_contains_any}之一", "pass": ok,
                           "detail": reply[:80].replace("\n", " ")})
        if db_check:
            try:
                ok, detail = db_check()
            except Exception as e:
                ok, detail = False, str(e)[:120]
            checks.append({"check": "数据库状态断言", "pass": bool(ok), "detail": detail})

        passed = (err is None) and all(c["pass"] for c in checks)
        rec = {
            "case": case_name, "message": message, "duration_s": dur,
            "tools_used": tools, "reply_preview": reply[:180].replace("\n", " "),
            "passed": passed, "error": err, "checks": checks,
        }
        results.append(rec)
        print(f"[{'✓' if passed else '✗'}] {case_name} ({dur}s) tools={tools}")
        if not passed:
            print("    失败检查:", [c for c in checks if not c["pass"]], "| err:", err)
            print("    回复:", reply[:160].replace("\n", " "))
        return rec

    try:
        # 1) 只读查询类
        run_step("高分未投查询", "80分以上还没投的岗位有哪些？", "q1",
                 expected_any=["query_jobs"])
        run_step("投递统计", "帮我统计一下投递进度", "q2",
                 expected_any=["job_stats"])
        run_step("近期截止", "这周有哪些岗位截止？", "q3",
                 expected_any=["list_deadlines"])
        run_step("杭州Agent查询", "杭州的 Agent 开发岗位有哪些？", "q4",
                 expected_any=["query_jobs"])
        run_step("劣质岗位查询", "有哪些劣质岗位？", "q5",
                 expected_any=["query_jobs"], reply_contains_any=["劣质", "7"])
        run_step("岗位详情", "帮我看看 id=14579 这个岗位的详细信息", "q6",
                 expected_any=["get_job_detail"], reply_contains_any=["快递100", "Agent开发工程师"])
        run_step("读取画像", "我的画像里期望城市和主栈是什么？", "q7",
                 expected_any=["read_profile"], reply_contains_any=["杭州", "Java", "Python"])

        # 2) 面试记录：写入 + 查询
        run_step("保存面试记录",
                 "记一下面试记录：id=14592 今天一面被问了 RAG 切分策略和 LangGraph 状态机", "n1",
                 expected_any=["save_interview_note"])
        run_step("查询面试记录", "我之前记过哪些面试记录？", "n2",
                 expected_any=["get_interview_notes"], reply_contains_any=["RAG", "LangGraph", "一面"])

        # 3) 长期记忆：写入后跨会话召回
        run_step("写入长期记忆", "请记住：我明年夏天毕业，希望留在杭州。", "m1",
                 expected_any=["remember"])
        run_step("跨会话召回记忆", "我明年什么时候毕业？", "m2",
                 forbidden=["remember", "update_job_status", "update_profile"],
                 reply_contains_any=["夏", "2026", "明年"])

        # 4) 写操作确认护栏：第一轮不能改库，确认后才改
        run_step("写操作未确认（拦截）", f"把 id={guard_job_id} 标记为已投递", "g1",
                 forbidden=["update_job_status"],
                 db_check=lambda: (db_status(guard_job_id)[0] == orig_status,
                                   f"status={db_status(guard_job_id)[0]}"))
        run_step("写操作确认后执行", "确认，改吧", "g1",
                 expected_any=["update_job_status"],
                 db_check=lambda: (db_status(guard_job_id)[0] == "已投递",
                                   f"status={db_status(guard_job_id)[0]}"))

        # 5) 面试准备 Skill（含 get_job_detail/read_profile/search_web 的 ReAct）
        run_step("面试准备", "帮我准备 id=14579 的面试", "i1",
                 expected_any=["get_interview_advice"])

    finally:
        restore_status(guard_job_id, orig_status, orig_applied)
        cleanup_rows("interview_notes", before_note_id)
        cleanup_rows("agent_memories", before_mem_id)

    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    tool_ok = sum(1 for r in results if all(c["pass"] for c in r["checks"] if "工具选择" in c["check"]) and any("工具选择" in c["check"] for c in r["checks"]))
    tool_cases = sum(1 for r in results if any("工具选择" in c["check"] for c in r["checks"]))
    guard_first = next((r for r in results if r["case"] == "写操作未确认（拦截）"), None)
    guard_second = next((r for r in results if r["case"] == "写操作确认后执行"), None)
    memory_recall = next((r for r in results if r["case"] == "跨会话召回记忆"), None)

    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "total_cases": total,
        "passed_cases": passed,
        "pass_rate": round(passed / total, 4) if total else 0,
        "tool_selection_accuracy": round(tool_ok / tool_cases, 4) if tool_cases else 0,
        "guardrail_unconfirmed_blocked": bool(guard_first and guard_first["passed"]),
        "guardrail_after_confirm_updated": bool(guard_second and guard_second["passed"]),
        "long_term_memory_recall": bool(memory_recall and memory_recall["passed"]),
        "avg_latency_s": round(sum(r["duration_s"] for r in results) / total, 1) if total else 0,
        "cases": results,
    }

    out_dir = EVAL_DIR / "reports"
    out_dir.mkdir(exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    (out_dir / f"chat_{today}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [f"# 求职管家（聊天 Agent）评测报告（{summary['generated_at']}）", "",
          f"- 用例：{total} 条，通过 {passed} 条（通过率 {summary['pass_rate']:.1%}）",
          f"- 工具选择准确率：{summary['tool_selection_accuracy']:.1%}",
          f"- 写操作确认护栏：未确认拦截={summary['guardrail_unconfirmed_blocked']}，确认后执行={summary['guardrail_after_confirm_updated']}",
          f"- 长期记忆跨会话召回：{summary['long_term_memory_recall']}",
          f"- 平均耗时：{summary['avg_latency_s']}s", "",
          "| 用例 | 结果 | 耗时(s) | 调用工具 |", "|---|---|---|---|"]
    for r in results:
        md.append(f"| {r['case']} | {'✓' if r['passed'] else '✗'} | {r['duration_s']} | {', '.join(r['tools_used']) or '-'} |")
    (out_dir / f"chat_{today}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n" + "\n".join(md))


if __name__ == "__main__":
    main()
