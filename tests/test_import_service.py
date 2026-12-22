"""手动粘贴导入测试（保底通道）。

这个模块值得单独测，因为它是「信息不遗漏」定位的最后防线：
自动抓取全部失效时，用户手动粘贴的内容**必须**能进系统。

测试全部离线，用 tests/fixtures/ 下的真实页面样本。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from backend.services.import_service import (
    detect_format,
    import_service,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ======================================================================
# 格式识别
# ======================================================================
class TestDetectFormat:
    def test_empty(self):
        assert detect_format("") == "empty"
        assert detect_format("   \n  ") == "empty"

    def test_html_list_page(self):
        assert detect_format(_read("list_page.html")) == "html_list"

    def test_html_detail_page(self):
        assert detect_format(_read("detail_page_1.html")) == "html_detail"

    def test_text_list(self):
        raw = "关于开展奖学金评选的通知\n学生工作部\n2026-09-30\n"
        assert detect_format(raw) == "text_list"

    def test_single_paragraph(self):
        raw = "关于校园卡系统维护的通知\n\n信息中心将于本周六进行维护。"
        assert detect_format(raw) == "single"

    def test_one_line_is_single(self):
        """只有一行时不算列表 —— 没有日期参照，列表解析没有意义。"""
        assert detect_format("关于XXX的通知") == "single"


# ======================================================================
# HTML 输入 —— 必须复用自动抓取的那套解析器
# ======================================================================
class TestHtmlImport:
    def test_real_list_page_parses_all_20(self):
        """真实列表页源码 → 与自动抓取完全相同的结果。

        这是本模块最重要的断言：如果这里和 BodaCMSParser 不一致，
        说明"不写第二套解析逻辑"的设计被破坏了。
        """
        result = import_service.parse(_read("list_page.html"))

        assert result.detected_format == "html_list"
        assert len(result.notices) == 20

        expected = json.loads(_read("expected.json"))
        assert [n.title for n in result.notices] == [e["title"] for e in expected]

    def test_real_detail_page_gives_content(self):
        """详情页源码 → 一条通知 + 正文（不需要再去抓一次）。"""
        result = import_service.parse(_read("detail_page_1.html"))

        assert result.detected_format == "html_detail"
        assert len(result.notices) == 1
        assert result.notices[0].title
        assert result.content_text, "详情页源码应该能提取出正文"

    def test_broken_html_falls_back_to_text(self):
        """残缺的 HTML 片段不该直接失败，要退到文本启发式。"""
        raw = (
            '<div class="width04"><a href="#">关于开展安全教育的通知</a></div>\n'
            "<div>安全保卫中心</div>\n"
            "<div>2026-09-30</div>\n"
        )
        result = import_service.parse(raw)
        # 认不出列表结构 → 但里面有标题和日期，应能捞出一条
        assert len(result.notices) >= 1
        assert any("安全教育" in n.title for n in result.notices)


# ======================================================================
# 纯文本列表
# ======================================================================
class TestTextList:
    def test_tab_separated_rows(self):
        """浏览器复制表格：一行一条，制表符分隔。"""
        raw = (
            "科研\t科研与校企合作部\t关于申报2026年重点专项的通知\t2026-09-30\n"
            "教务\t教务部\t关于公布学业预警结果的通知\t2026-09-29\n"
        )
        result = import_service.parse(raw)

        assert result.detected_format == "text_list"
        assert len(result.notices) == 2

        first = result.notices[0]
        assert first.title == "关于申报2026年重点专项的通知"
        assert first.site_category == "科研"
        assert first.department == "科研与校企合作部"
        assert first.publish_date == date(2026, 9, 30)

    def test_cells_on_separate_lines(self):
        """另一种常见情况：每个单元格各占一行（div 布局被浏览器换行）。"""
        raw = (
            "学工\n"
            "学生工作部\n"
            "关于国家奖学金评选工作的通知\n"
            "2026-09-28\n"
            "行政\n"
            "人力资源部\n"
            "关于教师培训报名的通知\n"
            "2026-09-27\n"
        )
        result = import_service.parse(raw)

        assert len(result.notices) == 2
        assert result.notices[0].title == "关于国家奖学金评选工作的通知"
        assert result.notices[0].department == "学生工作部"
        assert result.notices[1].title == "关于教师培训报名的通知"

    def test_title_is_longest_cell(self):
        """标题永远比单位名长 —— 这是启发式的核心判据。"""
        raw = "校团委\t关于组织遴选主题团课比赛项目的通知\t2026-09-30\n"
        result = import_service.parse(raw)
        assert result.notices[0].title == "关于组织遴选主题团课比赛项目的通知"

    def test_trailing_record_without_date_is_kept(self):
        """最后一条没有日期也不该丢 —— 用户会以为漏了一条。"""
        raw = (
            "关于第一条通知的完整标题内容\n"
            "2026-09-30\n"
            "关于第二条通知的完整标题内容\n"
        )
        result = import_service.parse(raw)
        assert len(result.notices) == 2

    def test_short_trailing_junk_is_dropped(self):
        """但页脚那种短碎行不该被当成通知。"""
        raw = "关于第一条通知的完整标题内容\n2026-09-30\n共 20 条\n"
        result = import_service.parse(raw)
        assert len(result.notices) == 1

    def test_chinese_date_format(self):
        raw = "教务\t教务部\t关于期末考试安排的通知\t2026年9月30日\n"
        result = import_service.parse(raw)
        assert result.notices[0].publish_date == date(2026, 9, 30)

    def test_invalid_date_does_not_crash(self):
        """2026-13-45 这种非法日期当作没有日期处理，而不是抛异常。"""
        raw = "教务\t教务部\t关于某事的通知\t2026-13-45\n"
        result = import_service.parse(raw)
        assert result.notices
        assert result.notices[0].publish_date is None

    def test_title_containing_date_is_not_split(self):
        """标题里带日期时不能被拦腰截断。

        这是真实的坑：公文通里大量标题形如
            "关于2026年9月30日前提交材料的通知"
        如果按"单元格里出现日期就断开"，这个标题会被切成
        "关于" + 日期 + "前提交材料的通知"，还会多出一条假通知。
        """
        raw = "教务\t教务部\t关于2026年9月30日前提交材料的通知\t2026-10-08\n"
        result = import_service.parse(raw)

        assert len(result.notices) == 1, "不该多出由残渣拼成的假通知"
        assert result.notices[0].title == "关于2026年9月30日前提交材料的通知"
        assert result.notices[0].publish_date == date(2026, 10, 8)

    def test_bracket_category_marker(self):
        """行首的 [科研] 标记应被识别为栏目，而不是留在标题里。"""
        raw = "[科研]\t关于申报重点专项的通知\t科研与校企合作部\t2026-09-30\n"
        result = import_service.parse(raw)

        assert result.notices[0].site_category == "科研"
        assert result.notices[0].title == "关于申报重点专项的通知"


# ======================================================================
# 正文 vs 列表的判别（容易搞错，单独测）
# ======================================================================
class TestFormatDisambiguation:
    def test_notice_body_with_signature_date_is_single(self):
        """正文末尾的落款日期不能让它被当成列表。

        落款长这样：
            党委组织部
            2026年9月30日
        只看"有行以日期结尾"会误判成列表，于是整篇正文被拆成好几条假通知。
        判据里加了"正文以句号结尾"这一条来区分。
        """
        raw = (
            "关于组织干部培训的通知\n"
            "各单位：\n"
            "现将有关事项通知如下，请遵照执行。\n"
            "党委组织部\n"
            "2026年9月30日\n"
        )
        result = import_service.parse(raw)

        assert result.detected_format == "single"
        assert len(result.notices) == 1
        assert result.notices[0].title == "关于组织干部培训的通知"

    def test_single_list_row_is_still_a_list(self):
        """只粘一行列表也要能正确解析（不能退化成"整行当标题"）。"""
        raw = "学工\t学生工作部\t关于国家奖学金评选工作的通知\t2026-09-28\n"
        result = import_service.parse(raw)

        assert result.detected_format == "text_list"
        assert result.notices[0].title == "关于国家奖学金评选工作的通知"
        assert result.notices[0].department == "学生工作部"


# ======================================================================
# 单条正文
# ======================================================================
class TestSingleNotice:
    def test_title_from_first_line(self):
        raw = "关于校园卡系统维护的通知\n\n各单位：\n现将有关事项通知如下。"
        result = import_service.parse(raw)

        assert result.detected_format == "single"
        assert len(result.notices) == 1
        assert result.notices[0].title == "关于校园卡系统维护的通知"

    def test_pasted_text_becomes_content(self):
        """粘贴的正文本身就是正文 —— 不该再去详情页抓一次。"""
        raw = "关于校园卡系统维护的通知\n\n各单位：\n现将有关事项通知如下。"
        result = import_service.parse(raw)
        assert "现将有关事项通知如下" in result.content_text

    def test_very_long_title_is_truncated(self):
        raw = "标" * 500 + "\n\n正文"
        result = import_service.parse(raw)
        assert len(result.notices[0].title) == 200


# ======================================================================
# 入库（与自动抓取共用同一套去重）
# ======================================================================
class TestImportIntoDb:
    @pytest.fixture
    def source(self, temp_db):
        from backend.repository.source_repo import source_repo

        sid = source_repo.create(
            name="测试源",
            url="https://nbw.sztu.edu.cn/list.jsp?wbtreeid=1029",
            requires_login=True,
        )
        return sid

    def test_import_then_dedupe(self, source):
        """同一份内容导入两次，第二次应该全部判为重复。"""
        from backend.collector.fingerprint import fingerprint as make_fingerprint
        from backend.repository.notice_repo import notice_repo

        result = import_service.parse(_read("list_page.html"))
        assert len(result.notices) == 20

        inserted, skipped, _ = notice_repo.insert_many(
            source, result.notices, return_ids=True
        )
        assert (inserted, skipped) == (20, 0)

        # 第二次：全部命中指纹
        inserted2, skipped2, _ = notice_repo.insert_many(
            source, result.notices, return_ids=True
        )
        assert (inserted2, skipped2) == (0, 20)

        # 指纹去重对"没有 URL"的粘贴内容同样有效（退化为标题+日期哈希）
        assert make_fingerprint("", "标题", None).startswith("t:")

    def test_pasted_text_is_searchable(self, source):
        """粘贴进正文后立刻可被搜索 —— FTS 触发器会自动更新索引。"""
        from backend.repository.notice_repo import NoticeQuery, notice_repo

        result = import_service.parse(
            "关于实验室安全培训的通知\n\n请各实验室负责人于10月9日前完成报名。"
        )
        inserted, _, ids = notice_repo.insert_many(
            source, result.notices, return_ids=True
        )
        assert inserted == 1
        notice_repo.save_content(ids[0], "", result.content_text)

        rows, total = notice_repo.list(NoticeQuery(search="实验室负责人"))
        assert total == 1
        assert rows[0]["id"] == ids[0]
