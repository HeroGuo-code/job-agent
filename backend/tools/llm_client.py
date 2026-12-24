"""
DeepSeek LLM 客户端（用内置 urllib，无第三方依赖）。
从项目根目录的 .env 读取 API Key。
"""
import os
import json
import urllib.request
from pathlib import Path

# 读取 .env（项目根目录：tools -> backend -> 求职智能体）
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

API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")


def chat(messages, temperature=0.3, response_json=False):
    """
    调用 DeepSeek 对话接口。
    messages: [{"role": "system"/"user", "content": "..."}]
    返回：模型回复的文本（str）
    """
    body = {
        "model": MODEL,
        "messages": messages,
        "temperature": temperature,
    }
    if response_json:
        body["response_format"] = {"type": "json_object"}

    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8")
        raise RuntimeError(f"DeepSeek API 调用失败 (HTTP {e.code}): {err}")


def chat_vision(messages, temperature=0.1, max_tokens=3000):
    """
    多模态对话（支持 content 为数组：text + image_url）。
    返回模型回复文本。
    """
    body = {
        "model": MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        msg = data["choices"][0]["message"]
        return msg.get("content") or ""
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8")
        raise RuntimeError(f"视觉模型调用失败 (HTTP {e.code}): {err}")


if __name__ == "__main__":
    # 快速测试：验证 Key 和模型名是否可用
    print(f"使用模型: {MODEL}")
    reply = chat([{"role": "user", "content": "用一句话回答：你好，你是谁？"}])
    print("DeepSeek 回复:", reply)
