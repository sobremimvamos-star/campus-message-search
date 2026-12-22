"""评估指标 —— **纯函数，不碰文件、不碰数据库、不依赖任何项目模块**。

=====================================================================
为什么单独一个模块
=====================================================================

沿用本项目一贯的分工（见 DESIGN.md 5.1）：

    纯函数负责"算"，调用方负责"取数"与"写报告"。

这样指标本身可以用构造出来的小样本反复验证 ——
混淆矩阵算错了，整份评估报告的结论就全错了，而这是最难靠肉眼发现的那类错误。

=====================================================================
几个刻意的设计取舍
=====================================================================

**1. 未定义与零值要分开**

某个类别一次都没被预测过时，它的精确率是 `0/0`，**没有定义**，
不是 0。两者含义完全不同：

    精确率 = 0    → 预测了，但全错
    精确率 = None → 根本没预测过这一类

如果都记成 0，宏平均会被拉低，而报告里看不出原因。
所以这里用 `None` 表示未定义，宏平均只对**有定义**的类别求均值，
并在报告里说明排除了几类。

**2. 同时给宏平均和加权平均**

宏平均（各类等权）能暴露"小类别表现差"，
加权平均（按支持数加权）反映"整体体验"。
两个差距大，说明模型在长尾类别上不行 —— 这个信息比单一数字有用得多。

**3. 给 Cohen's κ**

准确率有一个天然的问题：类别不平衡时，全猜最多的那类也能有不错的准确率。
κ 扣掉了"随机猜也能对"的那部分，衡量的是**超出随机的真实一致性**。

     κ < 0     比随机还差
     0 ~ 0.20  极弱
     0.21~0.40 一般
     0.41~0.60 中等
     0.61~0.80 显著
     0.81~1.00 几乎完全一致

答辩时这个数字比准确率更经得起追问。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence


# ======================================================================
# 数据结构
# ======================================================================
@dataclass(slots=True)
class ClassMetrics:
    """单个类别的指标。

    precision / recall / f1 为 None 表示**未定义**（分母为 0），
    与"算出来是 0"是两回事，见模块开头的说明。
    """

    label: str
    support: int          # 真实属于这一类的样本数
    predicted: int        # 被预测为这一类的样本数
    tp: int = 0
    fp: int = 0
    fn: int = 0

    @property
    def precision(self) -> float | None:
        denom = self.tp + self.fp
        return (self.tp / denom) if denom else None

    @property
    def recall(self) -> float | None:
        denom = self.tp + self.fn
        return (self.tp / denom) if denom else None

    @property
    def f1(self) -> float | None:
        p, r = self.precision, self.recall
        if p is None or r is None or (p + r) == 0:
            return None
        return 2 * p * r / (p + r)

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "support": self.support,
            "predicted": self.predicted,
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "precision": self.precision,
            "recall": self.recall,
            "f1": self.f1,
        }


@dataclass(slots=True)
class EvalResult:
    """一次评估的完整结果。"""

    labels: list[str]
    matrix: dict[str, dict[str, int]]
    per_class: list[ClassMetrics]
    total: int
    correct: int
    accuracy: float
    macro: dict[str, float | None]
    weighted: dict[str, float | None]
    kappa: float
    # 逐条明细，供错误分析使用
    records: list[dict] = field(default_factory=list)

    @property
    def errors(self) -> list[dict]:
        """分错的样本。错误分析比总体准确率更有指导意义。"""
        return [r for r in self.records if not r.get("correct")]

    @property
    def classes_with_support(self) -> list[str]:
        """真实样本中出现过的类别（有支持数的）。"""
        return [m.label for m in self.per_class if m.support > 0]

    @property
    def classes_never_predicted(self) -> list[str]:
        """一次都没被预测过的类别 —— 报告里要显式指出。"""
        return [m.label for m in self.per_class if m.predicted == 0]

    @property
    def classes_never_seen(self) -> list[str]:
        """标注集里一条都没有的类别 —— 说明评估覆盖不到它。"""
        return [m.label for m in self.per_class if m.support == 0]


# ======================================================================
# 核心计算
# ======================================================================
def confusion_matrix(
    y_true: Sequence[str], y_pred: Sequence[str], labels: Sequence[str]
) -> dict[str, dict[str, int]]:
    """混淆矩阵：`matrix[真实][预测] = 条数`。

    ⚠️ 出现 labels 之外的取值会抛 ValueError，而不是静默忽略。
       静默忽略会让分母悄悄变小，指标看起来更好看 —— 那是评估里最危险的事。
    """
    if len(y_true) != len(y_pred):
        raise ValueError(f"长度不一致：y_true={len(y_true)} y_pred={len(y_pred)}")

    known = set(labels)
    matrix = {t: {p: 0 for p in labels} for t in labels}

    for t, p in zip(y_true, y_pred):
        if t not in known:
            raise ValueError(f"真实标签不在分类体系中：{t!r}")
        if p not in known:
            raise ValueError(f"预测标签不在分类体系中：{p!r}")
        matrix[t][p] += 1

    return matrix


def accuracy(y_true: Sequence[str], y_pred: Sequence[str]) -> float:
    """准确率。空输入返回 0.0（调用方应自行判断样本量是否够）。"""
    if not y_true:
        return 0.0
    return sum(1 for t, p in zip(y_true, y_pred) if t == p) / len(y_true)


def per_class_metrics(
    matrix: dict[str, dict[str, int]], labels: Sequence[str]
) -> list[ClassMetrics]:
    """从混淆矩阵推出每个类别的 P / R / F1。

    对类别 c：
        TP = matrix[c][c]              真实 c 且预测 c
        FN = 真实 c 但预测成别的      = sum(matrix[c]) - TP
        FP = 预测 c 但真实是别的      = sum(matrix[:][c]) - TP
    """
    out: list[ClassMetrics] = []

    for c in labels:
        tp = matrix[c][c]
        support = sum(matrix[c].values())
        predicted = sum(matrix[t][c] for t in labels)

        out.append(
            ClassMetrics(
                label=c,
                support=support,
                predicted=predicted,
                tp=tp,
                fp=predicted - tp,
                fn=support - tp,
            )
        )

    return out


def _average(
    per_class: Sequence[ClassMetrics], *, weights: Sequence[int] | None = None
) -> dict[str, float | None]:
    """对各类指标求平均。

    **只对"有定义"的类别求均值**（见模块开头：未定义 ≠ 0）。
    weights 为 None 时是宏平均（等权），否则按给定权重加权。
    """
    keys = ("precision", "recall", "f1")
    sums: dict[str, float] = {k: 0.0 for k in keys}
    weights_sum: dict[str, float] = {k: 0.0 for k in keys}

    for i, m in enumerate(per_class):
        w = 1.0 if weights is None else float(weights[i])
        if w <= 0:
            continue
        for k in keys:
            v = getattr(m, k)
            if v is None:
                # 该类指标未定义，不参与平均 —— 也不占权重
                continue
            sums[k] += v * w
            weights_sum[k] += w

    return {
        k: (sums[k] / weights_sum[k] if weights_sum[k] else None) for k in keys
    }


def macro_average(per_class: Sequence[ClassMetrics]) -> dict[str, float | None]:
    """宏平均：每个类别等权。能暴露"小类别表现差"。"""
    return _average(per_class)


def weighted_average(per_class: Sequence[ClassMetrics]) -> dict[str, float | None]:
    """加权平均：按各类真实样本数加权。反映整体体验。"""
    return _average(per_class, weights=[m.support for m in per_class])


def wilson_interval(
    successes: int, total: int, *, z: float = 1.96
) -> tuple[float, float]:
    """准确率的置信区间（Wilson score interval），默认 95%。

    =================================================================
    为什么不用"准确率 ± 1.96·√(p(1-p)/n)"那个常见公式
    =================================================================

    那个（Wald）区间在小样本、或准确率接近 0/1 时会**崩掉**：

        n=20，全对 → p=1.0 → 标准误 = 0 → 区间 [100%, 100%]
        但凭 20 条样本就断言"准确率就是 100%"，显然荒唐。

    Wilson 区间在同样的数据下给出 [83.9%, 100%] —— 这才是诚实的说法。

    本项目的标注集注定是小样本（人工标注 100 条已是上限），
    所以必须用在小样本下仍然可靠的方法。
    """
    if total <= 0:
        return (0.0, 0.0)

    p = successes / total
    n = total
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z / denom) * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)

    return (max(0.0, center - half), min(1.0, center + half))


def cohen_kappa(matrix: dict[str, dict[str, int]], labels: Sequence[str]) -> float:
    """Cohen's κ —— 扣除"随机猜也能对"之后的一致性。

    κ = (p_o - p_e) / (1 - p_e)

        p_o = 观测一致率（也就是准确率）
        p_e = 随机一致率 = Σ (该行占比 × 该列占比)

    p_e 接近 1 时（极端不平衡）分母趋于 0，此时 κ 不稳定，
    因此这里做保护：分母过小时返回 0.0，由调用方在报告里说明。
    """
    total = sum(sum(row.values()) for row in matrix.values())
    if total == 0:
        return 0.0

    p_o = sum(matrix[c][c] for c in labels) / total
    p_e = sum(
        (sum(matrix[c].values()) / total) * (sum(matrix[t][c] for t in labels) / total)
        for c in labels
    )

    denom = 1.0 - p_e
    if denom < 1e-9:
        return 0.0
    return (p_o - p_e) / denom


def evaluate(
    y_true: Sequence[str],
    y_pred: Sequence[str],
    labels: Sequence[str],
    *,
    records: Sequence[dict] | None = None,
) -> EvalResult:
    """一次算完所有指标。

    Args:
        records: 可选，与 y_true 等长的明细（每条至少含 id/title 等），
                 用于错误分析。会补上 correct / gold / predicted 三个字段。
    """
    labels = list(labels)
    matrix = confusion_matrix(y_true, y_pred, labels)
    per_class = per_class_metrics(matrix, labels)

    total = len(y_true)
    correct = sum(matrix[c][c] for c in labels)

    detail: list[dict] = []
    for i, (t, p) in enumerate(zip(y_true, y_pred)):
        base = dict(records[i]) if records and i < len(records) else {"index": i}
        base.update({"gold": t, "predicted": p, "correct": t == p})
        detail.append(base)

    return EvalResult(
        labels=labels,
        matrix=matrix,
        per_class=per_class,
        total=total,
        correct=correct,
        accuracy=(correct / total) if total else 0.0,
        macro=macro_average(per_class),
        weighted=weighted_average(per_class),
        kappa=cohen_kappa(matrix, labels),
        records=detail,
    )


# ======================================================================
# 渲染（返回 Markdown 片段，不写文件）
# ======================================================================
def _pct(v: float | None) -> str:
    """百分比格式化。None 显示为 "—"，而不是 "0.0%" —— 两者含义不同。"""
    return "—" if v is None else f"{v * 100:.1f}%"


def render_summary(result: EvalResult) -> str:
    """总体指标表。"""
    lines = [
        "| 指标 | 数值 | 说明 |",
        "|---|---|---|",
        f"| 样本数 | {result.total} | 标注集中实际参与评估的条数 |",
        f"| 准确率 | {_pct(result.accuracy)} | 预测正确的比例 |",
        f"| 宏平均 F1 | {_pct(result.macro['f1'])} | 各类等权，能暴露小类别表现差 |",
        f"| 加权平均 F1 | {_pct(result.weighted['f1'])} | 按真实样本数加权，反映整体体验 |",
        f"| Cohen's κ | {result.kappa:.3f} | 扣除随机猜测后的一致性 |",
    ]
    return "\n".join(lines)


def render_per_class(result: EvalResult) -> str:
    """各类别指标表。按支持数降序 —— 样本多的类别结论更可靠，排前面。"""
    lines = [
        "| 类别 | 精确率 | 召回率 | F1 | 支持数 | 被预测数 |",
        "|---|---|---|---|---|---|",
    ]

    for m in sorted(result.per_class, key=lambda x: (-x.support, x.label)):
        mark = ""
        if m.support == 0:
            mark = " ⚠️ 标注集里没有"
        elif m.predicted == 0:
            mark = " ⚠️ 从未被预测"
        lines.append(
            f"| {m.label}{mark} | {_pct(m.precision)} | {_pct(m.recall)} "
            f"| {_pct(m.f1)} | {m.support} | {m.predicted} |"
        )

    return "\n".join(lines)


def render_matrix(result: EvalResult, *, only_seen: bool = False) -> str:
    """混淆矩阵（Markdown 表格）。

    行 = 真实类别，列 = 预测类别，对角线加粗。

    Args:
        only_seen: 只显示标注集中出现过的类别。
                   默认 False（显示全部），这样"哪些类别完全没覆盖到"一眼可见。
    """
    labels = (
        [m.label for m in result.per_class if m.support > 0]
        if only_seen
        else result.labels
    )

    header = "| 真实 ＼ 预测 | " + " | ".join(labels) + " | 合计 |"
    sep = "|---" * (len(labels) + 2) + "|"
    lines = [header, sep]

    for t in labels:
        cells = []
        for p in labels:
            n = result.matrix[t][p]
            if n == 0:
                cells.append("·")
            elif t == p:
                cells.append(f"**{n}**")
            else:
                cells.append(str(n))
        row_total = sum(result.matrix[t].values())
        lines.append(f"| **{t}** | " + " | ".join(cells) + f" | {row_total} |")

    # 列合计
    col_totals = [
        sum(result.matrix[t][p] for t in labels) for p in labels
    ]
    lines.append(
        "| **合计** | " + " | ".join(str(c) for c in col_totals) + f" | {result.total} |"
    )

    return "\n".join(lines)


def render_errors(result: EvalResult, *, limit: int = 30) -> str:
    """错误分析：逐条列出分错的样本及方向。

    这是整份报告里最有指导意义的一节 ——
    总体准确率只告诉你"差多少"，错误清单告诉你"差在哪、该改什么"。
    """
    errors = result.errors
    if not errors:
        return "本次评估没有分类错误。"

    lines = [
        f"共 {len(errors)} 条分错（占 {_pct(len(errors) / result.total)}）。",
        "",
        "| # | 标题 | 标注 | 预测 | 说明 |",
        "|---|---|---|---|---|",
    ]

    for i, r in enumerate(errors[:limit], 1):
        title = str(r.get("title", ""))[:52]
        note = str(r.get("note", "") or "")
        lines.append(
            f"| {i} | {title} | {r['gold']} | {r['predicted']} | {note} |"
        )

    if len(errors) > limit:
        lines.append(f"| … | 另有 {len(errors) - limit} 条，见 JSON 明细 | | | |")

    return "\n".join(lines)


def render_error_pairs(result: EvalResult) -> str:
    """错误方向汇总：哪两类之间最容易混。

    比逐条清单更能看出系统性问题。
    """
    pairs: dict[tuple[str, str], int] = {}
    for r in result.errors:
        key = (r["gold"], r["predicted"])
        pairs[key] = pairs.get(key, 0) + 1

    if not pairs:
        return "无混淆对。"

    lines = ["| 真实 → 预测 | 条数 | 占错误总数 |", "|---|---|---|"]
    for (t, p), n in sorted(pairs.items(), key=lambda kv: -kv[1]):
        lines.append(f"| {t} → {p} | {n} | {_pct(n / len(result.errors))} |")

    return "\n".join(lines)


def kappa_interpretation(kappa: float) -> str:
    """把 κ 翻译成人话（Landis & Koch 的标准）。"""
    if kappa < 0:
        return "比随机猜测还差"
    if kappa < 0.21:
        return "极弱一致"
    if kappa < 0.41:
        return "一般一致"
    if kappa < 0.61:
        return "中等一致"
    if kappa < 0.81:
        return "显著一致"
    return "几乎完全一致"
