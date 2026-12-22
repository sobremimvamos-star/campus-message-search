"""调度器测试。

**不启动真实调度器**（那需要事件循环和 APScheduler 后台线程），
而是直接测核心决策逻辑：

    · 什么时候应该跳过同步（这是本模块最重要的判断）
    · 什么时候应该补抓
    · 状态上报的字段
    · 异常不能穿透（调度器里的异常会导致后续任务永久停摆）

跳过逻辑值得单独测，因为它决定了软件会不会"做无意义的事"：
会话不跨浏览器实例，所以未登录时同步必然失败 ——
盲目重试只会浪费请求、污染健康看板、还可能加剧 WAF 风控。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backend.repository.settings_repo import settings_repo
from backend.repository.source_repo import HealthStatus, source_repo
from backend.scheduler.jobs import SchedulerService, _humanize


# ======================================================================
# 假 fetcher：模拟各种认证状态
# ======================================================================
class FakeBrowser:
    """冒充 browser_fetcher，只提供调度器需要的两个属性。"""

    def __init__(self, *, running: bool = True, auth_state: str = "ok"):
        self.is_running = running
        self.auth_state = auth_state
        self.auth_detail = ""
        self._headless = True
        self._fetch_count = 0
        self._started_at = None
        self._profile_dir = "."

    def status(self) -> dict:
        return {
            "running": self.is_running,
            "headless": self._headless,
            "auth_state": self.auth_state,
            "auth_detail": self.auth_detail,
            "fetch_count": self._fetch_count,
            "uptime_seconds": 0,
            "profile_dir": self._profile_dir,
            "last_probe": {},
        }


@pytest.fixture
def fake_browser(monkeypatch):
    """把全局 browser_fetcher 替换成可控的假实现。"""
    holder = {"browser": FakeBrowser()}

    def _install(**kwargs):
        holder["browser"] = FakeBrowser(**kwargs)
        import backend.collector.fetchers.playwright_fetcher as pf

        monkeypatch.setattr(pf, "browser_fetcher", holder["browser"])
        return holder["browser"]

    yield _install


# ======================================================================
# 跳过逻辑 —— 本模块最重要的部分
# ======================================================================
class TestSkipLogic:
    def test_skip_when_browser_not_running(self, temp_db, fake_browser):
        """浏览器没运行 → 跳过。

        绝不主动启动浏览器：那会弹出窗口要求登录，打断用户。
        """
        browser = fake_browser(running=False, auth_state="unknown")
        svc = SchedulerService()

        # 先确认 fixture 真的生效了 —— 否则这条断言会因为
        # 真实 browser_fetcher 恰好也是"未运行"而假阳性通过
        assert browser.is_running is False
        assert svc._skip_reason(), "未运行时必须跳过"

        # 反证：同一个 svc，只把 running 改成 True 就应不再跳过
        browser.is_running = True
        browser.auth_state = "ok"
        assert svc._skip_reason() == "", "运行且认证有效时不应跳过"

    def test_skip_when_login_required(self, temp_db, fake_browser):
        """认证失效 → 跳过。

        这是最常见的跳过原因：会话不跨浏览器实例，
        用户没登录时同步必然失败。
        """
        fake_browser(running=True, auth_state="login_required")
        reason = SchedulerService()._skip_reason()

        assert reason
        assert "登录" in reason

    def test_skip_when_waf_blocked(self, temp_db, fake_browser):
        """被 WAF 拦 → 跳过，不要继续撞。"""
        fake_browser(running=True, auth_state="waf_blocked")
        reason = SchedulerService()._skip_reason()

        assert reason
        assert "拦截" in reason or "安全" in reason

    def test_no_skip_when_all_good(self, temp_db, fake_browser):
        """一切正常 → 不跳过（返回空串）。"""
        fake_browser(running=True, auth_state="ok")
        assert SchedulerService()._skip_reason() == ""

    def test_unknown_state_does_not_skip(self, temp_db, fake_browser):
        """unknown 状态不跳过 —— 让它去试，结果会更新真实状态。

        为什么：unknown 只表示"还没探测过"，不代表一定不能用。
        跳过会导致永远不探测，陷入死锁。
        """
        fake_browser(running=True, auth_state="unknown")
        assert SchedulerService()._skip_reason() == ""


# ======================================================================
# 补抓判断
# ======================================================================
class TestCatchUp:
    def test_catch_up_when_never_synced(self, temp_db):
        """从未成功同步过 → 需要补抓。"""
        assert SchedulerService().should_catch_up() is True

    def test_no_catch_up_when_recent(self, seeded_db):
        """刚同步过 → 不需要补抓。

        避免用户重启软件就立刻再抓一次（浪费请求，还可能触发风控）。
        """
        source_repo.set_health(1, HealthStatus.HEALTHY, "刚刚同步")
        assert SchedulerService().should_catch_up() is False

    def test_catch_up_when_stale(self, seeded_db):
        """超过一个间隔 → 需要补抓。"""
        from backend.db.database import transaction

        old = (datetime.now() - timedelta(hours=5)).isoformat(timespec="seconds")
        with transaction() as conn:
            conn.execute(
                "UPDATE sources SET last_success_at = ? WHERE id = 1", (old,)
            )

        assert SchedulerService().should_catch_up() is True

    def test_interval_respected(self, seeded_db):
        """间隔设置应该被尊重。"""
        from backend.db.database import transaction

        # 设为 10 分钟
        settings_repo.set("sync_interval_minutes", 10)

        # 20 分钟前同步过 → 超过 10 分钟，应补抓
        t = (datetime.now() - timedelta(minutes=20)).isoformat(timespec="seconds")
        with transaction() as conn:
            conn.execute("UPDATE sources SET last_success_at = ? WHERE id = 1", (t,))
        assert SchedulerService().should_catch_up() is True

        # 5 分钟前同步过 → 未超过，不补抓
        t2 = (datetime.now() - timedelta(minutes=5)).isoformat(timespec="seconds")
        with transaction() as conn:
            conn.execute("UPDATE sources SET last_success_at = ? WHERE id = 1", (t2,))
        assert SchedulerService().should_catch_up() is False

    def test_bad_timestamp_treated_as_stale(self, seeded_db):
        """时间戳损坏时应保守地认为需要补抓，而不是崩溃。"""
        from backend.db.database import transaction

        with transaction() as conn:
            conn.execute(
                "UPDATE sources SET last_success_at = '不是时间' WHERE id = 1"
            )
        assert SchedulerService().should_catch_up() is True


# ======================================================================
# 异常隔离 —— 调度任务绝不能抛异常
# ======================================================================
class TestExceptionIsolation:
    def test_tick_swallows_exceptions(self, temp_db, fake_browser):
        """_tick 内部异常不能穿透。

        为什么关键：APScheduler 里未捕获的异常可能导致
        该任务后续不再执行 —— 定时同步会**永久停摆**，
        而且没有任何提示。
        """
        import asyncio

        fake_browser(running=True, auth_state="ok")
        svc = SchedulerService()

        # 让 _do_sync 抛异常
        async def boom():
            raise RuntimeError("模拟同步崩溃")

        svc._do_sync = boom  # type: ignore[method-assign]

        # 不应抛异常
        asyncio.run(svc._tick())

        # 但应该记录下来了
        assert svc._last_skip_reason
        assert "RuntimeError" in svc._last_skip_reason

    def test_tick_counts_runs(self, temp_db, fake_browser):
        import asyncio

        fake_browser(running=False, auth_state="unknown")
        svc = SchedulerService()
        asyncio.run(svc._tick())
        asyncio.run(svc._tick())

        assert svc._run_count == 2
        assert svc._skip_count == 2


# ======================================================================
# 状态上报
# ======================================================================
class TestStatus:
    def test_status_shape(self, temp_db):
        status = SchedulerService().status()
        for key in (
            "running", "interval_minutes", "started_at", "next_run_at",
            "last_run_at", "last_success_at", "last_skip_reason",
            "run_count", "skip_count", "last_sync_human",
        ):
            assert key in status, f"缺少字段：{key}"

    def test_not_running_by_default(self, temp_db):
        svc = SchedulerService()
        assert svc.running is False
        assert svc.status()["running"] is False

    def test_interval_reads_from_settings(self, temp_db):
        settings_repo.set("sync_interval_minutes", 90)
        assert SchedulerService().status()["interval_minutes"] == 90

    def test_last_sync_human_never_empty(self, temp_db):
        status = SchedulerService().status()
        assert status["last_sync_human"]
        assert any("一" <= c <= "鿿" for c in status["last_sync_human"])


# ======================================================================
# 时间格式化
# ======================================================================
class TestHumanize:
    def test_never_synced(self):
        assert _humanize(None) == "从未同步"
        assert _humanize("") == "从未同步"

    def test_just_now(self):
        now = datetime.now().isoformat(timespec="seconds")
        assert _humanize(now) == "刚刚"

    def test_minutes_ago(self):
        t = (datetime.now() - timedelta(minutes=7)).isoformat(timespec="seconds")
        assert "分钟前" in _humanize(t)

    def test_hours_ago(self):
        t = (datetime.now() - timedelta(hours=3)).isoformat(timespec="seconds")
        assert "小时前" in _humanize(t)

    def test_days_ago(self):
        t = (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")
        assert "天前" in _humanize(t)

    def test_bad_input_does_not_crash(self):
        assert _humanize("不是时间") == "未知"

    def test_future_time_shows_just_now(self):
        """时间戳在未来（时钟不同步）不应显示负数。"""
        t = (datetime.now() + timedelta(hours=1)).isoformat(timespec="seconds")
        assert _humanize(t) == "刚刚"


# ======================================================================
# 生命周期（不真正启动 APScheduler）
# ======================================================================
class TestLifecycle:
    def test_stop_is_safe_when_never_started(self):
        import asyncio

        svc = SchedulerService()
        asyncio.run(svc.stop())          # 不应抛异常
        assert svc.running is False

    def test_update_interval_without_scheduler(self, temp_db):
        """调度器没启动时改间隔应返回 False，而不是崩溃。"""
        assert SchedulerService().update_interval(60) is False

    def test_double_stop_is_safe(self):
        import asyncio

        svc = SchedulerService()
        asyncio.run(svc.stop())
        asyncio.run(svc.stop())          # 第二次也应安全
        assert svc.running is False
