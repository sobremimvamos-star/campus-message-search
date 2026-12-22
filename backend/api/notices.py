"""通知相关接口。"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..repository.notice_repo import NoticeQuery, notice_repo
from ..repository.source_repo import source_repo

router = APIRouter(prefix="/api/notices", tags=["通知"])


# ======================================================================
# 响应模型
# ======================================================================
class NoticeOut(BaseModel):
    id: int
    title: str
    url: str | None = None
    site_category: str | None = None
    department: str | None = None
    publish_date: date | None = None
    has_attachment: bool = False

    content_fetched: bool = False

    ai_category: str | None = None
    ai_summary: str | None = None
    ai_deadline: date | None = None
    ai_importance: int | None = None
    ai_target_audience: str | None = None
    ai_status: str = "pending"

    user_status: str = "unread"

    @property
    def category(self) -> str | None:
        return self.ai_category or self.site_category


class NoticeDetailOut(NoticeOut):
    content_text: str | None = None
    content_html: str | None = None


class NoticeListOut(BaseModel):
    items: list[NoticeOut]
    total: int
    page: int
    page_size: int
    pages: int


class StatusUpdate(BaseModel):
    status: Literal["unread", "read", "starred", "ignored"]


class BulkStatusUpdate(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=500)
    status: Literal["unread", "read", "starred", "ignored"]


class ImportRequest(BaseModel):
    """手动粘贴导入的请求体。"""

    raw_text: str = Field(
        min_length=1,
        max_length=2_000_000,
        description="粘贴的内容：整页 HTML 源码 / 列表文本 / 单条正文",
    )
    source_id: int | None = Field(
        None, description="归入哪个信息源；不传则用第一个启用的源"
    )
    base_url: str = Field(
        "", description="可选。粘贴内容来自哪个页面，用于补全相对链接"
    )


# ======================================================================
# 接口
# ======================================================================
@router.get("", response_model=NoticeListOut, summary="通知列表")
def list_notices(
    source_id: int | None = None,
    category: str | None = None,
    status: Literal["unread", "read", "starred", "ignored"] | None = None,
    unread_only: bool = False,
    starred_only: bool = False,
    deadline_within: int | None = Query(None, ge=1, le=365, description="N 天内截止"),
    search: str | None = None,
    sort: Literal["publish_date", "deadline", "importance", "created_at"] = "publish_date",
    order: Literal["asc", "desc"] = "desc",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """查询通知列表，支持筛选、搜索、排序、分页。"""
    q = NoticeQuery(
        source_id=source_id,
        category=category,
        status=status,
        unread_only=unread_only,
        starred_only=starred_only,
        deadline_within_days=deadline_within,
        search=search,
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
    )
    rows, total = notice_repo.list(q)

    return NoticeListOut(
        items=[NoticeOut(**_coerce(r)) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/stats", summary="统计概览")
def stats() -> dict[str, Any]:
    """未读数、各分类数量、AI 处理进度等。"""
    return notice_repo.stats()


@router.get("/{notice_id}", response_model=NoticeDetailOut, summary="通知详情")
def get_notice(notice_id: int):
    row = notice_repo.get(notice_id)
    if row is None:
        raise HTTPException(status_code=404, detail="通知不存在")
    return NoticeDetailOut(**_coerce(row))


@router.patch("/{notice_id}", response_model=NoticeOut, summary="更新通知状态")
def update_status(notice_id: int, body: StatusUpdate):
    if not notice_repo.set_user_status(notice_id, body.status):
        raise HTTPException(status_code=404, detail="通知不存在")
    row = notice_repo.get(notice_id)
    return NoticeOut(**_coerce(row or {}))


@router.post("/batch-status", summary="批量更新状态")
def batch_status(body: BulkStatusUpdate) -> dict[str, int]:
    n = notice_repo.set_user_status_bulk(body.ids, body.status)
    return {"updated": n}


@router.post("/import", summary="手动粘贴导入（保底通道）")
def import_notices(body: ImportRequest) -> dict[str, Any]:
    """把用户粘贴的内容解析后入库。

    **为什么必须有这个接口**（DESIGN.md 7.1.1）：
    aTrust 认证可能失效、WAF 可能拦截、学校可能改版。
    无论哪种情况，用户手动粘贴的内容都必须能进入系统 ——
    这是「信息不遗漏」定位的最后防线。

    支持三种输入，自动识别：整页 HTML 源码 / 列表文本 / 单条正文。
    走与自动抓取**完全相同**的去重与 AI 分析管道。
    """
    from ..collector.fingerprint import fingerprint as make_fingerprint
    from ..services.import_service import ImportItem, import_service

    # ---- 确定目标源 ----
    if body.source_id is not None:
        source = source_repo.get(body.source_id)
        if source is None:
            raise HTTPException(status_code=404, detail="信息源不存在")
    else:
        enabled = source_repo.list_all(enabled_only=True)
        if not enabled:
            raise HTTPException(
                status_code=400,
                detail="还没有启用的信息源，请先在「信息源管理」里添加一个",
            )
        source = enabled[0]

    # ---- 解析（纯函数，不碰数据库）----
    parsed = import_service.parse(
        body.raw_text,
        base_url=body.base_url or source.url or "",
    )

    if not parsed.notices:
        return {
            "imported": 0,
            "skipped": 0,
            "detected_format": parsed.detected_format,
            "detail": [],
            "message": "没有从粘贴的内容里识别出任何通知",
        }

    # ---- 逐条判定重复（用于给用户逐条反馈）----
    # 先算出每条的状态，再一次性入库：这样用户能看到"哪几条是重复的"，
    # 而不是只有一个总数。
    detail: list[ImportItem] = []
    seen: set[str] = set()
    for n in parsed.notices:
        fp = make_fingerprint(n.url, n.title, n.publish_date)
        duplicate = fp in seen or notice_repo.exists(fp)
        seen.add(fp)
        detail.append(
            ImportItem(
                title=n.title,
                status="duplicate" if duplicate else "imported",
                url=n.url or "",
            )
        )

    # ---- 入库 ----
    # 正文类输入（单条正文 / 详情页源码）最多只有一条，
    # 单独走一次以便把正文一并写入 —— 粘贴的内容本身就是正文，
    # 不该再去详情页抓一遍（也抓不到：可能根本没有 URL）。
    content = parsed.content_text
    if content and len(parsed.notices) == 1:
        inserted, skipped, ids = notice_repo.insert_many(
            source.id, parsed.notices, return_ids=True
        )
        if ids:
            notice_repo.save_content(ids[0], "", content)
    else:
        inserted, skipped, ids = notice_repo.insert_many(
            source.id, parsed.notices, return_ids=True
        )

    # ---- 接上 AI 分析管道 ----
    #
    # ⚠️ 这里**不无条件触发正文抓取**。
    #    用户会来手动粘贴，往往正是因为抓取不可用（登录失效 / 被拦截 /
    #    学校改版）。此时去抓正文必然失败，只会污染健康看板。
    #    只有浏览器当前确实可用时才顺带抓，否则直接把标题交给 AI ——
    #    分析质量会降级（摘要退化成标题），但这条通知不会丢。
    if ids:
        from ..tasks.task_queue import task_queue

        task_queue.enqueue(ids)

        from ..collector.fetchers.playwright_fetcher import browser_fetcher

        if browser_fetcher.is_running and browser_fetcher.auth_state == "ok":
            from ..services.content_service import content_service

            content_service.start_background(budget=len(ids))

    parsed.imported = inserted
    parsed.skipped = skipped
    parsed.detail = detail

    return {
        **parsed.to_dict(),
        "source_id": source.id,
        "source_name": source.name,
        "message": (
            f"已导入 {inserted} 条"
            + (f"，跳过重复 {skipped} 条" if skipped else "")
            if inserted
            else "没有新增内容（都已存在）"
        ),
    }


# ======================================================================
def _coerce(row: dict[str, Any]) -> dict[str, Any]:
    """把数据库行转成响应模型可接受的类型。

    数据库里 has_attachment / content_fetched 存的是 0/1，
    Pydantic 的 bool 字段需要真正的布尔值。
    """
    d = dict(row)
    for key in ("has_attachment", "content_fetched", "category_fixed"):
        if key in d:
            d[key] = bool(d[key])
    return d
