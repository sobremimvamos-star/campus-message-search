"""AI 服务层测试：任务队列、设置仓储、偏好学习。

**全部离线**，不调用真实 API。
LLM 相关的降级逻辑已在 test_ai.py 覆盖，这里测的是持久化与编排。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from backend.repository.notice_repo import notice_repo
from backend.repository.settings_repo import (
    DEFAULTS,
    SettingsRepository,
    _is_mask,
    _mask,
    settings_repo,
)
from backend.services.ai_service import AIService, PreferenceService
from backend.tasks.task_queue import TaskQueue, task_queue


# ======================================================================
# 设置仓储
# ======================================================================
class TestSettingsRepo:
    def test_defaults_when_empty(self, temp_db):
        assert settings_repo.get("theme") == "auto"
        assert settings_repo.get("sync_interval_minutes") == "120"

    def test_set_and_get(self, temp_db):
        settings_repo.set("theme", "dark")
        assert settings_repo.get("theme") == "dark"

    def test_typed_getters(self, temp_db):
        settings_repo.set("llm_timeout", "90")
        assert settings_repo.get_int("llm_timeout") == 90

        settings_repo.set("page_interval_seconds", "3.5")
        assert settings_repo.get_float("page_interval_seconds") == 3.5

        settings_repo.set("ai_enabled", "1")
        assert settings_repo.get_bool("ai_enabled") is True
        settings_repo.set("ai_enabled", "0")
        assert settings_repo.get_bool("ai_enabled") is False

    def test_bad_int_falls_back(self, temp_db):
        settings_repo.set("llm_timeout", "abc")
        assert settings_repo.get_int("llm_timeout", default=42) == 42

    def test_upsert_overwrites(self, temp_db):
        settings_repo.set("theme", "dark")
        settings_repo.set("theme", "light")
        assert settings_repo.get("theme") == "light"

    def test_all_redacts_api_key(self, temp_db):
        settings_repo.set("llm_api_key", "sk-1234567890abcdef")
        data = settings_repo.all(redact_secrets=True)

        assert "1234567890" not in str(data["llm_api_key"])
        assert data["llm_api_key_set"] is True

    def test_all_without_redaction_shows_key(self, temp_db):
        settings_repo.set("llm_api_key", "sk-abcdefghijklmn")
        data = settings_repo.all(redact_secrets=False)
        assert data["llm_api_key"] == "sk-abcdefghijklmn"

    def test_set_many_skips_empty_api_key(self, temp_db):
        """用户没改 Key 时前端回传空串，不能把真 Key 覆盖掉。"""
        settings_repo.set("llm_api_key", "sk-realkey123456")
        settings_repo.set_many({"llm_api_key": "", "llm_model": "gpt-4"})

        assert settings_repo.get("llm_api_key") == "sk-realkey123456"
        assert settings_repo.get("llm_model") == "gpt-4"

    def test_set_many_skips_masked_api_key(self, temp_db):
        """前端拿到的是掩码，原样回传时不能把掩码存进去。"""
        settings_repo.set("llm_api_key", "sk-realkey123456")
        masked = _mask("sk-realkey123456")

        settings_repo.set_many({"llm_api_key": masked})
        assert settings_repo.get("llm_api_key") == "sk-realkey123456"

    def test_set_many_ignores_unknown_keys(self, temp_db):
        n = settings_repo.set_many({"totally_unknown": "x", "theme": "dark"})
        assert n == 1
        assert settings_repo.get("theme") == "dark"

    def test_llm_configured_flag(self, temp_db):
        assert not settings_repo.llm_configured()
        settings_repo.set("llm_base_url", "https://x/v1")
        settings_repo.set("llm_api_key", "k")
        assert not settings_repo.llm_configured()
        settings_repo.set("llm_model", "m")
        assert settings_repo.llm_configured()

    def test_llm_summary_never_leaks_key(self, temp_db):
        settings_repo.set("llm_base_url", "https://x/v1")
        settings_repo.set("llm_api_key", "sk-supersecretvalue")
        settings_repo.set("llm_model", "m")

        summary = settings_repo.llm_summary()
        assert summary["configured"] is True
        assert summary["api_key_set"] is True
        assert "supersecretvalue" not in str(summary)

    @pytest.mark.parametrize(
        "secret,expected_contains",
        [("", ""), ("short", "*"), ("sk-1234567890abcdef", "sk-1")],
    )
    def test_mask(self, secret, expected_contains):
        result = _mask(secret)
        if secret:
            assert expected_contains in result
        else:
            assert result == ""

    def test_is_mask(self):
        assert _is_mask("sk-1********cdef")
        assert not _is_mask("sk-realkey")

    def test_all_defaults_present(self, temp_db):
        data = settings_repo.all()
        for key in DEFAULTS:
            assert key in data, f"缺少默认项：{key}"


# ======================================================================
# 任务队列
# ======================================================================
class TestTaskQueue:
    def test_enqueue_and_claim(self, seeded_db):
        q = TaskQueue()
        assert q.enqueue([1, 2, 3]) == 3

        task = q.claim()
        assert task is not None
        assert task.notice_id in (1, 2, 3)
        assert task.status == "running"

    def test_claim_marks_running(self, seeded_db):
        q = TaskQueue()
        q.enqueue([1])
        q.claim()
        # 已标记 running，不该再被取到
        assert q.claim() is None

    def test_claim_empty_queue(self, seeded_db):
        assert TaskQueue().claim() is None

    def test_duplicate_enqueue_skipped(self, seeded_db):
        q = TaskQueue()
        q.enqueue([1])
        assert q.enqueue([1]) == 0      # 已有 pending 任务

    def test_complete(self, seeded_db):
        q = TaskQueue()
        q.enqueue([1])
        task = q.claim()
        q.complete(task.id)

        stats = q.stats()
        assert stats["done"] == 1
        assert stats["pending"] == 0

    def test_fail_schedules_retry(self, seeded_db):
        """失败的任务应退避重试，而不是立刻重跑。"""
        q = TaskQueue()
        q.enqueue([1])
        task = q.claim()

        status = q.fail(task.id, "网络错误", task.attempts, task.max_attempts)
        assert status == "pending"

        # 已推迟到未来，此刻取不到
        assert q.claim() is None

    def test_fail_eventually_marks_failed(self, seeded_db):
        q = TaskQueue()
        q.enqueue([1])

        for _ in range(3):
            task = q.claim()
            if task is None:
                # 退避未到点，手动把时间拉回
                _force_ready(q)
                task = q.claim()
            status = q.fail(task.id, "错误", task.attempts, task.max_attempts)

        assert status == "failed"
        assert q.stats()["failed"] == 1

    def test_recover_stale_running(self, seeded_db):
        """应用崩溃时卡在 running 的任务要被捡回来。"""
        q = TaskQueue()
        q.enqueue([1])
        q.claim()

        # 手动把 updated_at 改成很久以前
        from backend.db.database import transaction

        old = (datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds")
        with transaction() as conn:
            conn.execute("UPDATE ai_tasks SET updated_at = ?", (old,))

        assert q.recover_stale(older_than_seconds=600) == 1
        assert q.claim() is not None

    def test_reset_failed(self, seeded_db):
        q = TaskQueue()
        q.enqueue([1])
        task = q.claim()
        q.fail(task.id, "错误", 99, 3)      # 直接到上限

        assert q.stats()["failed"] == 1
        assert q.reset_failed() == 1
        assert q.stats()["pending"] == 1
        assert q.stats()["failed"] == 0

    def test_enqueue_pending_notices(self, seeded_db):
        """把 ai_status=pending 的通知全部入队。"""
        q = TaskQueue()
        n = q.enqueue_pending_notices()
        assert n == 20

    def test_enqueue_pending_skips_already_done(self, seeded_db):
        rows, _ = notice_repo.list(__import__(
            "backend.repository.notice_repo", fromlist=["NoticeQuery"]
        ).NoticeQuery(page_size=5))
        for r in rows:
            notice_repo.save_ai_result(
                r["id"], category="教务", summary="x", deadline=None,
                importance=3, target_audience="", model="t", prompt_version="v1",
            )

        q = TaskQueue()
        assert q.enqueue_pending_notices() == 15

    def test_all_notices_flag_requeues_done_ones(self, seeded_db):
        """⚠️ 配好大模型 Key 之后必须能"重跑已分析过的"。

        否则用户会遇到一个很困惑的情况：
        填好 Key、点了保存、等了半天 —— **界面上的摘要一点没变**。
        因为 `analyze_notice` 看到 `ai_status='done'` 就跳过了。

        这个开关就是那条出路（设置页的「重新分析全部通知」按钮）。
        """
        from backend.repository.notice_repo import NoticeQuery

        # 先让 5 条"已经分析过"（模拟之前用规则引擎跑的结果）
        rows, _ = notice_repo.list(NoticeQuery(page_size=5))
        for r in rows:
            notice_repo.save_ai_result(
                r["id"], category="教务", summary="规则引擎的旧结果",
                deadline=None, importance=3, target_audience="",
                model="rule", prompt_version="v1",
            )

        q = TaskQueue()

        # 默认：只排 pending 的（20 - 5 = 15）
        assert q.enqueue_pending_notices() == 15, "默认不该重排已完成的"

    def test_all_notices_includes_done(self, seeded_db):
        """all_notices=True 时连已分析过的一起排队。"""
        from backend.repository.notice_repo import NoticeQuery

        rows, _ = notice_repo.list(NoticeQuery(page_size=5))
        for r in rows:
            notice_repo.save_ai_result(
                r["id"], category="教务", summary="旧", deadline=None,
                importance=3, target_audience="", model="rule", prompt_version="v1",
            )

        q = TaskQueue()
        # 全新队列，直接开 all_notices
        assert q.enqueue_pending_notices(all_notices=True) == 20, (
            "all_notices=True 应该把 20 条全部排队（含已完成的 5 条）"
        )

    def test_all_notices_still_skips_queued(self, seeded_db):
        """已在队列里的不重复排队 —— 否则会重复消耗额度。"""
        q = TaskQueue()
        first = q.enqueue_pending_notices(all_notices=True)
        assert first == 20

        second = q.enqueue_pending_notices(all_notices=True)
        assert second == 0, "同一批不该被排第二次"

    def test_stats_shape(self, seeded_db):
        stats = TaskQueue().stats()
        for key in ("pending", "running", "done", "failed", "total"):
            assert key in stats


# ======================================================================
# 偏好学习
# ======================================================================
class TestPreferenceService:
    def _correct(self, svc, nid, category):
        """模拟用户手动修正一条通知的分类。"""
        from backend.db.database import transaction

        with transaction() as conn:
            conn.execute(
                "UPDATE notices SET category_fixed = 1, ai_category = ? WHERE id = ?",
                (category, nid),
            )

    def test_learn_creates_keyword_rule(self, seeded_db):
        """改一条就应学到关键词规则（精确、低风险）。"""
        svc = PreferenceService()
        ids = svc.learn(
            source_id=1,
            title="关于国家奖学金评选工作的通知",
            department="学生工作部",
            target_category="奖学金",
        )
        assert ids

        rules = svc.list_all()
        assert any(r["match_type"] == "title_keyword" for r in rules)
        assert all(r["target_category"] == "奖学金" for r in rules)

    def test_single_correction_does_not_create_department_rule(self, seeded_db):
        """⚠️ 关键设计：只改一条**不应**建立单位级规则。

        单位规则覆盖面太广 —— 用户改了一条通知，却会让该部门
        以后所有通知都被归到同一分类，下次看到会困惑。
        """
        svc = PreferenceService()
        svc.learn(source_id=1, title="关于某事项的通知", department="某部门",
                  target_category="科研")

        dept_rules = [r for r in svc.list_all() if r["match_type"] == "department"]
        assert dept_rules == []

    def test_repeated_corrections_create_department_rule(self, seeded_db):
        """同一单位改满阈值后才建立单位规则（走完整的修正流程）。"""
        svc = PreferenceService()

        # 找出同一单位下的多条通知
        dept = "科研与校企合作部"
        rows = [
            dict(r) for r in __import__("backend.db.database",
                                        fromlist=["get_connection"]
                                        ).get_connection().execute(
                "SELECT id, title, source_id FROM notices WHERE department = ?",
                (dept,),
            ).fetchall()
        ]
        assert len(rows) >= 2, "种子数据里该单位应有多条通知"

        def correct(nid, title):
            """模拟 correct_category 的完整流程：先标记，再学习。"""
            from backend.db.database import transaction
            with transaction() as conn:
                conn.execute(
                    "UPDATE notices SET category_fixed = 1 WHERE id = ?", (nid,)
                )
            return svc.learn(
                source_id=1, title=title, department=dept, target_category="科研"
            )

        # 第一次修正：只有关键词规则，没有单位规则
        correct(rows[0]["id"], rows[0]["title"])
        assert [r for r in svc.list_all() if r["match_type"] == "department"] == []

        # 第二次修正同一单位：这次建立单位规则
        correct(rows[1]["id"], rows[1]["title"])
        dept_rules = [r for r in svc.list_all() if r["match_type"] == "department"]
        assert len(dept_rules) == 1
        assert dept_rules[0]["match_value"] == dept

    def test_department_rule_matches(self, seeded_db):
        """单位规则建立后，同单位通知应直接命中。"""
        svc = PreferenceService()
        svc._upsert(1, "department", "科研与校企合作部", "科研")

        match = svc.find(1, "随便什么标题", "科研与校企合作部")
        assert match is not None
        assert match.category == "科研"

    def test_department_takes_priority_over_keyword(self, seeded_db):
        """单位匹配比标题关键词可靠，应优先。"""
        svc = PreferenceService()
        svc._upsert(1, "department", "人力资源部", "行政")
        svc._upsert(1, "title_keyword", "人力资源部竞赛", "竞赛")

        match = svc.find(1, "人力资源部竞赛相关事项说明", "人力资源部")
        assert match.category == "行政"

    def test_keyword_rule_matches_title(self, seeded_db):
        """关键词规则应能命中包含该词的标题。"""
        svc = PreferenceService()
        ids = svc.learn(source_id=1, title="关于国家奖学金评选工作的通知",
                        department="", target_category="奖学金")
        assert ids

        rules = [r for r in svc.list_all() if r["id"] in ids]
        kw = rules[0]["match_value"]
        match = svc.find(1, f"关于{kw}的补充说明", "")
        assert match is not None
        assert match.category == "奖学金"

    def test_no_match_returns_none(self, seeded_db):
        svc = PreferenceService()
        svc.learn(source_id=1, title="关于奖学金的通知", department="学生工作部",
                  target_category="奖学金")
        assert svc.find(1, "完全无关的标题", "完全无关的部门") is None

    def test_learn_is_idempotent(self, seeded_db):
        """同一关键词改两次分类，规则应更新而不是重复插入。"""
        svc = PreferenceService()
        title = "关于国家奖学金评选工作的通知"
        svc.learn(source_id=1, title=title, department="", target_category="教务")
        svc.learn(source_id=1, title=title, department="", target_category="竞赛")

        rules = [r for r in svc.list_all() if r["match_type"] == "title_keyword"]
        assert len(rules) == 1
        assert rules[0]["target_category"] == "竞赛"

    def test_record_hit_increments(self, seeded_db):
        svc = PreferenceService()
        ids = svc.learn(source_id=1, title="关于国家奖学金评选的通知",
                        department="", target_category="奖学金")
        svc.record_hit(ids[0])
        svc.record_hit(ids[0])

        rule = [r for r in svc.list_all() if r["id"] == ids[0]][0]
        assert rule["hit_count"] == 2

    def test_toggle_and_delete(self, seeded_db):
        svc = PreferenceService()
        ids = svc.learn(source_id=1, title="关于国家奖学金评选的通知",
                        department="", target_category="奖学金")
        rid = ids[0]

        assert svc.toggle(rid, False) is True
        assert svc.delete(rid) is True
        assert all(r["id"] != rid for r in svc.list_all())

    def test_keyword_extraction(self):
        """关键词提取要能去掉套话，留下有区分度的片段。"""
        svc = PreferenceService()
        kw = svc._extract_keyword("关于国家奖学金评选工作的通知")
        assert kw
        assert "关于" not in kw
        assert "通知" not in kw

    def test_keyword_extraction_empty_for_numeric_title(self):
        assert PreferenceService()._extract_keyword("2026 2027 12345") == ""


# ======================================================================
# AI 服务编排
# ======================================================================
class TestAIService:
    def test_analyze_without_llm_uses_rule_engine(self, seeded_db):
        """没配 Key 时分析仍要成功 —— 这是软件可用的底线。"""
        svc = AIService()
        svc.analyzer._llm = None
        svc.analyzer._get_setting = None       # 强制走规则引擎

        rows, _ = notice_repo.list(
            __import__("backend.repository.notice_repo",
                       fromlist=["NoticeQuery"]).NoticeQuery(page_size=1)
        )
        nid = rows[0]["id"]

        assert svc.analyze_notice(nid, force=True) is True

        got = notice_repo.get(nid)
        assert got["ai_status"] == "done"
        assert got["ai_category"]
        assert got["ai_summary"]

    def test_analyze_missing_notice(self, temp_db):
        assert AIService().analyze_notice(999999) is False

    def test_skips_already_done_without_force(self, seeded_db):
        svc = AIService()
        rows, _ = notice_repo.list(
            __import__("backend.repository.notice_repo",
                       fromlist=["NoticeQuery"]).NoticeQuery(page_size=1)
        )
        nid = rows[0]["id"]

        svc.analyze_notice(nid, force=True)
        assert svc.analyze_notice(nid) is True   # 直接跳过

    def test_correct_category_learns(self, seeded_db):
        svc = AIService()
        rows, _ = notice_repo.list(
            __import__("backend.repository.notice_repo",
                       fromlist=["NoticeQuery"]).NoticeQuery(page_size=1)
        )
        nid = rows[0]["id"]

        out = svc.correct_category(nid, "竞赛")
        assert out["category"] == "竞赛"
        assert out["learned_rules"]

        got = notice_repo.get(nid)
        assert got["ai_category"] == "竞赛"
        assert got["category_fixed"] == 1

    def test_correct_category_missing_notice(self, temp_db):
        with pytest.raises(ValueError):
            AIService().correct_category(999999, "竞赛")

    def test_preference_overrides_analysis(self, seeded_db):
        """偏好命中时，分类应被覆盖为用户的偏好。"""
        svc = AIService()
        svc.analyzer._llm = None
        svc.analyzer._get_setting = None

        rows, _ = notice_repo.list(
            __import__("backend.repository.notice_repo",
                       fromlist=["NoticeQuery"]).NoticeQuery(page_size=1)
        )
        row = rows[0]
        nid = row["id"]

        # 先学一条偏好：这个单位的一律归"其他"
        svc.preferences.learn(
            source_id=int(row["source_id"]),
            title=row["title"],
            department=row["department"],
            target_category="其他",
        )

        svc.analyze_notice(nid, force=True)
        assert notice_repo.get(nid)["ai_category"] == "其他"

    def test_analyze_sync_batch(self, seeded_db):
        svc = AIService()
        svc.analyzer._llm = None
        svc.analyzer._get_setting = None

        rows, _ = notice_repo.list(
            __import__("backend.repository.notice_repo",
                       fromlist=["NoticeQuery"]).NoticeQuery(page_size=3)
        )
        result = svc.analyze_sync([r["id"] for r in rows])
        assert result["done"] == 3
        assert result["failed"] == 0

    def test_status_shape(self, seeded_db):
        status = AIService().status()
        for key in ("ai_enabled", "llm", "llm_available", "queue",
                    "worker_running", "stats"):
            assert key in status

    def test_token_preview(self, seeded_db):
        svc = AIService()
        rows, _ = notice_repo.list(
            __import__("backend.repository.notice_repo",
                       fromlist=["NoticeQuery"]).NoticeQuery(page_size=1)
        )
        preview = svc.token_preview(rows[0]["id"])
        assert "raw_tokens_est" in preview
        assert "saved_tokens_est" in preview


# ======================================================================
# 辅助
# ======================================================================
def _force_ready(q: TaskQueue) -> None:
    """把队列里所有 pending 任务的 scheduled_at 拉到现在，便于测试。"""
    from backend.db.database import transaction

    now = datetime.now().isoformat(timespec="seconds")
    with transaction() as conn:
        conn.execute(
            "UPDATE ai_tasks SET scheduled_at = ? WHERE status = 'pending'", (now,)
        )
