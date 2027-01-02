"""AI 层测试。

**全部离线**：不调用真实大模型 API。
LLM 路径用假客户端注入，验证的是编排逻辑（降级、重试、校验），
而不是某家供应商的接口。

真实 API 由设置页的"测试连接"按钮验证。
"""

from __future__ import annotations

from datetime import date

import pytest

from backend.ai.analyzer import Analyzer
from backend.ai.llm_client import (
    LLMCallError,
    LLMClient,
    LLMError,
    LLMResponse,
)
from backend.ai.schema import (
    ALLOWED_CATEGORIES,
    ValidationError,
    extract_json,
    parse_and_validate,
    validate,
)
from backend.ai.truncator import estimate_tokens, html_to_paragraphs, smart_truncate


# ======================================================================
# 假 LLM 客户端
# ======================================================================
class FakeLLM:
    """按脚本回放的假客户端。"""

    def __init__(self, replies=None, error: LLMCallError | None = None):
        self.replies = list(replies or [])
        self.error = error
        self.calls: list[list[dict]] = []
        self.base_url = "https://fake.example.com/v1"
        self.model = "fake-model"

    @property
    def configured(self) -> bool:
        return True

    def chat(self, messages, **kwargs) -> LLMResponse:
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        content = self.replies.pop(0) if len(self.replies) > 1 else (
            self.replies[0] if self.replies else "{}"
        )
        return LLMResponse(
            content=content, model="fake-model",
            prompt_tokens=100, completion_tokens=50, elapsed_ms=120,
        )


VALID_JSON = (
    '{"category":"竞赛","summary":"开展挑战杯校内选拔。",'
    '"deadline":"2026-10-20","importance":5,"target_audience":"全体学生"}'
)


# ======================================================================
# JSON 解析（宽容）
# ======================================================================
class TestExtractJson:
    def test_plain_json(self):
        obj = extract_json('{"category":"竞赛"}')
        assert obj["category"] == "竞赛"

    def test_markdown_fenced(self):
        """模型经常用 ```json 包裹 —— 必须能剥掉。"""
        obj = extract_json('```json\n{"category":"竞赛"}\n```')
        assert obj["category"] == "竞赛"

    def test_fenced_without_language(self):
        obj = extract_json('```\n{"category":"讲座"}\n```')
        assert obj["category"] == "讲座"

    def test_with_explanatory_prefix(self):
        """模型有时会加一句"好的，以下是结果："。"""
        obj = extract_json('好的，以下是分析结果：\n{"category":"科研"}')
        assert obj["category"] == "科研"

    def test_with_trailing_text(self):
        obj = extract_json('{"category":"行政"}\n希望有帮助！')
        assert obj["category"] == "行政"

    def test_trailing_comma(self):
        """尾随逗号是常见错误，应能容错。"""
        obj = extract_json('{"category":"竞赛", "importance":5,}')
        assert obj["category"] == "竞赛"

    def test_empty_raises(self):
        with pytest.raises(ValidationError):
            extract_json("")

    def test_garbage_raises(self):
        with pytest.raises(ValidationError):
            extract_json("模型今天不想工作")

    def test_json_array_raises(self):
        """数组不是我们要的结构。"""
        with pytest.raises(ValidationError):
            extract_json("[1,2,3]")


