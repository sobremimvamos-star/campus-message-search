"""数据访问层测试，重点是**混合全文搜索**。

用真实抓取的 20 条通知做种子数据，验证：
  · 中文子串搜索能命中（这是 unicode61 分词器做不到的）
  · 1~2 字查询回退到 LIKE 后仍能命中
  · 去重、筛选、排序、统计
"""

from __future__ import annotations

from datetime import date

import pytest

from backend.repository.notice_repo import NoticeQuery, NoticeRepository, notice_repo


# ======================================================================
# 写入与去重
# ======================================================================
class TestInsert:
    def test_inserts_real_notices(self, seeded_db):
        assert notice_repo.count() == 20

    def test_duplicate_insert_is_skipped(self, seeded_db):
        """同样的通知再插一次，应全部被指纹拦住。"""
        import json
        from pathlib import Path

        from backend.collector.types import RawNotice

        fixtures = Path(__file__).parent / "fixtures"
        expected = json.loads((fixtures / "expected.json").read_text(encoding="utf-8"))
        base = "https://nbw.sztu.edu.cn/"
        again = [
            RawNotice(
                title=e["title"],
                url=base + e["url"],
                site_category=e["category"],
                department=e["department"],
                publish_date=date.fromisoformat(e["date"]),
            )
            for e in expected
        ]

        inserted, skipped = notice_repo.insert_many(1, again)
        assert inserted == 0
        assert skipped == 20
        assert notice_repo.count() == 20

    def test_empty_db_flag(self, temp_db):
        assert notice_repo.is_empty()

    def test_not_empty_after_seed(self, seeded_db):
        assert not notice_repo.is_empty()


# ======================================================================
# 混合搜索 —— 本项目的检索核心
# ======================================================================
class TestSearch:
    def _search(self, term: str):
        rows, total = notice_repo.list(NoticeQuery(search=term, page_size=100))
        return rows, total

    def test_long_chinese_query_hits_via_fts(self, seeded_db):
        """>=3 字走 FTS5 trigram 索引。

        这条是核心验证：若用 unicode61 分词器，这里会是 0 命中。
        """
        rows, total = self._search("奖学金")
        assert total > 0, "中文三字词搜索应命中（trigram 索引）"
        assert all("奖学金" in r["title"] for r in rows)

    def test_four_char_query(self, seeded_db):
        rows, total = self._search("国家奖学金")
        assert total > 0
        assert all("国家奖学金" in r["title"] for r in rows)

    def test_short_query_falls_back_to_like(self, seeded_db):
        """2 字查询 trigram 无法索引，必须回退 LIKE 才有结果。

        中文里两字高频词极多（选课、考试、讲座…），
        若不回退，用户会误以为"搜不到就是没有"。
        """
        rows, total = self._search("科研")
        assert total > 0, "2 字查询应通过 LIKE 回退命中"
        assert all("科研" in (r["title"] or "") or "科研" in (r["department"] or "")
                   for r in rows)

    def test_single_char_query(self, seeded_db):
        rows, total = self._search("学")
        assert total > 0, "单字查询也应命中"

    def test_search_matches_department(self, seeded_db):
        rows, total = self._search("人力资源部")
        assert total > 0
        assert all("人力资源部" in r["department"] for r in rows)

    def test_search_no_match_returns_empty(self, seeded_db):
        rows, total = self._search("量子纠缠超导材料")
        assert total == 0
        assert rows == []

    def test_search_with_quotes_does_not_crash(self, seeded_db):
        """用户输入含引号时不能让 FTS5 语法错误炸掉整个请求。"""
        for term in ['"奖学金"', "a\"b", "奖学金\"", "'", "%", "_"]:
            notice_repo.list(NoticeQuery(search=term, page_size=10))

    def test_search_empty_string_returns_all(self, seeded_db):
        _, total = self._search("")
        assert total == 20

    def test_search_whitespace_only(self, seeded_db):
        _, total = self._search("   ")
        assert total == 20


