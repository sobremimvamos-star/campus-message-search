"""定时调度接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..config import settings
from ..repository.settings_repo import settings_repo
from ..scheduler.jobs import scheduler_service

router = APIRouter(prefix="/api/scheduler", tags=["调度"])


class IntervalUpdate(BaseModel):
    minutes: int = Field(ge=10, le=1440, description="同步间隔（分钟）")


@router.get("/status", summary="调度器状态")
def status() -> dict[str, Any]:
    """调度器是否在运行、下次触发时间、上次同步时间等。

    `last_skip_reason` 非空说明上一次触发被跳过了 ——
    最常见的原因是"尚未登录"。这不是故障，是设计如此
    （会话不跨浏览器实例，未登录时同步必然失败）。
    """
    return scheduler_service.status()


@router.post("/run", summary="立即执行一次同步")
async def run_now() -> dict[str, Any]:
    """手动触发同步。

    与定时任务的区别：这里**不做跳过判断** ——
    用户主动点了就该给出明确反馈，而不是静默跳过。
    """
    return await scheduler_service.run_now()


@router.post("/interval", summary="修改同步间隔")
def update_interval(body: IntervalUpdate) -> dict[str, Any]:
    """修改定时同步的间隔。

    会被持久化到设置表，重启后依然生效。
    ⚠️ 不建议设得太短：实测中短时间多次请求会触发 WAF 风控。
    """
    settings_repo.set("sync_interval_minutes", body.minutes)
    applied = scheduler_service.update_interval(body.minutes)

    warning = None
    if body.minutes < 30:
        warning = (
            "间隔短于 30 分钟可能触发站点的安全策略，"
            "导致访问被临时拦截。建议保持 60 分钟以上。"
        )

    return {
        "interval_minutes": body.minutes,
        "applied_now": applied,
        "message": f"同步间隔已设为 {body.minutes} 分钟",
        "warning": warning,
    }


@router.post("/catch-up", summary="补抓（若距上次同步过久）")
async def catch_up() -> dict[str, Any]:
    """距上次成功同步超过一个间隔时，立即同步一次。

    典型用法：用户刚登录完，前端调这个接口，
    让用户立刻看到最新通知，而不是等下一个整点。

    认证无效时会明确返回原因，而不是静默失败。
    """
    from ..collector.fetchers.playwright_fetcher import browser_fetcher

    if not browser_fetcher.is_running:
        return {
            "status": "skipped",
            "reason": "浏览器未运行（尚未登录）",
            "synced": False,
        }

    if browser_fetcher.auth_state != "ok":
        return {
            "status": "skipped",
            "reason": "登录状态无效，请先登录",
            "synced": False,
        }

    if not scheduler_service.should_catch_up():
        return {
            "status": "ok",
            "reason": "距上次同步不久，无需补抓",
            "synced": False,
            "last_success_at": scheduler_service.status()["last_success_at"],
        }

    result = await scheduler_service.run_now()
    return {**result, "synced": result.get("status") == "ok"}


@router.post("/reset-interval", summary="恢复默认间隔")
def reset_interval() -> dict[str, Any]:
    default = settings.sync_interval_minutes
    settings_repo.set("sync_interval_minutes", default)
    scheduler_service.update_interval(default)
    return {"interval_minutes": default, "message": f"已恢复默认 {default} 分钟"}
