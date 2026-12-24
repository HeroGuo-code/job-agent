"""
打分/排序评测脚本：
  - 用人工标注黄金集评估 JD 打分排序效果
  - 指标：NDCG@10、Precision@5/10、Spearman、80+ 准确率、非后端误入率、硬排除合规、劣质岗位识别
  - 可选 --stability 做重复打分稳定性测试（选 6 个代表岗位，共额外 2 次重复调用）
用法（backend 目录下）：
  python eval/run_scoring_eval.py
  python eval/run_scoring_eval.py --stability
"""
import argparse
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from database import get_conn  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
GOLDEN = json.loads((EVAL_DIR / "golden_jobs.json").read_text(encoding="utf-8"))
BACKEND_ROLES = {"backend", "fullstack", "agent", "ai_app"}

REAL_COND = ("(source LIKE '%Moka%' OR parse_tier IN ('text','vision','t0')) "
             "AND match_score IS NOT NULL AND length(trim(COALESCE(jd,''))) >= 30")


def dcg(rels):
    return sum((2 ** r - 1) / math.log2(i + 2) for i, r in enumerate(rels))


def rankdata(values):
    """平均秩（处理并列）。"""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(x, y):
    rx, ry = rankdata(x), rankdata(y)
    n = len(x)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return round(num / den, 4) if den else 0.0


def load_jobs():
    conn = get_conn()
    cur = conn.cursor()
    rows = [dict(r) for r in cur.execute(
        f"""SELECT id, company, title, location, match_score, match_reason, status,
                   publish_date, is_low_quality, low_quality_reason, jd
            FROM jobs WHERE {REAL_COND} AND COALESCE(is_low_quality,0)=0
            ORDER BY match_score DESC, id DESC"""
    ).fetchall()]
    low_rows = [dict(r) for r in cur.execute(
        f"SELECT id, title, is_low_quality FROM jobs WHERE {REAL_COND} AND COALESCE(is_low_quality,0)=1"
    ).fetchall()]
    conn.close()
    return rows, low_rows


def run(stability=False):
    rows, low_rows = load_jobs()
    golden = GOLDEN["normal_jobs"]
    missing = [r["id"] for r in rows if str(r["id"]) not in golden]
    extra = [int(k) for k in golden if int(k) not in {r["id"] for r in rows}]

    scored = []
    for r in rows:
        g = golden.get(str(r["id"]), {"relevance": None, "role": "unknown"})
        scored.append({
            "id": r["id"], "company": r["company"], "title": r["title"],
            "location": r["location"], "score": r["match_score"],
            "reason": r["match_reason"], "publish_date": r["publish_date"],
            "relevance": g["relevance"], "role": g["role"],
        })

    ranked = sorted(scored, key=lambda x: (-(x["score"] or 0), -x["id"]))
    rels = [x["relevance"] or 0 for x in ranked]

    # 排序指标
    k10 = min(10, len(ranked))
    dcg10 = dcg(rels[:k10])
    idcg10 = dcg(sorted(rels, reverse=True)[:k10])
    ndcg10 = round(dcg10 / idcg10, 4) if idcg10 else 0.0
    precision5 = round(sum(1 for x in ranked[:5] if (x["relevance"] or 0) >= 2) / max(1, min(5, len(ranked))), 4)
    precision10 = round(sum(1 for x in ranked[:10] if (x["relevance"] or 0) >= 2) / max(1, k10), 4)
    sp = spearman([x["score"] or 0 for x in ranked], [x["relevance"] or 0 for x in ranked])

    # 岗位类型门控
    top10_non_backend = [x for x in ranked[:10] if x["role"] not in BACKEND_ROLES]
    non_backend_over45 = [x for x in ranked if x["role"] not in BACKEND_ROLES and (x["score"] or 0) > 45]
    hard_exclusion_high = [x for x in ranked if x["relevance"] == 0 and (x["score"] or 0) > 45]

    # 校准：80+ 里人工认为可投及以上的比例 / 高度匹配比例
    high80 = [x for x in ranked if (x["score"] or 0) >= 80]
    high80_good = [x for x in high80 if (x["relevance"] or 0) >= 2]
    high80_3 = [x for x in high80 if (x["relevance"] or 0) == 3]
    over80_with_rel_lt2 = [x for x in high80 if (x["relevance"] or 0) < 2]

    # 低分但人工高相关（漏排）
    top_rel3 = [x for x in ranked if x["relevance"] == 3]
    rel3_low = [x for x in top_rel3 if (x["score"] or 0) < 80]

    # 劣质岗位识别
    expected_low = set(GOLDEN.get("low_quality_expected", []))
    flagged_low = {r["id"] for r in low_rows if r["is_low_quality"]}
    low_tp = len(expected_low & flagged_low)
    low_fp = len(flagged_low - expected_low)
    low_fn = len(expected_low - flagged_low)

    result = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "dataset": {"normal_jobs": len(rows), "low_quality_jobs": len(low_rows),
                    "missing_labels": missing, "extra_labels": extra},
        "ranking": {
            "NDCG@10": ndcg10,
            "Precision@5": precision5,
            "Precision@10": precision10,
            "Spearman": sp,
        },
        "gating": {
            "top10_non_backend_count": len(top10_non_backend),
            "non_backend_over_45": [(x["id"], x["title"], x["score"], x["role"]) for x in non_backend_over45],
            "hard_exclusion_over_45": [(x["id"], x["title"], x["score"]) for x in hard_exclusion_high],
        },
        "calibration": {
            "score_ge_80_count": len(high80),
            "score_ge_80_relevance_ge_2_rate": round(len(high80_good) / len(high80), 4) if high80 else 0.0,
            "score_ge_80_relevance_eq_3_rate": round(len(high80_3) / len(high80), 4) if high80 else 0.0,
            "over80_but_relevance_lt2": [(x["id"], x["title"], x["score"], x["relevance"]) for x in over80_with_rel_lt2],
            "relevance_3_but_score_lt80": [(x["id"], x["title"], x["score"]) for x in rel3_low],
        },
        "low_quality_classification": {
            "expected": len(expected_low), "flagged": len(flagged_low),
            "TP": low_tp, "FP": low_fp, "FN": low_fn,
            "accuracy": round((low_tp + (len(low_rows) - len(expected_low) - low_fp)) / max(1, len(low_rows)), 4),
        },
        "top10": [
            {"rank": i + 1, "id": x["id"], "company": x["company"], "title": x["title"],
             "score": x["score"], "relevance": x["relevance"], "role": x["role"]}
            for i, x in enumerate(ranked[:10])
        ],
    }

    if stability:
        from tools.jd_analyzer import analyze_job
        conn = get_conn(); cur = conn.cursor()
        profile = dict(cur.execute("SELECT * FROM profiles ORDER BY id DESC LIMIT 1").fetchone())
        conn.close()
        sample_ids = [14579, 14592, 14577, 14573, 14590, 14608]
        stab = []
        for jid in sample_ids:
            row = next((r for r in rows if r["id"] == jid), None)
            if not row:
                continue
            runs = [row["match_score"]]
            for _ in range(2):
                try:
                    res = analyze_job(row, profile)
                    if res.get("score") is not None:
                        runs.append(int(res["score"]))
                except Exception:
                    pass
            if len(runs) >= 2:
                stab.append({
                    "id": jid, "title": row["title"], "scores": runs,
                    "mean": round(sum(runs) / len(runs), 2),
                    "range": max(runs) - min(runs),
                    "mae": round(sum(abs(a - b) for a in runs for b in runs) / (len(runs) ** 2), 2),
                })
        result["stability"] = {"sample_size": len(stab), "details": stab,
                               "avg_range": round(sum(s["range"] for s in stab) / len(stab), 2) if stab else 0}

    return result, scored


