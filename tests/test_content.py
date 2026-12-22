"""正文抓取测试。

**用假 fetcher 注入，不启动浏览器。**
真实链路由 verify_content.py 手工验证（需登录）。

样本说明：
    `fixtures/detail_page.html` 目前是**按博达结构构造的样本**，
    等 verify_content.py 抓到真实详情页后会替换掉。
    测试断言写的是**结构性质**（能提取到正文、日期、附件），
    不是具体文字，所以替换样本后依然有效。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from backend.collector.fetchers.base import BaseFetcher
from backend.collector.parsers.boda_cms import BodaCMSParser
from backend.collector.types import FetchResult, PageKind
from backend.repository.notice_repo import NoticeQuery, notice_repo
from backend.services.content_service import ContentService

FIXTURES = Path(__file__).parent / "fixtures"
DETAIL_HTML = (FIXTURES / "detail_page.html").read_text(encoding="utf-8")
LIST_HTML = (FIXTURES / "list_page.html").read_text(encoding="utf-8")

# 本样本里明确写了 "请各参赛团队于2026年10月20日前..."
SAMPLE_DEADLINE = "2026-10-20"


# ======================================================================
# 假 fetcher
# ======================================================================
class FakeFetcher(BaseFetcher):
    def __init__(self, responses=None, auth_state: str = "ok") -> None:
        self.responses = list(responses or [])
        self.auth_state = auth_state
        self.auth_detail = ""
        self.calls: list[str] = []

    async def start(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def check_auth(self) -> PageKind:
        return PageKind.DETAIL_OK

    async def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        if not self.responses:
            return FetchResult(status="error", message="没有更多预设响应", url=url)
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return FetchResult(status=r.status, html=r.html, message=r.message, url=url or r.url)


def ok(html: str = DETAIL_HTML) -> FetchResult:
    return FetchResult(status="ok", html=html, url="")


@pytest.fixture(autouse=True)
def zero_interval(temp_db, monkeypatch):
    """把页间间隔设为 0。

    生产环境默认 2.5 秒（避免触发 WAF 风控），
    但测试里没必要真的等待 —— 否则一个用例要跑十几秒。
    """
    from backend.config import settings
    from backend.repository.source_repo import source_repo

    source_repo.update(1, page_interval=0.0)
    monkeypatch.setattr(settings, "page_interval_seconds", 0.0)
    yield


# ======================================================================
# 解析器：详情页
# ======================================================================
class TestParseDetail:
    @pytest.fixture
    def detail(self):
        parser = BodaCMSParser()
        return parser.parse_detail(DETAIL_HTML, "https://nbw.sztu.edu.cn/info/1/2.htm")

    def test_extracts_content(self, detail):
        assert not detail.is_empty
        assert len(detail.content_text) > 200

    def test_content_has_key_info(self, detail):
        """正文必须包含关键信息，不能只剩导航。"""
        assert "挑战杯" in detail.content_text
        assert "参赛对象" in detail.content_text

    def test_extracts_title(self, detail):
        assert "挑战杯" in detail.title
        # 站点名后缀应被剥掉
        assert "深圳技术大学" not in detail.title

    def test_extracts_publish_date(self, detail):
        from datetime import date

        assert detail.publish_date == date(2026, 9, 30)

    def test_extracts_attachments(self, detail):
        assert len(detail.attachments) == 2
        names = [a.name for a in detail.attachments]
        assert any("申报书" in n for n in names)
        assert any(".xlsx" in n or "汇总表" in n for n in names)

    def test_attachment_urls_absolute(self, detail):
        for a in detail.attachments:
            assert a.url.startswith("https://")

    def test_empty_html(self):
        parser = BodaCMSParser()
        assert parser.parse_detail("").is_empty

    def test_html_without_content_container(self):
        parser = BodaCMSParser()
        d = parser.parse_detail("<html><body><p>没有正文容器</p></body></html>")
        assert d.is_empty

    def test_list_page_has_no_detail_content(self):
        """把列表页当详情页解析应返回空，而不是乱抓一通。"""
        parser = BodaCMSParser()
        d = parser.parse_detail(LIST_HTML, "https://nbw.sztu.edu.cn/")
        # 列表页没有 v_news_content，应返回空
        assert d.is_empty


# ======================================================================
# 正文里的截止时间能被规则引擎抽到（本节核心价值）
# ======================================================================
class TestDeadlineFromContent:
    def test_rule_engine_finds_deadline_in_real_content(self):
        """这是加正文抓取的**主要收益**：能抽到截止时间了。

        没有正文时（只有标题），60 条真实通知中 0 条能抽到截止时间。
        """
        from backend.ai.rule_engine import RuleEngine

        parser = BodaCMSParser()
        detail = parser.parse_detail(DETAIL_HTML)
        engine = RuleEngine()

        result = engine.analyze(
            title="关于开展2026年“挑战杯”全国大学生课外学术科技作品竞赛校内选拔的通知",
            content=detail.content_text,
        )

        assert result.deadline is not None, "正文里明明有'2026年10月20日前'"
        assert result.deadline.isoformat() == SAMPLE_DEADLINE
        assert result.category == "竞赛"

    def test_summary_comes_from_content_not_title(self):
        """有正文后，摘要应是正文的概括，而不是标题复制。"""
        from backend.ai.rule_engine import RuleEngine

        parser = BodaCMSParser()
        detail = parser.parse_detail(DETAIL_HTML)
        engine = RuleEngine()

        title = "关于开展挑战杯校内选拔的通知"
        summary = engine.make_summary(title, detail.content_text)

        assert summary != title, "摘要不应等于标题"
        assert len(summary) > 5


# ======================================================================
# 正文抓取服务
# ======================================================================
class TestContentService:
    def _target_ids(self, n=1):
        rows, _ = notice_repo.list(NoticeQuery(page_size=n))
        return [r["id"] for r in rows]

    def test_fetch_one_saves_content(self, seeded_db):
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        nid = self._target_ids(1)[0]

        result = asyncio.run(svc.fetch_one(nid))

        assert result.success
        assert result.chars > 200

        row = notice_repo.get(nid)
        assert row["content_fetched"] == 1
        assert row["content_text"]
        assert "挑战杯" in row["content_text"]

    def test_fetch_saves_attachments(self, seeded_db):
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        nid = self._target_ids(1)[0]
        asyncio.run(svc.fetch_one(nid))

        row = notice_repo.get(nid)
        assert row["attachments"]
        import json

        attachments = json.loads(row["attachments"])
        assert len(attachments) == 2
        assert all("url" in a and "name" in a for a in attachments)

    def test_content_becomes_searchable(self, seeded_db):
        """正文入库后应立刻能被搜索到（FTS 触发器生效）。"""
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        nid = self._target_ids(1)[0]
        asyncio.run(svc.fetch_one(nid))

        _, total = notice_repo.list(NoticeQuery(search="挑战杯", page_size=10))
        assert total >= 1

    def test_fetch_one_missing_notice(self, temp_db):
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        result = asyncio.run(svc.fetch_one(999999))
        assert not result.success
        assert "不存在" in result.message

    def test_fetch_one_no_url(self, seeded_db):
        from backend.db.database import transaction

        with transaction() as conn:
            conn.execute("UPDATE notices SET url = NULL WHERE id = 1")
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        result = asyncio.run(svc.fetch_one(1))
        assert not result.success
        assert "链接" in result.message

    # ---- 认证与拦截的处理 ----
    def test_login_required_stops_batch(self, seeded_db):
        """认证失效时必须立即停止整批，不要继续撞墙。"""
        svc = ContentService(
            fetcher=FakeFetcher([FetchResult(status="login_required", message="需登录")])
        )
        out = asyncio.run(svc.fetch_pending(budget=10))

        assert out["status"] == "ok"
        assert out["progress"]["stopped_reason"] == "login_required"
        assert out["progress"]["done"] <= 1     # 第一条就停

    def test_waf_blocked_stops_batch(self, seeded_db):
        svc = ContentService(
            fetcher=FakeFetcher([FetchResult(status="waf_blocked", message="被拦截")])
        )
        out = asyncio.run(svc.fetch_pending(budget=10))
        assert out["progress"]["stopped_reason"] == "waf_blocked"

    def test_fetch_pending_respects_budget(self, seeded_db):
        """预算上限必须生效 —— 这是速率控制的核心。"""
        fake = FakeFetcher([ok()])
        svc = ContentService(fetcher=fake)
        asyncio.run(svc.fetch_pending(budget=3))

        assert len(fake.calls) == 3
        assert notice_repo.content_stats()["fetched"] == 3

    def test_fetch_pending_no_targets(self, temp_db):
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        out = asyncio.run(svc.fetch_pending(budget=10))
        assert out["status"] == "ok"
        assert "没有待抓取" in out["message"]

    def test_failure_recorded_and_retried_then_given_up(self, seeded_db):
        """连续失败达上限后不再重试，避免反复撞同一个坏链接。"""
        from backend.services.content_service import MAX_CONTENT_ATTEMPTS

        nid = self._target_ids(1)[0]

        # 抓满失败次数
        for _ in range(MAX_CONTENT_ATTEMPTS):
            svc = ContentService(
                fetcher=FakeFetcher([FetchResult(status="error", message="超时")])
            )
            asyncio.run(svc.fetch_one(nid))

        row = notice_repo.get(nid)
        assert row["content_attempts"] == MAX_CONTENT_ATTEMPTS
        assert row["content_fetched"] == 0

        # 之后不应再被列入目标
        targets = notice_repo.list_without_content(limit=50)
        assert nid not in [t["id"] for t in targets]

    def test_empty_parse_counts_as_failure(self, seeded_db):
        """页面能打开但没正文 → 记为失败，不应误判为成功。"""
        svc = ContentService(fetcher=FakeFetcher([ok("<html><body>空页面</body></html>")]))
        nid = self._target_ids(1)[0]
        result = asyncio.run(svc.fetch_one(nid))

        assert not result.success
        assert "未解析到正文" in result.message
        assert notice_repo.get(nid)["content_attempts"] == 1

    def test_success_resets_attempt_counter(self, seeded_db):
        nid = self._target_ids(1)[0]

        svc = ContentService(fetcher=FakeFetcher([FetchResult(status="error", message="超时")]))
        asyncio.run(svc.fetch_one(nid))
        assert notice_repo.get(nid)["content_attempts"] == 1

        svc = ContentService(fetcher=FakeFetcher([ok()]))
        asyncio.run(svc.fetch_one(nid))
        assert notice_repo.get(nid)["content_attempts"] == 0

    def test_successful_fetch_queues_for_ai(self, seeded_db):
        """抓到正文后应自动排入 AI 队列。"""
        from backend.tasks.task_queue import TaskQueue

        svc = ContentService(fetcher=FakeFetcher([ok()]))
        out = asyncio.run(svc.fetch_pending(budget=2))

        assert out["queued_for_ai"] >= 1
        assert TaskQueue().stats()["pending"] >= 1

    def test_progress_reported(self, seeded_db):
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        asyncio.run(svc.fetch_pending(budget=2))

        p = svc.progress
        assert p.running is False
        assert p.total == 2
        assert p.done == 2
        assert p.ok == 2
        assert p.to_dict()["percent"] == 100

    def test_status_shape(self, seeded_db):
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        status = svc.status()
        for key in ("progress", "stats", "budget", "interval_seconds", "max_attempts"):
            assert key in status
        assert status["stats"]["total"] == 20

    def test_cancel_without_running(self, seeded_db):
        svc = ContentService(fetcher=FakeFetcher([ok()]))
        assert svc.cancel() is False

    # ---- 降级：正文彻底抓不到时仍做分析 ----
    def test_permanent_failure_degrades_to_title_only(self, seeded_db):
        """正文抓满失败次数后，仍应基于标题做一次分析。

        为什么：没有正文的分析质量差，但**比没有好** ——
        用户至少能看到分类。一直不分析的话，这条通知
        永远没有标签，看起来像坏了。
        """
        from backend.services.content_service import MAX_CONTENT_ATTEMPTS
        from backend.tasks.task_queue import TaskQueue

        nid = self._target_ids(1)[0]
        q = TaskQueue()

        for i in range(MAX_CONTENT_ATTEMPTS):
            svc = ContentService(
                fetcher=FakeFetcher([FetchResult(status="error", message="超时")])
            )
            asyncio.run(svc.fetch_one(nid))

            if i < MAX_CONTENT_ATTEMPTS - 1:
                # 还没到上限，不应降级
                assert q.stats()["pending"] == 0, f"第 {i+1} 次失败就降级了"

        # 到达上限，应已排队做 AI
        assert q.stats()["pending"] == 1
        assert "仅基于标题" in (notice_repo.get(nid)["ai_error"] or "")

    def test_degrade_does_not_requeue_done_notice(self, seeded_db):
        """已经分析过的通知，正文失败也不应重复排队。"""
        from backend.repository.notice_repo import notice_repo as nr
        from backend.services.content_service import MAX_CONTENT_ATTEMPTS

        nid = self._target_ids(1)[0]
        nr.save_ai_result(
            nid, category="教务", summary="已有结果", deadline=None,
            importance=3, target_audience="", model="t", prompt_version="v1",
        )

        for _ in range(MAX_CONTENT_ATTEMPTS):
            svc = ContentService(
                fetcher=FakeFetcher([FetchResult(status="error", message="超时")])
            )
            asyncio.run(svc.fetch_one(nid))

        from backend.tasks.task_queue import TaskQueue

        assert TaskQueue().stats()["pending"] == 0

    def test_unexpected_exception_does_not_leave_running_true(self, seeded_db):
        """⚠️ 后台任务抛异常时，进度**不能**停在 running=True。

        这是后台 asyncio 任务的通病：未捕获的异常不会弹到界面上，
        只会被 asyncio 记一条 "Task exception was never retrieved"。
        如果 `progress.running` 停在 True：

            · 顶栏永久显示"抓正文 12/40"，进度条再也不动
            · 前端 contentRunning 恒为真 → 轮询一直卡在 4 秒
            · 用户以为程序卡死，却没有任何错误提示

        调度器早就为同类问题加过保护（见 test_tick_swallows_exceptions），
        内容服务这里原本漏了。

        ⚠️ 桩函数**必须先真的把 running 置为 True** 再抛异常 ——
        否则 running 从头到尾都是 False，那条断言恒真、形同虚设。
        """
        svc = ContentService(fetcher=FakeFetcher([ok()]))

        # 让内部实现抛一个非预期异常
        async def boom(**kwargs):
            # 模拟真实实现：先把状态置为"进行中"，然后中途崩溃
            svc._progress.running = True
            raise RuntimeError("模拟内部崩溃")

        svc._fetch_pending_locked = boom  # type: ignore[method-assign]

        result = asyncio.run(svc.fetch_pending(budget=1))

        assert result["status"] == "error"
        assert "RuntimeError" in result["message"]
        assert svc.progress.running is False, "不能带着 running=True 退出"
        assert svc.progress.stopped_reason == "error"
        assert svc.progress.finished_at, "结束时间要写上，否则界面显示不出'已结束'"

    def test_can_start_again_after_crash(self, seeded_db):
        """崩溃之后必须还能再启动一次 —— 否则用户只能重启软件。"""
        svc = ContentService(fetcher=FakeFetcher([ok()]))

        async def boom(**kwargs):
            raise RuntimeError("崩")

        original = svc._fetch_pending_locked
        svc._fetch_pending_locked = boom  # type: ignore[method-assign]
        asyncio.run(svc.fetch_pending(budget=1))

        # 恢复正常实现后应能重新跑
        svc._fetch_pending_locked = original  # type: ignore[method-assign]
        result = asyncio.run(svc.fetch_pending(budget=1))

        assert result.get("status") != "busy", "锁应该已释放"
        assert svc.progress.running is False

    def test_cancel_flag_reset_on_restart(self, seeded_db):
        """停止之后重新启动，取消标记必须被清掉。

        否则新任务一开始就会立刻检测到 `_cancelled=True` 然后退出，
        表现为"点了抓取但什么都没发生"。

        （`start_background` 需要事件循环才能起任务，所以这里直接
        验证标记本身 —— 那才是这条测试关心的东西。）
        """
        svc = ContentService(fetcher=FakeFetcher([ok()]))

        # 模拟"上一轮被取消了"
        svc._cancelled = True

        async def run():
            # start_background 里的 create_task 需要运行中的循环
            return svc.start_background(budget=1)

        assert asyncio.run(run()) is True
        assert svc._cancelled is False, "重启时必须清掉取消标记"

        # 收拾掉后台任务，避免 "Task was destroyed but it is pending"
        svc._task.cancel()


# ======================================================================
# 仓储层：正文相关
# ======================================================================
class TestContentRepository:
    def test_content_stats_on_fresh_db(self, seeded_db):
        stats = notice_repo.content_stats()
        assert stats["total"] == 20
        assert stats["fetched"] == 0
        assert stats["pending"] == 20
        assert stats["failed"] == 0

    def test_list_without_content_newest_first(self, seeded_db):
        targets = notice_repo.list_without_content(limit=5, newest_first=True)
        assert len(targets) == 5
        dates = [t["publish_date"] for t in targets if t["publish_date"]]
        assert dates == sorted(dates, reverse=True)

    def test_list_without_content_excludes_url_less(self, seeded_db):
        from backend.db.database import transaction

        with transaction() as conn:
            conn.execute("UPDATE notices SET url = NULL WHERE id = 1")
        targets = notice_repo.list_without_content(limit=50)
        assert 1 not in [t["id"] for t in targets]

    def test_save_content_updates_fts(self, seeded_db):
        notice_repo.save_content(1, "<p>x</p>", "这是一个关于量子纠缠的独特测试文本")
        _, total = notice_repo.list(NoticeQuery(search="量子纠缠", page_size=5))
        assert total == 1
