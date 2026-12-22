"""规则引擎测试。

规则引擎是**兜底方案**，保证没有 API Key 时软件仍可用。
它的准确率不如大模型，但必须做到：
  · 常见类型能分对
  · 截止时间抽得准（抽错比抽不到更糟）
  · 绝不崩溃

这里也顺便验证它在**真实通知**上的表现。
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend.ai.rule_engine import RuleEngine, rule_engine

# 固定"今天"，让日期相关断言可复现
TODAY = date(2026, 10, 1)


@pytest.fixture
def engine() -> RuleEngine:
    return RuleEngine(today=TODAY)


# ======================================================================
# 分类
# ======================================================================
class TestClassify:
    @pytest.mark.parametrize(
        "title,expected",
        [
            ("健康与环境工程学院2025-2026学年度本科生国家奖学金拟推荐人选公示", "奖学金"),
            ("关于报名参加2027寒假西澳大学批判性思维与学术技能训练访学项目的通知", "教务"),
            ("关于组织遴选2026年广东高校共青团主题团课说课比赛项目的通知", "竞赛"),
            ("关于公布2025-2026学年第二学期本科生学业预警结果的通知", "教务"),
            ("2026届第二次研究生学位工作温馨提示（1）：关于学位论文送审及评阅", "教务"),
            ("关于对“十五五”国家重点研发计划“智慧水网”重点专项2026项目申报指南征求意见的通知", "科研"),
            ("关于近期国家自然科学基金项目申报信息汇总的温馨提示", "科研"),
            ("关于选派对口帮扶连平、陆河干部的通知", "行政"),
            ("关于防范假期诈骗的提醒", "行政"),
            ("喜报：2026年全国定向锦标赛我校定向越野队斩获佳绩", "活动"),
            ("转发深圳市人力资源和社会保障局关于开展2026年“鹏城卓越工程师”评选推荐工作的通知", "行政"),
        ],
    )
    def test_real_titles(self, engine, title, expected):
        """用真实通知标题验证 —— 这些是实测抓到的原文。"""
        category, score, _ = engine.classify(title)
        assert category == expected, f"「{title[:24]}…」分成了 {category}，期望 {expected}"

    def test_unknown_text_falls_back_to_other(self, engine):
        category, score, _ = engine.classify("zzz qqq 123")
        assert category == "其他"
        assert score == 0.0

    def test_empty_text(self, engine):
        assert engine.classify("")[0] == "其他"

    def test_weighted_scoring_beats_simple_counting(self, engine):
        """加权打分：强特征应压过弱特征的数量优势。

        "奖学金" 权重 3，而 "公示" 只有 1。
        标题里"公示"出现两次也不该改变结果。
        """
        text = "国家奖学金公示 公示"
        category, _, _ = engine.classify(text)
        assert category == "奖学金"

    def test_returns_matched_keywords(self, engine):
        _, _, matched = engine.classify("关于国家奖学金评选工作的通知")
        assert "奖学金" in matched

    def test_content_contributes_to_classification(self, engine):
        """正文里的关键词也应该参与分类。"""
        category, _, _ = engine.classify("关于某项工作的通知 本次选课将于下周开始")
        assert category == "教务"


# ======================================================================
# 截止时间抽取
# ======================================================================
class TestDeadline:
    def test_standard_pattern(self, engine):
        d, conf = engine.extract_deadline("请于2026年10月20日前提交申报书")
        assert d == date(2026, 10, 20)
        assert conf == "high"

    def test_dash_format(self, engine):
        d, conf = engine.extract_deadline("截止日期：2026-10-20")
        assert d == date(2026, 10, 20)
        assert conf == "high"

    def test_slash_format(self, engine):
        d, conf = engine.extract_deadline("截止时间为 2026/10/20")
        assert d == date(2026, 10, 20)

    def test_zhuyu_pattern(self, engine):
        d, _ = engine.extract_deadline("各参赛团队于2026年10月20日前将作品申报书提交至校团委")
        assert d == date(2026, 10, 20)

    def test_baoming_jiezhi(self, engine):
        d, _ = engine.extract_deadline("报名截止：2026年11月5日")
        assert d == date(2026, 11, 5)

    def test_year_omitted_uses_current_year(self, engine):
        """缺年份时补当年（通知里"12月1日前"在 10 月发布时指今年）。"""
        d, _ = engine.extract_deadline("请于12月1日前提交")
        assert d == date(2026, 12, 1)

    def test_no_year_no_ambiguous_leap_to_next_year(self, engine):
        """已过去很久的无年份日期才认为是明年。"""
        d, _ = engine.extract_deadline("请于3月1日前提交")
        # 2026-03-01 距 2026-10-01 已过 214 天 > 180，判为 2027
        assert d == date(2027, 3, 1)

    def test_relative_workdays(self, engine):
        """'3 个工作日内' —— 跳过周末。"""
        d, conf = engine.extract_deadline("请于3个工作日内反馈")
        assert conf == "high"
        # 2026-10-01 是周四，3 个工作日后 = 10-06（周二）
        assert d == date(2026, 10, 6)
        assert d.weekday() < 5

    def test_relative_days(self, engine):
        d, conf = engine.extract_deadline("请于5日内反馈")
        assert d == TODAY + timedelta(days=5)
        assert conf == "high"

    def test_no_deadline_returns_none(self, engine):
        d, conf = engine.extract_deadline("这是一份普通的通知，没有任何时间要求。")
        assert d is None
        assert conf == ""

    def test_empty_text(self, engine):
        assert engine.extract_deadline("") == (None, "")

    def test_medium_confidence_needs_context(self, engine):
        """中置信度日期若没有'截止'语义上下文，宁可不填。

        抽错比抽不到更糟 —— 用户会按错误的时间行动。
        """
        # 没有截止语境的裸日期
        d, conf = engine.extract_deadline("会议于2026年10月20日召开")
        assert d is None or conf != "medium"

    def test_picks_nearest_future_date(self, engine):
        """有多个日期时选最近的未来日期，而不是第一个或最后一个。"""
        text = "通知发布于2026年9月1日。活动时间2026年10月10日。请于2026年10月20日前提交材料。"
        d, _ = engine.extract_deadline(text)
        assert d == date(2026, 10, 20)

    def test_past_date_not_chosen_over_future(self, engine):
        text = "报名截止2026年9月15日。补充材料请于2026年10月20日前提交。"
        d, _ = engine.extract_deadline(text)
        assert d is not None and d >= TODAY

    def test_invalid_date_rejected(self, engine):
        """非法日期（13月、32日）不能让程序崩溃。"""
        for bad in ["2026年13月1日", "2026年2月30日", "2026年0月0日"]:
            d, _ = engine.extract_deadline(f"截止：{bad}")
            assert d is None or isinstance(d, date)

    def test_leap_year_handled(self, engine):
        d, _ = engine.extract_deadline("请于2028年2月29日前提交")
        assert d == date(2028, 2, 29)


# ======================================================================
# 摘要
# ======================================================================
class TestSummary:
    def test_uses_content_first_sentence(self, engine):
        content = "各单位：为做好本学期选课工作，现将有关事项通知如下。选课系统将于10月8日开放。"
        s = engine.make_summary("关于选课的通知", content)
        assert "选课" in s
        assert len(s) <= 60

    def test_skips_short_headers(self, engine):
        """'各单位：' 这类抬头不该成为摘要。"""
        content = "各单位：\n根据上级要求，现开展奖学金评选工作，请符合条件的同学于10月20日前提交材料。"
        s = engine.make_summary("奖学金评选通知", content)
        assert s != "各单位："
        assert len(s) > 5

    def test_falls_back_to_title(self, engine):
        s = engine.make_summary("关于校园卡系统维护的通知", "")
        assert s == "关于校园卡系统维护的通知"

    def test_truncates_long_title(self, engine):
        long_title = "关" * 200
        s = engine.make_summary(long_title, "")
        assert len(s) <= 60

    def test_empty_input(self, engine):
        assert engine.make_summary("", "") == ""


# ======================================================================
# 摘要：跳过列表条款、剥离依据引用
# ======================================================================
class TestSummarySentenceSelection:
    """规则引擎的摘要 = "挑一句最像概括的话"。

    实测（2026-10-11）发现原来的选句规则会挑错，这里锁住修复后的行为。

    背景：原来的规则是"第一个长度在 12~120 字之间的自然语言句子"。
    在真实的《关于选派对口帮扶连平、陆河干部的通知》上：

        第 1 句 170 字（理想答案，含一串依据文件引用）
            → 因为超过 120 字被跳过 ✗
        第 4 句 31 字
            → "（一）政治立场坚定，敢于担当尽责…" 被选中 ✗

    跳过"太长"的句子等于**惩罚信息量最大的那句** ——
    公文第一段往往很长，因为它要把依据、目的、事项都交代清楚。
    """

    def test_skips_numbered_clauses(self, engine):
        """（一）/一、/1. 这类分项条款不该被当作摘要。"""
        content = (
            "各单位：\n"
            "为做好本年度考核工作，现将有关事项通知如下：\n"
            "一、考核范围\n"
            "（一）全体在编教职工均需参加本次年度考核；\n"
            "（二）考核结果将作为岗位聘用的重要依据。\n"
        )
        s = engine.make_summary("关于开展年度考核工作的通知", content)

        assert not s.startswith("（一）")
        assert not s.startswith("一、")
        assert "考核" in s

    @pytest.mark.parametrize(
        "clause",
        ["（一）全体教职工均需参加本次考核工作",
         "(1) 全体教职工均需参加本次考核工作",
         "一、全体教职工均需参加本次考核工作",
         "1. 全体教职工均需参加本次考核工作",
         "① 全体教职工均需参加本次考核工作",
         "第一，全体教职工均需参加本次考核工作",
         "一是，全体教职工均需参加本次考核工作"],
    )
    def test_all_list_marker_styles(self, engine, clause):
        """公文里的编号写法很多，全都要挡住。"""
        assert engine._looks_like_list_item(clause) is True

    def test_normal_sentence_is_not_a_list_item(self, engine):
        assert engine._looks_like_list_item("为做好本年度考核工作") is False
        assert engine._looks_like_list_item("现就有关事项通知如下") is False

    def test_long_sentence_is_truncated_not_skipped(self, engine):
        """⚠️ 核心修复：长句要截断，不能跳过。

        跳过会让摘要落到后面的列表条款上 —— 那才是真正没用的内容。
        """
        content = (
            "为深入贯彻落实上级有关精神，进一步规范学校科研经费管理，"
            "提高资金使用效益，根据《高等学校科研经费管理办法》等文件要求，"
            "结合我校实际情况，现就有关事项通知如下："
        )
        s = engine.make_summary("关于规范科研经费管理的通知", content)

        assert s, "长句不该导致摘要为空"
        assert len(s) <= 60
        assert "科研经费" in s

    def test_citation_heavy_clause_is_dropped(self, engine):
        """整句都在列依据文件时，那些小句要整段丢掉。

        实测原文（注意 〈 是被 》 关掉的，不规范）：
            《…印发〈关于开展…实施方案》的通知》（粤委办〔2023〕10号）

        用正则 `《[^》]*》` 替换会剩下 "的通知》" 这种碎片。
        按逗号切分后整句丢掉，不会留碎片。
        """
        content = (
            "为贯彻落实《中共广东省委关于实施“百县千镇万村高质量发展工程”"
            "促进城乡区域协调发展的决定》以及《中共广东省委办公厅印发"
            "〈关于开展百校联百县行动的实施方案》的通知》（粤委办〔2023〕10号）"
            "等部署要求，组织开展帮扶干部新一轮选派工作，现拟选派2人参与。"
        )
        s = engine.make_summary("关于选派帮扶干部的通知", content)

        assert "《" not in s, f"摘要里不该残留书名号：{s}"
        assert "》" not in s, f"摘要里不该残留书名号碎片：{s}"
        assert "〔" not in s, f"摘要里不该残留发文字号：{s}"
        assert "帮扶" in s

    def test_summary_has_no_dangling_punctuation(self, engine):
        """拼接小句而不是硬截，避免断在半截词上或留下悬空标点。"""
        content = (
            "为贯彻落实上级文件精神，根据学校统一部署安排，"
            "现组织开展本年度教师培训报名工作，请各单位及时传达。"
        )
        s = engine.make_summary("关于教师培训报名的通知", content)

        assert s
        assert not s.endswith(("、", "，", "；", "："))
        assert len(s) <= 60

    def test_all_citations_still_returns_something(self, engine):
        """整句都在列依据时也要给出东西，不能返回空。"""
        content = "《文件一》《文件二》《文件三》等文件的相关规定和要求说明如下所述。"
        s = engine.make_summary("关于某事的通知", content)
        assert s, "不能返回空串"


class TestTableRowDetection:
    """表格行 vs 人话 —— 只看数字占比会误伤。

    实测（2026-10-11）：算力中心的公示正文里有一句

        "自2025年11月24日正式开通校级算力平台用户试用以来，
          截至2026年10月1日已稳定运营311天，算力平台平均使用率61%"

    数字占比 33% > 25%，被误判成表格行而跳过 —— 它明明是句完整的人话。
    修法：加一条中文数量的下界，两者一起判。
    """

    def test_digit_heavy_but_human_sentence(self, engine):
        """数字多但中文也多的句子是人话，不是表格行。"""
        s = (
            "自2025年11月24日正式开通校级算力平台用户试用以来，"
            "截至2026年10月1日已稳定运营311天，算力平台平均使用率61%"
        )
        assert engine._looks_like_table_row(s) is False

    def test_real_table_row_is_still_detected(self, engine):
        """真正的表格行中文很少，仍然要挡住。"""
        assert engine._looks_like_table_row("已完成作业GPU卡时12926") is True
        assert engine._looks_like_table_row("2026/09/30") is True
        assert engine._looks_like_table_row("人工智能学院 617 29137.56") is True

    def test_date_range_is_still_detected(self, engine):
        """日期区间是统计口径的特征，即使中文不少也要挡住。"""
        s = "2025年11月24日-2025年12月29日 已完成作业GPU卡时12926"
        assert engine._looks_like_table_row(s) is True

    def test_empty_is_table_row(self, engine):
        assert engine._looks_like_table_row("") is True

    def test_plain_prose(self, engine):
        assert engine._looks_like_table_row("请各单位及时传达并组织落实") is False


# ======================================================================
# 重要度
# ======================================================================
class TestImportance:
    def test_range_always_1_to_5(self, engine):
        cases = [
            ("", "", None),
            ("关于国家奖学金评选的通知", "学生工作部", date(2026, 10, 2)),
            ("普通通知", "某学院", None),
            ("国家重点研发计划申报", "科研部", date(2026, 12, 1)),
        ]
        for title, dept, dl in cases:
            score = engine.estimate_importance(title, dept, dl)
            assert 1 <= score <= 5, f"{title} -> {score}"

    def test_deadline_raises_importance(self, engine):
        without = engine.estimate_importance("普通通知")
        with_dl = engine.estimate_importance("普通通知", "", TODAY + timedelta(days=30))
        assert with_dl > without

    def test_urgent_deadline_highest(self, engine):
        soon = engine.estimate_importance("普通通知", "", TODAY + timedelta(days=1))
        later = engine.estimate_importance("普通通知", "", TODAY + timedelta(days=30))
        assert soon >= later

    def test_key_phrase_raises_importance(self, engine):
        normal = engine.estimate_importance("关于某事项的通知")
        key = engine.estimate_importance("关于开展国家奖学金评选的通知")
        assert key > normal


# ======================================================================
# 面向对象
# ======================================================================
class TestAudience:
    """面向对象判定：**具体优先，宽泛兜底**。

    ⚠️ 这里的期望值在 2026-10-11 改过一次。

    原来 `"面向全体本科生"` 的期望是 `"全校师生"` —— 那是把 bug 当成了正确行为。
    原因是判定的**顺序反了**："全体/全校/各单位"最先匹配，
    把后面所有更具体的规则都遮住了。

    真实后果：《关于选派对口帮扶连平、陆河干部的通知》正文以"全校各单位："
    开头，被判成"面向：全校师生"，而它实际面向管理干部 ——
    学生看到会以为跟自己有关。

    现在改成从具体到宽泛，所以"面向全体本科生"正确地判为"本科生"。
    """

    @pytest.mark.parametrize(
        "text,expected",
        [
            # 兜底：只有没有更具体的线索时，才认为是对全校说的
            ("请各单位知悉", "全校师生"),
            # ⚠️ 这一条改了：具体线索优先于"全体"
            ("面向全体本科生", "本科生"),
            ("研究生学位论文送审", "研究生"),
            ("本科生学业预警", "本科生"),
            ("教职工体检安排", "教职工"),
            ("党员组织生活", "党员"),
            ("某学院内部事务", ""),
            # 本硕都提到 → 不硬选一个
            ("面向全体本科生和研究生", "学生"),
            # 具体的教职工线索不该被"各单位"盖掉（真实样本的失败模式）
            ("全校各单位：现选派2名干部参与帮扶工作", "教职工"),
            # 完全没有线索 → 宁可返回空，界面就不显示这一行
            ("特此通知", ""),
            ("", ""),
        ],
    )
    def test_audience(self, engine, text, expected):
        assert engine.guess_audience(text) == expected


# ======================================================================
# 完整分析
# ======================================================================
class TestAnalyze:
    def test_analyze_returns_all_fields(self, engine):
        r = engine.analyze(
            title="关于国家奖学金评选工作的通知",
            content="各单位：请于2026年10月20日前完成评选工作。",
            department="学生工作部",
        )
        assert r.category == "奖学金"
        assert r.deadline == date(2026, 10, 20)
        assert r.summary
        assert 1 <= r.importance <= 5
        assert r.source == "rule_engine"
        assert r.deadline_confidence == "high"

    def test_analyze_never_raises(self, engine):
        """任何输入都不能让兜底方案崩溃。"""
        weird = [
            ("", ""),
            ("a" * 5000, "b" * 5000),
            ("！！！", "？？？"),
            ("\n\n\n", "\t\t"),
            ("关于2026年13月45日的通知", "截止2026年99月99日"),
        ]
        for title, content in weird:
            r = engine.analyze(title, content)
            assert r.category
            assert isinstance(r.importance, int)

    def test_global_singleton_works(self):
        r = rule_engine.analyze("关于选课的通知")
        assert r.category == "教务"


# ======================================================================
# 真实数据上的表现（不是断言准确率，而是确保不崩且结果合理）
# ======================================================================
class TestOnRealData:
    def test_all_real_titles_produce_valid_results(self):
        """把 60 条真实通知全部跑一遍，确保不崩溃且结果合法。

        准确率由 eval/ 下的评估脚本量化，这里只做健全性检查。
        """
        import json
        from pathlib import Path

        fixtures = Path(__file__).parent / "fixtures"
        expected = json.loads(
            (fixtures / "expected.json").read_text(encoding="utf-8")
        )

        engine = RuleEngine(today=TODAY)
        results = [engine.analyze(n["title"]) for n in expected]

        assert len(results) == len(expected)
        for r in results:
            assert r.category in (
                "教务", "竞赛", "讲座", "奖学金", "科研",
                "就业", "活动", "行政", "其他",
            )
            assert 1 <= r.importance <= 5
            assert r.summary

    def test_not_everything_falls_into_other(self):
        """分类不能退化成"全部分到其他"——那等于没分类。

        真实数据上至少应该有 60% 能分到具体类别。
        """
        import json
        from pathlib import Path

        fixtures = Path(__file__).parent / "fixtures"
        expected = json.loads(
            (fixtures / "expected.json").read_text(encoding="utf-8")
        )

        engine = RuleEngine(today=TODAY)
        results = [engine.analyze(n["title"]) for n in expected]
        classified = sum(1 for r in results if r.category != "其他")
        ratio = classified / len(results)

        assert ratio >= 0.6, f"只有 {ratio:.0%} 分到了具体类别，太低了"
