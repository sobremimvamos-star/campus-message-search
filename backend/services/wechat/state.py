"""微信桥接的状态与路径解析。

为什么单独一层
--------------
`cli.py`（读数据）和 `manager.py`（取密钥、建快照）都要知道"现在该读哪个目录"，
而 manager 又要用 cli 去自检 —— 直接互相 import 会成环。
把"读哪个目录 / 开关状态"抽到这里，两边都只依赖它。

目录语义（三个不要混）
--------------------
    data/wechat/config.json        用户的真实微信库路径（只由初始化写入）
    data/wechat/cli_config.json    当前实际查询用的路径（快照 or 真库）
    data/wechat/snapshot/          可选：真库的副本（含 -wal/-shm）

快照存在的理由：微信在持续写库，直接解密真库偶尔会读到
`database disk image is malformed`。复制一份再查就稳定了。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ...config import settings
from ...repository.settings_repo import settings_repo

SNAPSHOT_DIRNAME = "snapshot"


# ----------------------------------------------------------------------
# 用户开关（存 settings 表，界面里改）
# ----------------------------------------------------------------------
def is_enabled() -> bool:
    return settings_repo.get_bool("wechat_enabled", False)


def set_enabled(value: bool) -> None:
    settings_repo.set("wechat_enabled", "1" if value else "0")


def use_snapshot() -> bool:
    return settings_repo.get_bool("wechat_snapshot", False)


def set_use_snapshot(value: bool) -> None:
    settings_repo.set("wechat_snapshot", "1" if value else "0")


# ----------------------------------------------------------------------
# 磁盘状态
# ----------------------------------------------------------------------
def snapshot_dir() -> Path:
    return settings.wechat_state_dir / SNAPSHOT_DIRNAME


def cli_config_path() -> Path:
    return settings.wechat_state_dir / "cli_config.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def live_db_dir() -> str:
    """用户真实微信库目录（初始化时写入 config.json）。"""
    return str(_read_json(settings.wechat_config_path).get("db_dir") or "")


def snapshot_meta() -> dict[str, Any]:
    return _read_json(snapshot_dir() / "meta.json")


def has_snapshot() -> bool:
    meta = snapshot_meta()
    return bool(meta) and snapshot_dir().is_dir()


def effective_db_dir() -> str:
    """查询时实际用哪个目录：开了快照且快照存在就用快照。"""
    if use_snapshot() and has_snapshot():
        return str(snapshot_dir())
    return live_db_dir()


def write_cli_config() -> str:
    """把"当前该读哪个目录"写成 wechat-cli 能吃的 config.json。

    返回写进去的 db_dir（可能为空字符串，表示还没初始化）。
    """
    db_dir = effective_db_dir()
    settings.wechat_state_dir.mkdir(parents=True, exist_ok=True)
    cli_config_path().write_text(
        json.dumps({"db_dir": db_dir}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return db_dir


# ----------------------------------------------------------------------
# 汇总状态（给 /api/wechat/status 和设置页用）
# ----------------------------------------------------------------------
def describe() -> dict[str, Any]:
    meta = snapshot_meta()
    return {
        "enabled": is_enabled(),
        "initialized": bool(live_db_dir()) and settings.wechat_keys_path.exists(),
        "live_db_dir": live_db_dir(),
        "use_snapshot": use_snapshot(),
        "has_snapshot": has_snapshot(),
        "active_db_dir": effective_db_dir(),
        "snapshot": {
            "path": str(snapshot_dir()),
            "created_at": meta.get("created_at", ""),
            "files": meta.get("files", 0),
            "bytes": meta.get("bytes", 0),
            "source": meta.get("source", ""),
        },
        "keys_file": str(settings.wechat_keys_path),
        "state_dir": str(settings.wechat_state_dir),
        "deps_ok": not _missing_deps(),
    }


def _missing_deps() -> list[str]:
    import importlib

    missing = []
    for name in ("Crypto", "zstandard"):
        try:
            importlib.import_module(name)
        except ImportError:
            missing.append(name)
    return missing


def ensure_dirs() -> None:
    settings.wechat_state_dir.mkdir(parents=True, exist_ok=True)


def remove_snapshot() -> None:
    """删掉快照目录（用户关闭快照或想省空间时）。"""
    target = snapshot_dir()
    if not target.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(target, topdown=False):
        for name in filenames:
            try:
                os.remove(os.path.join(dirpath, name))
            except OSError:
                pass
        for name in dirnames:
            try:
                os.rmdir(os.path.join(dirpath, name))
            except OSError:
                pass
    try:
        target.rmdir()
    except OSError:
        pass
