"""信息源与健康看板接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from ..repository.source_repo import source_repo

router = APIRouter(prefix="/api/sources", tags=["信息源"])


class SourceOut(BaseModel):
    id: int
    name: str
    url: str
    fetcher: str
    parser: str
    enabled: bool
    requires_login: bool
    sync_interval: int
    page_interval: float
    health_status: str
    health_text: str
    health_detail: str | None = None
    consecutive_failures: int = 0
    last_sync_at: str | None = None
    last_success_at: str | None = None
    last_error: str | None = None
    needs_user_action: bool = False


class SourceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1)
    fetcher: str = "playwright"
    parser: str = "boda_cms"
    requires_login: bool = False
    sync_interval: int = Field(120, ge=10, le=1440)
    page_interval: float = Field(2.5, ge=1.0, le=30.0)
    config: dict[str, Any] = Field(default_factory=dict)


class SourceUpdate(BaseModel):
    name: str | None = None
    url: str | None = None
    enabled: bool | None = None
    requires_login: bool | None = None
    sync_interval: int | None = Field(None, ge=10, le=1440)
    page_interval: float | None = Field(None, ge=1.0, le=30.0)
    config: dict[str, Any] | None = None


# ======================================================================
# 可视化选择器
# ======================================================================
# 允许被覆盖的选择器字段 —— 与 ListSelectors 的字段一一对应
_LIST_SELECTOR_FIELDS = frozenset(
    {
        "container", "item", "category", "department",
        "title_link", "attachment", "date", "title_attr",
    }
)


class PreviewRequest(BaseModel):
    """用给定的一组选择器试解析一段 HTML。"""

    html: str = Field(min_length=1, max_length=4_000_000)
    selectors: dict[str, str] = Field(
        default_factory=dict,
        description="覆盖默认的列表选择器，例如 {item: 'li.row', title_link: 'a.t'}",
    )
    base_url: str = ""

    @field_validator("selectors")
    @classmethod
    def _check_keys(cls, v: dict[str, str]) -> dict[str, str]:
        """字段名写错时要报错，不能静默忽略。

        否则界面会显示"预览成功"，但实际用的是默认选择器 ——
        用户以为自己配好了，等到同步时才发现没生效。
        """
        unknown = set(v) - _LIST_SELECTOR_FIELDS
        if unknown:
            raise ValueError(
                f"不认识的选择器字段：{'、'.join(sorted(unknown))}。"
                f"可用：{'、'.join(sorted(_LIST_SELECTOR_FIELDS))}"
            )
        return v


def _to_out(s) -> SourceOut:
    return SourceOut(
        id=s.id,
        name=s.name,
        url=s.url,
        fetcher=s.fetcher,
        parser=s.parser,
        enabled=s.enabled,
        requires_login=s.requires_login,
        sync_interval=s.sync_interval,
        page_interval=s.page_interval,
        health_status=s.health_status.value,
        health_text=s.health_text,
        health_detail=s.health_detail,
        consecutive_failures=s.consecutive_failures,
        last_sync_at=s.last_sync_at,
        last_success_at=s.last_success_at,
        last_error=s.last_error,
        needs_user_action=s.health_status.needs_user_action,
    )


@router.get("", response_model=list[SourceOut], summary="信息源列表")
def list_sources(enabled_only: bool = False):
    return [_to_out(s) for s in source_repo.list_all(enabled_only=enabled_only)]


@router.get("/dashboard", summary="源健康看板")
def dashboard() -> dict[str, Any]:
    """看板汇总：异常源数量、需要用户操作的源、各源状态。

    这是「不遗漏」定位的可靠性保障 —— 用户永远知道
    采集是否在正常工作，而不是默默抓不到。
    """
    return source_repo.dashboard()


@router.get("/{source_id}", response_model=SourceOut, summary="信息源详情")
def get_source(source_id: int):
    s = source_repo.get(source_id)
    if s is None:
        raise HTTPException(status_code=404, detail="信息源不存在")
    return _to_out(s)


@router.get("/{source_id}/logs", summary="信息源健康日志")
def get_logs(source_id: int, limit: int = 20):
    if source_repo.get(source_id) is None:
        raise HTTPException(status_code=404, detail="信息源不存在")
    return source_repo.recent_logs(source_id, limit=limit)


# ======================================================================
# 可视化选择器
# ======================================================================
@router.post("/preview", summary="用给定选择器试解析 HTML")
def preview(body: PreviewRequest) -> dict[str, Any]:
    """拿一段 HTML + 一组选择器，返回能解析出什么。

    这是可视化选择器的后端：前端让用户点选元素生成选择器，
    每改一次就调这个接口看效果 —— 所见即所得，不用等同步。

    ⚠️ **不联网**。HTML 由前端提供（用户粘贴的，或从信息源取的）。
       这样即使登录失效也能调选择器，与「保底通道」的思路一致。
    """
    from ..collector.parsers.boda_cms import BodaCMSParser, ListSelectors

    try:
        selectors = ListSelectors(**body.selectors)
    except TypeError as e:
        raise HTTPException(status_code=400, detail=f"选择器参数不对：{e}") from e

    # 用户给了自定义选择器 → 信任它们，不再要求"必须像博达的列表页"。
    # 否则站点改版后预览永远是 0 条，可视化选择器就没法用了。
    parser = BodaCMSParser(
        list_selectors=selectors,
        trust_selectors=bool(body.selectors),
    )
    parsed = parser.parse_list(body.html, body.base_url)

    items = [
        {
            "title": n.title,
            "url": n.url,
            "site_category": n.site_category,
            "department": n.department,
            "publish_date": n.publish_date.isoformat() if n.publish_date else None,
            "has_attachment": n.has_attachment,
        }
        for n in parsed.notices[:20]
    ]

    return {
        "count": len(parsed.notices),
        "items": items,
        "kind": parsed.kind.value,
        "diagnostics": parsed.diagnostics,
        "effective": {
            f: getattr(selectors, f) for f in sorted(_LIST_SELECTOR_FIELDS)
        },
    }


@router.post("/suggest", summary="分析 HTML，推荐一组选择器")
def suggest(body: PreviewRequest) -> dict[str, Any]:
    """从一段 HTML 里猜出列表结构，给出一组候选选择器。

    用户点「自动识别」时调用。猜得准不准不重要 ——
    重要的是给一个**接近正确**的起点，让用户只需微调，
    而不是从空白开始。

    ⚠️ 猜出来的结果**必须经用户确认**再保存。
       自动推荐是"建议"，不是"结论" —— 猜错了静默保存，
       用户会以为配好了，直到同步时才发现抓不到东西。
    """
    from ..services.selector_suggest import suggest_selectors

    result = suggest_selectors(body.html)
    return result


@router.get("/{source_id}/html", summary="取信息源列表页的原始 HTML")
async def source_html(source_id: int) -> dict[str, Any]:
    """取列表页 HTML，供可视化选择器使用。

    需要浏览器可用且已登录。不可用时返回 409 并说明原因 ——
    前端据此提示用户改为「粘贴 HTML」。
    """
    from ..collector.fetchers.playwright_fetcher import browser_fetcher

    source = source_repo.get(source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="信息源不存在")

    if not browser_fetcher.is_running:
        raise HTTPException(
            status_code=409,
            detail="浏览器未运行（尚未登录）。可以改为粘贴页面源码。",
        )
    if browser_fetcher.auth_state not in ("ok", "unknown"):
        raise HTTPException(
            status_code=409,
            detail="登录状态无效。可以改为粘贴页面源码。",
        )

    try:
        await browser_fetcher.start()
        result = await browser_fetcher.fetch(source.url)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"抓取失败：{e}") from e

    if not result.ok or not result.html:
        status = result.status
        hint = {
            "login_required": "登录状态已失效，请先登录；或改为粘贴页面源码。",
            "waf_blocked": "访问被安全策略拦截；或改为粘贴页面源码。",
        }.get(status, result.message or "抓取失败")
        raise HTTPException(status_code=409, detail=hint)

    return {
        "html": result.html,
        "url": source.url,
        "bytes": len(result.html),
    }


@router.post("", response_model=SourceOut, status_code=201, summary="新建信息源")
def create_source(body: SourceCreate):
    sid = source_repo.create(
        name=body.name,
        url=body.url,
        fetcher=body.fetcher,
        parser=body.parser,
        requires_login=body.requires_login,
        sync_interval=body.sync_interval,
        page_interval=body.page_interval,
        config=body.config,
    )
    return _to_out(source_repo.get(sid))  # type: ignore[arg-type]


@router.put("/{source_id}", response_model=SourceOut, summary="编辑信息源")
def update_source(source_id: int, body: SourceUpdate):
    fields = body.model_dump(exclude_none=True)
    if not source_repo.update(source_id, **fields):
        raise HTTPException(status_code=404, detail="信息源不存在或无可更新字段")
    s = source_repo.get(source_id)
    if s is None:
        raise HTTPException(status_code=404, detail="信息源不存在")
    return _to_out(s)


@router.delete("/{source_id}", summary="删除信息源")
def delete_source(source_id: int):
    if not source_repo.delete(source_id):
        raise HTTPException(status_code=404, detail="信息源不存在")
    return {"deleted": source_id}
