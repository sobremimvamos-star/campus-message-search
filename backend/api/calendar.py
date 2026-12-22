"""日历任务接口：按月/日期范围查看日程，支持在对应日期下写任务。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..repository.calendar_repo import calendar_repo
from ..services.calendar_service import calendar_service

router = APIRouter(prefix="/api/calendar", tags=["日历日程"])


class CalendarTaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    task_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    description: str = Field(default="", max_length=20000)
    due_time: str = Field(default="", max_length=20)
    category: str = Field(default="个人", max_length=20)
    priority: Literal["normal", "high"] = "normal"
    source_type: Literal["manual", "capture", "notice"] = "manual"
    notice_id: int | None = None


class CalendarTaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    task_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    description: str | None = Field(default=None, max_length=20000)
    due_time: str | None = Field(default=None, max_length=20)
    category: str | None = Field(default=None, max_length=20)
    priority: Literal["normal", "high"] | None = None
    status: Literal["todo", "done"] | None = None


@router.get("", summary="获取某月或日期区间的日历任务与公文通截止项")
def get_calendar_overview(
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    start: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
) -> dict[str, Any]:
    try:
        return calendar_service.overview(month=month, start=start, end=end)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"日期参数无效：{e}") from e


@router.get("/reminders", summary="获取临期日程与截止提醒列表")
def get_calendar_reminders(
    days: int = Query(default=1, ge=0, le=30),
) -> dict[str, Any]:
    return calendar_service.upcoming_reminders(days_ahead=days)


@router.get("/export.ics", summary="导出标准 .ics 日历文件")
def export_calendar_ics(
    start: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    include_notices: bool = True,
) -> Response:
    ics_text = calendar_service.export_ics(
        start=start,
        end=end,
        include_notices=include_notices,
    )
    return Response(
        content=ics_text,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="campus-schedule.ics"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/tasks", status_code=201, summary="在指定日期下写下新任务")
def create_calendar_task(body: CalendarTaskCreate) -> dict[str, Any]:
    task = calendar_repo.create(
        title=body.title,
        task_date=body.task_date,
        description=body.description,
        due_time=body.due_time,
        category=body.category,
        priority=body.priority,
        source_type=body.source_type,
        notice_id=body.notice_id,
    )
    return {"task": task}


@router.patch("/tasks/{task_id}", summary="更新日历任务")
def update_calendar_task(task_id: int, body: CalendarTaskUpdate) -> dict[str, Any]:
    if not calendar_repo.get(task_id):
        raise HTTPException(status_code=404, detail="日历任务不存在")
    fields = body.model_dump(exclude_unset=True)
    updated = calendar_repo.update(task_id, **fields)
    return {"task": updated}


@router.delete("/tasks/{task_id}", summary="删除日历任务")
def delete_calendar_task(task_id: int) -> dict[str, Any]:
    if not calendar_repo.delete(task_id):
        raise HTTPException(status_code=404, detail="日历任务不存在")
    return {"ok": True}
