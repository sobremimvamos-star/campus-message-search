"""微信桥接层测试。

不依赖真实微信/wechat-cli：CLI 调用全部用假数据替换，验证
① 排版文本能被正确解析回字段；② 工具层在微信不可用时不崩、给出可读错误。
"""

from __future__ import annotations

import pytest

from backend.services import wechat as wechat_pkg
from backend.services.wechat import cli as wechat_cli
from backend.services.wechat import service as wechat_service


# ======================================================================
# 文本解析
# ======================================================================
@pytest.mark.parametrize(
    "line, has_chat, expected",
    [
        (
            "[2026-12-10 18:40] [示例项目群] 同学A: 13号截止",
            True,
            {
                "time": "2026-12-10 18:40",
                "chat": "示例项目群",
                "sender": "同学A",
                "content": "13号截止",
            },
        ),
        (
            "[2026-12-14 01:46] 联系人甲: 明天见",
            False,
            {
                "time": "2026-12-14 01:46",
                "chat": "",
                "sender": "联系人甲",
                "content": "明天见",
            },
        ),
        (
            "[2026-12-14 01:46] [表情]",
            False,
            {
                "time": "2026-12-14 01:46",
                "chat": "",
                "sender": "",
                "content": "[表情]",
            },
        ),
    ],
)
def test_parse_entry(line, has_chat, expected):
    got = wechat_service._parse_entry(line, has_chat=has_chat)
    for key, value in expected.items():
        assert got[key] == value, f"{key}: {got[key]!r} != {value!r}"


def test_parse_entry_keeps_raw_and_never_loses_content():
    line = "没有时间前缀的一行"
    got = wechat_service._parse_entry(line)
    assert got["raw"] == line
    assert got["content"] == line


def test_parse_entry_does_not_split_on_embedded_colon():
    """正文里带冒号时不应该把前半句当成发送者（发送者不含空白）。"""
    line = "[2026-12-12 23:39] 同学B(负责: 周二截止吧"
    got = wechat_service._parse_entry(line)
    # 时间解析出来了，正文完整保留
    assert got["time"] == "2026-12-12 23:39"
    assert "周二截止吧" in got["content"]


# ======================================================================
# 服务层（替换 CLI 调用）
# ======================================================================
def test_list_chats_normalizes(monkeypatch):
    fake = [
        {
            "chat": "示例交流群", "username": "12345678901@chatroom", "is_group": True,
            "unread": 1, "last_message": "调好了", "msg_type": "文本",
            "sender": "群友甲", "timestamp": 1797184203, "time": "12-14 01:50",
        }
    ]
    monkeypatch.setattr(wechat_service, "run_cli", lambda args, **kw: fake)
    data = wechat_service.list_chats(limit=5)
    assert data["count"] == 1
    assert data["chats"][0]["chat"] == "示例交流群"
    assert data["chats"][0]["is_group"] is True


def test_search_messages_parses_results(monkeypatch):
    fake = {
        "scope": "全部消息",
        "keyword": "截止",
        "results": [
            "[2026-12-10 18:40] [示例项目群] 同学A: 13号截止",
        ],
        "failures": None,
    }
    monkeypatch.setattr(wechat_service, "run_cli", lambda args, **kw: fake)
    data = wechat_service.search_messages("截止", limit=3)
    assert data["count"] == 1
    msg = data["messages"][0]
    assert msg["chat"] == "示例项目群"
    assert msg["sender"] == "同学A"
    assert msg["content"] == "13号截止"


def test_search_messages_requires_keyword():
    with pytest.raises(ValueError):
        wechat_service.search_messages("   ")


def test_chat_history_parses(monkeypatch):
    fake = {"chat": "联系人甲", "username": "mock_user_1", "messages": ["[2026-12-14 01:46] 联系人甲: 明天见"]}
    monkeypatch.setattr(wechat_service, "run_cli", lambda args, **kw: fake)
    data = wechat_service.chat_history("联系人甲", limit=5)
    assert data["chat"] == "联系人甲"
    assert data["messages"][0]["content"] == "明天见"


# ======================================================================
# 工具层
# ======================================================================
def test_tool_specs_registered():
    from backend.services.assistant.tools import TOOLS_BY_NAME

    for name in ("list_wechat_chats", "search_wechat_messages", "get_wechat_history"):
        assert name in TOOLS_BY_NAME


def test_tool_returns_compact_messages(monkeypatch):
    from backend.services.assistant import tools as tools_mod

    monkeypatch.setattr(
        tools_mod.wechat_service,
        "chat_history",
        lambda chat, limit=20: {
            "chat": chat,
            "count": 1,
            "messages": [
                {"time": "2026-12-14 01:46", "chat": "", "sender": "联系人甲",
                 "content": "明天见", "raw": "[2026-12-14 01:46] 联系人甲: 明天见"}
            ],
            "failures": None,
        },
    )
    result = tools_mod.execute("get_wechat_history", {"chat": "联系人甲", "limit": 3})
    assert result.ok is True
    msg = result.data["messages"][0]
    assert "raw" not in msg
    assert msg["content"] == "明天见"


def test_tool_reports_unavailable_without_crash(monkeypatch):
    from backend.services.assistant import tools as tools_mod

    def boom(*_a, **_kw):
        raise wechat_pkg.WechatCliError("微信未初始化")

    monkeypatch.setattr(tools_mod.wechat_service, "list_chats", boom)
    result = tools_mod.execute("list_wechat_chats", {"limit": 5})
    assert result.ok is False
    assert "微信未初始化" in result.error


def test_is_ready_reports_disabled(monkeypatch):
    from backend.services.wechat import state

    monkeypatch.setattr(state, "is_enabled", lambda: False)
    ok, reason = wechat_cli.is_ready()
    assert ok is False
    assert "启用" in reason


