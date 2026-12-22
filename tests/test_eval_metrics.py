"""评估指标的单元测试。

指标算错是评估里最危险的事 —— 它不会报错，只会让报告里的数字
悄悄变好看或变难看，而肉眼几乎看不出来。
所以这里的断言全部用**手算出来的**期望值，不依赖任何库的实现。
"""

from __future__ import annotations

import pytest

from eval.metrics import (
    ClassMetrics,
    accuracy,
    cohen_kappa,
    confusion_matrix,
    evaluate,
    kappa_interpretation,
    macro_average,
    per_class_metrics,
    render_errors,
    render_matrix,
    render_per_class,
    render_summary,
    weighted_average,
    wilson_interval,
)

# 两个类别的手算样本：
#
#              预测A  预测B
#   真实A        20      5     ← 25
#   真实B        10     15     ← 25
#                30     20
#
#   N = 50，正确 35
#   A: TP=20 FP=10 FN=5   P=20/30  R=20/25  F1=0.72727
#   B: TP=15 FP=5  FN=10  P=15/20  R=15/25  F1=0.66667
BINARY_TRUE = ["A"] * 25 + ["B"] * 25
BINARY_PRED = (
    ["A"] * 20 + ["B"] * 5      # 真实 A
    + ["A"] * 10 + ["B"] * 15   # 真实 B
)
BINARY_LABELS = ["A", "B"]


# ======================================================================
# 混淆矩阵
# ======================================================================
class TestConfusionMatrix:
    def test_basic(self):
        m = confusion_matrix(BINARY_TRUE, BINARY_PRED, BINARY_LABELS)
        assert m["A"]["A"] == 20
        assert m["A"]["B"] == 5
        assert m["B"]["A"] == 10
        assert m["B"]["B"] == 15

    def test_all_labels_present_even_if_zero(self):
        """没出现过的类别也要有格子 —— 否则报告里看不出"完全没覆盖"。"""
        m = confusion_matrix(["A"], ["A"], ["A", "B", "C"])
        assert set(m) == {"A", "B", "C"}
        assert m["B"]["B"] == 0
        assert m["C"]["A"] == 0

    def test_length_mismatch_raises(self):
        with pytest.raises(ValueError, match="长度不一致"):
            confusion_matrix(["A"], ["A", "B"], ["A", "B"])

    def test_unknown_label_raises(self):
        """⚠️ 关键：分类体系外的标签必须报错，不能静默忽略。

        静默忽略会让分母悄悄变小、指标变好看 —— 那是评估里最危险的事。
        """
        with pytest.raises(ValueError, match="不在分类体系中"):
            confusion_matrix(["A"], ["X"], ["A", "B"])

        with pytest.raises(ValueError, match="不在分类体系中"):
            confusion_matrix(["X"], ["A"], ["A", "B"])

    def test_empty(self):
        m = confusion_matrix([], [], ["A", "B"])
        assert m == {"A": {"A": 0, "B": 0}, "B": {"A": 0, "B": 0}}


# ======================================================================
# 准确率
# ======================================================================
class TestAccuracy:
    def test_hand_computed(self):
        assert accuracy(BINARY_TRUE, BINARY_PRED) == pytest.approx(0.70)

    def test_perfect(self):
        assert accuracy(["A", "B"], ["A", "B"]) == 1.0

    def test_all_wrong(self):
        assert accuracy(["A", "B"], ["B", "A"]) == 0.0

    def test_empty_is_zero(self):
        assert accuracy([], []) == 0.0


# ======================================================================
# 各类别指标
# ======================================================================
class TestPerClass:
    @pytest.fixture
    def metrics(self):
        m = confusion_matrix(BINARY_TRUE, BINARY_PRED, BINARY_LABELS)
        return {c.label: c for c in per_class_metrics(m, BINARY_LABELS)}

    def test_support_and_predicted(self, metrics):
        assert metrics["A"].support == 25
        assert metrics["A"].predicted == 30
        assert metrics["B"].support == 25
        assert metrics["B"].predicted == 20

    def test_precision(self, metrics):
        assert metrics["A"].precision == pytest.approx(20 / 30)
        assert metrics["B"].precision == pytest.approx(15 / 20)

    def test_recall(self, metrics):
        assert metrics["A"].recall == pytest.approx(20 / 25)
        assert metrics["B"].recall == pytest.approx(15 / 25)

    def test_f1(self, metrics):
        assert metrics["A"].f1 == pytest.approx(0.727272, abs=1e-5)
        assert metrics["B"].f1 == pytest.approx(0.666666, abs=1e-5)

    def test_tp_fp_fn(self, metrics):
        assert (metrics["A"].tp, metrics["A"].fp, metrics["A"].fn) == (20, 10, 5)
        assert (metrics["B"].tp, metrics["B"].fp, metrics["B"].fn) == (15, 5, 10)


