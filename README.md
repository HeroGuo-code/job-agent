# 求职助手智能体

一个自用的校招求职助手：每天自动从多源采集岗位，结合个人画像用大模型打分排序，并提供对话式智能体管理投递进度、准备面试。

> 说明：仓库为个人项目脱敏版本，不包含 API Key、数据库、个人简历/画像与聊天记录。首次运行会自动创建空数据库，需要配置自己的 DeepSeek API Key 并重新采集数据。

## 功能特性

- **多源岗位采集**：从校招导航站线索出发，按域名分流：
  - T0 平台化招聘系统：北森（Beisen）、飞书招聘、Moka 等固定采集器
  - T1 通用网页解析：Playwright 抓正文 + LLM 判断页面类型并抽取岗位
  - T2 视觉兜底：图片型/需要交互的页面由多模态模型看截图提取
  - 支持近 60 天发布时间筛选（无日期新入库岗位有宽限）、JD 有效性门控、跨城市重复合并、每日 08:00 定时更新
- **LLM 匹配打分**：分层求职画像（技能/期望方向/城市/经验层级/排除项）+ DeepSeek 打分 + 规则修正（非目标方向封顶、研究生硬性要求归为不可投、发布时间衰减）
- **评测闭环**：`backend/eval/` 提供评测脚本与自建标注集（46 个岗位）；排序指标 NDCG@10 经 3 轮迭代从 0.76 提升至 0.95
- **求职管家 Agent**：基于 LangGraph ReAct，封装岗位查询、进度统计、截止提醒、面试准备、状态更新、长期记忆等 10 个工具；写操作前需用户确认；会话持久化
- **流式对话**：SSE 流式输出回答与工具调用步骤
- **前端展示**：Vue 3 岗位列表、状态看板、JD 详情、简历上传生成画像

## 技术栈

- 后端：Python、FastAPI、LangChain、LangGraph、SQLite
- 大模型：DeepSeek（OpenAI 兼容接口）
- 采集：Playwright、httpx / requests
- 前端：Vue 3、Vite、axios

## 项目结构

```
backend/
  main.py            # FastAPI 入口
  database.py        # SQLite 初始化与迁移
  scheduler.py       # 每日 08:00 定时采集
  routers/           # /api/jobs /api/profile /api/chat 等接口
  agent/             # LangGraph 采集工作流、ReAct 对话 Agent
  tools/             # 打分、画像、简历解析、LangChain 工具、聊天存储
  collector/         # 线索、关键词规则、T0/T1/T2 采集器
  eval/              # 评测脚本、标注集与报告
frontend/
  src/App.vue        # 岗位列表、详情、画像、聊天面板
```

## 快速开始

### 1. 后端

```bash
cd backend
python -m venv .venv

# Windows
.venv\Scripts\activate
# macOS / Linux
# source .venv/bin/activate

pip install -r requirements.txt
python -m playwright install chromium

# 配置环境变量
copy .env.example .env   # Windows（macOS/Linux 用 cp）
# 编辑 .env，填入 DEEPSEEK_API_KEY
```

启动后端（默认 `http://127.0.0.1:8000`）：

```bash
python main.py
```

启动后每天 08:00 自动执行一次采集工作流，也可以调用 `POST /api/refresh` 手动触发。

### 2. 前端

```bash
cd frontend
npm install
npm run dev
```

访问 `http://localhost:5173`（注意用 `localhost`，不要用 `127.0.0.1`）。

## 评测

```bash
cd backend
python -m eval.run_scoring_eval --stability
```

结果与说明见 `backend/eval/` 及 `backend/eval/reports/`。

## 免责声明

本项目仅用于个人求职学习与效率提升，采集对象均为公开招聘页面；请遵守目标网站的使用条款与访问频率限制，合理使用。
