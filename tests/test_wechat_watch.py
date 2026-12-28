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


def test_ingest_filters_sysmsg_xml_and_skips_at_all_title(tmp_path, monkeypatch):
    from backend.services.capture_service import _derive_task_fields

    fields = _derive_task_fields("@所有人\n关于延长开放奖学金申报系统的提示。")
    assert fields["title"] == "关于延长开放奖学金申报系统的提示"

    monkeypatch.setattr(database.settings, "db_path", tmp_path / "t3.db")
    database.close_connection()
    database.init_db()
    try:
        msgs = [
            {
                "time": "2026-12-28 22:17",
                "sender": "",
                "content": '[系统] <?xml version="1.0"?><sysmsg type="revokemsg"><revokemsg>撤回</revokemsg></sysmsg>',
            },
            {"time": "2026-12-28 23:00", "sender": "A", "content": "收到！！"},
            {
                "time": "2026-12-28 23:01",
                "sender": "B",
                "content": "@所有人\n关于12月30日提交期末报告的通知。",
            },
        ]
        monkeypatch.setattr(ingest, "chat_history", lambda _c, limit=20: {"chat": "测试群", "messages": msgs})
        res1 = ingest.ingest_chat_to_captures("测试群", use_llm=False, auto_assign=False)
        assert res1["created_count"] == 1
        assert res1["items"][0]["title"] == "关于12月30日提交期末报告的通知"
        assert res1["filtered_count"] == 2
        reasons = {x["reason"] for x in res1["filtered_items"]}
        assert "系统/撤回消息" in reasons
        assert "闲聊/表情" in reasons

        res2 = ingest.ingest_chat_to_captures("测试群", use_llm=False, auto_assign=False)
        assert res2["created_count"] == 0
        assert res2["skipped_duplicates"] == 1
        assert len(res2["skipped_items"]) == 1
        assert res2["skipped_items"][0]["reason"] == "已在工作台"
    finally:
        database.close_connection()
