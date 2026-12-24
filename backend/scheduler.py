"""
定时任务：每天自动触发 LangGraph 采集工作流。
"""
from apscheduler.schedulers.background import BackgroundScheduler
from agent.collect_workflow import run_daily_collection

scheduler = BackgroundScheduler(timezone="Asia/Shanghai")


def start_scheduler():
    """启动定时任务（FastAPI 启动时调用）。"""
    scheduler.add_job(run_daily_collection, "cron", hour=8, minute=0, id="daily_job")
    scheduler.start()
    print("定时任务已启动：每天 08:00 自动执行 LangGraph 采集工作流")


def stop_scheduler():
    scheduler.shutdown()
