"""设置接口。

⚠️ 安全要点
    · 读取设置时 API Key 一律返回掩码，不回传明文
    · 写入时，若值仍是掩码（用户没改），跳过不写 —— 否则会把真 Key 覆盖成星号
    · 日志与错误信息里不得出现 Key
"""

from __future__ import annotations

import base64
import datetime
import tempfile
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..db import database
from ..repository.settings_repo import DEFAULTS, settings_repo

router = APIRouter(prefix="/api/settings", tags=["设置"])


class SettingsUpdate(BaseModel):
    """可更新的设置项。全部可选，只改传进来的。"""

    # AI
    llm_base_url: str | None = None
    llm_api_key: str | None = Field(
        None, description="留空或回传掩码表示不修改"
    )
    llm_model: str | None = None
    llm_timeout: int | None = Field(None, ge=5, le=300)
    llm_max_retries: int | None = Field(None, ge=0, le=10)
    llm_max_content_chars: int | None = Field(None, ge=200, le=10000)
    prompt_version: str | None = None
    ai_enabled: bool | None = None

    # 采集
    sync_interval_minutes: int | None = Field(None, ge=10, le=1440)
    page_interval_seconds: float | None = Field(None, ge=1.0, le=30.0)
    max_pages_per_sync: int | None = Field(None, ge=1, le=50)
    initial_backfill_pages: int | None = Field(None, ge=1, le=100)

    # 界面
    theme: str | None = None
    default_sort: str | None = None
    page_size: int | None = Field(None, ge=5, le=100)
    onboarding_done: bool | None = None

    # 微信消息（可选数据源）
    wechat_enabled: bool | None = None
    wechat_snapshot: bool | None = None

    # 版本更新检查
    update_repo: str | None = None
    update_check_enabled: bool | None = None


@router.get("", summary="读取设置")
def get_settings() -> dict[str, Any]:
    """读取全部设置。API Key 返回掩码。"""
    data = settings_repo.all(redact_secrets=True)
    data["db_path"] = str(database.settings.db_path)
    data["data_dir"] = str(database.settings.data_dir)
    data["wechat_state_dir"] = str(database.settings.wechat_state_dir)
    data["db_size_bytes"] = database.db_size_bytes()
    return data


@router.put("", summary="更新设置")
def update_settings(body: SettingsUpdate) -> dict[str, Any]:
    values = {k: v for k, v in body.model_dump().items() if v is not None}

    if not values:
        return {"updated": 0, "message": "没有需要更新的项"}

    updated = settings_repo.set_many(values)

    # 快照开关变了要重写 wechat-cli 的 config（决定查真库还是查快照）
    if "wechat_snapshot" in values:
        from ..services.wechat import state

        if state.live_db_dir():
            state.write_cli_config()

    # AI 配置变了就重置降级状态，让新的 Key 立刻生效
    if any(k.startswith("llm_") or k in ("ai_enabled", "prompt_version") for k in values):
        from ..services.ai_service import ai_service

        ai_service.reload_llm()

    if "update_repo" in values:
        from ..services.update_service import reset_cache

        reset_cache()

    return {
        "updated": updated,
        "message": f"已更新 {updated} 项设置",
        "settings": settings_repo.all(redact_secrets=True),
    }


@router.post("/reset", summary="恢复默认设置")
def reset_settings() -> dict[str, Any]:
    """恢复默认值。**不会清除 API Key**（避免用户误操作后要重新申请）。"""
    keep = {k: settings_repo.get(k) for k in ("llm_api_key",)}
    for key in DEFAULTS:
        settings_repo.delete(key)
    for k, v in keep.items():
        if v:
            settings_repo.set(k, v)

    from ..services.ai_service import ai_service

    ai_service.reload_llm()
    return {"message": "已恢复默认设置（API Key 已保留）"}


# ======================================================================
# 数据导入导出
# ======================================================================
@router.get("/export", summary="导出通知数据")
def export_data(limit: int = 1000, include_content: bool = False) -> dict[str, Any]:
    """导出通知为 JSON，用于备份或迁移。

    默认不含正文（体积小）；需要完整备份时传 include_content=true。
    """
    from ..db.database import get_connection

    cols = (
        "id, title, url, site_category, department, publish_date, "
        "has_attachment, ai_category, ai_summary, ai_deadline, ai_importance, "
        "ai_status, user_status"
    )
    if include_content:
        cols += ", content_text"

    rows = get_connection().execute(
        f"SELECT {cols} FROM notices ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()

    return {
        "exported_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "count": len(rows),
        "include_content": include_content,
        "notices": [dict(r) for r in rows],
    }


class ImportDbRequest(BaseModel):
    db_base64: str = Field(min_length=32, max_length=80_000_000)
    mode: Literal["merge", "replace"] = "merge"


@router.get("/db-info", summary="数据库信息")
def db_info() -> dict[str, Any]:
    from ..repository.calendar_repo import calendar_repo
    from ..repository.capture_repo import capture_repo
    from ..repository.notice_repo import notice_repo

    seed_path = database.find_workspace_seed_db()
    return {
        "path": str(database.settings.db_path),
        "size_bytes": database.db_size_bytes(),
        "stats": notice_repo.stats(),
        "captures_pending": capture_repo.count_pending(),
        "calendar_count": len(calendar_repo.list_range("2000-01-01", "2099-12-31")),
        "workspace_seed_available": bool(seed_path),
        "workspace_seed_path": str(seed_path) if seed_path else "",
    }


@router.get("/backup.db", summary="导出完整 SQLite 数据库备份")
def download_backup_db() -> Response:
    raw = database.backup_sqlite_bytes()
    stamp = datetime.date.today().strftime("%Y%m%d")
    return Response(
        content=raw,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="campus-backup-{stamp}.db"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/import-db", summary="导入或合并 SQLite .db 数据库文件")
def import_database(body: ImportDbRequest) -> dict[str, Any]:
    payload = body.db_base64.strip()
    if payload.startswith("data:") and "," in payload:
        payload = payload.split(",", 1)[1]
    try:
        raw = base64.b64decode(payload, validate=True)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"文件解码失败：{e}") from e

    import os
    fd, tmp_name = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(raw)
        res = database.merge_from_sqlite(tmp_path, overwrite=(body.mode == "replace"))
        return {
            **res,
            "message": f"导入完成：新增 {res['notices_imported']} 条通知、{res['captures_imported']} 条截取、{res['calendar_imported']} 条日程",
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


@router.get("/update-check", summary="检查 GitHub Release 新版本")
async def check_app_update(
    force: bool = False,
    auto: bool = False,
    repo: str = "",
) -> dict[str, Any]:
    """异步查询 GitHub Releases，超时或离线静默返回结构化状态。"""
    import asyncio
    from ..services.update_service import check_github_release

    return await asyncio.to_thread(
        check_github_release,
        repo or None,
        force=force,
        auto=auto,
    )


@router.post("/seed-workspace", summary="从并存工作区 data/campus.db 合并历史数据")
def seed_from_workspace() -> dict[str, Any]:
    seed_path = database.find_workspace_seed_db()
    if seed_path is None:
        raise HTTPException(status_code=404, detail="未检测到可导入的工作区历史数据库")
    res = database.merge_from_sqlite(seed_path, overwrite=False)
    settings_repo.set("workspace_seeded", "1")
    return {
        **res,
        "message": f"已合并工作区数据：新增 {res['notices_imported']} 条通知、{res['captures_imported']} 条截取、{res['calendar_imported']} 条日程",
    }
