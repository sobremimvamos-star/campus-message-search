"""多群定时批量拉取单元测试。"""

from __future__ import annotations

import asyncio

from backend.api import wechat as wechat_api
from backend.db import database
from backend.repository.settings_repo import settings_repo
from backend.scheduler.jobs import SchedulerService
from backend.services.wechat import ingest


def test_ingest_watched_groups_aggregates_and_continues_on_error(monkeypatch):
    def fake_ingest(chat, **kwargs):
        if chat == "坏群":
            raise RuntimeError("群不存在")
        return {
            "chat": chat,
            "mode": "rules",
            "fetched_count": 10,
            "filtered_count": 8,
            "skipped_duplicates": 1,
            "created_count": 1,
            "assigned_count": 1,
            "pending_added_count": 0,
            "items": [{"id": chat, "title": f"{chat}待办", "status": "assigned"}],
        }

    monkeypatch.setattr(ingest, "ingest_chat_to_captures", fake_ingest)
    res = ingest.ingest_watched_groups(["群A", "群A", " 坏群 ", "群B"])
    assert res["groups"] == ["群A", "坏群", "群B"]
    assert res["fetched_count"] == 20
    assert res["created_count"] == 2
    assert res["assigned_count"] == 2
    assert len(res["errors"]) == 1
    assert res["errors"][0]["chat"] == "坏群"
    assert len(res["group_results"]) == 3


def test_watch_update_and_status_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "db_path", tmp_path / "t.db")
    database.close_connection()
    database.init_db()
    try:
        body = wechat_api.WatchConfigRequest(
            enabled=True,
            interval_minutes=120,
            groups=[" 示例班群 ", "竞赛群", "示例班群"],
            only_actionable=True,
            auto_assign=False,
        )
        res = wechat_api.watch_update(body)
        assert res["enabled"] is True
        assert res["interval_minutes"] == 120
        assert res["groups"] == ["示例班群", "竞赛群"]
        assert res["only_actionable"] is True
        assert res["auto_assign"] is False
    finally:
        database.close_connection()


def test_scheduler_wechat_tick_skips_when_disabled_or_unready(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "db_path", tmp_path / "t2.db")
    database.close_connection()
    database.init_db()
    try:
        sched = SchedulerService()
        settings_repo.set("wechat_auto_sync_enabled", "0")
        asyncio.run(sched._wechat_tick())
        assert "未开启" in sched.wechat_status()["last_skip_reason"]

        settings_repo.set("wechat_auto_sync_enabled", "1")
        settings_repo.set("wechat_watched_groups", '["示例班群"]')
        monkeypatch.setattr("backend.services.wechat.is_ready", lambda: (False, "微信未初始化"))
        asyncio.run(sched._wechat_tick())
        assert "未初始化" in sched.wechat_status()["last_skip_reason"]
    finally:
        database.close_connection()
