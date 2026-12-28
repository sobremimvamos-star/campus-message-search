"""定时调度器。

=====================================================================
设计前提（实测结论，决定了整个设计）
=====================================================================

HANDOFF 坑 #8：**aTrust 会话的生命周期 = 浏览器实例的生命周期**。
关掉浏览器再打开，会话必然失效，必须重新登录。

由此推出三条设计约束：

    1. **启动时不做自动同步**
       此刻浏览器还没启动，认证必然失效。自动同步只会白白失败，
       还可能在健康看板上留下一串没意义的"登录失效"记录。

    2. **调度任务只在"浏览器已运行且认证有效"时才真正干活**
       用户没登录 → 静默跳过，不做任何事。
       用户登录了 → 正常定时同步。

    3. **绝不主动拉起浏览器**
       那会弹出窗口要求登录，打断用户。浏览器只由用户操作触发
       （点"登录"或点"立即同步"）。

=====================================================================
调度的职责边界
=====================================================================

    定时触发列表同步  → 交给 sync_service（它自己会接着触发正文抓取）
    正文抓取          → 由 sync_service 触发，本模块不管
    AI 分析           → 由 AI worker 持续消费队列，本模块不管

所以本模块很薄：**只负责"什么时候该同步"**，不负责"怎么同步"。

=====================================================================
为什么间隔要保守（默认 2 小时）
=====================================================================

实测中短时间多次请求会触发 Sangine WAF 风控（我的 IP 就被标记过）。
学校的通知更新频率远低于 2 小时一次，所以这个间隔完全够用，
而且对站点服务器友好 —— 这也是"遵守 robots 精神"的体现。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any

from ..config import settings
from ..repository.notice_repo import notice_repo
from ..repository.settings_repo import settings_repo
from ..repository.source_repo import HealthStatus, source_repo

# 任务 id（用于查询和移除）
JOB_SYNC = "periodic_sync"
JOB_WECHAT_SYNC = "periodic_wechat_sync"
JOB_REMINDER = "deadline_reminder"
JOB_REMINDER_BOOT = "deadline_reminder_boot"


class SchedulerService:
    """定时同步调度。

    薄封装：只决定"何时触发"，具体同步逻辑在 sync_service。
    """

    def __init__(self) -> None:
        self._scheduler = None
        self._started_at: str = ""
        self._last_run_at: str = ""
        self._last_skip_reason: str = ""
        self._run_count: int = 0
        self._skip_count: int = 0
        self._wechat_last_run_at: str = ""
        self._wechat_last_skip_reason: str = ""
        self._wechat_last_result: dict[str, Any] | None = None

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._scheduler is not None and self._scheduler.running

    def start(self) -> bool:
        """启动调度器。应用启动时调用。

        Returns:
            True 表示已启动；False 表示已在运行或启动失败
        """
        if self.running:
            return False

        try:
            from apscheduler.schedulers.asyncio import AsyncIOScheduler
            from apscheduler.triggers.date import DateTrigger
            from apscheduler.triggers.interval import IntervalTrigger
        except ImportError:
            print("[scheduler] 未安装 APScheduler，定时同步不可用")
            print("[scheduler] 安装：pip install APScheduler")
            return False

        interval = settings_repo.get_int(
            "sync_interval_minutes", settings.sync_interval_minutes
        )

        self._scheduler = AsyncIOScheduler()
        self._scheduler.add_job(
            self._tick,
            trigger=IntervalTrigger(minutes=interval),
            id=JOB_SYNC,
            name="定时同步",
            # 防重入：上一次还没跑完就跳过这一次
            max_instances=1,
            # 应用休眠/卡顿导致错过多次触发时，只补跑一次
            coalesce=True,
            misfire_grace_time=300,
            replace_existing=True,
        )
        self._scheduler.add_job(
            self._reminder_tick,
            trigger=IntervalTrigger(minutes=10),
            id=JOB_REMINDER,
            name="临期日程提醒",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
        self._scheduler.add_job(
            self._reminder_tick,
            trigger=DateTrigger(run_date=datetime.now() + timedelta(seconds=6)),
            id=JOB_REMINDER_BOOT,
            name="启动临期提醒自检",
            max_instances=1,
            replace_existing=True,
        )
        wc_interval = max(
            15,
            min(1440, settings_repo.get_int("wechat_auto_sync_interval_minutes", 60)),
        )
        self._scheduler.add_job(
            self._wechat_tick,
            trigger=IntervalTrigger(minutes=wc_interval),
            id=JOB_WECHAT_SYNC,
            name="定时拉取关注微信群",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
            replace_existing=True,
        )
        self._scheduler.start()
        self._started_at = datetime.now().isoformat(timespec="seconds")

        print(f"[scheduler] 已启动，间隔 {interval} 分钟")
        return True

    async def stop(self) -> None:
        """停止调度器。应用关闭时调用。"""
        if self._scheduler is not None:
            try:
                self._scheduler.shutdown(wait=False)
            except Exception:
                pass
            self._scheduler = None

    # ------------------------------------------------------------------
    # 调度逻辑
    # ------------------------------------------------------------------
    async def _tick(self) -> None:
        """定时触发的入口。

        ⚠️ 本方法**绝不抛异常** —— 调度器里的异常会导致后续任务不再执行。
        """
        self._last_run_at = datetime.now().isoformat(timespec="seconds")
        self._run_count += 1

        try:
            reason = self._skip_reason()
            if reason:
                self._skip_count += 1
                self._last_skip_reason = reason
                return

            self._last_skip_reason = ""
            await self._do_sync()

        except Exception as e:
            # 兜底：任何异常都不能让调度器停摆
            print(f"[scheduler] 定时同步异常：{type(e).__name__}: {e}")
            self._last_skip_reason = f"异常：{type(e).__name__}"

    def _skip_reason(self) -> str:
        """判断本次是否应该跳过。返回空串表示可以执行。

        这是本模块最重要的逻辑：**不要做无意义的事**。
        """
        from ..collector.fetchers.playwright_fetcher import browser_fetcher

        # 浏览器没运行 → 用户还没登录过，或已关闭
        # 绝不主动启动（那会弹窗要求登录）
        if not browser_fetcher.is_running:
            return "浏览器未运行（尚未登录）"

        # 认证失效 → 同步必然失败，跳过
        if browser_fetcher.auth_state == "login_required":
            return "登录状态已失效，等待用户重新登录"

        # 被 WAF 拦 → 此刻再请求只会加剧风控
        if browser_fetcher.auth_state == "waf_blocked":
            return "访问被安全策略拦截，跳过本次"

        return ""

    async def _do_sync(self) -> None:
        """执行一次同步。"""
        from ..services.sync_service import sync_service

        result = await sync_service.sync_all()

        status = result.get("status")
        if status == "busy":
            # 用户手动同步正在进行，让给他
            self._last_skip_reason = "已有同步在进行"
            return

        if status == "login_required":
            self._last_skip_reason = "登录状态已失效"
            return

        inserted = sum(r.get("inserted", 0) for r in result.get("results", []))
        print(f"[scheduler] 定时同步完成，新增 {inserted} 条")

    async def _reminder_tick(self) -> None:
        """定期检查今明两天截止任务并推送桌面通知，异常静默吸收。"""
        try:
            from ..services.reminder_service import reminder_service

            reminder_service.check_and_notify(days_ahead=1)
        except Exception as e:
            print(f"[scheduler] 提醒检查异常：{type(e).__name__}: {e}")

    def _watched_groups(self) -> list[str]:
        raw = settings_repo.get("wechat_watched_groups", "[]")
        try:
            arr = json.loads(raw) if raw else []
        except (TypeError, ValueError):
            return []
        if not isinstance(arr, list):
            return []
        return [str(x).strip() for x in arr if str(x or "").strip()]

    async def _wechat_tick(self) -> None:
        """定时批量拉取关注的微信群，异常静默吸收不拖垮调度器。"""
        self._wechat_last_run_at = datetime.now().isoformat(timespec="seconds")
        try:
            if not settings_repo.get_bool("wechat_auto_sync_enabled", False):
                self._wechat_last_skip_reason = "微信定时拉取未开启"
                return
            groups = self._watched_groups()
            if not groups:
                self._wechat_last_skip_reason = "尚未添加关注群聊"
                return
            from ..services.wechat import ingest_watched_groups, is_ready

            ready, reason = is_ready()
            if not ready:
                self._wechat_last_skip_reason = reason or "微信桥接未就绪"
                return

            self._wechat_last_skip_reason = ""
            res = await asyncio.to_thread(
                ingest_watched_groups,
                groups,
                limit=20,
                only_actionable=settings_repo.get_bool("wechat_auto_sync_only_actionable", True),
                auto_assign=settings_repo.get_bool("wechat_auto_sync_auto_assign", True),
            )
            self._wechat_last_result = {
                k: v for k, v in res.items() if k not in ("items", "filtered_items", "skipped_items")
            }
            print(
                f"[scheduler] 微信关注群定时拉取完成：{len(groups)} 个群，"
                f"新增 {res['created_count']} 条（直达日历 {res['assigned_count']} 条）"
            )
        except Exception as e:
            print(f"[scheduler] 微信定时拉取异常：{type(e).__name__}: {e}")
            self._wechat_last_skip_reason = f"异常：{type(e).__name__}"

    async def run_wechat_now(self) -> dict[str, Any]:
        """立即批量拉取所有关注的微信群（用户手动触发）。"""
        from ..services.wechat import ingest_watched_groups, is_ready

        groups = self._watched_groups()
        if not groups:
            raise ValueError("尚未添加任何关注群聊，请先在设置页添加")
        ready, reason = is_ready()
        if not ready:
            raise ValueError(reason or "微信读取尚未就绪")

        self._wechat_last_run_at = datetime.now().isoformat(timespec="seconds")
        self._wechat_last_skip_reason = ""
        res = await asyncio.to_thread(
            ingest_watched_groups,
            groups,
            limit=20,
            only_actionable=settings_repo.get_bool("wechat_auto_sync_only_actionable", True),
            auto_assign=settings_repo.get_bool("wechat_auto_sync_auto_assign", True),
        )
        self._wechat_last_result = {
            k: v for k, v in res.items() if k not in ("items", "filtered_items", "skipped_items")
        }
        return res

    def wechat_status(self) -> dict[str, Any]:
        interval = max(
            15,
            min(1440, settings_repo.get_int("wechat_auto_sync_interval_minutes", 60)),
        )
        enabled = settings_repo.get_bool("wechat_auto_sync_enabled", False)
        next_run = None
        if enabled and self.running and self._scheduler is not None:
            job = self._scheduler.get_job(JOB_WECHAT_SYNC)
            if job is not None and job.next_run_time is not None:
                next_run = job.next_run_time.isoformat(timespec="seconds")
        return {
            "enabled": enabled,
            "interval_minutes": interval,
            "groups": self._watched_groups(),
            "only_actionable": settings_repo.get_bool("wechat_auto_sync_only_actionable", True),
            "auto_assign": settings_repo.get_bool("wechat_auto_sync_auto_assign", True),
            "next_run_at": next_run,
            "last_run_at": self._wechat_last_run_at,
            "last_skip_reason": self._wechat_last_skip_reason,
            "last_result": self._wechat_last_result,
        }

    def update_wechat_interval(self, minutes: int) -> bool:
        """运行时修改微信关注群定时拉取间隔。"""
        if not self.running or self._scheduler is None:
            return False
        from apscheduler.triggers.interval import IntervalTrigger

        try:
            self._scheduler.reschedule_job(
                JOB_WECHAT_SYNC,
                trigger=IntervalTrigger(minutes=max(15, min(1440, int(minutes)))),
            )
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 手动触发
    # ------------------------------------------------------------------
    async def run_now(self) -> dict[str, Any]:
        """立即执行一次同步（用户点"立即同步"时走这条）。

        与定时任务的区别：这里**不做跳过判断** ——
        用户主动点了，说明他想同步，即使认证失效也该给出明确反馈，
        而不是静默跳过。
        """
        from ..services.sync_service import sync_service

        result = await sync_service.sync_all()

        status = result.get("status")
        if status == "login_required":
            return {
                "status": "login_required",
                "message": "登录状态已失效，请先登录校园统一身份认证",
            }
        if status == "busy":
            return {
                "status": "busy",
                "message": "已有同步任务正在运行",
            }

        inserted = sum(r.get("inserted", 0) for r in result.get("results", []))
        return {
            "status": "ok",
            "inserted": inserted,
            "message": f"同步完成，新增 {inserted} 条",
            "results": result.get("results", []),
        }

    # ------------------------------------------------------------------
    # 状态与配置
    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """给界面用的状态快照。"""
        interval = settings_repo.get_int(
            "sync_interval_minutes", settings.sync_interval_minutes
        )

        next_run = None
        if self.running and self._scheduler is not None:
            job = self._scheduler.get_job(JOB_SYNC)
            if job is not None and job.next_run_time is not None:
                next_run = job.next_run_time.isoformat(timespec="seconds")

        last_sync = self._last_success_at()

        return {
            "running": self.running,
            "interval_minutes": interval,
            "started_at": self._started_at,
            "next_run_at": next_run,
            "last_run_at": self._last_run_at,
            "last_success_at": last_sync,
            "last_skip_reason": self._last_skip_reason,
            "run_count": self._run_count,
            "skip_count": self._skip_count,
            "last_sync_human": _humanize(last_sync),
        }

    def _last_success_at(self) -> str | None:
        """最近一次成功同步的时间（取所有源里最新的）。"""
        times = [
            s.last_success_at
            for s in source_repo.list_all()
            if s.last_success_at
        ]
        return max(times) if times else None

    def should_catch_up(self) -> bool:
        """是否需要"补抓"。

        场景：应用关闭了很久（超过一个间隔），重新打开后
        用户期望立刻看到新通知，而不是等下一个整点。

        ⚠️ 注意：调用方必须先确认认证有效。
        因为会话不跨浏览器实例，应用刚启动时认证必然是失效的，
        此时补抓没有意义。
        """
        last = self._last_success_at()
        if not last:
            return True                  # 从未成功同步过

        try:
            last_dt = datetime.fromisoformat(last)
        except (ValueError, TypeError):
            return True

        interval = settings_repo.get_int(
            "sync_interval_minutes", settings.sync_interval_minutes
        )
        return datetime.now() - last_dt > timedelta(minutes=interval)

    def update_interval(self, minutes: int) -> bool:
        """运行时修改同步间隔（设置页改了之后调用）。"""
        if not self.running or self._scheduler is None:
            return False

        from apscheduler.triggers.interval import IntervalTrigger

        try:
            self._scheduler.reschedule_job(
                JOB_SYNC, trigger=IntervalTrigger(minutes=minutes)
            )
            return True
        except Exception:
            return False


def _humanize(iso_time: str | None) -> str:
    """把时间戳变成"3 分钟前"这类人话。"""
    if not iso_time:
        return "从未同步"

    try:
        dt = datetime.fromisoformat(iso_time)
    except (ValueError, TypeError):
        return "未知"

    delta = datetime.now() - dt
    seconds = int(delta.total_seconds())

    if seconds < 0:
        return "刚刚"
    if seconds < 60:
        return "刚刚"
    if seconds < 3600:
        return f"{seconds // 60} 分钟前"
    if seconds < 86400:
        return f"{seconds // 3600} 小时前"
    return f"{seconds // 86400} 天前"


# 全局单例
scheduler_service = SchedulerService()
