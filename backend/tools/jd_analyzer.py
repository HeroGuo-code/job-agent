"""
JD 分析工具：读岗位 JD + 我的画像，输出匹配分和理由。
v3 评分：岗位类型门控（非后端岗封顶 45）+ 锚点评分表 + 分层扣分 + 发布时间时效加分/减分。
"""
import json
import re
from datetime import date

from tools.llm_client import chat
from tools.job_quality import classify_low_quality

# JD 有效性的最低长度与占位文案：空/过短/占位内容不参与打分与展示
MIN_JD_LEN = 30
PLACEHOLDER_JDS = {"该公司其他职位，3k-6k", "暂无", "无", "-", "详情请见官网"}

# 后端相关岗位类型：只有这些能拿高分；其余（算法/前端/测试/产品等）封顶 45
BACKEND_ROLES = {"backend", "fullstack", "agent", "ai_app"}
NON_BACKEND_CAP = 45

# JD 过简（少于 80 字）时信息不足，封顶 70，避免仅凭标题/一句话拿到 90+
SHORT_JD_LEN = 80
SHORT_JD_CAP = 70

# 标题里出现这些词直接视为非后端岗位（即使 LLM 归错类）
NON_BACKEND_TITLE_RE = re.compile(
    r"(前端|客户端|测试|运维|实施|售前|产品|运营|销售|市场|策划|管培|"
    r"算法|研究助理|训练|评测|推理优化|芯片|嵌入式|硬件|驱动|图形|3D|设计|数据标注)"
)

# JD 内容明显是数据/ETL 方向时（即使标题写“Python 开发工程师”）也按非后端处理
DATA_JD_RE = re.compile(
    r"(ETL|行情数据接入|数据接入|数据管道|数据Pipeline|数据 Pipeline|数据仓库|数据标注)"
)
BACKEND_TITLE_HINT_RE = re.compile(r"(后端|服务端|全栈|Agent|智能体|大模型)", re.I)


def jd_is_valid(jd, min_len: int = MIN_JD_LEN) -> bool:
    """判断岗位 JD 是否有效（非空、足够长、不是占位文案）。"""
    text = str(jd or "").strip()
    if len(text) < min_len:
        return False
    return text not in PLACEHOLDER_JDS


def _parse_date(value):
    """从 'YYYY-MM-DD' / 'YYYY年M月D日' / '2026.08.24' 等文本解析日期。"""
    m = re.search(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})", str(value or ""))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _extract_publish_date(job):
    """优先用 publish_date 字段，否则尝试从 JD 文本里找「发布于/更新于/发布日期」。"""
    d = _parse_date(job.get("publish_date"))
    if d:
        return d
    jd = str(job.get("jd") or "")
    m = re.search(
        r"(?:发布于|更新于|发布时间|发布日期|更新时间)[:：\s]*((?:20\d{2})\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2})",
        jd,
    )
    return _parse_date(m.group(1)) if m else None


def recency_adjust(publish_date) -> tuple:
    """按发布时间给时效加减分。返回 (adjust, note)。时间缺失返回 (0, '')。"""
    d = _parse_date(publish_date)
    if not d:
        return 0, ""
    days = (date.today() - d).days
    if days < -1:
        return 0, ""
    if days <= 14:
        return 3, "近14天发布+3"
    if days <= 30:
        return 2, "近30天发布+2"
    if days <= 60:
        return 0, ""
    if days <= 90:
        return -2, "发布已超60天-2"
    return -4, "发布已超90天-4"


def _title_is_non_backend(title: str) -> bool:
    t = title or ""
    if re.search(r"(全栈|后端|服务端)", t):
        return False
    return bool(NON_BACKEND_TITLE_RE.search(t))


def _jd_is_data_role(title: str, jd: str) -> bool:
    """JD 明确以 ETL/数据接入/数据清洗为主，且标题不是后端/Agent 岗时，归为非后端数据岗。"""
    if BACKEND_TITLE_HINT_RE.search(title or ""):
        return False
    return bool(DATA_JD_RE.search(jd or ""))