def test_is_ready_reports_missing_state(monkeypatch, tmp_path):
    from backend.config import settings
    from backend.services.wechat import state

    monkeypatch.setattr(state, "is_enabled", lambda: True)
    monkeypatch.setattr(settings, "wechat_cli_root_vendor", tmp_path)
    monkeypatch.setattr(state, "cli_config_path", lambda: tmp_path / "nope.json")
    ok, reason = wechat_cli.is_ready()
    assert ok is False
    assert "初始化" in reason


def test_is_ready_accepts_frozen_pyz_vendor(monkeypatch, tmp_path):
    """PyInstaller PYZ 内无物理目录时，仍能通过模块探测通过校验。"""
    from backend.config import settings
    from backend.services.wechat import state

    missing_dir = tmp_path / "nonexistent_vendor_dir"
    assert not missing_dir.exists()
    monkeypatch.setattr(state, "is_enabled", lambda: True)
    monkeypatch.setattr(settings, "wechat_cli_root_vendor", missing_dir)
    monkeypatch.setattr(state, "cli_config_path", lambda: tmp_path / "nope.json")
    ok, reason = wechat_cli.is_ready()
    assert ok is False
    assert "初始化" in reason
    assert "缺失" not in reason


# ======================================================================
# 规则模式（无 API Key）的微信意图
# ======================================================================
def test_intent_wechat_list_chats():
    from backend.services.assistant import intent

    parsed = intent.parse("微信有什么消息")
    assert parsed.kind == "wechat"
    assert parsed.chat == ""
    assert parsed.query == ""


def test_intent_wechat_quoted_chat():
    from backend.services.assistant import intent

    parsed = intent.parse("微信里「示例交流群」说了什么")
    assert parsed.kind == "wechat"
    assert parsed.chat == "示例交流群"
    assert parsed.query == ""


def test_intent_wechat_search_keyword():
    from backend.services.assistant import intent

    parsed = intent.parse("微信里搜一下 截止")
    assert parsed.kind == "wechat"
    assert parsed.query == "截止"


def test_intent_wechat_unread_flag():
    from backend.services.assistant import intent

    parsed = intent.parse("微信未读消息")
    assert parsed.kind == "wechat"
    assert parsed.unread_only is True


def test_intent_notice_parse_unaffected():
    """加了微信分支之后，普通通知提问仍走原路径。"""
    from backend.services.assistant import intent

    parsed = intent.parse("奖学金的通知")
    assert parsed.kind == "search"
    assert parsed.category == "奖学金"


def test_rules_mode_reports_unavailable(monkeypatch):
    from backend.services import wechat as wechat_pkg
    from backend.services.assistant import intent
    from backend.services.assistant.service import assistant_service

    monkeypatch.setattr(wechat_pkg, "is_ready", lambda: (False, "微信未初始化"))
    reply = assistant_service._chat_wechat_rules(intent.parse("微信有什么消息"))
    assert "还没打通" in reply.reply
    assert "微信未初始化" in reply.reply


def test_render_wechat_reply_for_chats():
    from backend.services.assistant import intent

    text = intent.render_wechat_reply(
        intent.parse("微信有什么消息"),
        {
            "chats": [
                {"chat": "示例交流群", "unread": 19, "sender": "群友乙",
                 "last_message": "早安", "time": "12-14 09:24"},
            ]
        },
    )
    assert "示例交流群" in text
    assert "19 条未读" in text


def test_render_wechat_reply_for_empty():
    from backend.services import wechat as wechat_pkg  # noqa: F401
    from backend.services.assistant import intent

    text = intent.render_wechat_reply(intent.parse("微信搜 不存在的词"), {"messages": []})
    assert "没在微信里找到" in text


def test_find_chats_merges_sessions_and_contacts_groups_first(monkeypatch):
    def fake_cli(args, **kw):
        if args[0] == "sessions":
            return [
                {
                    "chat": "LLM Application 2026 下",
                    "username": "111@chatroom",
                    "is_group": True,
                    "time": "12-29 19:00",
                    "last_message": "周三提交",
                },
                {
                    "chat": "张三",
                    "username": "wxid_abc",
                    "is_group": False,
                    "time": "12-29 18:00",
                    "last_message": "llm 作业",
                },
            ]
        if args[0] == "contacts":
            return [
                {"username": "111@chatroom", "nick_name": "LLM Application 2026 下", "remark": ""},
                {"username": "222@chatroom", "nick_name": "LLM", "remark": ""},
                {"username": "gh_llm_bot", "nick_name": "LLM 公众号", "remark": ""},
                {"username": "wxid_llm_friend", "nick_name": "LLM助教", "remark": ""},
            ]
        return []

    monkeypatch.setattr(wechat_service, "run_cli", fake_cli)
    data = wechat_service.find_chats("llm", limit=20)
    names = [c["chat"] for c in data["chats"]]
    assert names == ["LLM Application 2026 下", "LLM", "LLM助教"]
    assert data["count"] == 3
    assert data["chats"][0]["is_group"] is True
    assert data["chats"][1]["is_group"] is True
    assert data["chats"][2]["is_group"] is False


def test_api_wechat_chats_search_route(monkeypatch):
    from fastapi.testclient import TestClient

    from backend.main import app

    monkeypatch.setattr(
        wechat_pkg,
        "find_chats",
        lambda query="", limit=20: {
            "query": query,
            "count": 1,
            "chats": [{"chat": "LLM", "username": "222@chatroom", "is_group": True}],
        },
    )
    client = TestClient(app)
    resp = client.get("/api/wechat/chats/search", params={"query": "LLM", "limit": 10})
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    assert body["chats"][0]["chat"] == "LLM"
