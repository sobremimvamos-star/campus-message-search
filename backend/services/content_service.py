"""正文抓取服务。

=====================================================================
为什么单独做一个服务（而不是塞进 sync_service）
=====================================================================

列表页同步和正文抓取是**两种节奏完全不同的任务**：

    列表同步：1~3 次请求，秒级完成，频率高（每 2 小时）
    正文抓取：20~100 次请求，分钟级完成，频率低（按需触发）

混在一起会让同步变得很慢（用户点"立即同步"要等几分钟）。
分开之后：
    · 同步照旧秒级完成，列表立刻可见（"先显示后增强"原则）
    · 正文在后台慢慢抓，抓完再触发 AI 分析

=====================================================================
⚠️ 速率控制是本模块的第一要务
=====================================================================

每页 20 条通知 = 20 次详情页请求。实测中短时间多次请求会触发
Sangine WAF 风控（我的 IP 就被标记过，见 HANDOFF 坑 #8）。

因此：
    · 每次请求之间强制间隔（默认 2.5 秒）
    · 单次运行有**预算上限**（默认 40 条），抓完就停
    · 失败超过 N 次的通知不再重试（避免反复撞同一个坏链接）
    · 认证失效 / 被 WAF 拦 → 立即停止整个批次（不要继续撞）

宁可慢，也不能被站点封禁 —— 封了之后用户什么都拿不到。
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..config import settings
from ..collector.fetchers.playwright_fetcher import browser_fetcher
from ..collector.parsers.boda_cms import BodaCMSParser, parser_for_config
from ..collector.types import DetailResult
from ..repository.notice_repo import notice_repo
from ..repository.settings_repo import settings_repo
from ..repository.source_repo import source_repo
from ..tasks.task_queue import task_queue
from .background import log_task_failure

# 单次运行最多抓多少条正文。
# 为什么要上限：一次抓 500 条正文要 20 分钟，期间用户可能关掉软件，
# 而且长时间的连续请求更容易触发风控。分成多次小批量更安全。
DEFAULT_BUDGET = 40

# 正文抓取失败多少次后放弃
MAX_CONTENT_ATTEMPTS = 3


@dataclass
class ContentProgress:
    """正文抓取进度，供前端展示。"""

    running: bool = False
    total: int = 0            # 本批次计划抓多少
    done: int = 0             # 已完成
    ok: int = 0
    failed: int = 0
    current_title: str = ""
    message: str = ""
    started_at: str = ""
    finished_at: str = ""
    stopped_reason: str = ""  # 提前停止的原因（认证失效/被拦截等）

    def to_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "total": self.total,
            "done": self.done,
            "ok": self.ok,
            "failed": self.failed,
            "current_title": self.current_title,
            "message": self.message,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "stopped_reason": self.stopped_reason,
            "percent": round(self.done / self.total * 100) if self.total else 0,
        }


@dataclass
class ContentResult:
    """单条正文抓取结果。"""

    notice_id: int
    success: bool
    chars: int = 0
    attachments: int = 0
    message: str = ""


class ContentService:
    """正文抓取编排。"""

    def __init__(self, fetcher=None) -> None:
        self._fetcher_override = fetcher
        self._progress = ContentProgress()
        self._task: asyncio.Task | None = None
        self._lock: asyncio.Lock | None = None
        self._cancelled = False

    @property
    def fetcher(self):
        return self._fetcher_override or browser_fetcher

    @property
    def progress(self) -> ContentProgress:
        return self._progress

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    # ==================================================================
    # 对外入口
    # ==================================================================
    def start_background(self, *, budget: int | None = None) -> bool:
        """后台启动正文抓取（接口用，立即返回）。"""
        if self._task is not None and not self._task.done():
            return False
        self._cancelled = False
        self._task = asyncio.create_task(self.fetch_pending(budget=budget))
        log_task_failure(self._task, "正文抓取")
        return True

    def cancel(self) -> bool:
        """请求停止。当前这一条抓完后就会退出。"""
        if self._task is None or self._task.done():
            return False
        self._cancelled = True
        return True

    async def fetch_pending(self, *, budget: int | None = None) -> dict[str, Any]:
        """抓取还没正文的通知。"""
        lock = self._get_lock()
        if lock.locked():
            return {
                "status": "busy",
                "message": "已有正文抓取任务在运行",
                "progress": self._progress.to_dict(),
            }

        async with lock:
            # ⚠️ try/finally 不是可有可无的。
            #
            # 这是**后台 asyncio 任务**：未捕获的异常不会弹到界面上，
            # 只会被 asyncio 记一条 "Task exception was never retrieved"。
            # 而 _fetch_pending_locked 中途抛异常时，
            # `self._progress.running` 会**永远停在 True** ——
            #
            #   · 顶栏永久显示"抓正文 12/40"，进度条再也不动
            #   · 前端 contentRunning 恒为真 → 轮询一直卡在 4 秒
            #   · 用户以为程序卡死了，但没有任何错误提示
            #
            # 调度器早就为同类问题加过保护（见 test_tick_swallows_exceptions：
            # "未捕获的异常会导致该任务后续不再执行"）。这里漏了，补上。
            try:
                return await self._fetch_pending_locked(budget=budget)
            except Exception as e:  # noqa: BLE001 - 后台任务绝不能带着脏状态退出
                self._progress.running = False
                self._progress.finished_at = datetime.now().isoformat(timespec="seconds")
                self._progress.current_title = ""
                self._progress.stopped_reason = "error"
                self._progress.message = f"{type(e).__name__}: {str(e)[:150]}"
                return {
                    "status": "error",
                    "message": self._progress.message,
                    "progress": self._progress.to_dict(),
                }

    async def fetch_one(self, notice_id: int) -> ContentResult:
        """抓取单条通知的正文（用户点"重新抓取正文"时用）。"""
        row = notice_repo.get(notice_id)
        if row is None:
            return ContentResult(notice_id, False, message="通知不存在")
        if not row.get("url"):
            return ContentResult(notice_id, False, message="该通知没有详情页链接")

        try:
            await self.fetcher.start()
        except Exception as e:
            return ContentResult(notice_id, False, message=f"浏览器启动失败：{e}")

        return await self._fetch_detail(row)

    # ==================================================================
    # 内部实现
    # ==================================================================
    async def _fetch_pending_locked(self, *, budget: int | None = None) -> dict[str, Any]:
        budget = budget or DEFAULT_BUDGET

        # 确保浏览器可用
        try:
            await self.fetcher.start()
        except Exception as e:
            return {
                "status": "error",
                "message": f"浏览器启动失败：{e}",
                "progress": self._progress.to_dict(),
            }

        # 认证失效时不要逐条去撞墙
        if self.fetcher.auth_state == "login_required":
            self._progress = ContentProgress(
                running=False,
                message="需要登录后才能抓取正文",
                stopped_reason="login_required",
            )
            return {
                "status": "login_required",
                "message": "登录状态已失效，请先登录校园统一身份认证",
                "progress": self._progress.to_dict(),
            }

        targets = notice_repo.list_without_content(
            limit=budget, max_attempts=MAX_CONTENT_ATTEMPTS
        )

        if not targets:
            self._progress = ContentProgress(
                running=False, message="没有待抓取正文的通知"
            )
            return {
                "status": "ok",
                "message": "没有待抓取正文的通知",
                "progress": self._progress.to_dict(),
                "results": [],
            }

        self._progress = ContentProgress(
            running=True,
            total=len(targets),
            started_at=datetime.now().isoformat(timespec="seconds"),
            message=f"准备抓取 {len(targets)} 条正文",
        )

        results: list[ContentResult] = []
        # 页间间隔：这是速率控制的关键，不可省略。
        # 以数据库设置为准 —— 用户在界面里调过的值必须生效，
        # 环境变量只是默认值。
        gap = float(
            settings_repo.get("page_interval_seconds") or settings.page_interval_seconds
        )

        for i, row in enumerate(targets):
            if self._cancelled:
                self._progress.stopped_reason = "cancelled"
                break

            # 第一条不等，之后每条都等
            if i > 0:
                await asyncio.sleep(gap)

            self._progress.current_title = (row.get("title") or "")[:50]

            result = await self._fetch_detail(row)
            results.append(result)

            self._progress.done += 1
            if result.success:
                self._progress.ok += 1
            else:
                self._progress.failed += 1

            # ---- 遇到认证/拦截立即停止整批 ----
            # 继续抓只会加剧风控，而且注定全部失败
            if result.message in ("login_required", "waf_blocked"):
                self._progress.stopped_reason = result.message
                break

        self._progress.running = False
        self._progress.finished_at = datetime.now().isoformat(timespec="seconds")
        self._progress.current_title = ""

        if not self._progress.stopped_reason:
            self._progress.message = (
                f"完成：成功 {self._progress.ok} 条，失败 {self._progress.failed} 条"
            )

        # 新抓到正文的通知，排队做 AI 分析
        ok_ids = [r.notice_id for r in results if r.success]
        queued = task_queue.enqueue(ok_ids) if ok_ids else 0

        return {
            "status": "ok",
            "message": self._progress.message,
            "queued_for_ai": queued,
            "results": [
                {
                    "notice_id": r.notice_id,
                    "success": r.success,
                    "chars": r.chars,
                    "attachments": r.attachments,
                    "message": r.message,
                }
                for r in results
            ],
            "progress": self._progress.to_dict(),
        }

    async def _fetch_detail(
        self, row: dict[str, Any], *, parser: BodaCMSParser | None = None
    ) -> ContentResult:
        """抓取并保存单条通知的正文。"""
        notice_id = int(row["id"])
        url = row.get("url") or ""
        if parser is None:
            source = source_repo.get(int(row.get("source_id") or 0))
            parser = parser_for_config(source.config if source else None)

        fetch = await self.fetcher.fetch(url)

        if fetch.status == "login_required":
            return ContentResult(notice_id, False, message="login_required")

        if fetch.status == "waf_blocked":
            return ContentResult(notice_id, False, message="waf_blocked")

        if not fetch.ok or not fetch.html:
            attempts = notice_repo.record_content_failure(notice_id, fetch.message)
            self._maybe_degrade_to_title_only(notice_id, attempts)
            return ContentResult(
                notice_id, False, message=fetch.message or "抓取失败"
            )

        detail: DetailResult = parser.parse_detail(fetch.html, url)

        if detail.is_empty:
            # 页面拿到了但没有正文 —— 可能是纯图片通知，或结构变了
            attempts = notice_repo.record_content_failure(notice_id, "未解析到正文内容")
            self._maybe_degrade_to_title_only(notice_id, attempts)
            return ContentResult(notice_id, False, message="未解析到正文内容")

        attachments = [
            {"name": a.name, "url": a.url} for a in detail.attachments
        ]

        notice_repo.save_content(
            notice_id,
            detail.content_html,
            detail.content_text,
            attachments=attachments,
        )

        return ContentResult(
            notice_id,
            True,
            chars=len(detail.content_text),
            attachments=len(attachments),
            message="ok",
        )

    @staticmethod
    def _maybe_degrade_to_title_only(notice_id: int, attempts: int) -> None:
        """正文彻底抓不到时，仍基于标题做一次分析。

        为什么需要：没有正文的分析质量很差，但**比没有好** ——
        用户至少能看到分类和"这条大概是讲什么的"。
        如果一直不分析，这条通知就永远没有标签，看起来像坏了。

        只在失败次数达上限时触发，避免过早放弃（正文可能只是暂时抓不到）。
        """
        if attempts < MAX_CONTENT_ATTEMPTS:
            return

        row = notice_repo.get(notice_id)
        if row is None or row.get("ai_status") == "done":
            return

        # 标记为"跳过正文"，让 AI 用标题分析
        from ..db.database import transaction

        with transaction() as conn:
            conn.execute(
                "UPDATE notices SET ai_error = ? WHERE id = ?",
                ("正文抓取失败，仅基于标题分析", notice_id),
            )

        task_queue.enqueue([notice_id])

    # ==================================================================
    # 统计
    # ==================================================================
    def status(self) -> dict[str, Any]:
        return {
            "progress": self._progress.to_dict(),
            "stats": notice_repo.content_stats(),
            "budget": DEFAULT_BUDGET,
            "interval_seconds": float(
                settings_repo.get("page_interval_seconds")
                or settings.page_interval_seconds
            ),
            "max_attempts": MAX_CONTENT_ATTEMPTS,
        }


# 全局单例
content_service = ContentService()