def render_markdown(result):
    r = result
    lines = []
    lines.append(f"# 打分/排序评测报告（{r['generated_at']}）")
    lines.append("")
    lines.append(f"- 数据集：普通真实岗位 {r['dataset']['normal_jobs']} 个；劣质岗位 {r['dataset']['low_quality_jobs']} 个")
    lines.append("")
    lines.append("## 排序指标")
    lines.append("")
    lines.append("| 指标 | 结果 |")
    lines.append("|---|---|")
    for k, v in r["ranking"].items():
        lines.append(f"| {k} | {v} |")
    lines.append("")
    lines.append("## 类型门控合规")
    lines.append("")
    lines.append(f"- Top10 中非后端岗位数：{r['gating']['top10_non_backend_count']}")
    lines.append(f"- 非后端岗位但 >45 分：{len(r['gating']['non_backend_over_45'])}")
    lines.append(f"- 人工判不匹配（rel=0）但 >45 分：{len(r['gating']['hard_exclusion_over_45'])}")
    lines.append("")
    lines.append("## 分数校准（80+ 岗）")
    lines.append("")
    lines.append(f"- 80+ 岗位数：{r['calibration']['score_ge_80_count']}")
    lines.append(f"- 80+ 中人工可投及以上（rel≥2）比例：{r['calibration']['score_ge_80_relevance_ge_2_rate']}")
    lines.append(f"- 80+ 中人工高度匹配（rel=3）比例：{r['calibration']['score_ge_80_relevance_eq_3_rate']}")
    lines.append("")
    lines.append("80+ 但人工认为边缘/不匹配：")
    for x in r["calibration"]["over80_but_relevance_lt2"]:
        lines.append(f"- {x[0]} {x[1]}（模型 {x[2]} 分 / 人工 {x[3]} 分）")
    lines.append("")
    lines.append("人工高度匹配（rel=3）但模型 <80：")
    for x in r["calibration"]["relevance_3_but_score_lt80"]:
        lines.append(f"- {x[0]} {x[1]}（模型 {x[2]} 分）")
    lines.append("")
    lines.append("## 劣质岗位识别")
    lines.append("")
    lq = r["low_quality_classification"]
    lines.append(f"- 期望 {lq['expected']}，实际标记 {lq['flagged']}，TP={lq['TP']} FP={lq['FP']} FN={lq['FN']}，准确率 {lq['accuracy']}")
    lines.append("")
    lines.append("## Top 10 明细")
    lines.append("")
    lines.append("| 排名 | 岗位 | 公司 | 模型分 | 人工相关性 | 人工岗位类型 |")
    lines.append("|---|---|---|---|---|---|")
    for x in r["top10"]:
        lines.append(f"| {x['rank']} | {x['title']} | {x['company']} | {x['score']} | {x['relevance']} | {x['role']} |")
    if "stability" in r:
        lines.append("")
        lines.append("## 稳定性（重复打分）")
        lines.append("")
        lines.append(f"- 样本 {r['stability']['sample_size']} 个，平均极差 {r['stability']['avg_range']}")
        for d in r["stability"]["details"]:
            lines.append(f"  - {d['id']} {d['title']}：{d['scores']}（极差 {d['range']}）")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--stability", action="store_true", help="额外做重复打分稳定性测试（会调用 LLM）")
    args = ap.parse_args()
    result, _ = run(stability=args.stability)
    out_dir = EVAL_DIR / "reports"
    out_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d")
    (out_dir / f"scoring_{stamp}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_markdown(result)
    (out_dir / f"scoring_{stamp}.md").write_text(md, encoding="utf-8")
    print(md)
