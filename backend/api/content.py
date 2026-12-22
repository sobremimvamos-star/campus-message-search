"""正文抓取接口。

⚠️ 速率说明
    每页 20 条通知 = 20 次详情页请求，每次间隔默认 2.5 秒。
    单次运行预算默认 40 条，即约 100 秒。
    这是为了避免触发 Sangine WAF 风控（见 HANDOFF 坑 #8）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..repository.notice_repo import notice_repo
from ..services.content_service import DEFAULT_BUDGET, content_service

router = APIRouter(prefix="/api/content", tags=["正文抓取"])


class FetchRequest(BaseModel):
    budget: int = Field(
        DEFAULT_BUDGET, ge=1, le=200,
        description="本次最多抓多少条（每条间隔约 2.5 秒，40 条约 100 秒）",
    )


@router.post("/fetch", status_code=202, summary="抓取待处理的正文")
def fetch_content(body: FetchRequest | None = None) -> dict[str, Any]:
    """后台抓取还没正文的通知。立即返回，前端轮询进度。

    抓完后会自动把这些通知排入 AI 分析队列。
    """
    budget = body.budget if body else DEFAULT_BUDGET

    started = content_service.start_background(budget=budget)
    if not started:
        return {
            "status": "busy",
            "message": "已有正文抓取任务在运行",
            "progress": content_service.progress.to_dict(),
        }

    return {
        "status": "started",
        "message": f"开始抓取正文（最多 {budget} 条）",
        "budget": budget,
        "estimated_seconds": budget * 3,   # 粗估：间隔 + 请求耗时
        "progress": content_service.progress.to_dict(),
    }


@router.get("/status", summary="正文抓取进度")
def content_status() -> dict[str, Any]:
    """当前进度 + 总体统计。running 为 false 表示已结束。"""
    return content_service.status()


@router.post("/cancel", summary="停止正文抓取")
def cancel_content() -> dict[str, Any]:
    """请求停止。当前这一条抓完后退出（不会强制中断请求）。"""
    ok = content_service.cancel()
    return {
        "cancelled": ok,
        "message": "将在当前条目抓取完成后停止" if ok else "没有正在运行的抓取任务",
    }


@router.post("/fetch/{notice_id}", summary="抓取单条正文")
async def fetch_one(notice_id: int) -> dict[str, Any]:
    """抓取指定通知的正文（同步执行）。用于详情页的"重新抓取"按钮。"""
    if notice_repo.get(notice_id) is None:
        raise HTTPException(status_code=404, detail="通知不存在")

    result = await content_service.fetch_one(notice_id)

    if not result.success and result.message == "login_required":
        raise HTTPException(status_code=409, detail="登录状态已失效，请先登录")

    # 抓成功后顺手排入 AI 分析
    if result.success:
        from ..tasks.task_queue import task_queue

        task_queue.enqueue([notice_id])

    return {
        "notice_id": result.notice_id,
        "success": result.success,
        "chars": result.chars,
        "attachments": result.attachments,
        "message": result.message,
    }


@router.get("/attachments/{notice_id}", summary="查看某条通知的附件列表")
def get_attachments(notice_id: int) -> dict[str, Any]:
    """返回附件链接（只有链接和文件名，附件本体不下载）。"""
    row = notice_repo.get(notice_id)
    if row is None:
        raise HTTPException(status_code=404, detail="通知不存在")

    raw = row.get("attachments")
    if not raw:
        return {"notice_id": notice_id, "count": 0, "attachments": []}

    import json

    try:
        items = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        items = []

    return {
        "notice_id": notice_id,
        "count": len(items),
        "attachments": items,
    }
