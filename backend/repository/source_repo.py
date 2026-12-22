"""信息源数据访问层。

信息源（Source）是本项目的核心抽象：每个被抓取的站点是一条配置记录，
采集层按配置工作，新增站点不需要改代码（见 DESIGN.md 5.1）。

健康状态字段是本模块的重点 —— 它支撑「源健康看板」，
让"抓不到"永远不是静默的。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from ..db.database import get_connection, transaction


class HealthStatus(str, Enum):
    """源健康状态。

    区分 LOGIN_REQUIRED / WAF_BLOCKED 与普通 FAILED 是本项目的设计要点：
    前者需要用户操作（去登录）或等待，后者才是真正的故障。
    混为一谈会让用户看到"抓取失败"却不知道该做什么。
    """

    UNKNOWN = "unknown"                # 从未同步
    HEALTHY = "healthy"                # 正常
    DEGRADED = "degraded"              # 重试中
    FAILED = "failed"                  # 连续失败，需关注
    PARSE_SUSPECT = "parse_suspect"    # 页面能打开但解析到 0 条 → 可能改版
    LOGIN_REQUIRED = "login_required"  # 登录失效，需重新登录
    WAF_BLOCKED = "waf_blocked"        # 被安全策略拦截

    @property
    def needs_user_action(self) -> bool:
        """是否需要用户做点什么（用于看板排序：需要操作的排前面）。"""
        return self in (HealthStatus.LOGIN_REQUIRED, HealthStatus.PARSE_SUSPECT)

    @property
    def is_ok(self) -> bool:
        return self is HealthStatus.HEALTHY


# 用户可见的中文说明（前端直接展示，不暴露技术细节）
HEALTH_TEXT: dict[HealthStatus, str] = {
    HealthStatus.UNKNOWN: "尚未同步",
    HealthStatus.HEALTHY: "运行正常",
    HealthStatus.DEGRADED: "正在重试",
    HealthStatus.FAILED: "同步失败",
    HealthStatus.PARSE_SUSPECT: "页面结构可能已变，需要检查规则",
    HealthStatus.LOGIN_REQUIRED: "登录状态已失效，需要重新登录",
    HealthStatus.WAF_BLOCKED: "访问被安全策略拦截，将降低频率重试",
}


@dataclass(slots=True)
class Source:
    id: int
    name: str
    url: str
    fetcher: str
    parser: str
    enabled: bool
    requires_login: bool
    sync_interval: int
    page_interval: float
    config: dict[str, Any]
    health_status: HealthStatus
    health_detail: str | None
    consecutive_failures: int
    last_sync_at: str | None
    last_success_at: str | None
    last_error: str | None

    @property
    def health_text(self) -> str:
        return HEALTH_TEXT.get(self.health_status, "未知状态")

    @property
    def base_url(self) -> str:
        """用于把相对链接转成绝对链接。"""
        return self.config.get("base_url") or self.url


def _row_to_source(row: sqlite3.Row) -> Source:
    try:
        config = json.loads(row["config"]) if row["config"] else {}
    except (json.JSONDecodeError, TypeError):
        config = {}
    try:
        status = HealthStatus(row["health_status"])
    except ValueError:
        status = HealthStatus.UNKNOWN

    return Source(
        id=row["id"],
        name=row["name"],
        url=row["url"],
        fetcher=row["fetcher"],
        parser=row["parser"],
        enabled=bool(row["enabled"]),
        requires_login=bool(row["requires_login"]),
        sync_interval=row["sync_interval"],
        page_interval=row["page_interval"],
        config=config,
        health_status=status,
        health_detail=row["health_detail"],
        consecutive_failures=row["consecutive_failures"],
        last_sync_at=row["last_sync_at"],
        last_success_at=row["last_success_at"],
        last_error=row["last_error"],
    )


class SourceRepository:
    """信息源表的数据访问。"""

    def list_all(self, *, enabled_only: bool = False) -> list[Source]:
        sql = "SELECT * FROM sources"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id"
        rows = get_connection().execute(sql).fetchall()
        return [_row_to_source(r) for r in rows]

    def get(self, source_id: int) -> Source | None:
        row = get_connection().execute(
            "SELECT * FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
        return _row_to_source(row) if row else None

    def get_by_url(self, url: str) -> Source | None:
        row = get_connection().execute(
            "SELECT * FROM sources WHERE url = ?", (url,)
        ).fetchone()
        return _row_to_source(row) if row else None

    # ------------------------------------------------------------------
    # 健康状态
    # ------------------------------------------------------------------
    def set_health(
        self,
        source_id: int,
        status: HealthStatus,
        detail: str | None = None,
        *,
        reset_failures: bool = False,
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        sets = ["health_status = ?", "health_detail = ?", "updated_at = ?"]
        params: list[Any] = [status.value, detail, now]

        if reset_failures or status is HealthStatus.HEALTHY:
            sets.append("consecutive_failures = 0")
        if status is HealthStatus.HEALTHY:
            sets.append("last_success_at = ?")
            params.append(now)

        params.append(source_id)
        with transaction() as conn:
            conn.execute(
                f"UPDATE sources SET {', '.join(sets)} WHERE id = ?", params
            )

    def record_sync_start(self, source_id: int) -> None:
        with transaction() as conn:
            conn.execute(
                "UPDATE sources SET last_sync_at = ?, updated_at = ? WHERE id = ?",
                (
                    datetime.now().isoformat(timespec="seconds"),
                    datetime.now().isoformat(timespec="seconds"),
                    source_id,
                ),
            )

    def record_failure(self, source_id: int, error: str) -> int:
        """记录一次失败并累加计数，返回累计失败次数。"""
        with transaction() as conn:
            conn.execute(
                """
                UPDATE sources
                   SET consecutive_failures = consecutive_failures + 1,
                       last_error = ?, updated_at = ?
                 WHERE id = ?
                """,
                (
                    error[:500],
                    datetime.now().isoformat(timespec="seconds"),
                    source_id,
                ),
            )
            row = conn.execute(
                "SELECT consecutive_failures FROM sources WHERE id = ?", (source_id,)
            ).fetchone()
        return row["consecutive_failures"] if row else 0

    # ------------------------------------------------------------------
    # 健康日志
    # ------------------------------------------------------------------
    def log_health(
        self,
        source_id: int,
        event: str,
        *,
        status: str | None = None,
        message: str | None = None,
        item_count: int = 0,
        new_count: int = 0,
        duration_ms: int | None = None,
    ) -> None:
        with transaction() as conn:
            conn.execute(
                """
                INSERT INTO health_log
                    (source_id, event, status, message, item_count, new_count, duration_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (source_id, event, status, message, item_count, new_count, duration_ms),
            )

    def recent_logs(self, source_id: int, limit: int = 20) -> list[dict[str, Any]]:
        rows = get_connection().execute(
            "SELECT * FROM health_log WHERE source_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (source_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # 看板汇总
    # ------------------------------------------------------------------
    def dashboard(self) -> dict[str, Any]:
        """给「源健康看板」用的汇总数据。"""
        sources = self.list_all()

        # 需要用户操作的排最前，其次是有问题的，最后是正常的
        def sort_key(s: Source) -> tuple[int, int]:
            if s.health_status.needs_user_action:
                return (0, s.id)
            if not s.health_status.is_ok:
                return (1, s.id)
            return (2, s.id)

        sources.sort(key=sort_key)

        return {
            "total": len(sources),
            "healthy": sum(1 for s in sources if s.health_status.is_ok),
            "needs_attention": sum(
                1 for s in sources if not s.health_status.is_ok
            ),
            "needs_user_action": sum(
                1 for s in sources if s.health_status.needs_user_action
            ),
            "sources": [
                {
                    "id": s.id,
                    "name": s.name,
                    "url": s.url,
                    "enabled": s.enabled,
                    "requires_login": s.requires_login,
                    "health_status": s.health_status.value,
                    "health_text": s.health_text,
                    "health_detail": s.health_detail,
                    "consecutive_failures": s.consecutive_failures,
                    "last_sync_at": s.last_sync_at,
                    "last_success_at": s.last_success_at,
                    "last_error": s.last_error,
                    "needs_user_action": s.health_status.needs_user_action,
                }
                for s in sources
            ],
        }

    # ------------------------------------------------------------------
    # 增删改
    # ------------------------------------------------------------------
    def create(
        self,
        *,
        name: str,
        url: str,
        fetcher: str = "playwright",
        parser: str = "boda_cms",
        requires_login: bool = False,
        sync_interval: int = 120,
        page_interval: float = 2.5,
        config: dict[str, Any] | None = None,
    ) -> int:
        with transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO sources
                    (name, url, fetcher, parser, requires_login,
                     sync_interval, page_interval, config)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    url,
                    fetcher,
                    parser,
                    1 if requires_login else 0,
                    sync_interval,
                    page_interval,
                    json.dumps(config or {}, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def update(self, source_id: int, **fields: Any) -> bool:
        if not fields:
            return False

        allowed = {
            "name", "url", "fetcher", "parser", "enabled",
            "requires_login", "sync_interval", "page_interval", "config",
        }
        sets, params = [], []
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "config" and isinstance(v, dict):
                v = json.dumps(v, ensure_ascii=False)
            if k in ("enabled", "requires_login"):
                v = 1 if v else 0
            sets.append(f"{k} = ?")
            params.append(v)

        if not sets:
            return False

        sets.append("updated_at = ?")
        params.append(datetime.now().isoformat(timespec="seconds"))
        params.append(source_id)

        with transaction() as conn:
            cur = conn.execute(
                f"UPDATE sources SET {', '.join(sets)} WHERE id = ?", params
            )
        return cur.rowcount > 0

    def delete(self, source_id: int) -> bool:
        with transaction() as conn:
            cur = conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        return cur.rowcount > 0


source_repo = SourceRepository()
