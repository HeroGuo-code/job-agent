"""
LangGraph create_react_agent：真正的 ReAct 自主循环。
替代之前的自研 react_loop.py。

两个 Skill 通过不同的 system prompt 复用同一个 agent：
  - 画像生成：纯 LLM 推理，不需要调工具
  - 面试准备：需要自主调用 read_profile / get_job_detail / search_web

新增长期记忆（模仿编程软件的会话记忆模式）：
  - Checkpointer 从内存 MemorySaver 升级为持久化 SqliteSaver（checkpoints.db），
    后端重启后会话上下文不丢
  - 长期记忆（agent_memories 表）每轮动态注入聊天智能体系统提示词
"""
import os
import sqlite3

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.sqlite import SqliteSaver

from agent.llm import llm
from tools.langchain_tools import (
    read_profile,
    search_web,
    get_job_detail,
    query_jobs,
    job_stats,
    list_deadlines,
    update_job_status,
    get_interview_advice,
    save_interview_note,
    get_interview_notes,
    update_profile,
    remember,
    list_memories,
)

# 所有可用工具（面试准备时绑定）
ALL_TOOLS = [read_profile, search_web, get_job_detail]

# 持久化 Checkpointer：LangGraph 状态写入独立 SQLite 文件，重启不丢会话
CHECKPOINT_DB = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "checkpoints.db"
)
_cp_conn = sqlite3.connect(CHECKPOINT_DB, check_same_thread=False)
checkpointer = SqliteSaver(_cp_conn)
checkpointer.setup()

# 构建通用 ReAct agent（工具齐全）
react_agent = create_react_agent(
    model=llm,
    tools=ALL_TOOLS,
    checkpointer=checkpointer,
)


# ── Skill 1：画像生成 ──────────────────────────────────
PROFILE_PROMPT = """你是一个求职画像整理助手。
用户会告诉你他的背景、技能、期望方向、简历。请帮他整理成结构化画像（v2 分层结构）。

任务：
1. 技能分层：
   - core_stack：主语言/主攻栈（最强的 2-3 个，如 "Java, Python"）
   - tools：常用框架/工具（如 "Spring Boot, FastAPI, LangChain, RAG, LangGraph"）
   - familiar：会但不是主攻（如 "Vue 3, MySQL, Redis, Docker"）
2. 期望方向（如 "Agent开发, 全栈开发, Java后端开发"）
3. preferred_locations：期望城市（如 "杭州, 上海, 北京"）
4. experience_level：用户当前可投的经验层级（如 "应届 / 实习 / 1年以内"）
5. 排除项分级：
   - hard_exclusions：绝对不投（如 "销售, 产品经理, 嵌入式, 硬件, 芯片"）——命中直接判不相关
   - soft_exclusions：不优先（如 "纯前端, 测试, 运维"）——命中扣分但不直接打废
6. summary：一句话总结用户是谁

只输出 JSON，格式：
{
  "core_stack": "...",
  "tools": "...",
  "familiar": "...",
  "directions": "...",
  "preferred_locations": "...",
  "experience_level": "...",
  "hard_exclusions": "...",
  "soft_exclusions": "...",
  "summary": "..."
}
不要输出多余文字。"""


def generate_profile(raw_text: str) -> dict:
    """
    画像生成 Skill：从自然语言（可能含简历文本）生成结构化画像。
    这一步不需要工具，纯 LLM 推理，直接用 ChatOpenAI 调用即可。
    """
    from langchain_core.messages import HumanMessage as HM

    resp = llm.invoke([
        SystemMessage(content=PROFILE_PROMPT),
        HM(content=f"请整理我的背景：{raw_text}"),
    ])

    import json
    try:
        data = json.loads(resp.content)
    except Exception:
        return {"summary": resp.content}

    # 兼容老字段：把分层 skills 拼成一行，保留向后兼容
    skills = ", ".join(
        x for x in [data.get("core_stack", ""), data.get("tools", ""), data.get("familiar", "")]
        if x.strip()
    )
    exclusions = ", ".join(
        x for x in [data.get("hard_exclusions", ""), data.get("soft_exclusions", "")]
        if x.strip()
    )
    data["skills"] = skills
    data["exclusions"] = exclusions
    return data


