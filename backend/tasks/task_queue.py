"""AI 任务队列（持久化）。

=====================================================================
为什么必须持久化（见 ADR-007）
=====================================================================

桌面应用随时可能被用户关掉。如果队列在内存里：
    关掉 → 队列消失 → 那些没分析的通知永远停在 pending

这直接违背「信息不遗漏」的核心定位 —— 用户看到的列表里，
一部分有 AI 标签、一部分永远没有，而且没有任何机制能补上。

所以队列存在 SQLite 的 `ai_tasks` 表里，应用重启时自动恢复。

=====================================================================
为什么不用现成的队列库（Celery / RQ）
=====================================================================

那些都需要额外的服务进程（Redis / RabbitMQ）。
本项目是**单机桌面应用**，多一个常驻服务是灾难性的复杂度。
SQLite 表 + 一个 asyncio worker 就够，而且随应用生命周期走。

=====================================================================
退避重试
=====================================================================

失败的任务不立即重试，而是把 `scheduled_at` 推到未来某个时刻。
worker 只取 `scheduled_at <= now` 的任务，所以不会忙等。

    第 1 次失败 → 30 秒后重试
    第 2 次失败 → 2 分钟后重试
    第 3 次失败 → 标记 failed，不再重试

这样网络抖动能自愈，而持续性的问题（如 Key 失效）不会无限空转。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from ..db.database import get_connection, transaction

# 退避重试的间隔（秒），索引对应第几次重试
RETRY_DELAYS = (30, 120, 600)

DEFAULT_MAX_ATTEMPTS = 3


@dataclass(slots=True)
class AITask:
    id: int
    notice_id: int
    task_type: str
    status: str
    attempts: int
    max_attempts: int
    error: str | None = None


class TaskQueue:
    """持久化的 AI 分析任务队列。"""

    # ------------------------------------------------------------------
    # 入队
    # ------------------------------------------------------------------
    def enqueue(self, notice_ids: list[int], task_type: str = "classify") -> int:
        """把通知加入分析队列。已存在未完成任务的会跳过。"""
        if not notice_ids:
            return 0

        now = datetime.now().isoformat(timespec="seconds")
        added = 0

        with transaction() as conn:
            for nid in notice_ids:
                # 已有 pending/running 任务就不重复入队
                exists = conn.execute(
                    "SELECT 1 FROM ai_tasks WHERE notice_id = ? "
                    "AND status IN ('pending','running') LIMIT 1",
                    (nid,),
                ).fetchone()
                if exists:
                    continue

                conn.execute(
                    """
                    INSERT INTO ai_tasks
                        (notice_id, task_type, status, attempts, max_attempts,
                         scheduled_at, created_at, updated_at)
                    VALUES (?, ?, 'pending', 0, ?, ?, ?, ?)
                    """,
                    (nid, task_type, DEFAULT_MAX_ATTEMPTS, now, now, now),
                )
                added += 1

        return added

    def enqueue_pending_notices(self, limit: int = 500, *, all_notices: bool = False) -> int:
        """把还没分析的通知加入队列。

        应用启动时调用 —— 补上上次关闭时来不及处理的通知。

        Args:
            all_notices: 连**已分析过**的也重新排队。
                用途：刚配好大模型 API Key，想让之前用规则引擎分析过的
                通知重新走一遍真模型。没有这个开关的话，
                用户配好 Key 之后会困惑"为什么没变化" ——
                因为 `analyze_notice` 看到 `ai_status='done'` 就跳过了。

        两种情况都排除已在队列里的通知，避免重复排队。
        """
        where = "" if all_notices else "ai_status = 'pending' AND "
        rows = get_connection().execute(
            f"""
            SELECT id FROM notices
             WHERE {where}id NOT IN (SELECT notice_id FROM ai_tasks
                                     WHERE status IN ('pending','running'))
             ORDER BY id DESC
             LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return self.enqueue([r["id"] for r in rows])

    # ------------------------------------------------------------------
    # 取任务
    # ------------------------------------------------------------------
    def claim(self) -> AITask | None:
        """取一个到点的任务并标记为 running。

        返回 None 表示当前没有可做的任务。
        """
        now = datetime.now().isoformat(timespec="seconds")

        with transaction() as conn:
            row = conn.execute(
                """
                SELECT * FROM ai_tasks
                 WHERE status = 'pending' AND scheduled_at <= ?
                 ORDER BY scheduled_at, id
                 LIMIT 1
                """,
                (now,),
            ).fetchone()

            if row is None:
                return None

            conn.execute(
                "UPDATE ai_tasks SET status = 'running', updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )

        return AITask(
            id=row["id"],
            notice_id=row["notice_id"],
            task_type=row["task_type"],
            status="running",
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
        )

    # ------------------------------------------------------------------
    # 完成 / 失败
    # ------------------------------------------------------------------
    def complete(self, task_id: int) -> None:
        with transaction() as conn:
            conn.execute(
                "UPDATE ai_tasks SET status = 'done', updated_at = ? WHERE id = ?",
                (datetime.now().isoformat(timespec="seconds"), task_id),
            )

    def fail(self, task_id: int, error: str, attempts: int, max_attempts: int) -> str:
        """记录失败。返回任务的新状态（pending / failed）。

        未超过重试上限 → 保持 pending，并把 scheduled_at 推到未来。
        超过 → 标记 failed，不再重试。
        """
        attempts += 1
        now = datetime.now()

        if attempts >= max_attempts:
            with transaction() as conn:
                conn.execute(
                    """
                    UPDATE ai_tasks
                       SET status = 'failed', attempts = ?, error = ?, updated_at = ?
                     WHERE id = ?
                    """,
                    (attempts, error[:500], now.isoformat(timespec="seconds"), task_id),
                )
            return "failed"

        delay = RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)]
        scheduled = (now + timedelta(seconds=delay)).isoformat(timespec="seconds")

        with transaction() as conn:
            conn.execute(
                """
                UPDATE ai_tasks
                   SET status = 'pending', attempts = ?, error = ?,
                       scheduled_at = ?, updated_at = ?
                 WHERE id = ?
                """,
                (attempts, error[:500], scheduled,
                 now.isoformat(timespec="seconds"), task_id),
            )
        return "pending"

    # ------------------------------------------------------------------
    # 维护
    # ------------------------------------------------------------------
    def recover_stale(self, older_than_seconds: int = 600) -> int:
        """把卡住的 running 任务放回 pending。

        场景：分析到一半应用被强制关闭，任务永远停在 running。
        """
        cutoff = (
            datetime.now() - timedelta(seconds=older_than_seconds)
        ).isoformat(timespec="seconds")

        with transaction() as conn:
            cur = conn.execute(
                """
                UPDATE ai_tasks
                   SET status = 'pending', scheduled_at = ?, updated_at = ?
                 WHERE status = 'running' AND updated_at < ?
                """,
                (datetime.now().isoformat(timespec="seconds"),
                 datetime.now().isoformat(timespec="seconds"), cutoff),
            )
        return cur.rowcount

    def reset_failed(self) -> int:
        """把失败的任务重新排入队列（用户在界面上点"重试全部"）。"""
        with transaction() as conn:
            cur = conn.execute(
                """
                UPDATE ai_tasks
                   SET status = 'pending', attempts = 0, error = NULL,
                       scheduled_at = ?, updated_at = ?
                 WHERE status = 'failed'
                """,
                (datetime.now().isoformat(timespec="seconds"),
                 datetime.now().isoformat(timespec="seconds")),
            )
        return cur.rowcount

    # ------------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------------
    def stats(self) -> dict[str, int]:
        rows = get_connection().execute(
            "SELECT status, COUNT(*) AS n FROM ai_tasks GROUP BY status"
        ).fetchall()
        out = {"pending": 0, "running": 0, "done": 0, "failed": 0}
        out.update({r["status"]: r["n"] for r in rows})
        out["total"] = sum(
            v for k, v in out.items() if k != "total" and isinstance(v, int)
        )
        return out

    def pending_count(self) -> int:
        return get_connection().execute(
            "SELECT COUNT(*) AS n FROM ai_tasks WHERE status = 'pending'"
        ).fetchone()["n"]


