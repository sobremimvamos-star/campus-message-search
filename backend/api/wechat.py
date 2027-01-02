"""微信只读接口 + 初始化控制。

为什么初始化要异步
------------------
取密钥要扫 1GB+ 的进程内存，建快照要复制 1GB+ 文件 —— 同步执行会让
HTTP 请求等几十秒，界面直接超时。所以：

    POST /init        → 立即返回任务 id
    GET  /init/status → 前端每 1.5 秒轮询进度与日志

**只读**：除了写 `data/wechat/` 下的密钥/快照，不改微信任何文件、
不改本项目的通知库。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..repository.capture_repo import capture_repo
from ..repository.settings_repo import settings_repo
from ..services import wechat as wechat_service

router = APIRouter(prefix="/api/wechat", tags=["微信"])


# ======================================================================
# 状态
# ======================================================================
@router.get("/status", summary="微信读取状态")
def status() -> dict[str, Any]:
    """开关、是否初始化、当前用真库还是快照、正在跑的任务、依赖是否齐。"""
    return wechat_service.wechat_manager.status()


@router.get("/chats", summary="最近的微信会话")
def chats(limit: int = Query(10, ge=1, le=20)) -> dict[str, Any]:
    return _call(wechat_service.list_chats, limit)


@router.get("/chats/search", summary="按关键词筛选微信群聊与联系人")
def search_chats(
    query: str = Query("", max_length=100),
    limit: int = Query(20, ge=1, le=40),
) -> dict[str, Any]:
    return _call(wechat_service.find_chats, query=query, limit=limit)


@router.get("/search", summary="搜索微信消息")
def search(
    query: str = Query(..., min_length=1, max_length=100),
    chat: str = Query("", max_length=100),
    limit: int = Query(10, ge=1, le=20),
) -> dict[str, Any]:
    return _call(wechat_service.search_messages, query, chat=chat, limit=limit)


class WechatIngestRequest(BaseModel):
    chat: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=20, ge=1, le=20)
    only_actionable: bool = True
    auto_assign: bool = False
    also_add_to_inbox: bool = False
    use_llm: bool = True


@router.post("/ingest", summary="从指定微信群提取待办到待分配池或日历")
def ingest(body: WechatIngestRequest) -> dict[str, Any]:
    """拉取指定聊天的最近消息，过滤闲聊、去重并抽取截止时间进入工作台。"""
    res = _call(
        wechat_service.ingest_chat_to_captures,
        body.chat,
        limit=body.limit,
        only_actionable=body.only_actionable,
        auto_assign=body.auto_assign,
        also_add_to_inbox=body.also_add_to_inbox,
        use_llm=body.use_llm,
    )
    res["pending_count"] = capture_repo.count_pending()
    return res


@router.get("/history", summary="读取某个微信聊天的最近消息")
def history(
    chat: str = Query(..., min_length=1, max_length=100),
    limit: int = Query(20, ge=1, le=20),
) -> dict[str, Any]:
    return _call(wechat_service.chat_history, chat, limit=limit)


# ======================================================================
# 定时批量拉取（多个固定群）
# ======================================================================
class WatchConfigRequest(BaseModel):
    enabled: bool = False
    interval_minutes: int = Field(default=60, ge=15, le=1440)
    groups: list[str] = Field(default_factory=list, max_length=20)
    only_actionable: bool = True
    auto_assign: bool = True


@router.get("/watch", summary="读取微信关注群定时拉取配置与状态")
def watch_status() -> dict[str, Any]:
    from ..scheduler.jobs import scheduler_service

    return scheduler_service.wechat_status()


@router.put("/watch", summary="保存微信关注群定时拉取配置")
def watch_update(body: WatchConfigRequest) -> dict[str, Any]:
    import json

    from ..scheduler.jobs import scheduler_service

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in body.groups:
        name = str(raw or "").strip()[:100]
        if name and name not in seen:
            seen.add(name)
            cleaned.append(name)

    settings_repo.set_many({
        "wechat_auto_sync_enabled": "1" if body.enabled else "0",
        "wechat_auto_sync_interval_minutes": str(body.interval_minutes),
        "wechat_watched_groups": json.dumps(cleaned, ensure_ascii=False),
        "wechat_auto_sync_only_actionable": "1" if body.only_actionable else "0",
        "wechat_auto_sync_auto_assign": "1" if body.auto_assign else "0",
    })
    scheduler_service.update_wechat_interval(body.interval_minutes)
    return scheduler_service.wechat_status()


@router.post("/watch/run", summary="立即批量拉取所有关注的微信群")
async def watch_run() -> dict[str, Any]:
    from ..scheduler.jobs import scheduler_service

    try:
        res = await scheduler_service.run_wechat_now()
    except (wechat_service.WechatCliError, ValueError) as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    res["pending_count"] = capture_repo.count_pending()
    return res


# ======================================================================
# 初始化 / 快照
# ======================================================================
class InitRequest(BaseModel):
    db_dir: str | None = Field(
        None,
        description="微信 db_storage 路径。留空则自动检测（从 xwechat 的 ini 里找）",
        max_length=500,
    )


@router.post("/init", status_code=202, summary="初始化：提取密钥并自检")
def init(body: InitRequest | None = None) -> dict[str, Any]:
    """后台任务。已经有一个在跑时返回同一个任务，不会重复开。"""
    db_dir = (body.db_dir if body else None) or None
    job = wechat_service.wechat_manager.start_init(db_dir)
    return {"job": job}


@router.get("/init/status", summary="初始化进度")
def init_status() -> dict[str, Any]:
    manager = wechat_service.wechat_manager
    current = manager.current_job()
    return {
        "job": current or manager.last_job("init"),
        "status": manager.status(),
    }


@router.post("/snapshot", status_code=202, summary="建立/刷新快照并切换到快照查询")
def snapshot() -> dict[str, Any]:
    """把真库复制一份再查，避免微信持续写库导致的偶发损坏页。"""
    job = wechat_service.wechat_manager.start_snapshot()
    return {"job": job}


@router.post("/snapshot/off", summary="关闭快照，改回查真库")
def snapshot_off() -> dict[str, Any]:
    from ..services.wechat import state

    state.set_use_snapshot(False)
    state.write_cli_config()
    return {"ok": True, "status": wechat_service.wechat_manager.status()}


@router.delete("/snapshot", summary="删除快照目录，释放空间")
def snapshot_delete() -> dict[str, Any]:
    from ..services.wechat import state

    state.set_use_snapshot(False)
    state.write_cli_config()
    state.remove_snapshot()
    settings_repo.set("wechat_snapshot", "0")
    return {"ok": True, "status": wechat_service.wechat_manager.status()}


# ======================================================================
def _call(fn, *args, **kwargs) -> dict[str, Any]:
    """把服务层的异常翻译成 4xx/5xx，而不是 500 堆栈。"""
    try:
        return fn(*args, **kwargs)
    except (wechat_service.WechatCliError, ValueError) as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