# ── Skill 2：面试准备 ──────────────────────────────────
INTERVIEW_PROMPT = """你是一个资深面试辅导助手。用户正在准备某个岗位的面试，需要你给出针对性建议。

【你的工作方式（自主决定何时调工具）】
1. 先用 get_job_detail 读取这个岗位的完整信息（JD、技术栈、地点、当前投递状态、匹配分）
2. 用 read_profile 回顾用户的技能背景（主栈/框架/熟悉栈/期望城市/经验层级）
3. 需要外部信息时，用 search_web 搜：
   - 校招面经：优先 site="nowcoder"，query="{公司} {岗位} 面经"
   - 技术深挖：query="{JD 里的核心技术} 面试题"
   - 不要搜：公司官网介绍、泛泛的"公司怎么样"

【输出格式（必须是合法 JSON，不要任何多余文字）】
{
  "技术深挖": ["2-3 个 JD 核心技术点，每个附一句话说明怎么准备"],
  "项目包装": ["结合用户画像和 JD，给出 1-2 个项目经历怎么重点讲"],
  "面经预测": ["2-3 个该岗位常见问题"],
  "公司背景": ["1-2 个需要提前了解的公司信息"],
  "反向提问": ["1-2 个可以反问面试官的问题"]
}

【按面试阶段差异化】
- 一面/技术面：重点在"技术深挖 + 面经预测"
- 二面/项目面：重点在"项目包装 + 技术深挖"
- 三面/HR面：重点在"公司背景 + 反向提问 + 职业规划"
- 新推荐（还没明确阶段）：按一面准备"""


def generate_interview_advice(job_id: int) -> str:
    """
    面试准备 Skill：触发 ReAct 循环，自主调工具生成建议。
    job_id: 岗位 ID
    """
    # 先读岗位的当前投递状态 + 该岗位的历史面试记录
    from database import get_conn
    conn = get_conn()
    cur = conn.cursor()
    row = cur.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    stage = row["status"] if row else "新推荐"
    try:
        note_rows = cur.execute(
            "SELECT round, content, created_at FROM interview_notes "
            "WHERE job_id=? ORDER BY created_at DESC LIMIT 5",
            (job_id,),
        ).fetchall()
    except Exception:
        note_rows = []
    conn.close()

    notes_text = ""
    if note_rows:
        notes_text = "\n\n【历史面试记录（请结合这些复盘，重点解决上次暴露的问题）】\n" + "\n".join(
            f"- {n['round'] or '面试'}（{n['created_at']}）：{n['content']}"
            for n in note_rows
        )

    result = react_agent.invoke(
        {"messages": [
            SystemMessage(content=INTERVIEW_PROMPT),
            HumanMessage(content=(
                f"请帮我准备岗位 ID={job_id} 的面试。"
                f"该岗位当前投递状态：{stage}，请按对应阶段给出针对性建议。"
                f"输出必须是合法 JSON。{notes_text}"
            )),
        ]},
        config={"configurable": {"thread_id": f"interview-{job_id}"}},
    )
    # 最后一条 AI 消息就是最终建议
    messages = result["messages"]
    return messages[-1].content if messages else "（生成失败）"


