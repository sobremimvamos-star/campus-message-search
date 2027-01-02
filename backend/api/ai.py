"""AI 相关接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..ai.llm_client import LLMClient
from ..ai.schema import ALLOWED_CATEGORIES
from ..repository.notice_repo import notice_repo
from ..repository.settings_repo import settings_repo
from ..services.ai_service import ai_service
from ..tasks.task_queue import task_queue

router = APIRouter(prefix="/api/ai", tags=["AI"])


class CategoryFix(BaseModel):
    category: str = Field(description="修正后的分类")


class AnalyzeRequest(BaseModel):
    notice_ids: list[int] = Field(default_factory=list, max_length=200)
    force: bool = False


class LLMConfig(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None


# ======================================================================
# 状态
# ======================================================================
@router.get("/status", summary="AI 层状态")
def ai_status() -> dict[str, Any]:
    """AI 是否可用、队列积压、统计。

    没配 Key 时 `llm.configured` 为 false，
    但软件仍然完全可用（走规则引擎）—— 这是设计上的降级保证。
    """
    return ai_service.status()


@router.get("/categories", summary="可用分类枚举")
def categories() -> dict[str, Any]:
    return {"categories": list(ALLOWED_CATEGORIES)}


# ======================================================================
# 分析
# ======================================================================
@router.post("/analyze", summary="立即分析指定通知")
def analyze(body: AnalyzeRequest) -> dict[str, Any]:
    """同步分析一批通知（阻塞）。适合少量、需要立即看到结果的场景。"""
    if not body.notice_ids:
        raise HTTPException(status_code=400, detail="请提供 notice_ids")

    for nid in body.notice_ids:
        if notice_repo.get(nid) is None:
            raise HTTPException(status_code=404, detail=f"通知不存在：{nid}")

    if body.force:
        result = ai_service.analyze_sync(body.notice_ids)
        return {"status": "done", **result}

    added = task_queue.enqueue(body.notice_ids)
    return {
        "status": "queued",
        "queued": added,
        "message": f"已加入队列 {added} 条，后台分析中",
    }


@router.post("/analyze/pending", summary="分析全部未处理的通知")
def analyze_pending(limit: int = 500, reanalyze: bool = False) -> dict[str, Any]:
    """把通知排入分析队列。

    Args:
        reanalyze: 连**已分析过**的也重新排队。
            **配好大模型 API Key 之后应该传 true** ——
            否则之前用规则引擎分析过的通知不会重跑，
            用户会觉得"配了 Key 怎么没变化"。
    """
    added = ai_service.enqueue_all_pending(limit=limit, all_notices=reanalyze)
    if added:
        msg = f"已加入队列 {added} 条"
        if reanalyze:
            msg += "（含已分析过的，会用当前配置重新分析）"
    else:
        msg = "没有需要分析的通知"
    return {"status": "queued", "queued": added, "message": msg}


@router.post("/retry/{notice_id}", summary="重试单条分析")
def retry_one(notice_id: int) -> dict[str, Any]:
    if notice_repo.get(notice_id) is None:
        raise HTTPException(status_code=404, detail="通知不存在")
    ok = ai_service.analyze_notice(notice_id, force=True)
    return {"notice_id": notice_id, "success": ok}


@router.post("/retry-failed", summary="重试全部失败任务")
def retry_failed() -> dict[str, Any]:
    n = task_queue.reset_failed()
    return {"reset": n, "message": f"已重新排队 {n} 条失败任务"}


# ======================================================================
# 分类修正与偏好学习
# ======================================================================
@router.patch("/notices/{notice_id}/category", summary="手动修正分类（触发偏好学习）")
def fix_category(notice_id: int, body: CategoryFix) -> dict[str, Any]:
    if body.category not in ALLOWED_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail=f"分类必须是以下之一：{'、'.join(ALLOWED_CATEGORIES)}",
        )
    try:
        return ai_service.correct_category(notice_id, body.category)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.get("/preferences", summary="用户修正偏好列表")
def list_preferences() -> dict[str, Any]:
    rules = ai_service.preferences.list_all()
    return {"total": len(rules), "rules": rules}


@router.delete("/preferences/{rule_id}", summary="删除一条偏好规则")
def delete_preference(rule_id: int) -> dict[str, Any]:
    if not ai_service.preferences.delete(rule_id):
        raise HTTPException(status_code=404, detail="规则不存在")
    return {"deleted": rule_id}


@router.patch("/preferences/{rule_id}", summary="启用/停用偏好规则")
def toggle_preference(rule_id: int, enabled: bool = True) -> dict[str, Any]:
    if not ai_service.preferences.toggle(rule_id, enabled):
        raise HTTPException(status_code=404, detail="规则不存在")
    return {"rule_id": rule_id, "enabled": enabled}


# ======================================================================
# 连接测试与提示词
# ======================================================================
@router.post("/test", summary="测试 LLM 连接")
def test_llm(config: LLMConfig | None = None) -> dict[str, Any]:
    """测试 API 连通性。

    可以传入临时配置（设置页"测试"按钮，还没保存时用），
    也可以不传，用已保存的配置测试。
    """
    if config and (config.base_url or config.api_key or config.model):
        # 用传进来的值，缺的项用已保存的补
        client = LLMClient(
            base_url=config.base_url or settings_repo.get("llm_base_url"),
            api_key=config.api_key or settings_repo.get("llm_api_key"),
            model=config.model or settings_repo.get("llm_model"),
            timeout=float(settings_repo.get("llm_timeout", "60")),
            max_retries=1,          # 测试连接不重试，快速返回
        )
    else:
        from ..ai.llm_client import client_from_settings

        client = client_from_settings(settings_repo.get)
        if client is None:
            return {
                "ok": False,
                "message": "请先填写 Base URL、API Key 和模型名",
            }

    return client.test_connection()


@router.post("/models", summary="获取 LLM 可用模型列表")
def list_llm_models(config: LLMConfig | None = None) -> dict[str, Any]:
    """调用 OpenAI 兼容接口的 GET /models，方便设置页下拉选择模型。"""
    base_url = (
        (config.base_url if config and config.base_url else None)
        or settings_repo.get("llm_base_url")
        or ""
    )
    api_key = (
        (config.api_key if config and config.api_key else None)
        or settings_repo.get("llm_api_key")
        or ""
    )
    client = LLMClient(
        base_url=base_url,
        api_key=api_key,
        model="",
        timeout=min(float(settings_repo.get("llm_timeout", "60")), 20.0),
        max_retries=1,
    )
    return client.list_models()


@router.get("/prompts", summary="可用提示词版本")
def list_prompts() -> dict[str, Any]:
    """列出 prompts/ 目录下的版本。

    版本管理是答辩时的展示点：能拿出"v1 准确率 72% → v2 91%"的对比。
    """
    from ..config import settings

    current = settings_repo.get("prompt_version", "v1")
    versions = []

    if settings.prompts_dir.exists():
        for path in sorted(settings.prompts_dir.glob("classify_*.md")):
            version = path.stem.replace("classify_", "")
            versions.append({
                "version": version,
                "file": path.name,
                "size_bytes": path.stat().st_size,
                "current": version == current,
            })

    return {"current": current, "versions": versions}


@router.post("/prompts/select", summary="切换提示词版本")
def select_prompt(version: str) -> dict[str, Any]:
    from ..config import settings

    path = settings.prompts_dir / f"classify_{version}.md"
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"提示词版本不存在：{version}")

    settings_repo.set("prompt_version", version)
    ai_service.analyzer._prompt_cache.clear()
    return {"version": version, "message": f"已切换到 {version}"}


@router.get("/prompt/preview", summary="预览提示词（含填充效果）")
def preview_prompt(
    notice_id: int | None = None,
    version: str | None = Query(None, description="指定版本（如 v2）；不传用当前设置的版本"),
) -> dict[str, Any]:
    """预览提示词。

    不传 notice_id 时返回模板原文；
    传了则返回用该通知填充后的实际提示词（便于调优）。

    传 version 可以**预览未启用的版本** —— 这正是"可对比"的用途：
    切到 v2 之前先看看它长什么样。
    """
    version = version or settings_repo.get("prompt_version", "v1")
    try:
        template = ai_service.analyzer.load_prompt(version)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e

    if notice_id is None:
        return {"version": version, "template": template}

    row = notice_repo.get(notice_id)
    if row is None:
        raise HTTPException(status_code=404, detail="通知不存在")

    filled = ai_service.analyzer.build_prompt(
        title=row.get("title") or "",
        department=row.get("department") or "",
        publish_date=row.get("publish_date"),
        content=row.get("content_text") or "",
        version=version,
    )
    return {
        "version": version,
        "notice_id": notice_id,
        "prompt": filled,
        "chars": len(filled),
        "tokens_est": len(filled),
    }


@router.get("/token-preview/{notice_id}", summary="估算 token 消耗")
def token_preview(notice_id: int) -> dict[str, Any]:
    """展示智能截断省了多少 token（两级流水线的价值）。"""
    try:
        return ai_service.token_preview(notice_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