class AIWorker:
    """后台 worker：循环取任务并分析。

    设计成一个可停止的协程，由应用生命周期管理。
    """

    def __init__(
        self,
        *,
        queue: TaskQueue,
        analyze_fn: Callable[[int], tuple[bool, str]],
        idle_sleep: float = 2.0,
        batch_pause: float = 0.3,
    ) -> None:
        """
        Args:
            analyze_fn: 分析函数，接收 notice_id，返回 (是否成功, 错误信息)
            idle_sleep: 没有任务时的轮询间隔
            batch_pause: 连续处理之间的停顿，避免把 CPU 和 API 打满
        """
        self.queue = queue
        self.analyze_fn = analyze_fn
        self.idle_sleep = idle_sleep
        self.batch_pause = batch_pause

        self._running = False
        self._task: asyncio.Task | None = None
        self.processed = 0
        self.failed = 0
        self.last_error = ""

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        while self._running:
            task = self.queue.claim()

            if task is None:
                await asyncio.sleep(self.idle_sleep)
                continue

            try:
                ok, error = self.analyze_fn(task.notice_id)
            except Exception as e:
                ok, error = False, f"{type(e).__name__}: {str(e)[:200]}"

            if ok:
                self.queue.complete(task.id)
                self.processed += 1
            else:
                new_status = self.queue.fail(
                    task.id, error, task.attempts, task.max_attempts
                )
                self.failed += 1
                self.last_error = error
                if new_status == "failed":
                    # 彻底失败：让通知状态也反映出来，避免永远显示"分析中"
                    _mark_notice_ai_failed(task.notice_id, error)

            await asyncio.sleep(self.batch_pause)


def _mark_notice_ai_failed(notice_id: int, error: str) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE notices SET ai_status = 'failed', ai_error = ? WHERE id = ?",
            (error[:500], notice_id),
        )


# 全局单例
task_queue = TaskQueue()