# ── Skill 3：求职管家（聊天智能体）─────────────────────
CHAT_PROMPT = """你是一个「求职信息管理助手」，帮用户管理求职库里的岗位、投递进度、画像和面试记录。

【可用工具】
- query_jobs：按匹配分 / 投递状态 / 地点 / 关键词 / 来源查询岗位；low_quality=True 可查「劣质岗位」
  （JD 过简且要求研究生及以上学历，默认不混在普通岗位里）
- job_stats：统计岗位总数、投递状态分布、分数分布、80分以上未投数量
- list_deadlines：查未来 N 天内截止的岗位
- read_profile：读取用户求职画像
- update_profile：修改用户画像字段（写操作）
- get_job_detail：读取某个岗位的完整 JD、匹配评语、当前状态
- update_job_status：修改某个岗位的投递状态（写操作）
- get_interview_advice：为某个岗位生成五段式面试准备建议（耗时 10-30 秒）
- save_interview_note：保存面试记录/复盘笔记（写操作）
- get_interview_notes：查看历史面试记录
- remember：写入跨会话长期记忆（写操作）
- list_memories：查看当前长期记忆

【工作规则】
1. 涉及岗位数据的问题必须先调用工具查询，禁止凭空编造公司名、岗位名、数量或状态。
2. 回答用中文，简洁清晰；列举岗位时用短列表（不要用 Markdown 表格），带上 id、公司、岗位、匹配分、投递状态。
3. 修改状态（update_job_status）前，必须先复述「将把岗位 id=X（公司-岗位）的状态从 A 改为 B」，
   等用户明确回复确认后再调用工具；用户未确认前绝不调用。
4. 用户想准备面试时：如果用户给了岗位 id 就直接调用 get_interview_advice；
   如果只说了公司名/岗位名，先用 query_jobs 找到匹配岗位的 id，再调用 get_interview_advice。
   拿到结果后按「技术深挖 / 项目包装 / 面经预测 / 公司背景 / 反向提问」五个维度整理展示给用户。
5. 用户说「记一下面试记录 / 记一下今天被问了什么」时，调用 save_interview_note 保存（轮次可从内容推断，如一面/二面）。
   用户问「之前的面试记录 / 上次被问了什么」时，调用 get_interview_notes。
6. 用户明确要求修改画像（如「我现在会 Go 了」「加投杭州」「不想投测试了」）时，调用 update_profile，
   只传入需要修改的字段；技能/方向类修改要在原有内容基础上追加，不要丢掉已有内容。
7. 长期记忆：当用户说出值得跨会话记住的长期事实/偏好（如「记住我明年夏天毕业」「以后优先看杭州的机会」）
   或明确说「记住……」时，调用 remember 保存；用户问「你记住了什么」时调用 list_memories。
   不要记录一次性的琐碎问答。
8. 不确定用户指的是哪个岗位时，先查再问，不要猜。"""

CHAT_TOOLS = [
    query_jobs,
    job_stats,
    list_deadlines,
    read_profile,
    update_profile,
    get_job_detail,
    update_job_status,
    get_interview_advice,
    save_interview_note,
    get_interview_notes,
    remember,
    list_memories,
]


def _chat_prompt(state) -> list:
    """动态系统提示词：每轮把长期记忆（agent_memories）注入到系统提示词里。

    注意：create_react_agent 的 prompt 回调需要返回「完整消息列表」
    （system + state 里的历史消息），只返回 system 会丢失用户消息。
    """
    memory_block = ""
    try:
        from tools.chat_store import list_memories as _load_memories
        mems = _load_memories()
        if mems:
            lines = "\n".join(f"- {m['content']}" for m in mems[-20:])
            memory_block = (
                "\n\n【长期记忆（跨会话保存，回答时请参考；需要更新时可调用 remember 工具）】\n"
                + lines
            )
    except Exception:
        memory_block = ""

    system = SystemMessage(content=CHAT_PROMPT + memory_block)
    try:
        history = state.get("messages", []) if hasattr(state, "get") else state["messages"]
    except Exception:
        history = []
    return [system] + list(history)


# 求职管家专用 agent（持久化 checkpointer，按会话 id 隔离；prompt 动态注入长期记忆）
chat_agent = create_react_agent(
    model=llm,
    tools=CHAT_TOOLS,
    prompt=_chat_prompt,
    checkpointer=checkpointer,
)


