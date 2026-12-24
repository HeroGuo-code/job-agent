"""
轻量 ReAct 循环（自研，不依赖 LangGraph）。
原理：LLM 根据当前情况决定调用哪个工具，执行后把结果喂回，继续推理，
     直到 LLM 认为信息足够、给出最终回答。

协议约定（给 LLM 看）：
- 要调工具时，输出一行：【工具】工具名 参数JSON
- 信息足够时，直接输出自然语言回答（不要带【工具】前缀）
"""
import json
import re
from tools.llm_client import chat

# 最大循环次数
MAX_STEPS = 6


def run_react(system_prompt, user_input, tools):
    """
    ReAct 主循环。
    system_prompt: Skill 的提示词约束
    user_input:    当前任务
    tools:         {"工具名": {"func": 函数, "desc": "说明"}}
    返回：最终回答（str）
    """
    tool_desc = "\n".join([f"- {name}: {t['desc']}" for name, t in tools.items()])

    # 给 LLM 的协议说明
    protocol = f"""
可用工具：
{tool_desc}

调用工具的格式（每次只输出一行）：
【工具】工具名 {{"参数名": "参数值"}}

当你觉得信息足够了，不要再输出【工具】，直接用自然语言给出最终回答。
"""

    messages = [
        {"role": "system", "content": system_prompt + "\n" + protocol},
        {"role": "user", "content": user_input},
    ]

    for step in range(MAX_STEPS):
        reply = chat(messages, temperature=0.3)

        # 判断 LLM 是否要调工具
        m = re.match(r"\s*【工具】(\S+)\s*(.*)", reply, re.DOTALL)

        if not m:
            # 没有【工具】前缀 → LLM 给出了最终回答
            return reply.strip()

        # 解析工具名和参数
        tool_name = m.group(1).strip()
        args_str = m.group(2).strip()

        try:
            tool_args = json.loads(args_str) if args_str else {}
        except Exception:
            tool_args = {}

        if tool_name not in tools:
            messages.append({"role": "assistant", "content": reply})
            messages.append({"role": "user", "content": f"工具 {tool_name} 不存在。可用：{list(tools.keys())}"})
            continue

        # 执行工具
        try:
            result = tools[tool_name]["func"](**tool_args)
        except Exception as e:
            result = f"工具执行出错: {e}"

        # 把结果喂回，让 LLM 继续推理
        messages.append({"role": "assistant", "content": reply})
        messages.append({"role": "user", "content": f"工具返回结果：\n{result}\n\n请继续：要么继续调工具，要么给出最终回答。"})

    return "（已达最大推理步数）"