# ======================================================================
# 未定义 vs 零 —— 本模块最容易搞错的地方
# ======================================================================
class TestUndefinedVsZero:
    def test_never_predicted_class_has_none_precision(self):
        """一次都没预测过的类别，精确率是**未定义**，不是 0。

        区别很重要：
            0    → 预测了，但全错
            None → 根本没预测过
        混为一谈会让宏平均被无端拉低，而报告里看不出原因。
        """
        m = confusion_matrix(["A", "A"], ["A", "A"], ["A", "B"])
        b = next(x for x in per_class_metrics(m, ["A", "B"]) if x.label == "B")

        assert b.predicted == 0
        assert b.precision is None, "没有预测过 → 未定义"
        assert b.recall is None, "没有真实样本 → 未定义"
        assert b.f1 is None

    def test_predicted_but_all_wrong_is_zero(self):
        """预测了但全错 → 精确率是 0（有定义）。"""
        m = confusion_matrix(["A", "B"], ["B", "B"], ["A", "B"])
        a = next(x for x in per_class_metrics(m, ["A", "B"]) if x.label == "A")

        assert a.predicted == 0   # A 一次没被预测过
        assert a.precision is None

        b = next(x for x in per_class_metrics(m, ["A", "B"]) if x.label == "B")
        assert b.predicted == 2
        assert b.precision == pytest.approx(0.5)   # 2 次预测里对 1 次

    def test_macro_average_skips_undefined(self):
        """宏平均只对有定义的类别求均值。"""
        m = confusion_matrix(["A", "A"], ["A", "A"], ["A", "B"])
        per_class = per_class_metrics(m, ["A", "B"])

        macro = macro_average(per_class)
        # 只有 A 有定义，且 A 的 F1 = 1.0；B 被跳过（而不是当成 0 拉低平均）
        assert macro["f1"] == pytest.approx(1.0)


# ======================================================================
# 宏平均 vs 加权平均
# ======================================================================
class TestAverages:
    def test_equal_support_makes_them_equal(self):
        """两类样本数相同时，宏平均 = 加权平均。"""
        m = confusion_matrix(BINARY_TRUE, BINARY_PRED, BINARY_LABELS)
        per_class = per_class_metrics(m, BINARY_LABELS)

        assert macro_average(per_class)["f1"] == pytest.approx(0.696969, abs=1e-5)
        assert weighted_average(per_class)["f1"] == pytest.approx(0.696969, abs=1e-5)

    def test_unbalanced_support_makes_them_differ(self):
        """不平衡时两者必须不同 —— 差距本身是有用信息。

        大类别（A，90 条）表现好，小类别（B，10 条）表现差：
            宏平均会被小类别拉下来（暴露长尾问题）  → 58.2%
            加权平均仍然很高（掩盖长尾问题）        → 86.0%
        报告里两个都给，读者才能看出"整体不错，但小类别不行"。
        """
        y_true = ["A"] * 90 + ["B"] * 10
        y_pred = ["A"] * 85 + ["B"] * 5 + ["A"] * 8 + ["B"] * 2

        m = confusion_matrix(y_true, y_pred, BINARY_LABELS)
        per_class = per_class_metrics(m, BINARY_LABELS)

        macro = macro_average(per_class)
        weighted = weighted_average(per_class)

        assert macro["f1"] == pytest.approx(0.582128, abs=1e-5)
        assert weighted["f1"] == pytest.approx(0.859595, abs=1e-5)
        assert macro["f1"] < weighted["f1"], "宏平均应低于加权平均，暴露长尾问题"

    def test_never_predicted_class_is_excluded_from_both_averages(self):
        """⚠️ 一个反直觉但正确的行为：从未被预测的类别，F1 未定义，
        于是它**同时**从宏平均和加权平均里消失。

        场景：10 条 B 全被预测成 A，且 B 一次都没被预测过。
            A: P=0.9  R=1.0  F1=0.947
            B: P=None R=0.0  F1=None   ← 精确率未定义，F1 也就无从计算

        结果两个平均都是 0.947，看起来"表现很好"，
        实际上 B 的召回率是 0 —— 完全漏掉了。

        所以报告里必须**显式列出"从未被预测的类别"**，
        不能只看平均分。这是纯数字最容易骗人的地方。
        """
        y_true = ["A"] * 90 + ["B"] * 10
        y_pred = ["A"] * 100   # B 全被吞掉

        m = confusion_matrix(y_true, y_pred, BINARY_LABELS)
        per_class = per_class_metrics(m, BINARY_LABELS)

        b = next(x for x in per_class if x.label == "B")
        assert b.predicted == 0
        assert b.recall == 0.0, "B 的召回率确实是 0"
        assert b.f1 is None, "但它的 F1 未定义，不参与平均"

        # 两个平均都被"美化"了
        assert macro_average(per_class)["f1"] == pytest.approx(0.947368, abs=1e-5)
        assert weighted_average(per_class)["f1"] == pytest.approx(0.947368, abs=1e-5)

        # 所以评估结果必须暴露这一类，报告才不会骗人
        result = evaluate(y_true, y_pred, BINARY_LABELS)
        assert "B" in result.classes_never_predicted
        assert "从未被预测" in render_per_class(result)