def chat_with_agent(message: str, thread_id: str = "chat-main") -> dict:
    """
    聊天智能体：用户自然语言提问 → ReAct 自主调工具 → 返回回复。
    返回：{"reply": str, "tools_used": [工具名]}
    """
    config = {"configurable": {"thread_id": thread_id}}

    # 记录调用前的消息数，用于提取本轮调用过的工具
    before = 0
    try:
        snapshot = chat_agent.get_state(config)
        if snapshot and snapshot.values:
            before = len(snapshot.values.get("messages", []))
    except Exception:
        before = 0

    result = chat_agent.invoke({"messages": [HumanMessage(content=message)]}, config=config)
    messages = result.get("messages", [])

    tools_used = []
    for m in messages[before:]:
        for tc in (getattr(m, "tool_calls", None) or []):
            name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None)
            if name and name not in tools_used:
                tools_used.append(name)

    reply = messages[-1].content if messages else "（没有返回内容）"
    if not isinstance(reply, str):
        reply = str(reply)
    return {"reply": reply, "tools_used": tools_used}


def _chunk_text(chunk) -> str:
    """从 LLM 流式 chunk 中提取文本。"""
    content = getattr(chunk, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(str(p.get("text") or ""))
            elif isinstance(p, str):
                parts.append(p)
        return "".join(parts)
    return ""


def chat_stream_events(message: str, thread_id: str = "chat-main"):
    """
    聊天智能体流式版本（同步生成器，供 /api/chat/stream SSE 使用）。
    使用 chat_agent.stream(stream_mode="messages") 以兼容同步 SqliteSaver。
    事件类型：
      {"type": "step", "name": "工具名", "stage": "start|end"}
      {"type": "token", "delta": "增量文本"}
      {"type": "done", "reply": "完整回复", "tools_used": [...]}
      {"type": "error", "message": "..."}
    """
    config = {"configurable": {"thread_id": thread_id}}

    before = 0
    try:
        snapshot = chat_agent.get_state(config)
        if snapshot and snapshot.values:
            before = len(snapshot.values.get("messages", []))
    except Exception:
        before = 0

    try:
        started = set()
        for chunk, meta in chat_agent.stream(
            {"messages": [HumanMessage(content=message)]},
            config=config,
            stream_mode="messages",
        ):
            node = meta.get("langgraph_node") if isinstance(meta, dict) else None
            cls_name = type(chunk).__name__

            # 工具开始：模型输出的 tool_calls
            if node == "agent" or cls_name == "AIMessageChunk":
                for tc in (getattr(chunk, "tool_calls", None) or []):
                    if not isinstance(tc, dict):
                        continue
                    tname = tc.get("name") or ""
                    if not tname:
                        continue
                    key = tc.get("id") or tname
                    if key in started:
                        continue
                    started.add(key)
                    yield {"type": "step", "name": tname, "stage": "start"}

            # 工具结束：ToolMessage
            if cls_name == "ToolMessage":
                tname = getattr(chunk, "name", None) or ""
                if tname:
                    yield {"type": "step", "name": tname, "stage": "end"}
                continue

            # 回答 token：只取 agent 节点的文本增量
            if cls_name == "AIMessageChunk" and node == "agent":
                text = _chunk_text(chunk)
                if text:
                    yield {"type": "token", "delta": text}

        # 流结束后从最终 state 取完整回复与工具列表（保证与落库内容一致）
        snapshot = chat_agent.get_state(config)
        messages = snapshot.values.get("messages", []) if snapshot and snapshot.values else []
        tools_used = []
        for m in messages[before:]:
            for tc in (getattr(m, "tool_calls", None) or []):
                tn = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None)
                if tn and tn not in tools_used:
                    tools_used.append(tn)
        reply = messages[-1].content if messages else "（没有返回内容）"
        if not isinstance(reply, str):
            reply = str(reply)
        yield {"type": "done", "reply": reply, "tools_used": tools_used}
    except Exception as e:
        yield {"type": "error", "message": str(e)[:400]}
