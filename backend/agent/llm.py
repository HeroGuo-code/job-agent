"""
统一的 LLM 单例：用 LangChain ChatOpenAI 封装 DeepSeek。
其他模块（tools / agent）都从这里 import `llm`，避免重复创建。
"""
import os
from pathlib import Path

from langchain_openai import ChatOpenAI

# 读 .env（backend -> 求职智能体）
def _load_env():
    env_path = Path(__file__).resolve().parent.parent.parent / ".env"
    if not env_path.exists():
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

_load_env()

# DeepSeek 兼容 OpenAI 协议，直接用 ChatOpenAI
llm = ChatOpenAI(
    model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
    api_key=os.environ["DEEPSEEK_API_KEY"],
    base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    temperature=0.3,
    timeout=60,
)
