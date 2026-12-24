"""
智能体相关接口：
  POST /api/profile/generate          从自然语言生成结构化画像并入库
  POST /api/profile/generate/upload  上传简历（PDF/Word/TXT）生成画像并入库
  POST /api/jobs/{id}/interview-advice  生成面试准备建议
  POST /api/chat                      聊天智能体（求职管家）
"""
import json
from fastapi import APIRouter, UploadFile, File, Form
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from datetime import datetime

from agent.langgraph_agent import (
    generate_profile,
    generate_interview_advice,
    chat_with_agent,
    chat_stream_events,
)
from database import get_conn
from tools.resume_parser import parse_resume_bytes, ResumeParseError

router = APIRouter(prefix="/api", tags=["智能体"])


def _save_profile(raw_text: str, profile: dict) -> None:
    """画像入库：覆盖式（删除旧画像，只保留最新一条）。"""
    conn = get_conn()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()

    # 先清空旧画像
    cur.execute("DELETE FROM profiles")

    cur.execute(
        """INSERT INTO profiles
           (raw_input, skills, directions, keywords, exclusions, summary,
            preferred_locations, experience_level, hard_exclusions, soft_exclusions,
            updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            raw_text,
            profile.get("skills", ""),
            profile.get("directions", ""),
            profile.get("keywords", ""),
            profile.get("exclusions", ""),
            profile.get("summary", ""),
            profile.get("preferred_locations", ""),
            profile.get("experience_level", ""),
            profile.get("hard_exclusions", ""),
            profile.get("soft_exclusions", ""),
            now,
        ),
    )
    conn.commit()
    conn.close()


@router.post("/profile/generate")
def api_generate_profile(text: str = Form("")):
    """触发画像生成 Skill：把网页输入的自然语言整理成结构化画像并入库。"""
    if not text.strip():
        return {"error": "请输入你的背景描述"}

    profile = generate_profile(text)
    _save_profile(text, profile)
    return {"profile": profile, "message": "画像已生成并保存"}


@router.post("/profile/generate/upload")
async def api_generate_profile_from_resume(
    file: UploadFile = File(...),
    text: str = Form(""),
):
    """上传简历生成画像：先把简历转纯文本，再与用户网页输入融合，一起交给 LLM 整理。"""
    data = await file.read()
    try:
        resume_text = parse_resume_bytes(file.filename, data)
    except ResumeParseError as e:
        return {"error": f"简历解析失败: {e}"}

    # 简历文本截断，防止超长
    resume_text = resume_text[:4000]

    fused = f"【我的背景描述】\n{text.strip()}\n\n【我的简历正文】\n{resume_text}"
    profile = generate_profile(fused)
    _save_profile(f"简历:{file.filename} + {text.strip()}", profile)
    return {
        "profile": profile,
        "message": f"已读取简历《{file.filename}》（{len(resume_text)} 字），画像已生成并保存",
        "resume_length": len(resume_text),
    }


@router.post("/jobs/{job_id}/interview-advice")
def api_interview_advice(job_id: int):
    """触发面试准备 Skill：生成某个岗位的面试准备建议。"""
    advice = generate_interview_advice(job_id)
    return {"job_id": job_id, "advice": advice}


class ChatRequest(BaseModel):
    message: str
    session_id: str = ""
    thread_id: str = ""  # 兼容旧参数


@router.post("/chat")
def api_chat(body: ChatRequest):
    """聊天智能体（求职管家）：自然语言管理岗位与投递进度。
    会话与消息落库（chat_sessions / chat_messages），后端重启后可恢复历史；
    LangGraph 状态由持久化 SqliteSaver 保存，按 session_id 作为 thread_id 隔离。"""
    from tools.chat_store import ensure_session, append_message, create_session

    message = (body.message or "").strip()
    if not message:
        return {"error": "消息不能为空"}

    sid = (body.session_id or body.thread_id or "").strip()
    if not sid:
        sid = create_session()["id"]
    else:
        ensure_session(sid)

    append_message(sid, "user", message)
    result = chat_with_agent(message, sid)
    append_message(sid, "assistant", result["reply"], result.get("tools_used"))

    return {"session_id": sid, **result}


def _sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


@router.post("/chat/stream")
def api_chat_stream(body: ChatRequest):
    """聊天智能体流式接口（SSE）：实时推送工具调用步骤 + 回答 token。
    结束后才一次性把 assistant 完整回复写入 chat_messages，流中断不会落半截内容。"""
    from tools.chat_store import ensure_session, append_message, create_session

    message = (body.message or "").strip()
    if not message:
        return {"error": "消息不能为空"}

    sid = (body.session_id or body.thread_id or "").strip()
    if not sid:
        sid = create_session()["id"]
    else:
        ensure_session(sid)

    append_message(sid, "user", message)

    def gen():
        yield _sse({"type": "session", "session_id": sid})
        final = None
        try:
            for ev in chat_stream_events(message, sid):
                if ev.get("type") == "done":
                    final = ev
                yield _sse(ev)
        except Exception as e:
            yield _sse({"type": "error", "message": str(e)[:400]})
        if final:
            try:
                append_message(sid, "assistant", final.get("reply", ""), final.get("tools_used"))
            except Exception:
                pass

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ── 会话历史（模仿编程软件的会话列表 / 切换 / 恢复）─────────
@router.get("/chat/sessions")
def api_chat_sessions():
    """列出所有历史会话（按最近更新时间倒序）。"""
    from tools.chat_store import list_sessions
    return {"sessions": list_sessions()}


@router.post("/chat/sessions")
def api_chat_new_session():
    """新建一个空会话。"""
    from tools.chat_store import create_session
    return create_session()


@router.get("/chat/sessions/{session_id}/messages")
def api_chat_session_messages(session_id: str):
    """读取某个会话的历史消息（用于前端切换会话时恢复聊天记录）。"""
    from tools.chat_store import get_messages
    return {"session_id": session_id, "messages": get_messages(session_id)}


@router.delete("/chat/sessions/{session_id}")
def api_chat_delete_session(session_id: str):
    """删除一个会话及其消息。"""
    from tools.chat_store import delete_session
    delete_session(session_id)
    return {"deleted": session_id}


# ── 长期记忆 ─────────────────────────────────────────
@router.get("/chat/memories")
def api_chat_memories():
    """查看长期记忆（跨会话保存）。"""
    from tools.chat_store import list_memories
    return {"memories": list_memories()}


@router.delete("/chat/memories/{memory_id}")
def api_chat_delete_memory(memory_id: int):
    from tools.chat_store import delete_memory
    return {"deleted": delete_memory(memory_id)}
