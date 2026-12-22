"""信息截取与待分配任务池接口。"""

from __future__ import annotations

import base64
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..repository.capture_repo import capture_repo
from ..services.capture_service import capture_service
from ..services.capture_state import capture_state

router = APIRouter(prefix="/api/captures", tags=["信息截取"])


class WatcherToggleRequest(BaseModel):
    enabled: bool


class TextCaptureRequest(BaseModel):
    raw_text: str = Field(min_length=1, max_length=20000)
    source_type: str = Field(default="manual_text", max_length=40)
    source_label: str = Field(default="手动粘贴", max_length=40)
    skip_dedup: bool = True


class ImageCaptureRequest(BaseModel):
    image_base64: str = Field(min_length=16, max_length=12_000_000)
    source_type: str = Field(default="manual_image", max_length=40)
    source_label: str = Field(default="截图 OCR", max_length=40)
    skip_dedup: bool = True


class CaptureUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    content: str | None = Field(default=None, max_length=20000)
    deadline: str | None = None
    due_time: str | None = Field(default=None, max_length=20)
    suggested_category: str | None = Field(default=None, max_length=20)


class MergeCapturesRequest(BaseModel):
    task_ids: list[int] = Field(min_length=2, max_length=20)
    title: str | None = Field(default=None, max_length=200)
    content: str | None = Field(default=None, max_length=30000)
    deadline: str | None = None
    due_time: str | None = Field(default=None, max_length=20)
    category: str | None = Field(default=None, max_length=20)


class AssignCaptureRequest(BaseModel):
    task_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=20000)
    due_time: str | None = Field(default=None, max_length=20)
    category: str | None = Field(default=None, max_length=20)
    priority: Literal["normal", "high"] = "normal"
    also_add_to_inbox: bool = False


@router.get("", summary="待分配任务列表与截取状态")
def list_captures(status: str = "pending", limit: int = 100) -> dict[str, Any]:
    if status not in ("pending", "retracted", "assigned", "merged", "all"):
        raise HTTPException(status_code=400, detail=f"不支持的状态筛选：{status}")
    items = capture_repo.list(status=status, limit=limit)
    pending_count = capture_repo.count_pending()
    return {
        "items": items,
        "pending_count": pending_count,
        "watcher": capture_state.snapshot(pending_count=pending_count),
    }


@router.get("/watcher", summary="获取信息截取开关状态")
def get_watcher_status() -> dict[str, Any]:
    return capture_state.snapshot(pending_count=capture_repo.count_pending())


@router.post("/watcher", summary="开启或关闭信息截取模式")
def toggle_watcher(body: WatcherToggleRequest) -> dict[str, Any]:
    enabled = capture_state.set_enabled(body.enabled)
    snap = capture_state.snapshot(pending_count=capture_repo.count_pending())
    snap["message"] = (
        "已开启信息截取：去微信或其他软件复制文字/截图即可自动收入待分配池"
        if enabled
        else "已关闭信息截取模式"
    )
    return snap


@router.post("/text", summary="截取或粘贴文本并拆解为待分配任务")
def ingest_text(body: TextCaptureRequest) -> dict[str, Any]:
    created = capture_service.ingest_text(
        body.raw_text,
        source_type=body.source_type,
        source_label=body.source_label,
        skip_dedup=body.skip_dedup,
    )
    return {
        "created_count": len(created),
        "items": created,
        "pending_count": capture_repo.count_pending(),
    }


@router.post("/image", summary="截取或上传图片并 OCR 拆解为待分配任务")
def ingest_image(body: ImageCaptureRequest) -> dict[str, Any]:
    raw_b64 = body.image_base64.strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        image_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"图片编码格式无效：{e}") from e

    try:
        created = capture_service.ingest_image_bytes(
            image_bytes,
            source_type=body.source_type,
            source_label=body.source_label,
            skip_dedup=body.skip_dedup,
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"图片解析失败：{e}") from e

    return {
        "created_count": len(created),
        "items": created,
        "pending_count": capture_repo.count_pending(),
    }


@router.patch("/{capture_id}", summary="编辑待分配任务")
def update_capture(capture_id: int, body: CaptureUpdateRequest) -> dict[str, Any]:
    row = capture_repo.get(capture_id)
    if not row:
        raise HTTPException(status_code=404, detail="待分配任务不存在")
    fields = body.model_dump(exclude_unset=True)
    if "deadline" in fields and fields["deadline"] == "":
        fields["deadline"] = None
    updated = capture_repo.update(capture_id, **fields)
    return {"item": updated}


@router.post("/{capture_id}/retract", summary="撤回截错或不需要的任务")
def retract_capture(capture_id: int) -> dict[str, Any]:
    try:
        item = capture_service.retract(capture_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"item": item, "pending_count": capture_repo.count_pending()}


@router.post("/{capture_id}/restore", summary="恢复误撤回的任务")
def restore_capture(capture_id: int) -> dict[str, Any]:
    try:
        item = capture_service.restore(capture_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"item": item, "pending_count": capture_repo.count_pending()}


@router.post("/{capture_id}/reocr", summary="对截图任务重新执行离线 OCR 识别")
def reocr_capture(capture_id: int) -> dict[str, Any]:
    try:
        item = capture_service.reocr(capture_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"OCR 识别失败：{e}") from e
    return {"item": item}


@router.post("/{capture_id}/refine", summary="使用 AI/增强规则提炼任务标题、日期与分类")
def refine_capture(capture_id: int) -> dict[str, Any]:
    try:
        item = capture_service.refine_with_ai(capture_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"item": item}


@router.post("/merge", summary="按用户喜好把多条任务拼成一个任务")
def merge_captures(body: MergeCapturesRequest) -> dict[str, Any]:
    try:
        merged = capture_service.merge_tasks(
            body.task_ids,
            title=body.title,
            content=body.content,
            deadline=body.deadline,
            due_time=body.due_time,
            category=body.category,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"item": merged, "pending_count": capture_repo.count_pending()}


@router.post("/{capture_id}/assign", summary="把任务分配到日历指定日期")
def assign_capture(capture_id: int, body: AssignCaptureRequest) -> dict[str, Any]:
    try:
        res = capture_service.assign(
            capture_id,
            task_date=body.task_date,
            title=body.title,
            description=body.description,
            due_time=body.due_time,
            category=body.category,
            priority=body.priority,
            also_add_to_inbox=body.also_add_to_inbox,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    res["pending_count"] = capture_repo.count_pending()
    return res


@router.get("/media/{filename}", summary="查看截取保存的原截图")
def get_capture_image(filename: str):
    path = capture_service.image_file_path(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="截图不存在")
    return FileResponse(path)
