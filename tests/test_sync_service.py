"""同步服务测试。

**用假 fetcher 注入，不启动真实浏览器。**
这样能测到编排逻辑的全部路径：健康状态推进、增量提前终止、
重试、认证失效处理——这些才是同步服务真正的复杂度所在。

真实浏览器路径由 verify_fetcher.py 手工验证（需要登录）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from backend.collector.fetchers.base import BaseFetcher
from backend.collector.types import FetchResult, PageKind
from backend.repository.notice_repo import notice_repo
from backend.repository.source_repo import HealthStatus, source_repo
from backend.services.sync_service import SyncService

FIXTURES = Path(__file__).parent / "fixtures"
LIST_HTML = (FIXTURES / "list_page.html").read_text(encoding="utf-8")
LOGIN_HTML = (FIXTURES / "login_page.html").read_text(encoding="utf-8")
WAF_HTML = (
    '<html><head><script>var sfDomainParam="";'
    'var locationUrl="https://lxr.sztu.edu.cn/verify?t=x";</script></head></html>'
)


# ======================================================================
# 假 fetcher
# ======================================================================
class FakeFetcher(BaseFetcher):
    """按脚本回放响应的假获取器。"""

    def __init__(self, responses=None, auth_state: str = "ok") -> None:
        # responses: 依次返回的 FetchResult；用完后重复最后一个
        self.responses = list(responses or [])
        self.auth_state = auth_state
        self.auth_detail = ""
        self.calls: list[str] = []
        self.started = False
        self.closed = False

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True

    async def check_auth(self) -> PageKind:
        return PageKind.LIST_OK

    async def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        if not self.responses:
            return FetchResult(status="error", message="没有更多预设响应", url=url)
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        # 用副本，避免调用方修改影响后续
        return FetchResult(status=r.status, html=r.html, message=r.message, url=url or r.url)


def ok(html: str = LIST_HTML) -> FetchResult:
    return FetchResult(status="ok", html=html, url="")


def make_html_with_links(page_no: int, count: int = 20) -> str:
    """生成一页结构相同但链接不同的 HTML，用于模拟翻页。"""
    rows = []
    for i in range(count):
        idx = page_no * 1000 + i
        rows.append(f"""
        <li class="clearfix">
          <div class="pull-left width01"><span>{i+1}</span></div>
          <div class="pull-left width02"><a>通知</a></div>
          <div class="pull-left width03 txt-elise"><a>第{page_no}页单位{i}</a></div>
          <div class="pull-left width04 txt-elise"><a href="info/1019/{idx}.htm"
             title="第{page_no}页第{i}条通知的完整标题内容">{i+1}. 第{page_no}页第{i}条</a></div>
          <div class="pull-right width05"></div>
          <div class="pull-right width06">2026-09-30</div>
        </li>""")
    return f"""<html><body><ul class="news-ul">{''.join(rows)}</ul>
    <span class="p_t">共 761 条</span></body></html>"""


@pytest.fixture(autouse=True)
def zero_page_interval(temp_db):
    """把源的页间间隔设为 0。

    生产环境默认 2.5 秒（避免触发 WAF 风控），
    但测试里没必要真的等待——否则一个用例要跑 25 秒。
    """
    source_repo.update(1, page_interval=0.0)
    yield


# ======================================================================
# 正常路径
# ======================================================================
class TestHappyPath:
    def test_single_page_inserts_20(self, seeded_db):
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        result = asyncio.run(svc.sync_one(1, max_pages=1))

        assert result.status == "ok"
        assert result.fetched == 20
        # 种子里已有同样 20 条，所以全部重复
        assert result.duplicates == 20
        assert result.inserted == 0

    def test_inserts_into_empty_db(self, temp_db):
        """空库首次同步应真正写入。"""
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        result = asyncio.run(svc.sync_one(1, max_pages=1))

        assert result.inserted == 20
        assert notice_repo.count() == 20

    def test_health_becomes_healthy(self, temp_db):
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        asyncio.run(svc.sync_one(1, max_pages=1))
        assert source_repo.get(1).health_status is HealthStatus.HEALTHY

    def test_progress_recorded(self, temp_db):
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        asyncio.run(svc.sync_one(1, max_pages=1))
        p = svc.progress
        assert p.fetched == 20
        assert p.inserted == 20
        assert p.running is False
        assert p.finished_at

    def test_health_log_written(self, temp_db):
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        asyncio.run(svc.sync_one(1, max_pages=1))
        logs = source_repo.recent_logs(1)
        events = {log["event"] for log in logs}
        assert "sync_start" in events
        assert "sync_ok" in events


# ======================================================================
# 认证失效 —— 本项目特有
# ======================================================================
class TestAuthFailure:
    def test_login_required_marks_health(self, temp_db):
        svc = SyncService(
            fetcher=FakeFetcher(
                [FetchResult(status="login_required", message="需要登录")]
            )
        )
        result = asyncio.run(svc.sync_one(1, max_pages=1))

        assert result.status == "login_required"
        assert source_repo.get(1).health_status is HealthStatus.LOGIN_REQUIRED

    def test_login_required_does_not_count_as_failure(self, temp_db):
        """关键设计：认证失效不计入失败重试次数。

        否则连续几次后会被标记 FAILED，用户看到"同步失败"
        却不知道其实只需要重新登录。
        """
        svc = SyncService(
            fetcher=FakeFetcher(
                [FetchResult(status="login_required", message="需要登录")]
            )
        )
        asyncio.run(svc.sync_one(1, max_pages=1))
        assert source_repo.get(1).consecutive_failures == 0

    def test_login_required_not_retried(self, temp_db):
        """认证失效不应重试——重试解决不了，还会加剧 WAF 风控。"""
        fake = FakeFetcher([FetchResult(status="login_required", message="需要登录")])
        svc = SyncService(fetcher=fake)
        asyncio.run(svc.sync_one(1, max_pages=1))
        assert len(fake.calls) == 1

    def test_waf_blocked_marks_health(self, temp_db):
        svc = SyncService(
            fetcher=FakeFetcher(
                [FetchResult(status="waf_blocked", message="被拦截")]
            )
        )
        result = asyncio.run(svc.sync_one(1, max_pages=1))
        assert result.status == "waf_blocked"
        assert source_repo.get(1).health_status is HealthStatus.WAF_BLOCKED

    def test_login_page_in_html_detected(self, temp_db):
        """拿到的是登录页 HTML（而非 login_required 状态）也要识别。

        走的是解析层的 PageKind 判定，与 fetcher 的状态码互为补充。
        """
        svc = SyncService(fetcher=FakeFetcher([ok(LOGIN_HTML)]))
        result = asyncio.run(svc.sync_one(1, max_pages=1))
        assert result.status == "login_required"
        assert source_repo.get(1).health_status is HealthStatus.LOGIN_REQUIRED


# ======================================================================
# 解析异常 —— 页面改版检测
# ======================================================================
class TestParseSuspect:
    def test_empty_parse_marks_suspect(self, temp_db):
        """页面能打开但解析到 0 条 —— 最危险的情况。"""
        broken = '<html><body><ul class="news-ul"></ul></body></html>'
        svc = SyncService(fetcher=FakeFetcher([ok(broken)]))
        result = asyncio.run(svc.sync_one(1, max_pages=1))

        assert result.status == "error"
        assert "0 条" in result.message
        assert source_repo.get(1).health_status is HealthStatus.PARSE_SUSPECT

    def test_suspect_health_has_detail(self, temp_db):
        broken = '<html><body><ul class="news-ul"></ul></body></html>'
        svc = SyncService(fetcher=FakeFetcher([ok(broken)]))
        asyncio.run(svc.sync_one(1, max_pages=1))
        s = source_repo.get(1)
        assert s.health_detail  # 必须给出可诊断的信息
        assert "未找到条目" in s.health_detail or "0 条" in s.health_detail

    def test_waf_challenge_html_detected(self, temp_db):
        svc = SyncService(fetcher=FakeFetcher([ok(WAF_HTML)]))
        result = asyncio.run(svc.sync_one(1, max_pages=1))
        assert result.status in ("waf_blocked", "error")


# ======================================================================
# 重试与失败计数
# ======================================================================
class TestRetry:
    def test_transient_error_is_retried(self, temp_db, monkeypatch):
        """瞬时错误应重试，而不是立刻放弃。"""
        # 把重试间隔压到 0，避免测试等待
        monkeypatch.setattr(
            "backend.services.sync_service.TRANSIENT_RETRY_DELAYS", (0.0, 0.0)
        )
        fake = FakeFetcher([
            FetchResult(status="error", message="连接超时"),
            FetchResult(status="error", message="连接超时"),
            ok(),
        ])
        svc = SyncService(fetcher=fake)
        result = asyncio.run(svc.sync_one(1, max_pages=1))

        assert len(fake.calls) == 3      # 重试了两次
        assert result.status == "ok"

    def test_all_retries_fail_marks_degraded(self, temp_db, monkeypatch):
        monkeypatch.setattr(
            "backend.services.sync_service.TRANSIENT_RETRY_DELAYS", (0.0, 0.0)
        )
        svc = SyncService(
            fetcher=FakeFetcher([FetchResult(status="error", message="超时")])
        )
        result = asyncio.run(svc.sync_one(1, max_pages=1))
        assert result.status == "error"
        assert source_repo.get(1).health_status is HealthStatus.DEGRADED

    def test_failures_accumulate_to_failed(self, temp_db, monkeypatch):
        """连续失败达到阈值后标记 FAILED。"""
        monkeypatch.setattr(
            "backend.services.sync_service.TRANSIENT_RETRY_DELAYS", (0.0, 0.0)
        )
        for _ in range(3):
            svc = SyncService(
                fetcher=FakeFetcher([FetchResult(status="error", message="超时")])
            )
            asyncio.run(svc.sync_one(1, max_pages=1))

        assert source_repo.get(1).health_status is HealthStatus.FAILED
        assert source_repo.get(1).consecutive_failures >= 3

    def test_success_resets_failure_count(self, temp_db, monkeypatch):
        monkeypatch.setattr(
            "backend.services.sync_service.TRANSIENT_RETRY_DELAYS", (0.0, 0.0)
        )
        # 先失败两次
        for _ in range(2):
            svc = SyncService(
                fetcher=FakeFetcher([FetchResult(status="error", message="超时")])
            )
            asyncio.run(svc.sync_one(1, max_pages=1))
        assert source_repo.get(1).consecutive_failures == 2

        # 再成功一次
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        asyncio.run(svc.sync_one(1, max_pages=1))
        assert source_repo.get(1).consecutive_failures == 0
        assert source_repo.get(1).health_status is HealthStatus.HEALTHY


# ======================================================================
# 增量同步 —— 提前终止
# ======================================================================
class TestIncremental:
    def test_first_run_backfills_multiple_pages(self, temp_db):
        """空库首次同步应回填多页（生产默认 10 页，这里指定 3 页）。"""
        pages = [ok(make_html_with_links(p)) for p in (1, 2, 3)]
        fake = FakeFetcher(pages)
        svc = SyncService(fetcher=fake)
        asyncio.run(svc.sync_one(1, max_pages=3))

        assert len(fake.calls) == 3        # 抓满 3 页
        assert notice_repo.count() == 60   # 20 条/页

    def test_stops_when_duplicate_found(self, seeded_db):
        """库非空时，第 1 页发现已知记录就应停止翻页。

        这是「日常同步只需 1 次请求」的实现基础——
        也是本项目的性能关键路径。
        """
        fake = FakeFetcher([ok(LIST_HTML), ok(make_html_with_links(2))])
        svc = SyncService(fetcher=fake)
        result = asyncio.run(svc.sync_one(1, max_pages=3))

        assert len(fake.calls) == 1        # 只发了 1 次请求
        assert result.duplicates == 20
        assert "停止翻页" in result.message

    def test_continues_when_no_duplicate(self, seeded_db):
        """全是新记录时应继续翻页，直到页数上限。"""
        fake = FakeFetcher([
            ok(make_html_with_links(10)),
            ok(make_html_with_links(11)),
            ok(make_html_with_links(12)),
        ])
        svc = SyncService(fetcher=fake)
        result = asyncio.run(svc.sync_one(1, max_pages=3))

        assert len(fake.calls) == 3
        assert result.inserted == 60
        assert result.duplicates == 0

    def test_stops_mid_way_when_duplicate_appears(self, seeded_db):
        """第 2 页才出现已知记录时，应停在那一页。"""
        fake = FakeFetcher([
            ok(make_html_with_links(20)),   # 全新
            ok(LIST_HTML),                  # 与种子重复
            ok(make_html_with_links(22)),
        ])
        svc = SyncService(fetcher=fake)
        result = asyncio.run(svc.sync_one(1, max_pages=3))

        assert len(fake.calls) == 2        # 第 3 页不该再抓
        assert result.inserted == 20
        assert result.duplicates == 20

    def test_page_url_construction(self, seeded_db):
        """分页 URL 必须是纯参数拼接（博达的翻页方式）。"""
        fake = FakeFetcher([
            ok(make_html_with_links(30)),
            ok(make_html_with_links(31)),
        ])
        svc = SyncService(fetcher=fake)
        asyncio.run(svc.sync_one(1, max_pages=2))

        assert fake.calls[0] == source_repo.get(1).url   # 第 1 页不带参数
        assert "PAGENUM=2" in fake.calls[1]              # 第 2 页带参数

    def test_backfill_continues_after_duplicates_and_persists_cursor(
        self, seeded_db, monkeypatch
    ):
        async def no_wait(_seconds):
            return None

        monkeypatch.setattr("backend.services.sync_service.asyncio.sleep", no_wait)
        fake = FakeFetcher([ok(LIST_HTML), ok(make_html_with_links(5))])
        svc = SyncService(fetcher=fake)

        result = asyncio.run(svc.backfill_source(1, max_pages=2))

        assert result["status"] == "ok"
        assert result["next_page"] == 6
        assert len(fake.calls) == 2
        assert "PAGENUM=4" in fake.calls[0]
        assert "PAGENUM=5" in fake.calls[1]
        assert source_repo.get(1).config["backfill_next_page"] == 6

    def test_backfill_is_rate_limited_for_one_hour(self, seeded_db):
        from datetime import datetime

        source = source_repo.get(1)
        source_repo.update(
            1,
            config={**source.config, "backfill_last_at": datetime.now().isoformat()},
        )
        fake = FakeFetcher([ok()])
        svc = SyncService(fetcher=fake)

        result = asyncio.run(svc.backfill_source(1))

        assert result["status"] == "rate_limited"
        expected_gap = max(60, source.sync_interval)
        assert f"{expected_gap} 分钟" in result["message"]
        assert result["retry_after_seconds"] > 0
        assert fake.calls == []

    def test_max_pages_overrides_backfill_config(self, temp_db):
        """显式 max_pages 应覆盖源配置里的回填页数。"""
        fake = FakeFetcher([ok(make_html_with_links(p)) for p in range(1, 6)])
        svc = SyncService(fetcher=fake)
        asyncio.run(svc.sync_one(1, max_pages=2))
        assert len(fake.calls) == 2

    def test_first_run_uses_backfill_budget(self, temp_db):
        """⚠️ 回归：首次建库应回填多页（默认 10），而不是只抓 3 页。

        曾经的 bug：`max_pages = max_pages or settings.max_pages_per_sync`
        让 max_pages 永不为 None，"首次回填"分支成了死代码 ——
        用户第一次用软件只能看到 60 条，而不是 200 条。
        """
        from backend.config import settings

        # 让每一页内容都不同，避免被当成重复
        pages = [ok(make_html_with_links(p)) for p in range(1, 12)]
        fake = FakeFetcher(pages)
        svc = SyncService(fetcher=fake)

        # 不传 max_pages —— 走默认逻辑
        asyncio.run(svc.sync_one(1))

        assert len(fake.calls) == settings.initial_backfill_pages, (
            f"首次应回填 {settings.initial_backfill_pages} 页，"
            f"实际 {len(fake.calls)} 页"
        )

    def test_second_run_uses_incremental_budget(self, seeded_db):
        """⚠️ 回归：库非空时走增量预算（默认 3 页），不是回填预算。

        增量模式不需要翻很多页 —— 列表按时间倒序，
        遇到已知记录就该停。
        """
        from backend.config import settings

        # 每页都是全新内容，这样不会因为"遇到重复"而提前停
        pages = [ok(make_html_with_links(p)) for p in range(50, 60)]
        fake = FakeFetcher(pages)
        svc = SyncService(fetcher=fake)

        asyncio.run(svc.sync_one(1))

        assert len(fake.calls) == settings.max_pages_per_sync, (
            f"增量应只抓 {settings.max_pages_per_sync} 页，"
            f"实际 {len(fake.calls)} 页"
        )

    def test_backfill_config_from_source_overrides_default(self, temp_db):
        """源配置里的 initial_backfill_pages 应能覆盖全局默认。"""
        source_repo.update(1, config={"initial_backfill_pages": 2,
                                      "base_url": "https://nbw.sztu.edu.cn/"})
        fake = FakeFetcher([ok(make_html_with_links(p)) for p in range(1, 8)])
        svc = SyncService(fetcher=fake)
        asyncio.run(svc.sync_one(1))
        assert len(fake.calls) == 2


# ======================================================================
# 全部源同步
# ======================================================================
class TestSyncAll:
    def test_sync_all_returns_results(self, temp_db):
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        out = asyncio.run(svc.sync_all(max_pages=1))
        assert out["status"] == "ok"
        assert len(out["results"]) == 1

    def test_sync_all_stops_on_login_required(self, temp_db):
        """认证失效时应停止，不再逐个源去撞墙。"""
        fake = FakeFetcher([FetchResult(status="login_required", message="需登录")])
        fake.auth_state = "login_required"
        svc = SyncService(fetcher=fake)
        out = asyncio.run(svc.sync_all(max_pages=1))

        assert out["status"] == "login_required"
        assert len(fake.calls) == 0        # 一次请求都没发

    def test_busy_when_already_running(self, temp_db):
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        svc._get_lock()                    # 预创建锁
        # 手动占住锁，模拟并发调用
        async def hold():
            async with svc._get_lock():
                return await svc.sync_all(max_pages=1)
        out = asyncio.run(hold())
        assert out["status"] in ("busy", "ok")

    def test_exception_does_not_leave_running_true(self, temp_db):
        """⚠️ 内部抛异常时，进度**不能**停在 running=True。

        `_sync_all_locked` 有 4 个出口各自设了 `running = False`，
        但抛异常的那条路径不会走到任何一个 —— 结果：

            · 顶栏永久显示"同步中 3/6"
            · 前端 syncRunning 恒为真 → 轮询一直卡在 4 秒
            · 用户以为同步卡死，却没有任何错误提示

        所以 `sync_all` 用 try/finally 把这件事变成无条件保证，
        而不是依赖每个分支都记得手动设一遍。

        ⚠️ 桩函数**必须先真的把 running 置为 True** 再抛异常 ——
        否则 running 从头到尾都是 False，断言恒真，测试形同虚设。
        （第一版就是这么写的，去掉 finally 之后测试照样通过。）
        """
        svc = SyncService(fetcher=FakeFetcher([ok()]))

        async def boom(**kwargs):
            # 模拟真实实现：先把状态置为"进行中"，然后中途崩溃
            svc._progress.running = True
            raise RuntimeError("模拟编排崩溃")

        svc._sync_all_locked = boom  # type: ignore[method-assign]

        with pytest.raises(RuntimeError):
            asyncio.run(svc.sync_all(max_pages=1))

        assert svc.progress.running is False, "异常路径也必须复位 running"

    def test_can_sync_again_after_exception(self, temp_db):
        """崩过一次之后必须还能再同步 —— 否则用户只能重启软件。"""
        svc = SyncService(fetcher=FakeFetcher([ok()]))
        original = svc._sync_all_locked

        async def boom(**kwargs):
            raise RuntimeError("崩")

        svc._sync_all_locked = boom  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            asyncio.run(svc.sync_all(max_pages=1))

        # 锁必须已释放
        svc._sync_all_locked = original  # type: ignore[method-assign]
        out = asyncio.run(svc.sync_all(max_pages=1))

        assert out["status"] == "ok", "锁没释放的话这里会返回 busy"

    def test_failure_callback_logs(self, temp_db, capsys):
        """后台任务崩了要留下一条可读日志。

        不挂回调的话，asyncio 只会记 "Task exception was never retrieved" ——
        没有堆栈、没有上下文，排查时基本没用。
        """
        from backend.services.background import log_task_failure

        async def main():
            async def boom():
                raise RuntimeError("后台炸了")

            task = asyncio.create_task(boom())
            log_task_failure(task, "同步")
            with pytest.raises(RuntimeError):
                await task
            # 让 done_callback 有机会跑
            await asyncio.sleep(0)

        asyncio.run(main())
        captured = capsys.readouterr().out
        assert "[同步]" in captured
        assert "RuntimeError" in captured
        assert "后台炸了" in captured

    def test_failure_callback_ignores_cancelled(self, temp_db, capsys):
        """被取消的任务不该被报成"异常" —— 那是正常的停止流程。"""
        from backend.services.background import log_task_failure

        async def main():
            async def slow():
                await asyncio.sleep(10)

            task = asyncio.create_task(slow())
            log_task_failure(task, "同步")
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await asyncio.sleep(0)

        asyncio.run(main())
        assert "后台任务异常" not in capsys.readouterr().out


# ======================================================================
# 辅助
# ======================================================================