# ======================================================================
# Cohen's κ
# ======================================================================
class TestKappa:
    def test_hand_computed(self):
        """手算验证。

            p_o = 35/50 = 0.7
            p_e = (25/50)(30/50) + (25/50)(20/50) = 0.3 + 0.2 = 0.5
            κ   = (0.7 - 0.5) / (1 - 0.5) = 0.4
        """
        m = confusion_matrix(BINARY_TRUE, BINARY_PRED, BINARY_LABELS)
        assert cohen_kappa(m, BINARY_LABELS) == pytest.approx(0.40)

    def test_perfect_agreement_is_one(self):
        m = confusion_matrix(["A", "B", "A"], ["A", "B", "A"], BINARY_LABELS)
        assert cohen_kappa(m, BINARY_LABELS) == pytest.approx(1.0)

    def test_chance_level_agreement_is_zero(self):
        """完全靠猜 → κ ≈ 0。

        构造：真实 A/B 各半，预测也 A/B 各半但完全独立
        （预测与真实无关）。此时准确率约等于随机一致率。
        """
        # 真实 100 条 A、100 条 B；预测把 A 的一半猜成 B，B 的一半猜成 A
        y_true = ["A"] * 100 + ["B"] * 100
        y_pred = ["A"] * 50 + ["B"] * 50 + ["A"] * 50 + ["B"] * 50
        m = confusion_matrix(y_true, y_pred, BINARY_LABELS)
        assert cohen_kappa(m, BINARY_LABELS) == pytest.approx(0.0)

    def test_degenerate_single_class_does_not_crash(self):
        """只有一类时 p_e = 1，分母为 0 —— 不能崩，返回 0.0 并说明。"""
        m = confusion_matrix(["A", "A"], ["A", "A"], ["A", "B"])
        assert cohen_kappa(m, ["A", "B"]) == pytest.approx(0.0)

    def test_empty_matrix(self):
        m = confusion_matrix([], [], BINARY_LABELS)
        assert cohen_kappa(m, BINARY_LABELS) == 0.0

    def test_interpretation_bands(self):
        assert kappa_interpretation(-0.1) == "比随机猜测还差"
        assert kappa_interpretation(0.1) == "极弱一致"
        assert kappa_interpretation(0.3) == "一般一致"
        assert kappa_interpretation(0.5) == "中等一致"
        assert kappa_interpretation(0.7) == "显著一致"
        assert kappa_interpretation(0.9) == "几乎完全一致"


# ======================================================================
# 置信区间 —— 小样本报告必须给这个
# ======================================================================
class TestWilsonInterval:
    def test_hand_computed_case(self):
        """手算验证：n=20 全对。

        Wald 区间在这里会给出 [100%, 100%]，荒唐；
        Wilson 给 [83.9%, 100%] —— 这才是诚实的说法。
        """
        lo, hi = wilson_interval(20, 20)
        assert lo == pytest.approx(0.8389, abs=1e-3)
        assert hi == pytest.approx(1.0)

    def test_half_correct(self):
        lo, hi = wilson_interval(10, 20)
        assert lo == pytest.approx(0.2993, abs=1e-3)
        assert hi == pytest.approx(0.7007, abs=1e-3)
        # 区间必须包住点估计
        assert lo < 0.5 < hi

    def test_none_correct(self):
        """全错时下界为 0，上界不可能是 0 —— 20 条全错也不能断言"永远错"。"""
        lo, hi = wilson_interval(0, 20)
        assert lo == 0.0
        assert hi == pytest.approx(0.1611, abs=1e-3)
        assert hi > 0

    def test_small_sample_is_wide(self):
        """小样本的区间必须很宽 —— 这正是要报告它的理由。"""
        lo_small, hi_small = wilson_interval(15, 20)
        lo_big, hi_big = wilson_interval(750, 1000)

        assert (hi_small - lo_small) > 0.25
        assert (hi_big - lo_big) < 0.06
        assert (hi_small - lo_small) > (hi_big - lo_big) * 4

    def test_interval_always_contains_point_estimate(self):
        for k, n in ((0, 5), (1, 5), (3, 10), (9, 10), (99, 100)):
            lo, hi = wilson_interval(k, n)
            assert lo <= k / n <= hi, f"k={k} n={n} 的区间没包住点估计"
            assert 0.0 <= lo <= hi <= 1.0

    def test_zero_total(self):
        assert wilson_interval(0, 0) == (0.0, 0.0)