SYSTEM_PROMPT = """你是一个求职匹配助手。根据用户画像，判断一个岗位是否适合用户。
输出必须是 JSON，格式：
{"role_type": "岗位类型", "score": 0-100的整数, "reason": "一句话匹配理由（30字内）"}

【第一步：判定岗位类型 role_type（必填）】
- backend：后端/服务端开发（Java/Python 服务端、Web 后端、微服务、分布式）
- fullstack：全栈开发
- agent：Agent / 智能体工程开发（LLM 编排、工具调用、RAG 工程落地）
- ai_app：AI 应用开发（大模型应用、RAG 平台，偏后端工程实现）
- ai_algo：算法 / 模型训练 / 微调 / 评测 / 推理优化 / 推荐 / CV / 多模态研究
- frontend：前端 / 客户端 / 游戏客户端 / UI
- test：测试 / QA
- ops：运维 / SRE / 实施 / 技术支持 / 售前
- data：数据工程 / 数据分析 / 数据标注（含 ETL、行情数据接入、数据清洗等，即使标题写“开发工程师”）
- product：产品 / 运营 / 销售 / 市场 / 职能 / 管培
- other：嵌入式 / 硬件 / 芯片 / 3D / 图形学 / 其他

【后端优先规则（最重要）】
1. 只有 role_type 为 backend / fullstack / agent / ai_app 的岗位才可能进入高分（80+）。
2. 其他类型一律视为「非后端岗位」：无论技术栈多匹配，score 最高 45 分。
3. 岗位名或 JD 明确是「算法 / 研究 / 训练 / 评测 / 推理 / 前端 / 客户端 / 测试 / 运维 / 实施 / 产品 / 运营 / 管培 / 嵌入式 / 硬件 / 芯片 / 3D / 图形学」等，必须归入对应非后端类型。
4. 若 JD 信息太少、看不出是后端 / Agent / AI 应用工程岗，归 other，score ≤ 45。
5. JD 少于 80 字时信息不足，score 最高 70 分（不要因为标题匹配就给 90+）。JD ≥ 80 字时按正常锚点评分，不要仅因缺少「岗位职责/任职要求」小标题而压分。

【第二步：给后端相关岗位打基础分（锚点评分表）】
- 90-100: 核心栈（core_stack）命中 + 方向完全匹配（Java/Python 后端、全栈、Agent / AI 应用工程）
- 80-89:  核心栈命中 + 方向匹配，但属于相邻方向（如偏数据 ETL、偏 Infra）
- 70-79:  常用框架（tools）命中 + 方向部分匹配
- 60-69:  熟悉栈（familiar）命中 OR 方向沾边
- 40-59:  方向不沾边但不冲突
- 0-39:   方向完全不对

【第三步：扣分规则（从基础分往下扣）】
- 命中 hard_exclusions：直接 ≤ 30 分
- 命中 soft_exclusions 但方向匹配：扣 10-15 分（如用户排除"纯前端"，岗位是"前端+Java 全栈"）
- 地点不在 preferred_locations 且岗位明确：扣 5-10 分
- 岗位经验要求远超用户 experience_level（如用户应届，JD 要求 3 年）：扣 10-20 分
- JD 里要求的语言用户完全没有（如用户只有 Java/Python，JD 要求 C++/Rust 为主）：扣 15-25 分

只输出 JSON，不要多余文字。"""


def analyze_job(job, profile):
    """
    job: dict（含 company/title/location/jd，可含 publish_date）
    profile: dict（含 skills/directions/keywords/exclusions 以及 v2 的分层字段）
    返回: {"score": int, "reason": str}
    """
    jd = str(job.get("jd", "") or "").strip()
    # JD 缺失 / 过短时不做匹配打分（避免只凭标题给出虚高分），等补抓 JD 后再打
    if not jd_is_valid(jd):
        return {"score": None, "reason": "JD 缺失或过短，暂不打分"}

    profile_text = (
        f"主栈: {profile.get('core_stack', '') or profile.get('skills', '')}\n"
        f"常用框架: {profile.get('tools', '')}\n"
        f"熟悉栈: {profile.get('familiar', '')}\n"
        f"期望方向: {profile.get('directions', '')}\n"
        f"期望城市: {profile.get('preferred_locations', '')}\n"
        f"经验层级: {profile.get('experience_level', '')}\n"
        f"绝对不投: {profile.get('hard_exclusions', '')}\n"
        f"不优先: {profile.get('soft_exclusions', '')}\n"
    )
    job_text = (
        f"公司: {job.get('company', '')}\n"
        f"岗位: {job.get('title', '')}\n"
        f"地点: {job.get('location', '')}\n"
        f"简介: {jd}"
    )

    reply = chat(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"【用户画像】\n{profile_text}\n\n【岗位信息】\n{job_text}"},
        ],
        temperature=0.0,
        response_json=True,
    )

    try:
        result = json.loads(reply)
        score = int(result.get("score", 0))
        reason = str(result.get("reason", "") or "")
        role_type = str(result.get("role_type", "") or "").strip().lower()
    except Exception:
        return {"score": 0, "reason": "解析失败"}

    # 1) 发布时间时效调整（时间缺失则不调整）
    pub_date = _extract_publish_date(job)
    delta, recency_note = recency_adjust(pub_date)
    if delta:
        score += delta
        reason = f"{reason}（时效{'+' if delta > 0 else ''}{delta}）"

    # 2) 岗位类型门控：非后端岗（LLM 判定 + 标题硬规则）最高 45 分
    non_backend = (
        (role_type and role_type not in BACKEND_ROLES)
        or _title_is_non_backend(str(job.get("title") or ""))
        or _jd_is_data_role(str(job.get("title") or ""), jd)
    )
    if non_backend and score > NON_BACKEND_CAP:
        score = NON_BACKEND_CAP
        reason = f"{reason}（非后端岗≤45）"

    # 3) 劣质/不可投岗位（硬性要求研究生及以上等）同样封顶 45
    is_low, _ = classify_low_quality(jd)
    if is_low and score > NON_BACKEND_CAP:
        score = NON_BACKEND_CAP
        reason = f"{reason}（研究生要求/劣质岗位≤45）"

    # 4) JD 过简封顶：信息不足时不给 90+（避免一句话 JD 的岗位排到最前）
    if len(jd) < SHORT_JD_LEN and score > SHORT_JD_CAP:
        score = SHORT_JD_CAP
        reason = f"{reason}（JD过简≤70）"

    score = max(0, min(100, score))
    return {"score": score, "reason": reason}
