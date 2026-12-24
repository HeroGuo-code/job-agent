"""
线索过滤关键词规则（按岗位方向，正则匹配）。
目标岗位：Agent 开发 / 全栈开发，开发语言 Java 或 Python。

规则只匹配导航站线索的 title（公司全部岗位名拼接），不匹配 jd（公司简介噪音大）。
  P0：Agent / AI应用 / 全栈 / 语言开发
  P1：仅后端/服务端（次相关，后跑）
"""
import re

RULES = {
    "lang_dev":  re.compile(r"(?<![a-z])(java|python)(?![a-z])", re.I),
    "agent":     re.compile(r"agent|智能体|agentic", re.I),
    "ai_app":    re.compile(
        r"(大模型|llm|aigc|rag)[^,，、;；]{0,6}(开发|应用|工程师|算法)|ai应用|ai开发",
        re.I,
    ),
    "fullstack": re.compile(r"全栈|full[- ]?stack", re.I),
    "backend":   re.compile(r"后端|服务端|backend", re.I),
}

P0_GROUPS = {"lang_dev", "agent", "ai_app", "fullstack"}
P1_GROUPS = {"backend"}


def match_lead(title: str):
    """
    判断线索标题是否命中关键词规则。
    返回 (matched: bool, priority: int | None)
      priority 0 = P0（高相关），1 = P1（仅后端/服务端），None = 不匹配
    """
    t = title or ""
    hit = {name for name, pat in RULES.items() if pat.search(t)}
    if not hit:
        return False, None
    return True, (0 if hit & P0_GROUPS else 1)


def match_title(title: str) -> bool:
    """只关心是否命中的简化接口。"""
    return match_lead(title)[0]