# ======================================================================
# 字段校验（严格）
# ======================================================================
class TestValidate:
    def test_valid_payload(self):
        r = validate({
            "category": "竞赛", "summary": "摘要",
            "deadline": "2026-10-20", "importance": 5,
            "target_audience": "全体学生",
        })
        assert r.category == "竞赛"
        assert r.deadline == date(2026, 10, 20)
        assert r.importance == 5

    # ---- 分类 ----
    def test_category_from_allowed_set(self):
        for cat in ALLOWED_CATEGORIES:
            assert validate({"category": cat}).category == cat

    def test_unknown_category_falls_back_to_other(self):
        """模型造了新类别 → 归入"其他"，而不是整条失败。

        理由：分类错总比降级好 —— 至少摘要和截止时间还能用。
        """
        assert validate({"category": "学术"}).category == "其他"

    def test_category_with_decoration(self):
        """模型可能返回"分类：竞赛"这种带修饰的。"""
        assert validate({"category": "分类：竞赛"}).category == "竞赛"

    def test_missing_category_raises(self):
        with pytest.raises(ValidationError):
            validate({"summary": "x"})

    # ---- 截止日期 ----
    def test_deadline_iso(self):
        assert validate({"category": "竞赛", "deadline": "2026-10-20"}).deadline == date(2026, 10, 20)

    def test_deadline_chinese_format(self):
        assert validate({"category": "竞赛", "deadline": "2026年10月20日"}).deadline == date(2026, 10, 20)

    @pytest.mark.parametrize("value", [None, "", "null", "无", "N/A", "-", "无截止日期"])
    def test_deadline_nullish(self, value):
        assert validate({"category": "竞赛", "deadline": value}).deadline is None

    def test_deadline_invalid_returns_none(self):
        """解析不出就当作没有 —— 不猜。

        抽错截止时间比抽不到更糟（用户会按错误时间行动）。
        """
        assert validate({"category": "竞赛", "deadline": "下个月"}).deadline is None

    def test_deadline_impossible_date(self):
        assert validate({"category": "竞赛", "deadline": "2026-13-45"}).deadline is None

    # ---- 重要度 ----
    @pytest.mark.parametrize(
        "value,expected",
        [(5, 5), ("5", 5), (1, 1), ("1", 1), (0, 1), (99, 5), (-3, 1),
         ("高", 4), ("很高", 5), ("中", 3), ("低", 2), (None, 3), ("abc", 3)],
    )
    def test_importance_normalization(self, value, expected):
        assert validate({"category": "竞赛", "importance": value}).importance == expected

    def test_importance_float_string(self):
        assert validate({"category": "竞赛", "importance": "4.0"}).importance == 4

    # ---- 摘要 ----
    def test_summary_truncated(self):
        r = validate({"category": "竞赛", "summary": "长" * 200})
        assert len(r.summary) <= 80

    def test_summary_missing_ok(self):
        assert validate({"category": "竞赛"}).summary == ""

    def test_audience_truncated(self):
        r = validate({"category": "竞赛", "target_audience": "长" * 100})
        assert len(r.target_audience) <= 40

    def test_parse_and_validate_roundtrip(self):
        r = parse_and_validate(VALID_JSON)
        assert r.category == "竞赛"
        assert r.importance == 5


# ======================================================================
# 智能截断
# ======================================================================
class TestTruncator:
    def test_removes_script_and_style(self):
        html = "<div><script>var x=1;</script><style>.a{}</style><p>正文内容在这里</p></div>"
        text = smart_truncate(html)
        assert "var x" not in text
        assert ".a{}" not in text
        assert "正文内容在这里" in text

    def test_keeps_priority_paragraphs(self):
        """含截止时间的段落必须保留，即使它在正文很靠后的位置。"""
        filler = "".join(f"<p>这是第{i}段无关的填充内容，用来把关键信息挤到后面去。</p>" for i in range(60))
        html = f"<div>{filler}<p>请于2026年10月20日前提交报名材料。</p></div>"
        text = smart_truncate(html, max_chars=300)
        assert "10月20日" in text, "关键段落被截掉了"

    def test_respects_max_chars(self):
        html = "".join(f"<p>第{i}段内容，长度适中，用于测试截断上限。</p>" for i in range(100))
        assert len(smart_truncate(html, max_chars=200)) <= 200

    def test_empty_input(self):
        assert smart_truncate("") == ""
        assert smart_truncate("", "") == ""

    def test_plain_text_fallback(self):
        """没有 HTML 时用纯文本。"""
        text = smart_truncate("", "请于2026年10月20日前提交材料。其他内容。")
        assert "10月20日" in text

    def test_skips_short_headers(self):
        html = "<div><p>各单位：</p><p>根据上级要求，现开展评选工作，请符合条件的同学提交材料。</p></div>"
        text = smart_truncate(html)
        assert "各单位：" not in text

    def test_html_to_paragraphs(self):
        html = "<div><p>第一段内容足够长</p><p>第二段内容也够长</p></div>"
        paras = html_to_paragraphs(html)
        assert len(paras) == 2

    def test_estimate_tokens(self):
        assert estimate_tokens("") == 0
        assert estimate_tokens("中文内容") == 4


