"""
求职智能体 · FastAPI 入口
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager

# 导入数据库（自动建表）
import database  # noqa: F401

# 导入路由
from routers import jobs, profile, agent

# 定时任务
from scheduler import start_scheduler, stop_scheduler
from agent.collect_workflow import run_daily_collection


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动时：开启定时任务
    start_scheduler()
    yield
    # 关闭时：停止定时任务
    stop_scheduler()


app = FastAPI(title="求职智能体", version="0.1.0", lifespan=lifespan)

# 允许前端跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(jobs.router)
app.include_router(profile.router)
app.include_router(agent.router)


@app.get("/api/health")
def health():
    return {"status": "ok", "message": "求职智能体后端运行中"}


@app.post("/api/refresh")
def refresh():
    """手动触发一次：采集新岗位 + 打分（相当于"刷新"按钮）。"""
    run_daily_collection()
    return {"status": "ok", "message": "已完成一次采集与打分"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