# ======================================================================
# 筛选与排序
# ======================================================================
class TestFilterSort:
    def test_filter_by_category(self, seeded_db):
        rows, total = notice_repo.list(NoticeQuery(category="科研", page_size=50))
        assert total == 3
        assert all(r["site_category"] == "科研" for r in rows)

    def test_filter_by_status(self, seeded_db):
        rows, total = notice_repo.list(NoticeQuery(status="unread", page_size=50))
        assert total == 20  # 新入库默认未读

        first = rows[0]["id"]
        notice_repo.set_user_status(first, "read")

        _, unread = notice_repo.list(NoticeQuery(status="unread", page_size=50))
        assert unread == 19

    def test_unread_only_flag(self, seeded_db):
        _, total = notice_repo.list(NoticeQuery(unread_only=True, page_size=50))
        assert total == 20

    def test_sort_by_date_desc(self, seeded_db):
        rows, _ = notice_repo.list(NoticeQuery(sort="publish_date", order="desc",
                                               page_size=50))
        dates = [r["publish_date"] for r in rows if r["publish_date"]]
        assert dates == sorted(dates, reverse=True)

    def test_sort_by_date_asc(self, seeded_db):
        rows, _ = notice_repo.list(NoticeQuery(sort="publish_date", order="asc",
                                               page_size=50))
        dates = [r["publish_date"] for r in rows if r["publish_date"]]
        assert dates == sorted(dates)

    def test_pagination(self, seeded_db):
        p1, total = notice_repo.list(NoticeQuery(page=1, page_size=5))
        p2, _ = notice_repo.list(NoticeQuery(page=2, page_size=5))
        assert total == 20
        assert len(p1) == 5 and len(p2) == 5
        assert {r["id"] for r in p1}.isdisjoint({r["id"] for r in p2})

    def test_unknown_sort_key_is_ignored(self, seeded_db):
        """非法排序字段不能造成 SQL 注入，应静默回退到默认排序。"""
        rows, total = notice_repo.list(
            NoticeQuery(sort="; DROP TABLE notices; --", page_size=5)  # type: ignore[arg-type]
        )
        assert total == 20
        assert len(rows) == 5
        assert notice_repo.count() == 20  # 表还在

    def test_deadline_filter_excludes_null(self, seeded_db):
        """没有截止时间的通知不应出现在"即将截止"里。"""
        rows, total = notice_repo.list(
            NoticeQuery(deadline_within_days=7, page_size=50)
        )
        assert total == 0  # 种子数据尚未跑 AI，全部无截止时间


# ======================================================================
# 更新
# ======================================================================
class TestUpdate:
    def test_set_status_returns_true_when_found(self, seeded_db):
        rows, _ = notice_repo.list(NoticeQuery(page_size=1))
        assert notice_repo.set_user_status(rows[0]["id"], "starred") is True

    def test_set_status_missing_id(self, seeded_db):
        assert notice_repo.set_user_status(999999, "read") is False

    def test_bulk_status(self, seeded_db):
        rows, _ = notice_repo.list(NoticeQuery(page_size=5))
        ids = [r["id"] for r in rows]
        n = notice_repo.set_user_status_bulk(ids, "read")
        assert n == 5

    def test_bulk_status_empty_list(self, seeded_db):
        assert notice_repo.set_user_status_bulk([], "read") == 0

    def test_save_content(self, seeded_db):
        rows, _ = notice_repo.list(NoticeQuery(page_size=1))
        nid = rows[0]["id"]
        notice_repo.save_content(nid, "<p>正文</p>", "正文内容")
        got = notice_repo.get(nid)
        assert got["content_text"] == "正文内容"
        assert got["content_fetched"] == 1

    def test_save_ai_result(self, seeded_db):
        rows, _ = notice_repo.list(NoticeQuery(page_size=1))
        nid = rows[0]["id"]
        notice_repo.save_ai_result(
            nid,
            category="竞赛",
            summary="一句话摘要",
            deadline=date(2026, 10, 20),
            importance=5,
            target_audience="全体学生",
            model="test-model",
            prompt_version="v2",
        )
        got = notice_repo.get(nid)
        assert got["ai_category"] == "竞赛"
        assert got["ai_deadline"] == date(2026, 10, 20)
        assert got["ai_status"] == "done"
        assert got["ai_prompt_version"] == "v2"

    def test_ai_result_updates_search_index(self, seeded_db):
        """AI 回写后，新内容应立刻能被搜到（验证 FTS 触发器生效）。"""
        rows, _ = notice_repo.list(NoticeQuery(page_size=1))
        nid = rows[0]["id"]
        notice_repo.save_content(nid, "<p>x</p>", "这是一个关于量子计算的前沿报告")

        hits, total = notice_repo.list(NoticeQuery(search="量子计算", page_size=10))
        assert total == 1
        assert hits[0]["id"] == nid