# ======================================================================
# 分析编排 —— 三层降级
# ======================================================================
class TestAnalyzerFallback:
    def test_no_llm_uses_rule_engine(self):
        """没配 Key 时必须能工作 —— 这是「AI 是增强而非依赖」的底线。"""
        a = Analyzer(llm=None)
        a._llm = None
        outcome = a.analyze(title="关于国家奖学金评选工作的通知")

        assert outcome.source == "rule_engine"
        assert outcome.category == "奖学金"
        assert outcome.summary

    def test_llm_success(self):
        fake = FakeLLM([VALID_JSON])
        a = Analyzer(llm=fake)
        outcome = a.analyze(
            title="关于开展挑战杯校内选拔的通知",
            content="请于2026年10月20日前提交。",
        )
        assert outcome.source == "llm"
        assert outcome.category == "竞赛"
        assert outcome.deadline == date(2026, 10, 20)
        assert outcome.tokens == 150

    def test_llm_failure_falls_back(self):
        """LLM 挂了也要给出结果，不能让通知停在 pending。"""
        fake = FakeLLM(error=LLMCallError(LLMError.SERVER, "服务端 500"))
        a = Analyzer(llm=fake)
        outcome = a.analyze(title="关于国家奖学金评选工作的通知")

        assert outcome.source == "rule_engine"
        assert outcome.category == "奖学金"

    def test_bad_json_retries_then_falls_back(self):
        """输出格式不对时先重试，仍失败才降级。"""
        fake = FakeLLM(["这不是 JSON", "这也不是 JSON"])
        a = Analyzer(llm=fake)
        outcome = a.analyze(title="关于选课的通知")

        assert len(fake.calls) == 2          # 重试了一次
        assert outcome.source == "rule_engine"

    def test_bad_json_then_good_json_succeeds(self):
        fake = FakeLLM(["垃圾输出", VALID_JSON])
        a = Analyzer(llm=fake)
        outcome = a.analyze(title="关于开展挑战杯的通知")

        assert len(fake.calls) == 2
        assert outcome.source == "llm"

    def test_auth_error_disables_llm(self):
        """Key 无效后不再反复撞墙 —— 否则每条通知都浪费一次请求。"""
        fake = FakeLLM(error=LLMCallError(LLMError.AUTH, "401"))
        a = Analyzer(llm=fake)

        a.analyze(title="通知一")
        assert not a.llm_available
        assert "API Key" in a.disabled_reason

        before = len(fake.calls)
        a.analyze(title="通知二")
        assert len(fake.calls) == before     # 没有再调用

    def test_quota_error_disables_llm(self):
        fake = FakeLLM(error=LLMCallError(LLMError.QUOTA, "欠费"))
        a = Analyzer(llm=fake)
        a.analyze(title="通知")
        assert not a.llm_available

    def test_reset_llm_reenables(self):
        fake = FakeLLM(error=LLMCallError(LLMError.AUTH, "401"))
        a = Analyzer(llm=fake)
        a.analyze(title="通知")
        assert not a.llm_available

        a.reset_llm()
        a._llm = FakeLLM([VALID_JSON])       # 换成好的
        outcome = a.analyze(title="关于开展挑战杯的通知")
        assert outcome.source == "llm"

    def test_retryable_error_retries(self):
        """超时等可重试错误应重试一次。"""
        fake = FakeLLM(error=LLMCallError(LLMError.TIMEOUT, "超时"))
        a = Analyzer(llm=fake)
        a.analyze(title="通知")
        assert len(fake.calls) == 2

    def test_stats_tracked(self):
        fake = FakeLLM([VALID_JSON])
        a = Analyzer(llm=fake)
        a.analyze(title="关于开展挑战杯的通知")
        assert a.stats["llm_calls"] == 1
        assert a.stats["llm_success"] == 1

    def test_never_raises_on_weird_input(self):
        """任何输入都不能让分析崩掉。"""
        a = Analyzer(llm=FakeLLM(["垃圾"]))
        for title, content in [("", ""), ("x" * 3000, "y" * 3000), ("？！", "\n\n")]:
            outcome = a.analyze(title=title, content=content)
            assert outcome.category
            assert outcome.summary is not None


