"""微信群消息 → 待分配任务池 / 日历一体化同步与助手闭环测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.main import app
from backend.repository.calendar_repo import calendar_repo
from backend.repository.capture_repo import capture_repo
from backend.services import wechat as wechat_pkg
from backend.services.assistant import tools as tools_mod
from backend.services.wechat import ingest as wechat_ingest


def _fake_group_history(chat: str, limit: int = 20):
    return {
        "chat": chat,
        "username": "123456@chatroom",
        "count": 5,
        "messages": [
            {"time": "2026-12-10 09:00", "chat": "", "sender": "班长", "content": "收到", "raw": ""},
            {"time": "2026-12-10 09:01", "chat": "", "sender": "同学A", "content": "[表情]", "raw": ""},
            {"time": "2026-12-10 09:02", "chat": "", "sender": "同学B", "content": "哈哈哈", "raw": ""},
            {
                "time": "2026-12-10 14:00",
                "chat": "",
                "sender": "辅导员",
                "content": "明天18:00前提交实验报告到学习通",
                "raw": "",
            },
            {
                "time": "2026-12-10 15:30",
                "chat": "",
                "sender": "团支书",
                "content": "1. 12月18日前报名挑战杯校赛\n2. 收到请回复1",
                "raw": "",
            },
        ],
        "failures": None,
    }


def test_ingest_filters_chatter_extracts_deadlines_and_dedups(temp_db, monkeypatch):
    monkeypatch.setattr(wechat_ingest, "chat_history", _fake_group_history)

    res = wechat_pkg.ingest_chat_to_captures("示例班群", only_actionable=True, auto_assign=False)
    assert res["chat"] == "示例班群"
    assert res["fetched_count"] == 5
    assert res["filtered_count"] >= 3
    assert res["created_count"] == 2
    assert res["assigned_count"] == 0
    assert capture_repo.count_pending() == 2

    items = res["items"]
    deadlines = sorted(it["deadline"] for it in items if it.get("deadline"))
    assert deadlines == ["2026-12-11", "2026-12-18"]
    assert all(it["source_type"] == "wechat_chat" for it in items)
    assert all("示例班群" in it["source_label"] for it in items)
    assert any("辅导员" in it["content"] for it in items)

    # 重复拉取同一群聊不能产生重复任务
    res2 = wechat_pkg.ingest_chat_to_captures("示例班群", only_actionable=True, auto_assign=False)
    assert res2["created_count"] == 0
    assert res2["skipped_duplicates"] == 2
    assert capture_repo.count_pending() == 2


def test_ingest_auto_assign_pushes_deadlines_to_calendar(temp_db, monkeypatch):
    def fake_history(chat: str, limit: int = 20):
        return {
            "chat": chat,
            "username": "123456@chatroom",
            "count": 2,
            "messages": [
                {
                    "time": "2026-12-10 10:00",
                    "chat": "",
                    "sender": "教务员",
                    "content": "请于2026年12月20日17:30前提交物理实验报告",
                    "raw": "",
                },
                {
                    "time": "2026-12-10 10:05",
                    "chat": "",
                    "sender": "班委",
                    "content": "大家记得及时填写本周收集表通知",
                    "raw": "",
                },
            ],
            "failures": None,
        }

    monkeypatch.setattr(wechat_ingest, "chat_history", fake_history)
    res = wechat_pkg.ingest_chat_to_captures("示例班群", auto_assign=True)
    assert res["created_count"] == 2
    assert res["assigned_count"] == 1
    assert res["pending_added_count"] == 1
    assert capture_repo.count_pending() == 1

    day_tasks = calendar_repo.list_by_date("2026-12-20")
    assert len(day_tasks) == 1
    assert "物理实验报告" in day_tasks[0]["title"]
    assert day_tasks[0]["due_time"] == "17:30"


def test_api_wechat_ingest_and_error_translation(seeded_db, monkeypatch):
    monkeypatch.setattr(wechat_ingest, "chat_history", _fake_group_history)

    client = TestClient(app)
    r = client.post(
        "/api/wechat/ingest",
        json={"chat": "示例班群", "auto_assign": True},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["created_count"] == 2
    assert body["assigned_count"] == 2
    assert body["pending_count"] == 0
    assert len(calendar_repo.list_by_date("2026-12-11")) == 1
    assert len(calendar_repo.list_by_date("2026-12-18")) == 1

    def broken(*_a, **_kw):
        raise wechat_pkg.WechatCliError("微信尚未初始化")

    monkeypatch.setattr(wechat_ingest, "chat_history", broken)
    r_err = client.post("/api/wechat/ingest", json={"chat": "示例班群"})
    assert r_err.status_code == 503
    assert "微信尚未初始化" in r_err.json()["detail"]


def test_assistant_sync_wechat_tasks_confirmation_flow(seeded_db, monkeypatch):
    monkeypatch.setattr(wechat_pkg, "is_ready", lambda: (True, "ok"))
    monkeypatch.setattr(wechat_ingest, "chat_history", _fake_group_history)

    tool_res = tools_mod.execute(
        "sync_wechat_tasks",
        {"chat": "示例班群", "auto_assign": True},
    )
    assert tool_res.ok is True
    assert tool_res.pending_action is not None
    assert tool_res.pending_action["kind"] == "sync_wechat_tasks"
    assert capture_repo.count_pending() == 0
    assert len(calendar_repo.list_by_date("2026-12-11")) == 0

    client = TestClient(app)
    r_act = client.post("/api/assistant/action", json=tool_res.pending_action)
    assert r_act.status_code == 200
    data = r_act.json()
    assert data["ok"] is True
    assert data["affected"] == 2
    assert len(calendar_repo.list_by_date("2026-12-11")) == 1
    assert len(calendar_repo.list_by_date("2026-12-18")) == 1


def test_ingest_filters_pat_and_casual_tomorrow_chatter(temp_db, monkeypatch):
    def noisy_history(chat: str, limit: int = 20):
        return {
            "chat": chat,
            "username": "grp@chatroom",
            "count": 4,
            "messages": [
                {
                    "time": "2026-12-15 00:07",
                    "chat": "",
                    "sender": "",
                    "content": '[链接/文件] "同学A" 拍了拍 "同学B" 说好',
                    "raw": "",
                },
                {
                    "time": "2026-12-15 00:10",
                    "chat": "",
                    "sender": "同学C",
                    "content": "说什么明天要去办张银行卡订阅GPT",
                    "raw": "",
                },
                {
                    "time": "2026-12-15 00:11",
                    "chat": "",
                    "sender": "同学D",
                    "content": "等我明天复活继续改",
                    "raw": "",
                },
                {
                    "time": "2026-12-15 00:20",
                    "chat": "",
                    "sender": "班长",
                    "content": "通知：本周五18:00前提交实验报告清单",
                    "raw": "",
                },
            ],
            "failures": None,
        }

    monkeypatch.setattr(wechat_ingest, "chat_history", noisy_history)
    res = wechat_pkg.ingest_chat_to_captures("测试群", only_actionable=True, auto_assign=True)
    assert res["mode"] == "rules"
    assert res["filtered_count"] == 3
    assert res["created_count"] == 1
    assert res["assigned_count"] == 1
    assert "实验报告" in res["items"][0]["title"]


def test_ingest_batch_llm_organizer_mode(temp_db, monkeypatch):
    monkeypatch.setattr(wechat_ingest, "chat_history", _fake_group_history)
    monkeypatch.setattr(
        wechat_ingest,
        "_llm_organize_group_messages",
        lambda chat, cands: [
            {
                "source_idx": 0,
                "title": "提交实验报告至学习通",
                "content": "辅导员要求 12 月 11 日 18:00 前提交实验报告至学习通",
                "deadline": "2026-12-11",
                "due_time": "18:00",
                "suggested_category": "教务",
            }
        ],
    )

    res = wechat_pkg.ingest_chat_to_captures("示例班群", only_actionable=True, auto_assign=True)
    assert res["mode"] == "llm"
    assert res["created_count"] == 1
    assert res["assigned_count"] == 1
    tasks = calendar_repo.list_by_date("2026-12-11")
    assert len(tasks) == 1
    assert tasks[0]["title"] == "提交实验报告至学习通"


def test_ingest_api_passes_use_llm_false_to_skip_llm(temp_db, monkeypatch):
    monkeypatch.setattr(wechat_ingest, "chat_history", _fake_group_history)
    called = []

    def boom_llm(*args, **kwargs):
        called.append(True)
        raise AssertionError("use_llm=False 时不应该调用大模型")

    monkeypatch.setattr(wechat_ingest, "_llm_organize_group_messages", boom_llm)

    client = TestClient(app)
    resp = client.post(
        "/api/wechat/ingest",
        json={
            "chat": "示例班群",
            "limit": 20,
            "only_actionable": True,
            "auto_assign": False,
            "use_llm": False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "rules"
    assert not called
