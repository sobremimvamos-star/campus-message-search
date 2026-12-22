"""用**真实详情页样本**做的回归测试。

这些样本来自 2026-10-06 对深技大公文通的真实抓取（`verify_content.py`），
覆盖了第一版实现踩过的所有坑：

    · 附件链接是 download.jsp（无文件后缀），靠后缀找不到
    · 正文里数字被 <span> 拆成 "2 025 年 1 1 月"
    · 表格类通知的正文是日期区间，被误当成截止时间
    · 落款日期（"党委组织部 2026年9月30日"）被误当成截止时间
    · 缺年份的截止时间（"于10月9日…前"）匹配不到

**不要因为样本文件变动就删掉这些测试** —— 它们锁的是真实结构。
若将来页面改版导致失败，那是**有价值的信号**，说明解析器需要更新。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from backend.ai.rule_engine import RuleEngine
from backend.collector.parsers.boda_cms import BodaCMSParser

FIXTURES = Path(__file__).parent / "fixtures"
BASE_URL = "https://nbw.sztu.edu.cn/"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _has(name: str) -> bool:
    return (FIXTURES / name).exists()


# ======================================================================
# 样本 1：帮扶干部通知
# 特征：有 1 个附件；截止时间缺年份（"于10月9日…前"）；末尾有落款日期
# ======================================================================
@pytest.mark.skipif(
    not _has("detail_page_1.html"), reason="缺少真实样本 detail_page_1.html"
)
class TestSample1HelpCadre:
    TITLE = "关于选派对口帮扶连平、陆河干部的通知"

    @pytest.fixture
    def detail(self):
        return BodaCMSParser().parse_detail(_load("detail_page_1.html"), BASE_URL)

    def test_has_content(self, detail):
        assert not detail.is_empty
        assert len(detail.content_text) > 300

    def test_extracts_attachment(self, detail):
        """⚠️ 回归：附件链接是 download.jsp（**没有文件后缀**）。

        第一版靠 ".docx/.pdf" 后缀找链接，结果一个都没找到。
        """
        assert len(detail.attachments) == 1
        att = detail.attachments[0]
        assert "download.jsp" in att.url
        assert att.name.endswith(".docx")

    def test_digits_not_split(self, detail):
        """⚠️ 回归：数字不能被 span 拆开。

        原始 HTML 里数字被 <span> 包裹，用 get_text(" ") 会得到
        "2 025 年 1 1 月"，既难读也让日期正则失效。
        """
        assert "2 025" not in detail.content_text
        assert "1 1 月" not in detail.content_text
        # 正文里确实有连着的年份
        assert "2026" in detail.content_text

    def test_deadline_is_the_real_one_not_signature(self, detail):
        """⚠️ 回归：必须抽到真正的截止时间，而不是落款日期。

        正文里有两处日期：
            "于10月9日（星期五）12:00前将《报名表》报送..."   ← 真正的截止
            "党委组织部\\n2026年9月30日"                      ← 落款，不是截止

        第一版抽出了 2026-09-30（落款），会误导用户。
        """
        engine = RuleEngine(today=date(2026, 10, 1))
        result = engine.analyze(title=self.TITLE, content=detail.content_text)

        assert result.deadline == date(2026, 10, 9), (
            f"应抽到 10月9日（真正的报名截止），实际 {result.deadline}"
        )

    def test_signature_date_not_picked(self, detail):
        """落款日期必须被排除。"""
        engine = RuleEngine(today=date(2026, 10, 1))
        result = engine.analyze(title=self.TITLE, content=detail.content_text)
        assert result.deadline != date(2026, 9, 30)


# ======================================================================
# 样本 2：算力中心公示
# 特征：正文主体是表格（GPU 时长清单），4 个附件，**没有**截止时间
# ======================================================================
@pytest.mark.skipif(
    not _has("detail_page_2.html"), reason="缺少真实样本 detail_page_2.html"
)
class TestSample2ComputeCenter:
    TITLE = "算力中心试运营情况公示（截至2026年10月1日)"

    @pytest.fixture
    def detail(self):
        return BodaCMSParser().parse_detail(_load("detail_page_2.html"), BASE_URL)

    def test_has_content(self, detail):
        assert not detail.is_empty
        assert len(detail.content_text) > 500

    def test_extracts_all_attachments(self, detail):
        """⚠️ 回归：这条有 4 个附件，一个都不能漏。"""
        assert len(detail.attachments) == 4
        names = " ".join(a.name for a in detail.attachments)
        assert ".docx" in names or ".xlsx" in names

    def test_no_false_deadline_from_table(self, detail):
        """⚠️ 回归：表格里的日期区间不能被当成截止时间。

        正文含大量 "2025年11月24日-2025年12月29日" 这类统计区间。
        第一版抽出了 2025-11-24 —— 完全错误，用户会按错误时间行动。
        这条通知是"公示"，**没有**截止时间。
        """
        engine = RuleEngine(today=date(2026, 10, 1))
        result = engine.analyze(title=self.TITLE, content=detail.content_text)

        assert result.deadline is None, (
            f"公示类通知不应有截止时间，实际抽到 {result.deadline}"
        )

    def test_summary_is_not_table_data(self, detail):
        """⚠️ 回归：摘要不能是表格数据行。"""
        engine = RuleEngine(today=date(2026, 10, 1))
        summary = engine.make_summary(self.TITLE, detail.content_text)

        # 摘要里不应出现日期区间
        assert not engine._looks_like_table_row(summary), (
            f"摘要抽到了表格数据：{summary}"
        )
        # 也不应是纯数字串
        digits = sum(c.isdigit() for c in summary)
        assert digits / max(len(summary), 1) < 0.5, f"摘要数字过多：{summary}"


# ======================================================================
# 样本 3：挑战杯（构造样本，等有真实样本可替换）
# 特征：标准通知，有明确截止时间，2 个附件
# ======================================================================
@pytest.mark.skipif(
    not _has("detail_page.html"), reason="缺少样本 detail_page.html"
)
class TestSample3ChallengeCup:
    TITLE = "关于开展2026年“挑战杯”全国大学生课外学术科技作品竞赛校内选拔的通知"

    @pytest.fixture
    def detail(self):
        return BodaCMSParser().parse_detail(_load("detail_page.html"), BASE_URL)

    def test_extracts_content_and_attachments(self, detail):
        assert len(detail.content_text) > 200
        assert len(detail.attachments) == 2

    def test_deadline_extracted(self, detail):
        engine = RuleEngine(today=date(2026, 10, 1))
        result = engine.analyze(title=self.TITLE, content=detail.content_text)

        assert result.deadline == date(2026, 10, 20)
        assert result.category == "竞赛"


# ======================================================================
# 跨样本：解析器的通用性质
# ======================================================================
class TestParserGeneralProperties:
    @pytest.mark.parametrize(
        "name",
        ["detail_page_1.html", "detail_page_2.html", "detail_page.html"],
    )
    def test_title_suffix_stripped(self, name):
        """详情页标题不应带 " - 深圳技术大学" 后缀。"""
        if not _has(name):
            pytest.skip(f"缺少样本 {name}")
        detail = BodaCMSParser().parse_detail(_load(name), BASE_URL)
        assert "深圳技术大学" not in detail.title
        assert detail.title

    @pytest.mark.parametrize(
        "name",
        ["detail_page_1.html", "detail_page_2.html", "detail_page.html"],
    )
    def test_publish_date_extracted(self, name):
        """发布时间应能提取到（三种样本都有）。"""
        if not _has(name):
            pytest.skip(f"缺少样本 {name}")
        detail = BodaCMSParser().parse_detail(_load(name), BASE_URL)
        assert detail.publish_date is not None

    @pytest.mark.parametrize(
        "name",
        ["detail_page_1.html", "detail_page_2.html", "detail_page.html"],
    )
    def test_attachment_urls_are_absolute(self, name):
        if not _has(name):
            pytest.skip(f"缺少样本 {name}")
        detail = BodaCMSParser().parse_detail(_load(name), BASE_URL)
        for a in detail.attachments:
            assert a.url.startswith("https://"), a.url
            assert a.name, "附件必须有文件名"

    @pytest.mark.parametrize(
        "name",
        ["detail_page_1.html", "detail_page_2.html", "detail_page.html"],
    )
    def test_no_navigation_noise(self, name):
        """正文不能混入导航/页脚噪音。"""
        if not _has(name):
            pytest.skip(f"缺少样本 {name}")
        detail = BodaCMSParser().parse_detail(_load(name), BASE_URL)
        for noise in ("登录账号", "首页", "统一门户", "网站地图"):
            assert noise not in detail.content_text, f"正文混入了导航：{noise}"