# ======================================================================
# 统计
# ======================================================================
class TestStats:
    def test_stats_counts(self, seeded_db):
        s = notice_repo.stats()
        assert s["total"] == 20
        assert s["unread"] == 20
        assert s["ai_pending"] == 20
        assert s["ai_done"] == 0

    def test_stats_by_category(self, seeded_db):
        s = notice_repo.stats()
        cats = {c["category"]: c["count"] for c in s["by_category"]}
        assert cats["科研"] == 3
        assert cats["学工"] == 6
        assert sum(cats.values()) == 20

    def test_stats_on_empty_db(self, temp_db):
        s = notice_repo.stats()
        assert s["total"] == 0
        assert s["by_category"] == []

    def test_stats_has_urgent_window(self, temp_db):
        """`due_urgent` 是 3 天窗口，`due_soon` 是 7 天窗口。

        界面上的紧迫度本来就是两级的（≤3 天红、≤7 天黄）。
        只给一个 7 天的数字，公仔就分不清"还有 2 天"和"还有 6 天"——
        两者同等对待，公仔会**持续无差别着急**，
        久了对它就没感觉了（警报疲劳）。
        """
        from datetime import timedelta

        from backend.collector.types import RawNotice
        from backend.repository.source_repo import source_repo

        sid = source_repo.create(name="t", url="https://x/")
        today = date.today()
        offsets = [1, 2, 5, 6]          # 两条紧急（≤3）、两条临近（4~7）
        notices = [
            RawNotice(title=f"通知{i}", url=f"https://x/{i}", publish_date=today)
            for i in range(len(offsets))
        ]
        _, _, ids = notice_repo.insert_many(sid, notices, return_ids=True)
        for nid, off in zip(ids, offsets):
            notice_repo.save_ai_result(
                nid, category="教务", summary="x", deadline=today + timedelta(days=off),
                importance=3, target_audience="", model="t", prompt_version="v1",
            )

        s = notice_repo.stats()
        assert s["due_urgent"] == 2, f"3 天内应有 2 条，实际 {s['due_urgent']}"
        assert s["due_soon"] == 4, f"7 天内应有 4 条，实际 {s['due_soon']}"
        assert s["due_urgent"] <= s["due_soon"], "紧急数不可能多于临近数"

    def test_stats_urgent_excludes_overdue(self, temp_db):
        """过期的不能算进"紧急" —— 和列表筛选同一套口径。"""
        from datetime import timedelta

        from backend.collector.types import RawNotice
        from backend.repository.source_repo import source_repo

        sid = source_repo.create(name="t", url="https://x/")
        _, _, ids = notice_repo.insert_many(
            sid, [RawNotice(title="早就过期了", url="https://x/old")], return_ids=True
        )
        notice_repo.save_ai_result(
            ids[0], category="教务", summary="x",
            deadline=date.today() - timedelta(days=5),
            importance=3, target_audience="", model="t", prompt_version="v1",
        )

        s = notice_repo.stats()
        assert s["due_urgent"] == 0
        assert s["due_soon"] == 0