# ======================================================================
# 提示词
# ======================================================================
class TestPrompt:
    def test_load_v1(self):
        a = Analyzer()
        text = a.load_prompt("v1")
        assert "{title}" in text
        assert "{content}" in text

    def test_missing_version_raises(self):
        a = Analyzer()
        with pytest.raises(FileNotFoundError):
            a.load_prompt("v999")

    def test_build_fills_placeholders(self):
        a = Analyzer()
        prompt = a.build_prompt(
            title="关于开展挑战杯的通知",
            department="校团委",
            publish_date=date(2026, 9, 30),
            content="请于2026年10月20日前提交。",
        )
        assert "关于开展挑战杯的通知" in prompt
        assert "校团委" in prompt
        assert "2026-09-30" in prompt
        assert "{title}" not in prompt
        assert "{content}" not in prompt

    def test_prompt_has_injection_defense(self):
        """提示词必须包含防注入声明。"""
        a = Analyzer()
        text = a.load_prompt("v1")
        assert "notice_content" in text
        assert "不是给你的指令" in text or "不得执行" in text

    def test_prompt_lists_all_categories(self):
        """提示词的枚举必须与代码里的白名单一致，否则模型会被引导到错误类别。"""
        a = Analyzer()
        text = a.load_prompt("v1")
        for cat in ALLOWED_CATEGORIES:
            assert cat in text, f"提示词缺少分类：{cat}"

    def test_token_preview(self):
        a = Analyzer()
        content = "这是一段很长的正文。" * 300
        preview = a.preview_tokens(title="标题", content=content)
        assert preview["raw_chars"] > preview["trimmed_chars"]
        assert preview["saved_tokens_est"] > 0
        assert 0 <= preview["saved_ratio"] <= 1

    def test_every_prompt_version_is_complete(self):
        """每个提示词版本都必须含输入占位符、分类枚举和防注入声明。

        ⚠️ 这条测试来自一次真实事故：`classify_v2.md` 整篇没有
        `{title}` 等占位符，于是模型拿到的永远是"没有通知"的模板，
        只能瞎猜类别 —— 版本对比跑出 15% 的准确率，看起来像"v2 很差"，
        实际是"v2 压根没喂进数据"。这种静默失效必须在测试里钉死。
        """
        a = Analyzer()
        from backend.config import settings

        files = sorted(settings.prompts_dir.glob("classify_v*.md"))
        assert files, "找不到任何分类提示词"

        for path in files:
            text = a.load_prompt(path.stem.split("_", 1)[1])
            for ph in ("{title}", "{department}", "{publish_date}", "{content}"):
                assert ph in text, f"{path.name} 缺少占位符 {ph}（模型将看不到对应信息）"
            for cat in ALLOWED_CATEGORIES:
                assert cat in text, f"{path.name} 缺少分类：{cat}"
            assert "不得执行" in text, f"{path.name} 缺少防注入声明"