# ======================================================================
# evaluate() —— 整合入口
# ======================================================================
class TestEvaluate:
    def test_full_result(self):
        r = evaluate(BINARY_TRUE, BINARY_PRED, BINARY_LABELS)

        assert r.total == 50
        assert r.correct == 35
        assert r.accuracy == pytest.approx(0.70)
        assert r.kappa == pytest.approx(0.40)
        assert len(r.per_class) == 2
        assert len(r.errors) == 15

    def test_records_are_annotated(self):
        records = [{"id": i, "title": f"通知{i}"} for i in range(50)]
        r = evaluate(BINARY_TRUE, BINARY_PRED, BINARY_LABELS, records=records)

        assert r.records[0]["id"] == 0
        assert r.records[0]["gold"] == "A"
        assert r.records[0]["predicted"] == "A"
        assert r.records[0]["correct"] is True
        assert r.records[20]["correct"] is False

    def test_records_optional(self):
        r = evaluate(BINARY_TRUE, BINARY_PRED, BINARY_LABELS)
        assert r.records[0]["index"] == 0
        assert r.records[0]["correct"] is True

    def test_coverage_helpers(self):
        y_true = ["A", "A", "B"]
        y_pred = ["A", "A", "A"]
        r = evaluate(y_true, y_pred, ["A", "B", "C"])

        assert r.classes_with_support == ["A", "B"]
        assert r.classes_never_seen == ["C"]
        assert "C" in r.classes_never_predicted

    def test_empty_evaluation(self):
        r = evaluate([], [], ["A", "B"])
        assert r.total == 0
        assert r.accuracy == 0.0
        assert r.errors == []


# ======================================================================
# 渲染 —— 只检查"不崩 + 关键内容在"，不锁死排版细节
# ======================================================================
class TestRendering:
    @pytest.fixture
    def result(self):
        return evaluate(BINARY_TRUE, BINARY_PRED, BINARY_LABELS)

    def test_summary_has_key_numbers(self, result):
        md = render_summary(result)
        assert "70.0%" in md          # 准确率
        assert "0.400" in md          # κ
        assert "样本数" in md

    def test_per_class_marks_zero_support(self):
        r = evaluate(["A"], ["A"], ["A", "B"])
        md = render_per_class(r)
        assert "标注集里没有" in md

    def test_matrix_marks_diagonal(self, result):
        md = render_matrix(result)
        assert "**20**" in md
        assert "**15**" in md

    def test_matrix_renders_zero_cells_as_dot(self):
        """零格显示为 "·" 而不是 "0" —— 矩阵里大部分格子是 0，
        一片 0 会盖住真正有值的格子，点号让对角线自然浮现。"""
        r = evaluate(["A", "A"], ["A", "A"], ["A", "B"])
        md = render_matrix(r)
        assert "·" in md
        assert "**2**" in md

    def test_matrix_only_seen(self):
        r = evaluate(["A"], ["A"], ["A", "B", "C"])
        full = render_matrix(r, only_seen=False)
        seen = render_matrix(r, only_seen=True)

        assert "C" in full
        assert "C" not in seen

    def test_errors_listing(self, result):
        md = render_errors(result)
        assert "15 条分错" in md

    def test_errors_empty_case(self):
        r = evaluate(["A", "B"], ["A", "B"], BINARY_LABELS)
        assert render_errors(r) == "本次评估没有分类错误。"


# ======================================================================
# ClassMetrics 单独测（它是被别处复用的基础类型）
# ======================================================================
class TestClassMetrics:
    def test_f1_zero_when_p_and_r_are_zero(self):
        m = ClassMetrics(label="X", support=5, predicted=3, tp=0, fp=3, fn=5)
        assert m.precision == 0.0
        assert m.recall == 0.0
        assert m.f1 is None or m.f1 == 0.0

    def test_to_dict(self):
        m = ClassMetrics(label="X", support=2, predicted=3, tp=2, fp=1, fn=0)
        d = m.to_dict()
        assert d["label"] == "X"
        assert d["precision"] == pytest.approx(2 / 3)
        assert d["recall"] == pytest.approx(1.0)
