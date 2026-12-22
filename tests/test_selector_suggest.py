"""自动推荐选择器的测试。

这个模块的价值在真实页面上才体现得出来 ——
所以核心测试直接用真机抓的 `list_page.html`：
**从只有 HTML 开始，推荐出一套能完整解析 20 条的选择器。**
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.collector.parsers.boda_cms import BodaCMSParser, ListSelectors
from backend.services.selector_suggest import (
    _group_selector,
    suggest_selectors,
)

FIXTURES = Path(__file__).parent / "fixtures"
LIST_HTML = (FIXTURES / "list_page.html").read_text(encoding="utf-8")


# ======================================================================
# 真实页面上的端到端效果
# ======================================================================
class TestRealPage:
    def test_finds_all_items(self):
        r = suggest_selectors(LIST_HTML)
        assert r["ok"] is True
        assert r["found"] == 20

    def test_high_confidence(self):
        r = suggest_selectors(LIST_HTML)
        assert r["confidence"] == "high"

    def test_suggested_selectors_actually_parse(self):
        """⚠️ 这是最重要的一条：推荐出来的选择器必须真的能用。

        只断言"返回了非空字典"没有意义 ——
        第一版就返回了一套看起来合理、但只能解析 1 条的选择器。
        """
        r = suggest_selectors(LIST_HTML)
        selectors = ListSelectors(**r["selectors"])

        parsed = BodaCMSParser(list_selectors=selectors).parse_list(
            LIST_HTML, "https://nbw.sztu.edu.cn/"
        )

        assert len(parsed.notices) == 20, (
            f"推荐的选择器只解析出 {len(parsed.notices)} 条，应为 20 条"
        )

    def test_parsed_fields_are_correct(self):
        """不只是条数对，字段也要对。"""
        r = suggest_selectors(LIST_HTML)
        parsed = BodaCMSParser(
            list_selectors=ListSelectors(**r["selectors"])
        ).parse_list(LIST_HTML, "https://nbw.sztu.edu.cn/")

        first = parsed.notices[0]
        assert first.title.startswith("关于对")
        assert first.department == "科研与校企合作部"
        assert first.site_category == "科研"
        assert first.publish_date is not None

    def test_item_selector_matches_everything(self):
        """条目选择器必须匹配**全部**条目，不能只匹配第一条。

        实测踩过的坑：第一版用第一个元素的 `#id` 生成选择器，
        于是只能匹配到一条 —— 界面显示"推荐成功、解析出 1 条"，
        用户还以为页面上只有一条通知。
        """
        r = suggest_selectors(LIST_HTML)
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(LIST_HTML, "lxml")
        container = soup.select_one(r["selectors"]["container"])
        assert container is not None
        rows = container.select(r["selectors"]["item"])
        assert len(rows) == 20


class TestGroupSelector:
    """`_group_selector` 的单独测试。"""

    def _el(self, html: str):
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "lxml")
        return soup.find_all("li")

    def test_uses_common_class(self):
        els = self._el(
            '<ul><li class="row a" id="x1">1</li>'
            '<li class="row a" id="x2">2</li></ul>'
        )
        # 类名按字母排序 —— 保证同样的输入永远得到同样的选择器
        assert _group_selector(els) == "li.a.row"

    def test_never_uses_id(self):
        """⚠️ 绝不能返回 `#id` —— 那只匹配一个元素。"""
        els = self._el(
            '<ul><li id="line_0" class="row">1</li>'
            '<li id="line_1" class="row">2</li></ul>'
        )
        sel = _group_selector(els)
        assert "#" not in sel
        assert sel == "li.row"

    def test_falls_back_to_tag_when_no_common_class(self):
        els = self._el('<ul><li class="a">1</li><li class="b">2</li></ul>')
        assert _group_selector(els) == "li"

    def test_empty(self):
        assert _group_selector([]) == "*"


# ======================================================================
# 猜不出来的时候要诚实
# ======================================================================
class TestHonestFailure:
    def test_empty_html(self):
        r = suggest_selectors("")
        assert r["ok"] is False
        assert "空" in r["notes"]

    def test_no_repeating_structure(self):
        r = suggest_selectors("<html><body><p>只有一句话</p></body></html>")
        assert r["ok"] is False
        assert "没找到" in r["notes"]

    def test_navigation_like_html_is_low_confidence(self):
        """导航栏那种"很多重复的短链接"不该被高置信度推荐。"""
        nav = "<ul>" + "".join(
            f'<li><a href="/{i}">栏目{i}</a></li>' for i in range(10)
        ) + "</ul>"
        r = suggest_selectors(nav)
        # 可能仍会推荐，但置信度不能是 high
        if r["ok"]:
            assert r["confidence"] != "high"


# ======================================================================
# 推荐结果要能直接喂给 /preview
# ======================================================================
class TestContract:
    def test_selectors_only_contain_known_fields(self):
        """推荐的字段名必须都是解析器认识的 —— 否则 /preview 会 400。"""
        from backend.api.sources import _LIST_SELECTOR_FIELDS

        r = suggest_selectors(LIST_HTML)
        unknown = set(r["selectors"]) - _LIST_SELECTOR_FIELDS
        assert not unknown, f"推荐了不存在的字段：{unknown}"

    def test_result_shape(self):
        r = suggest_selectors(LIST_HTML)
        assert set(r) >= {"ok", "selectors", "confidence", "notes"}
        assert isinstance(r["selectors"], dict)


# ======================================================================
# trust_selectors：用户配过选择器时，别再拿"博达特征"拦解析
# ======================================================================
class TestTrustSelectors:
    """站点改版/换 CMS 后，博达的页面特征就没了。

    `detect()` 认的是 news-ul / width04 / clearfix 这些特征 ——
    改版后返回 UNKNOWN，于是解析**还没开始就被拦下**。

    这正好毁掉可视化选择器的意义：用户点选出了正确的选择器，
    却因为"这不是一个博达列表页"而解析不了。
    """

    # 一个"长得不像博达"的列表页：没有 news-ul / width04 / clearfix
    OTHER_HTML = (
        "<html><body><ul class='list'>"
        + "".join(
            f"<li class='row'><a class='t' title='通知{i}'>通知{i}</a>"
            f"<span class='d'>2026-11-{10 + i}</span></li>"
            for i in range(6)
        )
        + "</ul></body></html>"
    )

    OTHER_SELECTORS = {
        "container": "ul.list",
        "item": "li.row",
        "title_link": "a.t",
        "date": "span.d",
    }

    def test_default_rejects_unknown_page(self):
        """默认解析器（不信任自定义选择器）会拒绝 —— 这是原有行为。"""
        parsed = BodaCMSParser().parse_list(self.OTHER_HTML, "")
        assert len(parsed.notices) == 0

    def test_trust_selectors_parses_it(self):
        """信任选择器后就能解析 —— 这正是可视化选择器要的效果。"""
        parser = BodaCMSParser(
            list_selectors=ListSelectors(**self.OTHER_SELECTORS),
            trust_selectors=True,
        )
        parsed = parser.parse_list(self.OTHER_HTML, "")

        assert len(parsed.notices) == 6
        assert parsed.notices[0].title == "通知0"

    def test_login_page_still_blocked(self):
        """⚠️ 负面状态仍然要拦。

        登录页/拦截页不是"结构变了"，是"这次根本拿不到内容" ——
        硬解析只会得到 0 条，让用户以为选择器配错了。
        """
        from pathlib import Path as _P

        login_html = (_P(__file__).parent / "fixtures" / "login_page.html").read_text(
            encoding="utf-8"
        )
        parser = BodaCMSParser(
            list_selectors=ListSelectors(**self.OTHER_SELECTORS),
            trust_selectors=True,
        )
        parsed = parser.parse_list(login_html, "")

        assert parsed.kind.value == "login_required"
        assert len(parsed.notices) == 0

    def test_build_parser_sets_trust_when_configured(self):
        from backend.collector.parsers.boda_cms import build_parser

        p = build_parser({"selectors": self.OTHER_SELECTORS})
        assert p.trust_selectors is True
        assert p.ls.item == "li.row"

    def test_build_parser_defaults_without_config(self):
        from backend.collector.parsers.boda_cms import build_parser

        p = build_parser(None)
        assert p.trust_selectors is False
        assert p.ls.item == "li.clearfix"

    def test_build_parser_falls_back_on_bad_config(self):
        """配置写错时退回默认，而不是让同步崩掉。"""
        from backend.collector.parsers.boda_cms import build_parser

        p = build_parser({"selectors": {"不存在": "x"}})
        assert p.ls.item == "li.clearfix"
        assert p.trust_selectors is False