# ======================================================================
# 截止时间筛选 —— 曾经混进已过期的通知
# ======================================================================
class TestDeadlineFilter:
    """`deadline_within` 必须**同时有上下界**。

    第一版只写了上界（`<= now + N days`），结果一年前过期的通知
    也会出现在「即将截止」里 —— 而这个功能的全部意义就是
    "别漏掉截止时间"，混进已过期的条目正好把最该看的东西淹掉。

    同时侧栏的 due_soon 计数（stats()）一直是有下界的，
    所以还出现了"侧栏说 2 条、列表给 4 条"的不一致。
    """

    @pytest.fixture
    def deadlines(self, temp_db):
        """造 4 条：昨天过期 / 今天 / 3 天后 / 一年前过期。"""
        from datetime import timedelta

        from backend.collector.types import RawNotice
        from backend.repository.source_repo import source_repo

        sid = source_repo.create(name="t", url="https://x/")
        today = date.today()
        titles = ["昨天截止", "今天截止", "三天后截止", "一年前过期"]
        offsets = [-1, 0, 3, -365]

        notices = [
            RawNotice(title=t, url=f"https://x/{i}", publish_date=today)
            for i, t in enumerate(titles)
        ]
        _, _, ids = notice_repo.insert_many(sid, notices, return_ids=True)

        for nid, off in zip(ids, offsets):
            notice_repo.save_ai_result(
                nid, category="教务", summary="x",
                deadline=today + timedelta(days=off),
                importance=3, target_audience="", model="t", prompt_version="v1",
            )
        return sid

    def test_overdue_excluded(self, deadlines):
        rows, total = notice_repo.list(
            NoticeQuery(deadline_within_days=7, page_size=50)
        )
        titles = {r["title"] for r in rows}

        assert total == 2, f"只应有『今天截止』和『三天后截止』，实际 {total}"
        assert titles == {"今天截止", "三天后截止"}
        assert "一年前过期" not in titles, "过期的通知不该出现在『即将截止』里"
        assert "昨天截止" not in titles, "昨天已过期，同样不该出现"

    def test_matches_sidebar_count(self, deadlines):
        """列表条数必须和侧栏的 due_soon 计数一致。

        两个数字来自不同的 SQL（list 的 where 与 stats 的 CASE WHEN），
        只要有一边漏了下界就会对不上 —— 而用户会同时看到这两个数字。
        """
        _, total = notice_repo.list(NoticeQuery(deadline_within_days=7, page_size=50))
        assert total == notice_repo.stats()["due_soon"]

    def test_all_overdue_gives_empty(self, temp_db):
        """全部过期时应返回空，而不是把过期的都列出来。"""
        from datetime import timedelta

        from backend.collector.types import RawNotice
        from backend.repository.source_repo import source_repo

        sid = source_repo.create(name="t", url="https://x/")
        _, _, ids = notice_repo.insert_many(
            sid, [RawNotice(title="很早以前的通知", url="https://x/1")],
            return_ids=True,
        )
        notice_repo.save_ai_result(
            ids[0], category="教务", summary="x",
            deadline=date.today() - timedelta(days=100),
            importance=3, target_audience="", model="t", prompt_version="v1",
        )

        _, total = notice_repo.list(NoticeQuery(deadline_within_days=7, page_size=50))
        assert total == 0


# ======================================================================
# 数据版本 —— 前端判断"要不要重新拉列表"的判据
# ======================================================================
class TestDataRevision:
    """`data_revision` 必须对"内容变化"敏感、对"用户操作"不敏感。

    前端拿它当刷新信号：
      · 太迟钝 → AI 摘要不会自动出现（最初用"通知总数"就是这个问题）
      · 太敏感 → 每点开一条通知列表就整表重拉，界面不停跳动
    """

    def test_empty_db(self, temp_db):
        assert notice_repo.data_revision() == "0:0:0"

    def test_changes_when_notice_inserted(self, seeded_db):
        before = notice_repo.data_revision()
        from backend.collector.types import RawNotice

        notice_repo.insert_many(
            1, [RawNotice(title="新通知", url="https://x/new")]
        )
        assert notice_repo.data_revision() != before

    def test_changes_when_ai_completes(self, seeded_db):
        """⚠️ 这一条是关键：AI 分析完成**不改变通知总数**。

        最初前端用总数当判据，于是卡片上的 AI 摘要永远不会自己补上 ——
        用户必须手动切筛选才能看到，破坏了「AI 标签淡入」的设计。
        """
        before = notice_repo.data_revision()
        total_before = notice_repo.count()

        notice_repo.save_ai_result(
            1, category="科研", summary="摘要", deadline=None,
            importance=3, target_audience="", model="t", prompt_version="v1",
        )

        assert notice_repo.count() == total_before, "总数确实没变"
        assert notice_repo.data_revision() != before, "但数据版本必须变"

    def test_changes_when_content_fetched(self, seeded_db):
        """正文抓完同样不改变总数，也必须被 revision 捕获。"""
        before = notice_repo.data_revision()
        notice_repo.save_content(1, "<p>x</p>", "正文内容")
        assert notice_repo.data_revision() != before

    def test_unchanged_by_user_status(self, seeded_db):
        """⚠️ 标记已读/收藏**不能**改变 revision。

        否则用户每点开一条通知都会触发整表刷新，列表不停跳动，
        而数据其实没变。那些操作前端已经本地改过了。
        """
        before = notice_repo.data_revision()

        notice_repo.set_user_status(1, "read")
        assert notice_repo.data_revision() == before

        notice_repo.set_user_status(2, "starred")
        assert notice_repo.data_revision() == before

        notice_repo.set_user_status_bulk([3, 4], "ignored")
        assert notice_repo.data_revision() == before

    def test_idempotent(self, seeded_db):
        """同一个状态读两次必须得到同一个值 —— 否则前端会以为数据一直在变。"""
        assert notice_repo.data_revision() == notice_repo.data_revision()


