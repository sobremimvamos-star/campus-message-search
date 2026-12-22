"""助手测试 —— 工具层与意图解析。

不测模型模式（需要真 API Key，且模型输出本身不确定）。
模型模式里唯一确定的部分是 `_parse_action` 和 `_clean_citations`，
那两个单独测。

重点测**规则模式**，因为它是"没配 Key"时唯一的依靠，
而且它是纯确定性的 —— 适合用测试钉死。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend.ai.schema import ALLOWED_CATEGORIES
from backend.services.assistant import intent as intent_mod
from backend.services.assistant import tools as tools_mod
from backend.services.assistant.service import AssistantService

# ======================================================================
# 工具层
# ======================================================================
class TestTools:
    def test_search_returns_real_notices(self, seeded_db):
        r = tools_mod.execute("search_notices", {"query": "奖学金"})
        assert r.ok
        assert len(r.data) >= 1
        assert all("奖学金" in n["title"] or "奖学金" in (n["ai_summary"] or "")
                   for n in r.data)

    def test_search_filters_by_category(self, seeded_db):
        r = tools_mod.execute("search_notices", {"category": "科研"})
        assert r.ok
        assert all(n["ai_category"] == "科研" for n in r.data)

    def test_search_respects_limit(self, seeded_db):
        r = tools_mod.execute("search_notices", {"limit": 3})
        assert r.ok
        assert len(r.data) == 3

    def test_search_limit_is_capped(self, seeded_db):
        """limit 传超大也不能真返回那么多 —— 它要进模型上下文。"""
        r = tools_mod.execute("search_notices", {"limit": 9999})
        assert r.ok
        assert len(r.data) <= tools_mod.MAX_TOOL_RESULTS

    def test_unknown_category_is_ignored_not_raised(self, seeded_db):
        """模型偶尔会造分类。忽略它比让整轮对话失败好。"""
        r = tools_mod.execute("search_notices", {"category": "不存在的分类"})
        assert r.ok
        assert len(r.data) > 0      # 退化成"不带分类筛选"

    def test_get_notice_includes_content(self, seeded_db):
        r = tools_mod.execute("get_notice", {"notice_id": 1})
        assert r.ok
        assert r.data["id"] == 1
        assert "title" in r.data

    def test_get_notice_missing(self, seeded_db):
        r = tools_mod.execute("get_notice", {"notice_id": 999999})
        assert not r.ok
        assert "不存在" in r.error

    def test_overview(self, seeded_db):
        r = tools_mod.execute("get_overview")
        assert r.ok
        assert r.data["total"] == 20
        assert r.data["today"] == date.today().isoformat()

    def test_tool_keys_are_consistent(self, seeded_db):
        """工具返回的键名一律英文 —— 混用中英会让调用方猜不到用哪个。

        （这条是补的：`get_overview` 第一版返回的是中文键，
        和其他工具不一致，渲染层直接 KeyError。）
        """
        for name, args in (
            ("get_overview", {}),
            ("search_notices", {"limit": 1}),
            ("get_notice", {"notice_id": 1}),
        ):
            data = tools_mod.execute(name, args).data
            sample = data[0] if isinstance(data, list) else data
            for key in sample:
                assert key.isascii(), f"{name} 返回了非英文键名：{key!r}"

    def test_unknown_tool_gives_helpful_error(self, seeded_db):
        r = tools_mod.execute("no_such_tool")
        assert not r.ok
        assert "search_notices" in r.error, "错误信息里要列出可用工具，模型才能改正"

    def test_bad_args_gives_error_not_crash(self, seeded_db):
        r = tools_mod.execute("get_notice", {"wrong_param": 1})
        assert not r.ok
        assert "参数" in r.error


class TestMutatingTools:
    """写工具**不执行**，只返回待确认动作。

    理由：模型可能误解意图 —— 用户问"哪些是未读的"，
    模型可能理解成"把未读的标掉"。直接执行就删了用户的信息。
    """

    def test_mark_read_does_not_execute(self, seeded_db):
        before = [n["user_status"] for n in tools_mod.execute(
            "search_notices", {"limit": 3}).data]

        r = tools_mod.execute("mark_read", {"notice_ids": [1, 2, 3]})
        assert r.ok
        assert r.pending_action is not None
        assert r.pending_action["kind"] == "mark_read"
        assert r.pending_action["notice_ids"] == [1, 2, 3]

        after = [n["user_status"] for n in tools_mod.execute(
            "search_notices", {"limit": 3}).data]
        assert before == after, "工具层不该真的改数据"

    def test_set_category_does_not_execute(self, seeded_db):
        r = tools_mod.execute("set_category", {"notice_id": 1, "category": "讲座"})
        assert r.ok
        assert r.pending_action["kind"] == "set_category"
        assert r.pending_action["category"] == "讲座"

        from backend.repository.notice_repo import notice_repo

        assert notice_repo.get(1)["ai_category"] != "讲座"

    def test_set_category_rejects_invalid(self, seeded_db):
        r = tools_mod.execute("set_category", {"notice_id": 1, "category": "体育"})
        assert not r.ok
        assert "不在允许的取值里" in r.error

    def test_star_does_not_execute(self, seeded_db):
        r = tools_mod.execute("star_notice", {"notice_id": 1, "starred": True})
        assert r.ok
        assert r.pending_action["status"] == "starred"

    def test_add_calendar_does_not_execute(self, seeded_db):
        from backend.repository.calendar_repo import calendar_repo

        before = len(calendar_repo.list_range("2000-01-01", "2099-12-31"))
        r = tools_mod.execute(
            "add_calendar_task",
            {"title": "交创新竞赛报名表", "task_date": "2026-12-12"},
        )
        assert r.ok
        assert r.pending_action["kind"] == "add_calendar_task"
        assert r.pending_action["task_date"] == "2026-12-12"
        after = len(calendar_repo.list_range("2000-01-01", "2099-12-31"))
        assert before == after, "写日历工具在用户确认前不该落库"

        exec_res = AssistantService().execute_action(r.pending_action)
        assert exec_res["ok"]
        assert len(calendar_repo.list_range("2000-01-01", "2099-12-31")) == before + 1

    def test_mutating_tools_are_marked(self):
        """写工具的清单要准确 —— 前端靠它决定要不要弹确认框。"""
        assert tools_mod.MUTATING_TOOLS == {
            "mark_read", "set_category", "star_notice", "add_calendar_task", "sync_wechat_tasks"
        }
        for name in tools_mod.MUTATING_TOOLS:
            assert tools_mod.TOOLS_BY_NAME[name].mutating is True


# ======================================================================
# 意图解析（规则模式的大脑）
# ======================================================================
class TestIntentParse:
    def test_deadline_question(self):
        """"这周有什么要交的" → 7 天内截止。"""
        it = intent_mod.parse("这周有什么要交的")
        assert it.deadline_within == 7
        assert it.window_label == "本周"

    def test_deadline_without_time_word(self):
        """"有什么要交的"没提时间，默认看一周内 —— 潜台词是"近期"。"""
        it = intent_mod.parse("有什么要交的")
        assert it.deadline_within == 7

    def test_today(self):
        assert intent_mod.parse("今天有什么截止").deadline_within == 1

    def test_category(self):
        it = intent_mod.parse("奖学金有哪些")
        assert it.category == "奖学金"

    def test_unread(self):
        it = intent_mod.parse("未读的通知")
        assert it.unread_only is True

    def test_starred(self):
        it = intent_mod.parse("我收藏的")
        assert it.starred_only is True

    def test_keyword_search(self):
        it = intent_mod.parse("关于实习的通知")
        assert it.query == "实习"
        assert it.deadline_within is None

    def test_overview(self):
        assert intent_mod.parse("一共多少条").kind == "overview"
        assert intent_mod.parse("什么情况").kind == "overview"

    def test_unknown_is_honest(self):
        """⚠️ 解析不出来时要**明确说没听懂**，不能硬猜一个条件。

        硬猜的结果看起来像答案，用户会信 —— 比说不知道糟得多。
        """
        it = intent_mod.parse("嗯")
        assert it.kind == "unknown"

    def test_empty_input(self):
        assert intent_mod.parse("").kind == "unknown"
        assert intent_mod.parse("   ").kind == "unknown"

    def test_combined_conditions(self):
        it = intent_mod.parse("这周未读的奖学金通知")
        assert it.deadline_within == 7
        assert it.unread_only is True
        assert it.category == "奖学金"

    def test_stopwords_are_stripped_from_keyword(self):
        """"这周有什么要交的" 里的"这周/有什么/要交/的"都要剔掉，
        否则会拿整句去搜，命中 0 条。"""
        it = intent_mod.parse("这周有什么要交的")
        assert it.query == "", f"关键词应该被剔干净，实际是 {it.query!r}"

    def test_status_word_is_not_used_as_keyword(self):
        """⚠️ 状态词被识别成筛选后，必须从关键词里剔掉。

        否则 "未读的通知" 会变成 `unread_only=True AND search="未读"`，
        去正文里搜"未读"两个字 —— 命中 0 条。
        （第一版就是这个 bug，在真实接口上才暴露出来。）
        """
        it = intent_mod.parse("未读的通知")
        assert it.unread_only is True
        assert it.query == "", f"「未读」不该当关键词，实际是 {it.query!r}"

        it2 = intent_mod.parse("我收藏的")
        assert it2.starred_only is True
        assert it2.query == "", f"「收藏」不该当关键词，实际是 {it2.query!r}"

    def test_status_word_with_real_keyword(self):
        """状态词剔掉，但真正的内容词要留下。"""
        it = intent_mod.parse("未读的奖学金通知")
        assert it.unread_only is True
        assert it.category == "奖学金"
        assert it.query == ""

    def test_keyword_survives_stripping(self):
        it = intent_mod.parse("这周关于挑战杯的通知")
        assert "挑战杯" in it.query

    def test_describe_is_readable(self):
        it = intent_mod.parse("这周未读的奖学金")
        desc = it.describe()
        assert "本周" in desc
        assert "奖学金" in desc
        assert "未读" in desc


# ======================================================================
# 规则模式端到端
# ======================================================================
class TestRulesMode:
    @pytest.fixture
    def svc(self):
        return AssistantService()

    def test_deadline_question_answers_with_real_data(self, seeded_db, svc):
        """无 Key 时也要能回答"这周要交什么"，而且给的是真数据。"""
        # 造一条 3 天后截止的
        from backend.repository.notice_repo import notice_repo

        notice_repo.save_ai_result(
            1, category="教务", summary="x",
            deadline=date.today() + timedelta(days=3),
            importance=3, target_audience="", model="t", prompt_version="v1",
        )

        reply = svc.chat([{"role": "user", "content": "这周有什么要交的"}])

        assert reply.mode == "rules"
        assert "1" in reply.reply           # 找到 1 条
        assert reply.citations == [1]
        assert reply.steps[0]["tool"] == "search_notices"

    def test_overview_question(self, seeded_db, svc):
        reply = svc.chat([{"role": "user", "content": "一共多少条"}])
        assert reply.mode == "rules"
        assert "20" in reply.reply

    def test_unknown_question_offers_examples(self, seeded_db, svc):
        reply = svc.chat([{"role": "user", "content": "嗯"}])
        assert reply.mode == "rules"
        assert "没太听懂" in reply.reply
        assert "这周有什么要交的" in reply.reply, "要给例子，不能只说不知道"

    def test_no_results_is_stated_clearly(self, seeded_db, svc):
        reply = svc.chat([{"role": "user", "content": "关于量子纠缠的通知"}])
        assert "没有找到" in reply.reply

    def test_reply_wording_matches_behavior(self, seeded_db, svc):
        """⚠️ 回复里的提示必须和界面实际行为一致。

        第一版写的是"点上面的标题可以直接打开"——但标题没绑定点击，
        用户点了没反应。**文案承诺了做不到的事，比不提示还糟。**
        可点的只有下面的编号按钮。
        """
        # 用未读筛选（种子数据里 20 条都是未读），保证有结果
        reply = svc.chat([{"role": "user", "content": "未读的通知"}])
        assert reply.citations, "这条查询应该有结果，否则测不到文案"
        assert "标题" not in reply.reply, "标题不可点，不该让用户去点它"
        assert "编号" in reply.reply

    def test_empty_messages(self, seeded_db, svc):
        reply = svc.chat([])
        assert reply.reply


# ======================================================================
# 模型输出的解析与清洗（不联网，直接测纯函数）
# ======================================================================
class TestActionParsing:
    def test_plain_json(self):
        a = AssistantService._parse_action('{"action": "get_overview"}')
        assert a == {"action": "get_overview"}

    def test_code_fenced_json(self):
        """模型常把 JSON 包在 ```json 里 —— 必须宽容处理。"""
        a = AssistantService._parse_action(
            '```json\n{"action": "answer", "text": "好的"}\n```'
        )
        assert a["action"] == "answer"

    def test_json_with_prefix_prose(self):
        a = AssistantService._parse_action(
            '好的，我来查一下。\n{"action": "get_overview"}'
        )
        assert a["action"] == "get_overview"

    def test_garbage_returns_none(self):
        assert AssistantService._parse_action("我完全不知道该说什么") is None
        assert AssistantService._parse_action("") is None

    def test_missing_action_key_returns_none(self):
        assert AssistantService._parse_action('{"text": "没有 action 字段"}') is None


class TestCitationCleaning:
    def test_keeps_real_ids(self, seeded_db):
        assert AssistantService._clean_citations([1, 2]) == [1, 2]

    def test_drops_fabricated_ids(self, seeded_db):
        """⚠️ 模型可能编出不存在的编号。

        前端会拿编号去跳转 —— 编号错了就是一次误导。
        所以必须逐个核对是否真实存在。
        """
        cleaned = AssistantService._clean_citations([1, 999999, 2, 888888])
        assert cleaned == [1, 2]

    def test_dedupes_and_caps(self, seeded_db):
        assert AssistantService._clean_citations([1, 1, 1]) == [1]

    def test_handles_junk(self, seeded_db):
        assert AssistantService._clean_citations(None) == []
        assert AssistantService._clean_citations("不是数组") == []
        assert AssistantService._clean_citations(["abc", 1, None]) == [1]


# ======================================================================
# 执行确认过的写操作
# ======================================================================
class TestExecuteAction:
    @pytest.fixture
    def svc(self):
        return AssistantService()

    def test_mark_read(self, seeded_db, svc):
        from backend.repository.notice_repo import notice_repo

        assert notice_repo.get(1)["user_status"] == "unread"
        res = svc.execute_action({"kind": "mark_read", "notice_ids": [1, 2]})
        assert res["ok"]
        assert res["affected"] == 2
        assert notice_repo.get(1)["user_status"] == "read"

    def test_mark_read_drops_bad_ids(self, seeded_db, svc):
        """⚠️ 重新校验参数，不信任前端 —— 前端传来的和模型输出一样不可信。"""
        res = svc.execute_action({"kind": "mark_read", "notice_ids": [1, 999999]})
        assert res["ok"]
        assert res["affected"] == 1

    def test_mark_read_all_invalid(self, seeded_db, svc):
        res = svc.execute_action({"kind": "mark_read", "notice_ids": [999999]})
        assert not res["ok"]

    def test_set_category_validates(self, seeded_db, svc):
        res = svc.execute_action(
            {"kind": "set_category", "notice_id": 1, "category": "体育"}
        )
        assert not res["ok"]
        assert "不合法" in res["message"]

    def test_set_category_works_and_learns(self, seeded_db, svc):
        from backend.repository.notice_repo import notice_repo

        res = svc.execute_action(
            {"kind": "set_category", "notice_id": 1, "category": "讲座"}
        )
        assert res["ok"]
        assert notice_repo.get(1)["ai_category"] == "讲座"
        assert "learned_rules" in res

    def test_set_status(self, seeded_db, svc):
        from backend.repository.notice_repo import notice_repo

        res = svc.execute_action(
            {"kind": "set_status", "notice_id": 1, "status": "starred"}
        )
        assert res["ok"]
        assert notice_repo.get(1)["user_status"] == "starred"

    def test_unknown_kind(self, seeded_db, svc):
        res = svc.execute_action({"kind": "delete_everything"})
        assert not res["ok"]


# ======================================================================
# 状态上报
# ======================================================================
class TestStatus:
    def test_reports_rules_mode_without_key(self, temp_db):
        st = AssistantService().status()
        assert st["available"] is True, "没配 Key 也要可用 —— 这是设计承诺"
        assert st["mode"] == "rules"
        assert st["llm_configured"] is False
        assert "结构化提问" in st["hint"]

    def test_lists_tools(self, temp_db):
        st = AssistantService().status()
        assert "search_notices" in st["tools"]
        assert "mark_read" in st["tools"]


# ======================================================================
# 写操作意图（规则模式）
# ======================================================================
#
# 用户明确要的是「问答 + 执行操作」。写操作如果只在模型模式可用，
# 没配 Key 时这个能力就等于不存在 —— 所以规则层也要能识别。
class TestActionIntent:
    def test_mark_read_by_ordinal(self):
        a = intent_mod.parse_action("把第 1 条标记为已读", {"citations": [5, 6]})
        assert a is not None
        assert a.tool == "mark_read"
        assert a.args == {"notice_ids": [5]}

    def test_chinese_numeral(self):
        a = intent_mod.parse_action("第二条设为已读", {"citations": [7, 8]})
        assert a is not None and a.args == {"notice_ids": [8]}

    def test_two_ordinals(self):
        a = intent_mod.parse_action(
            "第 1 条和第 2 条标记为已读", {"citations": [3, 4, 5]}
        )
        assert a is not None and a.args == {"notice_ids": [3, 4]}

    def test_star(self):
        a = intent_mod.parse_action("收藏第 2 条", {"citations": [7, 8]})
        assert a is not None
        assert a.tool == "star_notice"
        assert a.args == {"notice_id": 8, "starred": True}

    def test_unstar(self):
        a = intent_mod.parse_action("取消收藏第 1 条", {"citations": [9]})
        assert a is not None
        assert a.args == {"notice_id": 9, "starred": False}

    def test_set_category(self):
        a = intent_mod.parse_action("把第 1 条改成竞赛", {"citations": [4]})
        assert a is not None
        assert a.tool == "set_category"
        assert a.args == {"notice_id": 4, "category": "竞赛"}

    def test_pronoun_uses_open_notice(self):
        a = intent_mod.parse_action("把这条标记为已读", {"notice_id": 12})
        assert a is not None and a.args == {"notice_ids": [12]}

    def test_pronoun_without_open_notice_explains(self):
        a = intent_mod.parse_action("把这条标记为已读", {})
        assert a is not None and a.tool == ""
        assert "打开某条通知" in a.error

    def test_ordinal_out_of_range_explains(self):
        a = intent_mod.parse_action("把第 9 条标记为已读", {"citations": [1, 2]})
        assert a is not None and a.tool == ""
        assert "没有第 9 条" in a.error

    def test_starred_listing_is_not_an_action(self):
        """「收藏的通知」是筛选收藏，不该被当成"去收藏某一条"。"""
        assert intent_mod.parse_action("收藏的通知", {"citations": [1]}) is None

    def test_plain_search_is_not_an_action(self):
        assert intent_mod.parse_action("奖学金有哪些", {"citations": [1]}) is None


class TestRulesModeActions:
    @pytest.fixture
    def svc(self):
        return AssistantService()

    def test_action_returns_pending_without_writing(self, seeded_db, svc):
        from backend.repository.notice_repo import notice_repo

        assert notice_repo.get(2)["user_status"] == "unread"
        reply = svc.chat(
            [{"role": "user", "content": "收藏第 2 条"}],
            context={"citations": [1, 2, 3]},
        )
        assert reply.pending_action is not None
        assert reply.pending_action["kind"] == "set_status"
        assert reply.pending_action["notice_id"] == 2
        assert "确认" in reply.reply
        # 关键：没确认之前不能动数据
        assert notice_repo.get(2)["user_status"] == "unread"

    def test_confirmed_action_executes(self, seeded_db, svc):
        from backend.repository.notice_repo import notice_repo

        reply = svc.chat(
            [{"role": "user", "content": "把第 1 条标记为已读"}],
            context={"citations": [1]},
        )
        res = svc.execute_action(reply.pending_action)
        assert res["ok"]
        assert notice_repo.get(1)["user_status"] == "read"

    def test_greeting_is_not_a_search(self, seeded_db, svc):
        reply = svc.chat([{"role": "user", "content": "你好"}])
        assert reply.mode == "rules"
        assert "小通" in reply.reply
        assert "没有找到" not in reply.reply

    def test_thanks(self, seeded_db, svc):
        reply = svc.chat([{"role": "user", "content": "谢谢"}])
        assert "不客气" in reply.reply

    def test_deadline_empty_wording(self, seeded_db, svc):
        """没有本周截止的，要说"没有要截止的"，不是"没有找到本周的通知"。"""
        reply = svc.chat([{"role": "user", "content": "这周有什么要交的"}])
        assert "截止" in reply.reply


class TestSystemPromptContext:
    def test_prompt_includes_citation_table(self, seeded_db):
        """「第 N 条」必须能映射到真实 id，靠的就是这段对照表。"""
        svc = AssistantService()
        prompt = svc._system_prompt(context={"citations": [3, 7]})
        assert "最近一次回答列出的通知" in prompt
        assert "1. id=3" in prompt
        assert "2. id=7" in prompt

    def test_prompt_without_citations(self, seeded_db):
        svc = AssistantService()
        prompt = svc._system_prompt(context=None)
        assert "1. id=" not in prompt


class TestLLMMalformedOutput:
    """模型输出坏 JSON 时不能把原文塞给用户。

    实测模型会吐 `{"}` 这种截断 JSON，第一版实现直接原样返回，
    用户看到的就是一串乱码 —— 比报错还糟。
    """

    def test_truncated_json_is_retried_not_shown(self, seeded_db):
        class FakeClient:
            configured = True

            def __init__(self):
                self.calls = 0

            def chat(self, convo, **kwargs):
                self.calls += 1

                class _Resp:
                    total_tokens = 5

                r = _Resp()
                if self.calls == 1:
                    r.content = '{"}'
                else:
                    r.content = '{"action": "answer", "text": "好的", "citations": []}'
                return r

        svc = AssistantService()
        client = FakeClient()
        reply = svc._chat_llm(
            client,
            [{"role": "user", "content": "收藏的通知"}],
            context=None,
        )
        assert client.calls == 2, "坏 JSON 应该触发重写，而不是直接展示"
        assert reply.reply == "好的"

    def test_dsml_markup_is_parsed_as_tool_call(self, seeded_db):
        """DeepSeek 系列偶发吐出 `<｜DSML｜ invoke>` 时，应解析并执行工具，而不是原文展示。"""

        class FakeClient:
            configured = True

            def __init__(self):
                self.calls = 0

            def chat(self, convo, **kwargs):
                self.calls += 1

                class _Resp:
                    total_tokens = 12

                r = _Resp()
                if self.calls == 1:
                    r.content = (
                        "<｜DSML｜ calls>\n"
                        '<｜DSML｜ invoke name="search_notices">\n'
                        '<｜DSML｜ parameter name="query" string="false">true</｜DSML｜ parameter>\n'
                        '<｜DSML｜ parameter name="limit" string="false">2</｜DSML｜ parameter>\n'
                        "</｜DSML｜ invoke>\n"
                        "</｜DSML｜ calls>"
                    )
                else:
                    r.content = '{"action": "answer", "text": "已查到近期通知。", "citations": [1]}'
                return r

        svc = AssistantService()
        reply = svc._chat_llm(
            FakeClient(),
            [{"role": "user", "content": "帮我查通知"}],
            context=None,
        )
        assert reply.mode == "llm"
        assert reply.reply == "已查到近期通知。"
        assert len(reply.steps) == 1
        assert reply.steps[0]["tool"] == "search_notices"
        assert reply.steps[0]["ok"] is True

    def test_three_tools_still_get_final_synthesis_turn(self, seeded_db):
        """连续调用 3 次工具后，第 4 次应当允许模型汇总成最终答复。"""

        class FakeClient:
            configured = True

            def __init__(self):
                self.calls = 0

            def chat(self, convo, **kwargs):
                self.calls += 1

                class _Resp:
                    total_tokens = 10

                r = _Resp()
                if self.calls == 1:
                    r.content = '{"action": "get_overview", "args": {}}'
                elif self.calls == 2:
                    r.content = '{"action": "get_calendar_tasks", "args": {}}'
                elif self.calls == 3:
                    r.content = '{"action": "search_notices", "args": {"limit": 2}}'
                else:
                    r.content = '{"action": "answer", "text": "汇总完成：共 20 条通知。", "citations": [1]}'
                return r

        svc = AssistantService()
        reply = svc._chat_llm(
            FakeClient(),
            [{"role": "user", "content": "汇总全部通知和日历待办"}],
            context=None,
        )
        assert reply.mode == "llm"
        assert reply.reply == "汇总完成：共 20 条通知。"
        assert len(reply.steps) == 3
        assert reply.citations == [1]
