"""博达 CMS 解析器单元测试。

**全部使用离线 HTML 样本，不发起任何网络请求。**
样本来自 2026-10-01 对深技大公文通的真实抓取（见 tests/fixtures/）。

这组测试的价值：
    解析器是纯函数，改代码后能立刻验证没破坏功能，
    且不需要重新登录校园门户。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from backend.collector.fingerprint import fingerprint, normalize_url
from backend.collector.pagedetect import detect, describe
from backend.collector.parsers.boda_cms import BodaCMSParser, parser_for_config
from backend.collector.types import PageKind

FIXTURES = Path(__file__).parent / "fixtures"
LIST_HTML = (FIXTURES / "list_page.html").read_text(encoding="utf-8")
EXPECTED = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))
LOGIN_HTML = (FIXTURES / "login_page.html").read_text(encoding="utf-8")

BASE_URL = "https://nbw.sztu.edu.cn/"
LIST_URL = "https://nbw.sztu.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1029"


@pytest.fixture(scope="module")
def parser() -> BodaCMSParser:
    return BodaCMSParser()


@pytest.fixture(scope="module")
def result(parser: BodaCMSParser):
    return parser.parse_list(LIST_HTML, BASE_URL)


# ======================================================================
# 列表页解析
# ======================================================================
class TestParseList:
    def test_returns_20_notices(self, result):
        """博达列表页固定每页 20 条。数量变化即意味着结构可能改了。"""
        assert len(result.notices) == 20

    def test_page_kind_is_list_ok(self, result):
        assert result.kind is PageKind.LIST_OK

    def test_no_rows_skipped(self, result):
        """实测中 20 行全部可解析，不应该有跳过。"""
        assert "跳过" not in result.diagnostics

    # ---- 标题（最容易出错的字段）------------------------------------
    def test_title_has_no_ellipsis_truncation(self, result):
        """标题不能被 CSS 截断。

        页面用 txt-elise 类做视觉截断；若误用元素文本而非 title 属性，
        就会拿到带 "..." 的半截标题。
        """
        for n in result.notices:
            assert not n.title.endswith("..."), f"标题被截断: {n.title}"
            assert "…" not in n.title, f"标题含省略号: {n.title}"

    def test_title_has_no_hanging_indent_decoration(self, result):
        """标题不能带博达的悬挂缩进装饰符。

        <a> 内嵌了一个只含 "." 的 span 用于排版，取文本会得到 ". 标题"。
        """
        for n in result.notices:
            assert not n.title.startswith("."), f"标题含装饰符: {n.title}"

    def test_titles_are_full_length(self, result):
        """抽查一条超长标题，确认是完整的。

        这条标题长度 40+ 字，远超 CSS 截断阈值，是很好的探针。
        """
        long_one = max(result.notices, key=lambda n: len(n.title))
        assert len(long_one.title) > 40
        assert "十五五" in long_one.title or "国家奖学金" in long_one.title

    # ---- 其他字段 --------------------------------------------------
    def test_urls_are_absolute(self, result):
        for n in result.notices:
            assert n.url.startswith("https://nbw.sztu.edu.cn/"), n.url
            assert n.url.endswith(".htm"), n.url

    def test_dates_parsed(self, result):
        for n in result.notices:
            assert isinstance(n.publish_date, date), f"日期未解析: {n.title}"

    def test_categories_are_known(self, result):
        known = {"教务", "科研", "行政", "学工", "校园", "通知", "公示"}
        for n in result.notices:
            assert n.site_category in known, f"未知栏目: {n.site_category}"

    def test_attachment_flag_present(self, result):
        """附件标志应被识别，且两种取值都出现（否则说明选择器没生效）。"""
        flags = {n.has_attachment for n in result.notices}
        assert flags == {True, False}

    def test_departments_non_empty(self, result):
        for n in result.notices:
            assert n.department, f"发布单位为空: {n.title}"

    # ---- 与真实抓取结果逐条比对 ------------------------------------
    def test_matches_captured_output(self, result):
        """与 probe_output 里的真实抓取结果逐字段比对。

        这是最强的一条断言：证明解析器在真实数据上与预期完全一致。
        """
        assert len(result.notices) == len(EXPECTED)

        for got, want in zip(result.notices, EXPECTED):
            assert got.title == want["title"], f"标题不符: {got.title}"
            assert got.site_category == want["category"], got.title
            assert got.department == want["department"], got.title
            assert got.publish_date.isoformat() == want["date"], got.title
            assert got.has_attachment == want["has_attachment"], got.title
            assert got.url.endswith(want["url"]), got.url

    def test_first_notice_exact(self, result):
        n = result.notices[0]
        assert n.site_category == "科研"
        assert n.department == "科研与校企合作部"
        assert n.publish_date == date(2026, 9, 30)
        assert "智慧水网" in n.title


class TestConfiguredSelectors:
    def test_configured_list_selectors_are_used(self):
        parser = parser_for_config({
            "list_selectors": {
                "container": "ul.news-ul",
                "item": "li.clearfix",
                "category": "div.width03 a",
                "ignored": "li.never-match",
            }
        })

        result = parser.parse_list(LIST_HTML, BASE_URL)

        assert len(result.notices) == 20
        assert result.notices[0].site_category == result.notices[0].department
        assert not hasattr(parser.ls, "ignored")

    def test_invalid_selector_config_falls_back_to_defaults(self):
        parser = parser_for_config({"list_selectors": ["not", "a", "mapping"]})

        assert parser.ls.item == "li.clearfix"
        assert len(parser.parse_list(LIST_HTML, BASE_URL).notices) == 20


# ======================================================================
# 分页信息
# ======================================================================
class TestPageInfo:
    def test_total_pages(self, result):
        assert result.page_info.total_pages == 761

    def test_total_items(self, result):
        assert result.page_info.total_items == 15209

    def test_current_page(self, result):
        assert result.page_info.current_page == 1


# ======================================================================
# 页面类型判定（WAF / 登录 / 正常）
# ======================================================================
class TestPageDetect:
    def test_detects_normal_list_page(self):
        assert detect(LIST_URL, LIST_HTML) is PageKind.LIST_OK

    def test_detects_login_page(self):
        """aTrust 门户页面应被识别为需要登录。

        样本是实测中无头浏览器被重定向时保存的真实页面。
        """
        url = "https://lxr.sztu.edu.cn/portal/?redirectid=0.18#/login"
        assert detect(url, LOGIN_HTML) is PageKind.LOGIN_REQUIRED

    def test_login_page_detected_by_content_even_without_url(self):
        """即使 URL 参数没传对，内容特征也应能识别。"""
        assert detect("", LOGIN_HTML) is PageKind.LOGIN_REQUIRED

    def test_detects_waf_challenge(self):
        """WAF 挑战页：体积小 + 含 sfDomain 变量。"""
        challenge = (
            '<html><head><script>var sfDomainParam = "";'
            'var locationUrl = "https://lxr.sztu.edu.cn/verify?t=xxx";'
            "</script></head><body></body></html>"
        )
        assert detect(LIST_URL, challenge) is PageKind.WAF_CHALLENGE

    def test_normal_page_not_misdetected_as_waf(self):
        """正常页面不能被误判为拦截——否则会把好数据丢掉。"""
        assert detect(LIST_URL, LIST_HTML) is not PageKind.WAF_CHALLENGE
        assert detect(LIST_URL, LIST_HTML) is not PageKind.LOGIN_REQUIRED

    def test_empty_html(self):
        assert detect(LIST_URL, "") is PageKind.UNKNOWN

    # ---- 回归：认证特征不得压过内容特征 ----------------------------
    def test_real_list_page_not_misdetected_as_login(self):
        """⚠️ 回归测试（2026-10-02 实测发现的 bug）。

        公文通**正常列表页的页脚含一个登录入口链接**，其 href 里带
        auth.sztu.edu.cn / idp / authcenter。若判定顺序把"认证特征"
        放在"内容特征"之前，就会把正常内容页误判为需要登录，
        导致抓到的数据被整批丢弃 —— 生产环境中的灾难性 bug。

        这条测试锁死判定顺序：看到 ul.news-ul 就一定是内容页。
        """
        assert "auth.sztu.edu.cn" in LIST_HTML      # 确认样本确实含该特征
        assert detect(LIST_URL, LIST_HTML) is PageKind.LIST_OK

    def test_content_wins_over_auth_url(self):
        """即使 URL 看起来像认证页，只要有内容容器就判为内容页。

        真实场景：登录成功后 aTrust 会重定向回列表页，
        此时 URL 可能还带着认证参数。
        """
        url = "https://lxr.sztu.edu.cn/portal/?redirect=1"
        assert detect(url, LIST_HTML) is PageKind.LIST_OK

    def test_idp_page_detected_by_url(self):
        """学校统一身份认证（IdP）页面也要识别为需要登录。

        实测登录要经过两层：aTrust 门户 -> 学校 IdP。
        两层都是"未完成登录"状态，漏判会让用户看到
        "页面结构无法识别"，被引向错误的方向。
        """
        url = "https://auth.sztu.edu.cn/idp/authcenter/ActionAuthChain"
        html = "<html><head><title>系统登录</title></head><body>x</body></html>"
        assert detect(url, html) is PageKind.LOGIN_REQUIRED

    def test_idp_page_detected_by_content_without_url(self):
        """URL 丢失时，靠页面标题也能识别 IdP 登录页。"""
        html = "<html><head><title>系统登录</title></head><body>x</body></html>"
        assert detect("", html) is PageKind.LOGIN_REQUIRED

    def test_describe_returns_chinese(self):
        for kind in PageKind:
            assert describe(kind)
            assert any("一" <= c <= "鿿" for c in describe(kind))


# ======================================================================
# 退化路径：页面改版时应给出可诊断的信息
# ======================================================================
class TestDegradation:
    def test_missing_container_reports_diagnostic(self, parser):
        """容器找不到时不能静默返回空，必须说明原因。"""
        html = "<html><body><ul class='news-ul'></ul></body></html>"
        r = parser.parse_list(html, BASE_URL)
        assert r.notices == []
        assert "未找到条目" in r.diagnostics

    def test_unrecognized_page(self, parser):
        r = parser.parse_list("<html><body>hello</body></html>", BASE_URL)
        assert r.notices == []
        assert r.kind is PageKind.UNKNOWN
        assert r.diagnostics

    def test_login_page_not_parsed_as_list(self, parser):
        """登录页必须被识别，而不是当成"解析到 0 条"。

        否则健康看板会报"页面可能改版"，误导用户去改选择器，
        而真正的问题是登录失效。
        """
        r = parser.parse_list(LOGIN_HTML, "https://lxr.sztu.edu.cn/portal/")
        assert r.kind is PageKind.LOGIN_REQUIRED
        assert r.notices == []


# ======================================================================
# 指纹与去重
# ======================================================================
class TestFingerprint:
    def test_url_fingerprint_stable(self):
        a = fingerprint("https://nbw.sztu.edu.cn/info/1019/52416.htm", "x", None)
        b = fingerprint("https://nbw.sztu.edu.cn/info/1019/52416.htm", "y", None)
        assert a == b

    def test_url_normalization_ignores_tracking_params(self):
        a = fingerprint("https://nbw.sztu.edu.cn/info/1019/52416.htm", "t", None)
        b = fingerprint(
            "https://nbw.sztu.edu.cn/info/1019/52416.htm?utm_source=wechat", "t", None
        )
        assert a == b

    def test_url_normalization_ignores_www_and_scheme(self):
        a = normalize_url("http://www.nbw.sztu.edu.cn/info/1.htm")
        b = normalize_url("https://nbw.sztu.edu.cn/info/1.htm")
        assert a == b

    def test_url_normalization_ignores_trailing_slash(self):
        assert normalize_url("https://a.edu.cn/x/") == normalize_url("https://a.edu.cn/x")

    def test_falls_back_to_title_hash(self):
        fp = fingerprint(None, "关于考试的通知", date(2026, 9, 30))
        assert fp.startswith("t:")

    def test_title_hash_differs_by_date(self):
        a = fingerprint(None, "通知", date(2026, 9, 30))
        b = fingerprint(None, "通知", date(2026, 10, 1))
        assert a != b

    def test_different_notices_have_different_fingerprints(self, result):
        """真实数据里 20 条通知的指纹必须互不相同。"""
        fps = {fingerprint(n.url, n.title, n.publish_date) for n in result.notices}
        assert len(fps) == len(result.notices)

    def test_fingerprint_is_short_and_prefixed(self, result):
        fp = fingerprint(result.notices[0].url, result.notices[0].title, None)
        assert fp.startswith("u:")
        assert len(fp) == 18  # "u:" + 16 位十六进制
