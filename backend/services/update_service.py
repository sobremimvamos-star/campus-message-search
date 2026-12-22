"""轻量级 GitHub Releases 版本检查服务。

设计要点：
    · 仅使用标准库 urllib + json，不增加打包体积与第三方依赖。
    · 短超时（默认 4s）、内存缓存（1 小时）且绝不向调用方抛异常，
      保证校园网离线或 GitHub 受限时软件照常秒开。
    · 仓库支持填写 `owner/repo` 或完整 GitHub 仓库链接。
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from ..config import APP_VERSION, settings
from ..repository.settings_repo import settings_repo

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GH_URL_RE = re.compile(
    r"^https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git|/.*)?$",
    re.I,
)
_CACHE_TTL_SECONDS = 3600.0
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def normalize_repo(raw: str) -> str:
    """将用户输入规整为 `owner/repo`，无效返回空串。"""
    s = (raw or "").strip().strip("/")
    if not s:
        return ""
    m = _GH_URL_RE.match(s)
    if m:
        s = m.group(1)
    if s.endswith(".git"):
        s = s[:-4]
    return s if _REPO_RE.match(s) else ""


def parse_version(tag: str) -> tuple[tuple[int, ...], bool]:
    """解析语义化版本号 `(数字元组, 是否正式版)`。"""
    cleaned = (tag or "").strip().lstrip("vV")
    if not cleaned:
        return ((0,), False)
    core, sep, pre = cleaned.partition("-")
    is_stable = not bool(sep and pre)
    nums: list[int] = []
    for part in core.split("."):
        m = re.match(r"^(\d+)", part.strip())
        nums.append(int(m.group(1)) if m else 0)
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return (tuple(nums) or (0,), is_stable)


def is_newer_version(latest: str, current: str) -> bool:
    """判断 latest 是否严格高于 current。"""
    l_nums, l_stable = parse_version(latest)
    c_nums, c_stable = parse_version(current)
    max_len = max(len(l_nums), len(c_nums))
    l_pad = l_nums + (0,) * (max_len - len(l_nums))
    c_pad = c_nums + (0,) * (max_len - len(c_nums))
    if l_pad != c_pad:
        return l_pad > c_pad
    return l_stable and not c_stable


def _pick_asset_url(assets: Any) -> str:
    if not isinstance(assets, list):
        return ""
    for suffix in (".exe", ".zip", ".7z"):
        for item in assets:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").lower()
            url = str(item.get("browser_download_url") or "")
            if name.endswith(suffix) and url:
                return url
    return ""


def reset_cache() -> None:
    """供测试清理内存缓存。"""
    _cache.clear()


def check_github_release(
    repo: str | None = None,
    *,
    force: bool = False,
    auto: bool = False,
    timeout: float = 4.0,
) -> dict[str, Any]:
    """查询指定 GitHub 仓库的最新 Release。"""
    if auto and not settings_repo.get_bool("update_check_enabled", True):
        return {
            "status": "disabled",
            "current_version": APP_VERSION,
            "has_update": False,
            "message": "已关闭启动自动检查更新",
        }

    raw_repo = (
        repo
        if (repo is not None and repo.strip())
        else (settings_repo.get("update_repo") or settings.github_repo)
    )
    resolved = normalize_repo(raw_repo)
    if not resolved:
        return {
            "status": "unconfigured",
            "current_version": APP_VERSION,
            "repo": "",
            "has_update": False,
            "message": "尚未配置 GitHub 仓库（格式如 owner/repo）",
        }

    now = time.monotonic()
    if not force and resolved in _cache:
        ts, cached = _cache[resolved]
        if now - ts < _CACHE_TTL_SECONDS:
            return dict(cached)

    api_url = f"https://api.github.com/repos/{resolved}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"CampusStudio/{APP_VERSION}",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        msg = "该仓库尚未发布正式 Release" if e.code == 404 else f"GitHub 返回 HTTP {e.code}"
        return {
            "status": "error",
            "current_version": APP_VERSION,
            "repo": resolved,
            "has_update": False,
            "message": msg,
        }
    except Exception as e:
        return {
            "status": "error",
            "current_version": APP_VERSION,
            "repo": resolved,
            "has_update": False,
            "message": f"检查更新失败（{type(e).__name__}）",
        }

    tag = str(payload.get("tag_name") or "").strip()
    release_url = str(payload.get("html_url") or f"https://github.com/{resolved}/releases")
    body = str(payload.get("body") or "").strip()
    if len(body) > 400:
        body = body[:400].rstrip() + "…"

    has_update = bool(tag) and is_newer_version(tag, APP_VERSION)
    result = {
        "status": "ok",
        "current_version": APP_VERSION,
        "latest_version": tag.lstrip("vV") or APP_VERSION,
        "latest_tag": tag,
        "repo": resolved,
        "has_update": has_update,
        "release_name": str(payload.get("name") or tag),
        "release_url": release_url,
        "asset_url": _pick_asset_url(payload.get("assets")),
        "published_at": str(payload.get("published_at") or ""),
        "release_notes": body,
        "message": (
            f"发现新版本 {tag or '新版'}（当前 v{APP_VERSION}）"
            if has_update
            else f"当前已是最新版本 v{APP_VERSION}"
        ),
    }
    _cache[resolved] = (now, dict(result))
    return result
