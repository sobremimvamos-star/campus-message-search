"""同步服务：编排一次完整的抓取流程。

职责：
    遍历启用的信息源 → 获取页面 → 解析 → 去重入库 → 更新健康状态

=====================================================================
增量同步：为什么日常只需 1 次请求
=====================================================================

列表页按时间倒序（新的在前）。因此只要某一页里出现了"库里已有"的记录，
说明后面的都是旧的，**可以立即停止翻页**。

    第 1 页：[新, 新, 新, 已知, 已知, ...]
                        ↑
                   发现已知记录 → 处理完本页的新记录后停止

首次建库（库为空）时没有"已知记录"可参照，此时按配置回填若干页
（默认 10 页 = 200 条），之后转入增量模式。

=====================================================================
健康状态的推进规则（见 DESIGN.md 5.4）
=====================================================================

    抓取成功且有数据          → HEALTHY
    抓取成功但解析到 0 条     → PARSE_SUSPECT（页面可能改版）
    被重定向到认证门户        → LOGIN_REQUIRED（用户需登录，不计入失败重试）
    被 WAF 拦截               → WAF_BLOCKED（用户无需操作，降频等待）
    网络/超时错误             → 重试；连续失败 N 次后 FAILED

关键设计：**LOGIN_REQUIRED 不消耗重试次数**。
盲目重试只会加剧 WAF 风控，还会让用户误以为是网络问题。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..config import settings
from ..repository.notice_repo import notice_repo
from ..repository.settings_repo import settings_repo
from ..repository.source_repo import HealthStatus, Source, source_repo
from ..collector.fetchers.playwright_fetcher import browser_fetcher
from ..collector.parsers.boda_cms import build_parser
from ..collector.types import FetchResult, PageKind, ParseResult
from .background import log_task_failure

# 连续失败多少次后标记为 FAILED
MAX_CONSECUTIVE_FAILURES = 3

# 瞬时错误的重试间隔（秒）。
# 注意：这里是"进程内短重试"，用于处理网络抖动。
# 更长周期的退避由调度器的下一个同步周期承担——
# 在进程内 sleep 15 分钟会长时间占住同步任务，不如交给调度器。
TRANSIENT_RETRY_DELAYS = (2.0, 5.0)


@dataclass
class SyncProgress:
    """同步进度快照，供前端展示。"""

    running: bool = False
    total_sources: int = 0
    done_sources: int = 0
    current_source: str = ""
    current_page: int = 0
    max_pages: int = 0
    fetched: int = 0
    inserted: int = 0
    message: str = ""
    started_at: str = ""
    finished_at: str = ""
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "total_sources": self.total_sources,
            "done_sources": self.done_sources,
            "current_source": self.current_source,
            "current_page": self.current_page,
            "max_pages": self.max_pages,
            "fetched": self.fetched,
            "inserted": self.inserted,
            "message": self.message,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "errors": self.errors[-10:],
        }


@dataclass
class SourceSyncResult:
    """单个源的同步结果。"""

    source_id: int
    source_name: str
    status: str                       # ok / login_required / waf_blocked / error / skipped
    fetched: int = 0                  # 抓到的条目数
    inserted: int = 0                 # 其中新增的
    duplicates: int = 0
    pages_fetched: int = 0
    queued_for_ai: int = 0            # 新入队等待 AI 分析的条数
    duration_ms: int = 0
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_name": self.source_name,
            "status": self.status,
            "fetched": self.fetched,
            "inserted": self.inserted,
            "duplicates": self.duplicates,
            "pages_fetched": self.pages_fetched,
            "queued_for_ai": self.queued_for_ai,
            "duration_ms": self.duration_ms,
            "message": self.message,
        }


class SyncService:
    """同步编排。"""

    def __init__(self, fetcher=None) -> None:
        # 允许注入 fetcher：单元测试用假实现，生产用常驻浏览器实例
        self._fetcher = fetcher
        self._progress = SyncProgress()
        self._task: asyncio.Task | None = None
        self._lock: asyncio.Lock | None = None

    @property
    def fetcher(self):
        return self._fetcher if self._fetcher is not None else browser_fetcher

    @property
    def progress(self) -> SyncProgress:
        return self._progress

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    # ==================================================================
    # 对外入口
    # ==================================================================
    async def sync_all(self, *, max_pages: int | None = None) -> dict[str, Any]:
        """同步全部启用的源。同一时刻只允许一次同步。"""
        lock = self._get_lock()
        if lock.locked():
            return {
                "status": "busy",
                "message": "已有同步任务正在运行",
                "progress": self._progress.to_dict(),
            }

        async with lock:
            # ⚠️ try/finally 是兜底，不是可有可无的。
            #
            # `_sync_all_locked` 有 4 个出口，每个都各自设了
            # `running = False`。但只要有**任何**一条路径漏掉
            # （抛异常、将来新增了 return、或者异常发生在设置之前），
            # `progress.running` 就会**永远停在 True**：
            #
            #   · 顶栏永久显示"同步中 3/6"
            #   · 前端 syncRunning 恒为真 → 轮询一直卡在 4 秒
            #   · 用户以为同步卡死了，而且没有任何错误提示
            #
            # 用 finally 把"退出时一定是 False"变成无条件成立的保证，
            # 就不需要每次加分支时都记得手动设一遍。
            # 内容服务（content_service.fetch_pending）有同样的问题，一并修了。
            try:
                return await self._sync_all_locked(max_pages=max_pages)
            finally:
                self._progress.running = False

    def start_background(self, *, max_pages: int | None = None) -> bool:
        """后台启动同步（接口用，立即返回）。

        Returns:
            True 表示已启动；False 表示已有任务在跑
        """
        if self._task is not None and not self._task.done():
            return False
        self._task = asyncio.create_task(self.sync_all(max_pages=max_pages))
        log_task_failure(self._task, "同步")
        return True

    async def sync_one(
        self, source_id: int, *, max_pages: int | None = None
    ) -> SourceSyncResult:
        """同步单个源。

        max_pages 用于覆盖默认页数预算（接口的"只抓 N 页"、以及测试）。
        """
        source = source_repo.get(source_id)
        if source is None:
            return SourceSyncResult(
                source_id=source_id, source_name="?", status="error",
                message="信息源不存在",
            )

        await self.fetcher.start()
        self._progress = SyncProgress(
            running=True,
            total_sources=1,
            started_at=datetime.now().isoformat(timespec="seconds"),
        )
        try:
            return await self._sync_source(source, max_pages=max_pages)
        finally:
            self._progress.running = False
            self._progress.finished_at = datetime.now().isoformat(timespec="seconds")

    async def backfill_source(
        self, source_id: int, *, max_pages: int = 3
    ) -> dict[str, Any]:
        """按持久化页游标受控回填历史页，强制遵守站点间隔。"""
        lock = self._get_lock()
        if lock.locked():
            return {"status": "busy", "message": "已有同步任务正在运行"}

        source = source_repo.get(source_id)
        if source is None:
            return {"status": "not_found", "message": "信息源不存在"}
        if not source.enabled:
            return {"status": "disabled", "message": "信息源未启用"}

        max_pages = min(max(int(max_pages), 1), 3)
        minimum_gap = max(60, source.sync_interval)
        config = dict(source.config)
        last_runs = [
            value
            for value in (config.get("backfill_last_at"), source.last_sync_at)
            if value
        ]
        if last_runs:
            try:
                last_run = max(datetime.fromisoformat(value) for value in last_runs)
                elapsed = datetime.now() - last_run
            except (TypeError, ValueError):
                elapsed = timedelta(minutes=minimum_gap)
            remaining = timedelta(minutes=minimum_gap) - elapsed
            if remaining.total_seconds() > 0:
                return {
                    "status": "rate_limited",
                    "message": f"历史回填需至少间隔 {minimum_gap} 分钟",
                    "retry_after_seconds": int(remaining.total_seconds()),
                    "next_page": int(config.get("backfill_next_page", 4)),
                }

        start_page = max(4, int(config.get("backfill_next_page", 4)))
        config["backfill_last_at"] = datetime.now().isoformat(timespec="seconds")
        source_repo.update(source.id, config=config)
        source.config = config

        async with lock:
            self._progress = SyncProgress(
                running=True,
                total_sources=1,
                current_source=source.name,
                current_page=start_page,
                max_pages=max_pages,
                started_at=datetime.now().isoformat(timespec="seconds"),
                message=f"历史回填从第 {start_page} 页开始",
            )
            try:
                await self.fetcher.start()
                result = await self._sync_source(
                    source,
                    max_pages=max_pages,
                    start_page=start_page,
                    stop_on_duplicate=False,
                    enforce_page_interval=True,
                )
                updated = source_repo.get(source.id)
                next_page = (
                    int(updated.config.get("backfill_next_page", start_page))
                    if updated
                    else start_page
                )
                return {
                    "status": result.status,
                    "message": result.message,
                    "next_page": next_page,
                    "result": result.to_dict(),
                    "progress": self._progress.to_dict(),
                }
            finally:
                self._progress.running = False
                self._progress.finished_at = datetime.now().isoformat(timespec="seconds")

    # ==================================================================
    # 内部实现
    # ==================================================================
    async def _sync_all_locked(self, *, max_pages: int | None = None) -> dict[str, Any]:
        sources = source_repo.list_all(enabled_only=True)

        self._progress = SyncProgress(
            running=True,
            total_sources=len(sources),
            started_at=datetime.now().isoformat(timespec="seconds"),
            message="准备同步",
        )

        results: list[SourceSyncResult] = []

        # 确保浏览器已启动（可能尚未登录）
        try:
            await self.fetcher.start()
        except Exception as e:
            self._progress.running = False
            self._progress.message = f"浏览器启动失败：{e}"
            return {
                "status": "error",
                "message": str(e),
                "results": [],
                "progress": self._progress.to_dict(),
            }

        # 认证无效时不必逐个源去撞墙——统一标记并直接返回
        if self.fetcher.auth_state == "login_required":
            for s in sources:
                source_repo.set_health(
                    s.id, HealthStatus.LOGIN_REQUIRED, "登录状态已失效，需要重新登录"
                )
            self._progress.running = False
            self._progress.message = "需要登录后才能同步"
            return {
                "status": "login_required",
                "message": "登录状态已失效，请先登录校园统一身份认证",
                "results": [],
                "progress": self._progress.to_dict(),
            }

        for source in sources:
            self._progress.current_source = source.name
            self._progress.current_page = 0
            result = await self._sync_source(source, max_pages=max_pages)
            results.append(result)
            self._progress.done_sources += 1

            if result.status == "login_required":
                self._progress.message = "登录已失效，停止本次同步"
                break

        self._progress.running = False
        self._progress.finished_at = datetime.now().isoformat(timespec="seconds")
        self._progress.message = (
            f"完成：新增 {sum(r.inserted for r in results)} 条，"
            f"共抓取 {sum(r.fetched for r in results)} 条"
        )

        return {
            "status": "ok",
            "results": [r.to_dict() for r in results],
            "progress": self._progress.to_dict(),
        }

    async def _sync_source(
        self,
        source: Source,
        *,
        max_pages: int | None = None,
        start_page: int = 1,
        stop_on_duplicate: bool = True,
        enforce_page_interval: bool = False,
    ) -> SourceSyncResult:
        """同步单个信息源。"""
        started = time.time()
        source_repo.record_sync_start(source.id)
        source_repo.log_health(source.id, "sync_start")

        # 按信息源配置构造解析器 —— 可视化选择器把点选结果存在
        # source.config["selectors"] 里，这里必须读，
        # 否则界面上配好了、实际抓取还在用默认选择器（等于没配）。
        parser = build_parser(source.config)
        new_id_list: list[int] = []      # 本次新入库的通知，供后续抓正文

        result = SourceSyncResult(
            source_id=source.id, source_name=source.name, status="ok"
        )

        # ---- 页数预算 ----
        # 优先级：显式指定 > 首次建库回填 > 常规增量
        #
        # ⚠️ 不要把 max_pages 提前赋默认值（`max_pages or settings.xxx`）——
        # 那样它永不为 None，"首次回填"分支就永远走不到，成了死代码。
        first_run = notice_repo.count(source.id) == 0
        if max_pages is not None:
            page_budget = max_pages
        elif first_run:
            # 首次建库：多回填几页（默认 10 页 = 200 条），
            # 让用户一打开就有内容可看，而不是只有 60 条
            page_budget = source.config.get(
                "initial_backfill_pages", settings.initial_backfill_pages
            )
        else:
            # 日常增量：通常 1 页就够 ——
            # 列表按时间倒序，第 1 页出现已知记录就停止翻页。
            # 以数据库设置为准（界面里调过的值要生效）。
            page_budget = int(
                settings_repo.get("max_pages_per_sync") or settings.max_pages_per_sync
            )

        known = notice_repo.recent_fingerprints(source.id, limit=page_budget * 20 + 20)

        try:
            for page_no in range(start_page, start_page + page_budget):
                self._progress.current_page = page_no
                self._progress.max_pages = page_budget

                # 页间间隔：避免触发 WAF 风控（设计红线）
                if page_no > 1:
                    gap = (
                        max(source.page_interval, 2.5)
                        if enforce_page_interval
                        else source.page_interval
                    )
                    await asyncio.sleep(gap)

                fetch = await self._fetch_with_retry(source, page_no)

                if fetch.status == "login_required":
                    source_repo.set_health(
                        source.id, HealthStatus.LOGIN_REQUIRED,
                        "登录状态已失效，需要重新登录",
                    )
                    source_repo.log_health(
                        source.id, "login_required", status="login_required",
                        message=fetch.message,
                    )
                    result.status = "login_required"
                    result.message = "需要重新登录"
                    break

                if fetch.status == "waf_blocked":
                    source_repo.set_health(
                        source.id, HealthStatus.WAF_BLOCKED,
                        "访问被安全策略拦截，将降低频率重试",
                    )
                    source_repo.log_health(
                        source.id, "waf_blocked", status="waf_blocked",
                        message=fetch.message,
                    )
                    result.status = "waf_blocked"
                    result.message = "被安全策略拦截"
                    break

                if not fetch.ok or not fetch.html:
                    failures = source_repo.record_failure(source.id, fetch.message)
                    status = (
                        HealthStatus.FAILED
                        if failures >= MAX_CONSECUTIVE_FAILURES
                        else HealthStatus.DEGRADED
                    )
                    source_repo.set_health(source.id, status, fetch.message)
                    source_repo.log_health(
                        source.id, "sync_fail", status=status.value,
                        message=fetch.message,
                    )
                    result.status = "error"
                    result.message = fetch.message
                    break

                # ---- 解析 ----
                parsed: ParseResult = parser.parse_list(fetch.html, source.base_url)
                result.pages_fetched += 1

                if parsed.kind is PageKind.LOGIN_REQUIRED:
                    source_repo.set_health(
                        source.id, HealthStatus.LOGIN_REQUIRED, "解析时发现登录页"
                    )
                    result.status = "login_required"
                    result.message = "需要重新登录"
                    break

                if parsed.is_empty:
                    # 页面能打开但没有内容 —— 最危险的情况：可能已改版
                    source_repo.set_health(
                        source.id, HealthStatus.PARSE_SUSPECT,
                        parsed.diagnostics or "页面可访问但解析到 0 条",
                    )
                    source_repo.log_health(
                        source.id, "parse_empty", status="parse_suspect",
                        message=parsed.diagnostics,
                    )
                    result.status = "error"
                    result.message = "解析到 0 条，页面结构可能已变"
                    break

                # ---- 入库（指纹自动去重）----
                inserted, skipped, new_ids = notice_repo.insert_many(
                    source.id, parsed.notices, return_ids=True
                )
                result.fetched += len(parsed.notices)
                result.inserted += inserted
                result.duplicates += skipped

                # ⚠️ 不在这里直接排队做 AI —— 此刻正文还没抓，
                # 基于标题做分析的质量很差（摘要只能退化成标题、
                # 抽不到截止时间）。
                #
                # 正确顺序：入库 → 抓正文 → 再分析。
                # 所以这里只触发正文抓取，由它抓完后排队做 AI。
                if new_ids:
                    new_id_list.extend(new_ids)

                if start_page > 1:
                    config = dict(source.config)
                    config["backfill_next_page"] = page_no + 1
                    source_repo.update(source.id, config=config)
                    source.config = config

                self._progress.fetched += len(parsed.notices)
                self._progress.inserted += inserted

                # ---- 增量判定：本页出现已知记录 → 停止翻页 ----
                if stop_on_duplicate and not first_run and skipped > 0:
                    result.message = f"第 {page_no} 页遇到已知记录，停止翻页"
                    break

            else:
                result.message = f"已达页数上限（{page_budget} 页）"

            # ---- 收尾：更新健康状态 ----
            if result.status == "ok":
                source_repo.set_health(
                    source.id, HealthStatus.HEALTHY,
                    f"正常，新增 {result.inserted} 条",
                )
                source_repo.log_health(
                    source.id, "sync_ok", status="healthy",
                    item_count=result.fetched, new_count=result.inserted,
                )

        except Exception as e:
            source_repo.record_failure(source.id, str(e))
            source_repo.set_health(source.id, HealthStatus.FAILED, str(e)[:200])
            source_repo.log_health(
                source.id, "sync_fail", status="failed", message=str(e)[:200]
            )
            result.status = "error"
            result.message = f"{type(e).__name__}: {str(e)[:150]}"

        result.duration_ms = int((time.time() - started) * 1000)

        # ---- 触发正文抓取（后台，不阻塞本次同步返回）----
        #
        # 为什么要后台：抓 20 条正文要 ~50 秒，让"立即同步"等这么久
        # 用户会以为卡死了。列表先返回，正文慢慢补（先显示后增强）。
        if new_id_list and result.status == "ok":
            from .content_service import content_service

            budget = max(len(new_id_list), 1)
            started_bg = content_service.start_background(budget=budget)
            if started_bg:
                result.message += "；已开始后台抓取正文"

        return result

    async def _fetch_with_retry(self, source: Source, page_no: int) -> FetchResult:
        """带短重试的抓取。

        只对**瞬时错误**重试（网络抖动、超时）。
        登录失效和 WAF 拦截不重试——重试解决不了，还会加剧风控。
        """
        url = _page_url(source, page_no)
        last: FetchResult | None = None

        # 首次立即尝试，之后按 TRANSIENT_RETRY_DELAYS 间隔重试
        for delay in (0.0, *TRANSIENT_RETRY_DELAYS):
            if delay:
                await asyncio.sleep(delay)
            result = await self.fetcher.fetch(url)
            last = result

            # 这三类结果重试没有意义：成功无需重试，
            # 登录失效/WAF 拦截重试只会加剧风控
            if result.status in ("login_required", "waf_blocked", "ok"):
                return result

        return last or FetchResult(status="error", message="未知错误", url=url)


def _page_url(source: Source, page_no: int) -> str:
    """构造分页 URL。

    博达的分页是纯 URL 参数（?totalpage=N&PAGENUM=n），不需要点击。
    第 1 页用原始 URL（不带 PAGENUM 更干净，也便于指纹比对）。
    """
    if page_no <= 1:
        return source.url

    sep = "&" if "?" in source.url else "?"
    total = source.config.get("total_pages")
    total_part = f"&totalpage={total}" if total else ""
    return f"{source.url}{sep}PAGENUM={page_no}{total_part}"


# 全局单例
sync_service = SyncService()