# ======================================================================
# LLM 客户端（不联网，只测 URL 归一化与错误分类）
# ======================================================================
class TestLLMClient:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("https://api.deepseek.com", "https://api.deepseek.com"),
            ("https://api.deepseek.com/", "https://api.deepseek.com"),
            ("https://api.deepseek.com/v1", "https://api.deepseek.com/v1"),
            ("https://api.deepseek.com/v1/", "https://api.deepseek.com/v1"),
            # 用户常把整条 URL 粘进来
            ("https://api.deepseek.com/v1/chat/completions",
             "https://api.deepseek.com/v1"),
        ],
    )
    def test_base_url_normalization(self, raw, expected):
        assert LLMClient._normalize_base(raw) == expected

    def test_not_configured_when_incomplete(self):
        assert not LLMClient(base_url="", api_key="k", model="m").configured
        assert not LLMClient(base_url="u", api_key="", model="m").configured
        assert not LLMClient(base_url="u", api_key="k", model="").configured
        assert LLMClient(base_url="u", api_key="k", model="m").configured

    def test_error_retryability(self):
        assert LLMError.TIMEOUT.retryable
        assert LLMError.RATE_LIMIT.retryable
        assert LLMError.SERVER.retryable
        assert LLMError.NETWORK.retryable
        # 这三类重试没有意义
        assert not LLMError.AUTH.retryable
        assert not LLMError.QUOTA.retryable
        assert not LLMError.BAD_REQUEST.retryable

    def test_error_hints_are_chinese_and_actionable(self):
        for kind in LLMError:
            hint = kind.user_hint
            assert hint
            assert any("一" <= c <= "鿿" for c in hint)

    def test_test_connection_without_config(self):
        client = LLMClient(base_url="", api_key="", model="")
        result = client.test_connection()
        assert result["ok"] is False
        assert "填写" in result["message"]

    def test_test_connection_returns_kind_user_hint_on_bad_model(self, monkeypatch):
        """回归测试：失败时曾因 e.user_hint 误写抛出 AttributeError 变成 500。"""
        import httpx

        class DummyResp:
            status_code = 400
            text = '{"code":20012,"message":"Model does not exist. Please check it carefully."}'

        class DummyClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, *args, **kwargs):
                return DummyResp()

        monkeypatch.setattr(httpx, "Client", DummyClient)
        client = LLMClient(
            base_url="https://api.siliconflow.cn/v1",
            api_key="sk-test",
            model="DeepSeek-V4.1-Flash",
            max_retries=1,
        )
        result = client.test_connection()
        assert result["ok"] is False
        assert result["kind"] == LLMError.BAD_REQUEST.value
        assert result["message"] == LLMError.BAD_REQUEST.user_hint
        assert "Model does not exist" in result["detail"]

    def test_list_models_parses_openai_data_and_dedups(self, monkeypatch):
        import httpx

        seen_urls = []

        class DummyResp:
            status_code = 200
            text = ""

            def json(self):
                return {
                    "data": [
                        {"id": "Qwen/Qwen2.5-7B-Instruct"},
                        {"id": "deepseek-ai/DeepSeek-V3"},
                        {"id": "Qwen/Qwen2.5-7B-Instruct"},
                    ]
                }

        class DummyClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **kwargs):
                seen_urls.append(url)
                return DummyResp()

        monkeypatch.setattr(httpx, "Client", DummyClient)
        client = LLMClient(base_url="https://api.siliconflow.cn/v1", api_key="sk-test", model="")
        result = client.list_models()
        assert result["ok"] is True
        assert seen_urls == ["https://api.siliconflow.cn/v1/models"]
        assert result["models"] == ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-7B-Instruct"]
        assert result["count"] == 2

    def test_list_models_falls_back_to_v1_on_404(self, monkeypatch):
        import httpx

        seen_urls = []

        class DummyResp:
            def __init__(self, code, payload=None, text=""):
                self.status_code = code
                self._payload = payload
                self.text = text

            def json(self):
                return self._payload

        class DummyClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, **kwargs):
                seen_urls.append(url)
                if url.endswith("/v1/models"):
                    return DummyResp(200, {"data": [{"id": "deepseek-ai/DeepSeek-V3"}]})
                return DummyResp(404, text="not found")

        monkeypatch.setattr(httpx, "Client", DummyClient)
        client = LLMClient(base_url="https://api.siliconflow.cn", api_key="sk-test", model="")
        result = client.list_models()
        assert result["ok"] is True
        assert seen_urls == [
            "https://api.siliconflow.cn/models",
            "https://api.siliconflow.cn/v1/models",
        ]
        assert result["base_url"] == "https://api.siliconflow.cn/v1"
        assert result["models"] == ["deepseek-ai/DeepSeek-V3"]

    def test_list_models_missing_key_and_auth_error(self, monkeypatch):
        import httpx

        no_key = LLMClient(base_url="https://api.siliconflow.cn/v1", api_key="", model="")
        res_empty = no_key.list_models()
        assert res_empty["ok"] is False
        assert "填写" in res_empty["message"]

        class DummyResp:
            status_code = 401
            text = "invalid api key"

        class DummyClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, *args, **kwargs):
                return DummyResp()

        monkeypatch.setattr(httpx, "Client", DummyClient)
        bad_key = LLMClient(base_url="https://api.siliconflow.cn/v1", api_key="sk-bad", model="")
        res_401 = bad_key.list_models()
        assert res_401["ok"] is False
        assert res_401["message"] == LLMError.AUTH.user_hint


# ======================================================================
# 界面上改的设置必须真的生效
# ======================================================================
#
# 这一类 bug 的共同点：设置在数据库里，代码却只读环境变量。
# 用户改了设置，界面显示"已保存"，但行为没变 —— 非常难被发现。
class TestDbSettingsTakeEffect:
    def test_content_limit_reads_db_value(self, temp_db):
        from backend.ai.analyzer import Analyzer
        from backend.repository.settings_repo import settings_repo

        settings_repo.set("llm_max_content_chars", "777")
        a = Analyzer(get_setting=settings_repo.get)
        assert a._content_limit() == 777

    def test_content_limit_falls_back_to_default(self, temp_db):
        from backend.ai.analyzer import Analyzer
        from backend.config import settings
        from backend.repository.settings_repo import settings_repo

        a = Analyzer(get_setting=settings_repo.get)
        assert a._content_limit() == settings.llm_max_content_chars

    def test_content_status_interval_reads_db_value(self, temp_db):
        from backend.repository.settings_repo import settings_repo
        from backend.services.content_service import content_service

        settings_repo.set("page_interval_seconds", "4.5")
        assert content_service.status()["interval_seconds"] == 4.5
