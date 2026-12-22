"""同步接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ..services.sync_service import sync_service

router = APIRouter(prefix="/api/sync", tags=["同步"])


@router.post("/backfill/{source_id}", summary="受控历史回填")
async def backfill_source(
    source_id: int, max_pages: int = Query(default=3, ge=1, le=3)
) -> dict[str, Any]:
    """按持久化页游标回填旧记录，每轮最多 3 页且至少间隔 60 分钟。"""
    result = await sync_service.backfill_source(source_id, max_pages=max_pages)
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail=result["message"])
    if result["status"] == "rate_limited":
        raise HTTPException(status_code=429, detail=result)
    if result["status"] == "busy":
        raise HTTPException(status_code=409, detail=result["message"])
    if result["status"] == "disabled":
        raise HTTPException(status_code=409, detail=result["message"])
    return result


@router.post("/all", status_code=202, summary="同步全部信息源")
async def sync_all(max_pages: int | None = None) -> dict[str, Any]:
    """触发一次全量同步。立即返回，后台执行。

    前端轮询 /api/sync/status 获取进度。
    """
    started = sync_service.start_background(max_pages=max_pages)
    if not started:
        return {
            "status": "busy",
            "message": "已有同步任务正在运行",
            "progress": sync_service.progress.to_dict(),
        }
    return {
        "status": "started",
        "message": "同步已开始",
        "progress": sync_service.progress.to_dict(),
    }


@router.get("/status", summary="同步进度")
def sync_status() -> dict[str, Any]:
    """当前同步进度。running 为 false 表示已结束。"""
    return sync_service.progress.to_dict()


@router.post("/source/{source_id}", summary="同步单个信息源")
async def sync_one(source_id: int) -> dict[str, Any]:
    """同步指定的信息源（同步执行，等待完成）。"""
    try:
        result = await sync_service.sync_one(source_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"同步失败：{e}") from e

    if result.status == "error" and result.message == "信息源不存在":
        raise HTTPException(status_code=404, detail="信息源不存在")

    return result.to_dict()
