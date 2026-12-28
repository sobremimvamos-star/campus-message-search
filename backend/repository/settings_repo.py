"""应用设置数据访问层。

设置存在数据库而不是环境变量或配置文件，原因（见 ADR-006）：

    这是给普通学生用的桌面应用，用户不会去配环境变量。
    界面上填完 Key 保存进 settings 表，下次启动自动生效。
    打包成 exe 后，数据库在用户目录下，也不涉及写程序目录的权限问题。

⚠️ 安全说明
    `llm_api_key` 以**明文**存在本地 SQLite 中。
    这符合"纯本地应用、数据不上云"的定位，但界面上应明确告知用户。
    可选的增强是改用 Windows 凭据管理器（keyring），列为后续优化项。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..db.database import get_connection, transaction

# 设置的默认值。数据库里没有记录时用这些。
DEFAULTS: dict[str, str] = {
    # ---- AI ----
    "llm_base_url": "",
    "llm_api_key": "",
    "llm_model": "",
    "llm_timeout": "60",
    "llm_max_retries": "3",
    "llm_max_content_chars": "1500",
    "prompt_version": "v1",
    "ai_enabled": "1",

    # ---- 采集 ----
    "sync_interval_minutes": "120",
    "page_interval_seconds": "2.5",
    "max_pages_per_sync": "3",
    "initial_backfill_pages": "10",

    # ---- 界面 ----
    "theme": "auto",              # auto / light / dark
    "default_sort": "publish_date",
    "page_size": "20",
    "onboarding_done": "0",       # 首次启动使用引导是否已完成

    # ---- 微信消息（可选数据源）----
    # 默认关闭：没初始化前打开只会得到"还没准备好"的报错。
    # 初始化成功时后端会把 wechat_enabled 置为 1。
    "wechat_enabled": "0",
    # 用真库还是用快照查询。快照更稳（微信在持续写库），代价是多占一份空间。
    "wechat_snapshot": "0",
    # 定时批量拉取多个固定群（应用运行期间由 APScheduler 触发）
    "wechat_auto_sync_enabled": "0",
    "wechat_auto_sync_interval_minutes": "60",
    "wechat_watched_groups": "[]",
    "wechat_auto_sync_only_actionable": "1",
    "wechat_auto_sync_auto_assign": "1",

    # ---- 版本更新检查 ----
    "update_repo": "",
    "update_check_enabled": "1",
}

# 这些键的值不应通过接口返回给前端（避免 Key 泄露到日志/截图里）
SECRET_KEYS = {"llm_api_key"}


class SettingsRepository:
    """settings 表的键值读写。"""

    def get(self, key: str, default: str | None = None) -> str:
        row = get_connection().execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        if row is not None and row["value"] is not None:
            return row["value"]
        if default is not None:
            return default
        return DEFAULTS.get(key, "")

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.get(key))
        except (TypeError, ValueError):
            return default

    def get_float(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self.get(key))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key: str, default: bool = False) -> bool:
        raw = self.get(key)
        if raw == "":
            return default
        return raw.lower() in ("1", "true", "yes", "on")

    def all(self, *, redact_secrets: bool = True) -> dict[str, Any]:
        """读取全部设置。

        Args:
            redact_secrets: 为 True 时把 API Key 替换成掩码。
                            接口返回给前端时必须为 True。
        """
        rows = get_connection().execute("SELECT key, value FROM settings").fetchall()
        result: dict[str, Any] = dict(DEFAULTS)
        result.update({r["key"]: r["value"] for r in rows})

        if redact_secrets:
            for key in SECRET_KEYS:
                if result.get(key):
                    result[key] = _mask(result[key])
                    result[f"{key}_set"] = True
                else:
                    result[f"{key}_set"] = False
        return result

    def set(self, key: str, value: Any) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with transaction() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                                               updated_at = excluded.updated_at
                """,
                (key, str(value), now),
            )

    def set_many(self, values: dict[str, Any]) -> int:
        """批量写入。返回写入条数。

        特例：值为空字符串的 llm_api_key **跳过不写** ——
        前端拿到的是掩码，用户没改 Key 时提交上来的就是掩码，
        直接写会把真实 Key 覆盖掉。
        """
        count = 0
        for key, value in values.items():
            if key in SECRET_KEYS and (value == "" or _is_mask(str(value))):
                continue
            if key not in DEFAULTS:
                # 未知键忽略，避免脏数据
                continue
            self.set(key, value)
            count += 1
        return count

    def delete(self, key: str) -> None:
        with transaction() as conn:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    # ------------------------------------------------------------------
    def llm_configured(self) -> bool:
        return bool(
            self.get("llm_base_url") and self.get("llm_api_key") and self.get("llm_model")
        )

    def llm_summary(self) -> dict[str, Any]:
        """给界面用的 LLM 配置摘要（不含明文 Key）。"""
        return {
            "configured": self.llm_configured(),
            "base_url": self.get("llm_base_url"),
            "model": self.get("llm_model"),
            "api_key_set": bool(self.get("llm_api_key")),
            "api_key_masked": _mask(self.get("llm_api_key")),
            "prompt_version": self.get("prompt_version"),
            "ai_enabled": self.get_bool("ai_enabled", True),
        }


def _mask(secret: str) -> str:
    """把密钥变成掩码，只保留首尾便于用户辨认是不是自己那把。"""
    if not secret:
        return ""
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}{'*' * 8}{secret[-4:]}"


def _is_mask(value: str) -> bool:
    """判断是否是掩码（用户没改 Key 时前端会回传掩码）。"""
    return "*" * 4 in value


settings_repo = SettingsRepository()