# ======================================================================
# 时区 —— "今天"必须是本地日期
# ======================================================================
class TestLocalDate:
    """SQLite 的 `date('now')` 返回 **UTC** 日期，不是本地日期。

    ⚠️ 这个 bug **只在本地时间 00:00~08:00 之间发作**（东八区）：
    那段时间里 UTC 还停在前一天，于是"今天截止"的通知被判成未来，
    "昨天刚过期"的被判成今天到期，仍然出现在「即将截止」里。
    白天怎么测都发现不了 —— 我就是在凌晨 01:19 跑测试才撞上的。

    这与前端 `new Date('2026-10-05')` 被当成 UTC 解析（HANDOFF 坑 #25）
    是同一个问题的两半：**跨时区做日期比较，两边都得说清用哪个时区**。

    修法是显式加 `'localtime'` 修饰符，见 notice_repo._TODAY。
    """

    def test_sqlite_today_matches_python_today(self, temp_db):
        """核心不变量：SQLite 算出的"今天"必须等于 Python 算出的今天。

        这条测试直接比对两个日期。修之前它会在凌晨失败 ——
        那正是发现问题的时刻。
        """
        from backend.db.database import get_connection
        from backend.repository.notice_repo import _TODAY

        sqlite_today = get_connection().execute(
            f"SELECT {_TODAY} AS d"
        ).fetchone()["d"]

        assert sqlite_today == date.today().isoformat(), (
            f"SQLite 认为是 {sqlite_today}，Python 认为是 {date.today()}。\n"
            "    多半是又有人把 _TODAY 写回了 date('now')（那是 UTC）。"
        )

    def test_today_constant_uses_localtime(self):
        """常量里必须带 'localtime' 修饰符。

        上面那条测试比这条强，但它依赖"当前时刻正好在会出错的时段"。
        这条是静态检查，任何时刻都能挡住回退。
        """
        from backend.repository.notice_repo import _TODAY

        assert "localtime" in _TODAY, (
            f"_TODAY = {_TODAY!r} 没有 'localtime' 修饰符，"
            "会在凌晨算错日期"
        )

    def test_no_bare_date_now_in_queries(self):
        """仓库层不该再出现裸的 `date('now')`（没有 localtime 的）。

        用静态扫描而不是运行时断言 —— 将来新增查询时也能挡住。
        """
        import inspect

        from backend.repository import notice_repo as mod

        source = inspect.getsource(mod)
        # 允许出现在注释与说明里，只看真正拼进 SQL 的字符串
        offenders = [
            line.strip()
            for line in source.splitlines()
            if "date('now')" in line
            and not line.strip().startswith("#")
            and "⚠️" not in line
            and "'localtime'" not in line
        ]
        assert not offenders, (
            "发现没有 localtime 修饰符的 date('now')：\n  "
            + "\n  ".join(offenders)
        )


# ======================================================================
# 增量同步辅助
# ======================================================================
class TestIncremental:
    def test_recent_fingerprints(self, seeded_db):
        fps = notice_repo.recent_fingerprints(source_id=1, limit=60)
        assert len(fps) == 20

    def test_recent_fingerprints_respects_limit(self, seeded_db):
        fps = notice_repo.recent_fingerprints(source_id=1, limit=5)
        assert len(fps) == 5

    def test_recent_fingerprints_other_source(self, seeded_db):
        assert notice_repo.recent_fingerprints(source_id=999) == set()
