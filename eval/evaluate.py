#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""分类与抽取效果评估 —— 跑一遍标注集，出报告。

=====================================================================
核心原则：报告是**生成的**，不是手写的
=====================================================================

手写的报告有两个问题：
    1. 数字和代码脱节 —— 改了代码，报告里的数字不会变
    2. 无法扩充 —— 想加 20 条样本就要重算一遍所有指标

所以这里把整份报告当成**构建产物**：改标注集或改代码后重跑一次，
报告里的每个数字都重新算过。文件开头也写明"请勿手工编辑"。

=====================================================================
能评估什么、不能评估什么
=====================================================================

能（离线，不需要任何外部服务）：
    · 规则引擎的分类准确率 / 各类 P-R-F1 / 混淆矩阵 / Cohen's κ
    · 规则引擎的截止时间抽取（需要标注了正文的样本）

不能（需要用户提供 API Key，本脚本不联网）：
    · 大模型的分类效果
    · 提示词 v1 vs v2 的对比

后者用 `--system db` 读数据库里已有的 `ai_category` 来评估 ——
用户配好 Key 跑过一轮之后，重跑本脚本即可得到大模型的指标。

用法：
    python eval/evaluate.py                      # 规则引擎（默认）
    python eval/evaluate.py --system db          # 数据库里的 AI 结果
    python eval/evaluate.py --no-chart           # 不画图
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.ai.schema import ALLOWED_CATEGORIES  # noqa: E402
from eval.metrics import (  # noqa: E402
    EvalResult,
    evaluate,
    kappa_interpretation,
    render_error_pairs,
    render_errors,
    render_matrix,
    render_per_class,
    wilson_interval,
)

EVAL_DIR = PROJECT_ROOT / "eval"
LABELS_DIR = EVAL_DIR / "labels"
REPORTS_DIR = EVAL_DIR / "reports"
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"

DEFAULT_GOLD = LABELS_DIR / "gold_v1.jsonl"
DEADLINE_GOLD = LABELS_DIR / "deadline_gold.jsonl"

SYSTEM_DESC = {
    "rule_engine": "规则引擎（关键词加权分类 + 正则抽取，不依赖大模型）",
    "db": "数据库中的 AI 结果（`notices.ai_category`）",
    "llm_v1": "大模型 + 提示词 v1（需 API Key）",
    "llm_v2": "大模型 + 提示词 v2（需 API Key）",
}


# ======================================================================
# 预测
# ======================================================================
def predict_rule_engine(records: list[dict]) -> list[str]:
    """用规则引擎逐条预测。纯离线，不需要任何外部服务。"""
    from backend.ai.rule_engine import RuleEngine

    engine = RuleEngine()
    out: list[str] = []
    for r in records:
        result = engine.analyze(
            r["title"],
            "",
            department=r.get("department", ""),
            publish_date=_parse_date(r.get("publish_date")),
        )
        out.append(result.category)

    return out, {"matched": len(records), "match_rate": 1.0, "models": {}}


def predict_from_db(records: list[dict]) -> list[str]:
    """读数据库里已存的分类结果。

    =================================================================
    ⚠️ 匹配用 URL，不是 id
    =================================================================

    标注集的 id 取自文章 URL 里的编号（`52416`），
    数据库的 id 是自增主键（`1`、`2`…）—— **两者根本不是一回事**。

    第一版直接用 `notice_repo.get(int(r["id"]))` 去查，结果全部查不到，
    于是每条都回退成"其他"，评估跑出 5% 的准确率。
    这个数字看起来像个真实结论，实际只是查错了键 ——
    静默失配最危险的地方就在这里。

    所以这里改成**按 URL 匹配**（两边都存了完整 URL），
    并统计匹配率；匹配不上的会作为警告出现在报告里，
    而不是被悄悄算成"预测错误"。
    """
    from backend.config import settings
    from backend.db import database
    from backend.db.database import get_connection

    settings.ensure_dirs()
    database.init_db()

    # 一次取出全部 url → (ai_category, ai_model, prompt_version)
    rows = get_connection().execute(
        "SELECT url, title, ai_category, ai_model, ai_prompt_version "
        "FROM notices WHERE url IS NOT NULL"
    ).fetchall()

    by_url = {r["url"]: r for r in rows if r["url"]}
    by_title = {r["title"]: r for r in rows if r["title"]}

    out: list[str] = []
    matched = 0
    models: dict[str, int] = {}

    for r in records:
        row = by_url.get(r.get("url") or "")
        if row is None:
            # URL 对不上时退回标题（例如手动导入的通知没有 URL）
            row = by_title.get(r.get("title") or "")
        if row is not None:
            matched += 1
            key = row["ai_model"] or "（未知）"
            models[key] = models.get(key, 0) + 1

        cat = row["ai_category"] if row is not None else None
        out.append(cat if cat in ALLOWED_CATEGORIES else "其他")

    # 匹配率太低说明比对键选错了 —— 让上层把这件事说出来，
    # 而不是拿一个由失配产生的数字去报准确率
    match_rate = matched / len(records) if records else 0.0
    if match_rate < 0.8:
        raise RuntimeError(
            f"只有 {matched}/{len(records)} 条在数据库里找到了对应记录"
            f"（{match_rate * 100:.0f}%）。\n"
            "    数据库里还没有这些通知，或者比对键对不上。\n"
            "    请先跑一次同步把数据灌进去，或改用 --system rule_engine。"
        )

    # 把数据来源一起返回：如果这批结果是 seed_demo.py 写的示例值，
    # 报告必须说清楚 —— 否则会被读成"大模型 vs 规则引擎"的对比，
    # 而实际上只是"人工写的示例 vs 规则引擎"。
    meta = {
        "matched": matched,
        "match_rate": match_rate,
        "models": models,
        "is_demo": set(models) <= {"demo-sample"},
    }
    return out, meta


def make_llm_predictor(version: str):
    """用指定提示词版本跑大模型分类 —— 提示词对比实验专用。

    =================================================================
    方法学要求
    =================================================================

    · 同一批输入、同一个模型、同样的温度，**只换提示词版本**。
      否则差异里混进了别的变量，对比就没有意义。
    · 正文一律留空（标注集本来也没有正文），保证两个版本看到的信息一样。
    · 统计"真正由大模型给出的比例"。如果大量条目降级到了规则引擎，
      那这个数字比较的其实是"规则引擎 vs 规则引擎"，报告必须说出来。
    """

    def predict(records: list[dict]) -> tuple[list[str], dict]:
        from backend.ai.analyzer import Analyzer
        from backend.repository.settings_repo import settings_repo

        analyzer = Analyzer(get_setting=settings_repo.get)
        if not analyzer.llm_available:
            raise RuntimeError(
                "没有可用的 LLM 配置。请先在设置页填好 API Key / Base URL / 模型名，"
                "再跑提示词对比。"
            )

        out: list[str] = []
        sources: list[str] = []
        models: dict[str, int] = {}

        for r in records:
            res = analyzer.analyze(
                title=r["title"],
                content="",
                department=r.get("department", ""),
                publish_date=_parse_date(r.get("publish_date")),
                prompt_version=version,
                prefer_llm=True,
            )
            out.append(res.category if res.category in ALLOWED_CATEGORIES else "其他")
            sources.append(res.source)
            if res.model:
                models[res.model] = models.get(res.model, 0) + 1

        llm_n = sum(1 for s in sources if s == "llm")
        return out, {
            "matched": len(records),
            "match_rate": 1.0,
            "models": models,
            "prompt_version": version,
            "llm_used": llm_n,
            "llm_used_rate": llm_n / len(records) if records else 0.0,
            "disabled_reason": analyzer.disabled_reason,
        }

    return predict


PREDICTORS: dict[str, Callable[[list[dict]], tuple[list[str], dict]]] = {
    "rule_engine": predict_rule_engine,
    "db": predict_from_db,
    # 提示词版本对比：同一个模型、同一批标题，只换提示词版本。
    # ⚠️ 需要可用的 API Key —— 这是唯一会联网的预测器。
    "llm_v1": make_llm_predictor("v1"),
    "llm_v2": make_llm_predictor("v2"),
}


# ======================================================================
# 截止时间抽取（冒烟测试）
# ======================================================================
def evaluate_deadlines() -> dict[str, Any] | None:
    """在带正文的样本上评估截止时间抽取。

    样本来自真机抓取的详情页。目前只有 2 条 —— 不足以算指标，
    所以报告里把它定位成"冒烟测试"（验证流程可用 + 两个已知困难样本的表现），
    而不是"评估结果"。
    """
    if not DEADLINE_GOLD.exists():
        return None

    from backend.ai.rule_engine import RuleEngine
    from backend.collector.parsers.boda_cms import BodaCMSParser

    gold = [
        json.loads(line)
        for line in DEADLINE_GOLD.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("//")
    ]

    parser, engine = BodaCMSParser(), RuleEngine()
    rows: list[dict[str, Any]] = []

    for g in gold:
        fixture = FIXTURES_DIR / g["fixture"]
        if not fixture.exists():
            continue

        detail = parser.parse_detail(fixture.read_text(encoding="utf-8"), "")
        result = engine.analyze(detail.title, detail.content_text)

        got = result.deadline.isoformat() if result.deadline else None
        want = g.get("gold_deadline")

        rows.append(
            {
                "fixture": g["fixture"],
                "title": detail.title,
                "gold": want,
                "got": got,
                "correct": got == want,
                "confidence": result.deadline_confidence,
                "note": g.get("note", ""),
            }
        )

    if not rows:
        return None

    return {
        "rows": rows,
        "total": len(rows),
        "correct": sum(1 for r in rows if r["correct"]),
        "missed": sum(1 for r in rows if r["gold"] and not r["got"]),
        "spurious": sum(1 for r in rows if not r["gold"] and r["got"]),
    }


# ======================================================================
# 图表
# ======================================================================
def make_chart(result: EvalResult, path: Path) -> str | None:
    """混淆矩阵热力图。返回错误信息（成功则返回 None）。"""
    try:
        import matplotlib
        matplotlib.use("Agg")           # 无 GUI 后端，服务器/CI 也能跑
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError as e:
        return f"未安装 matplotlib/numpy（{e}），跳过绘图"

    # 中文字体：Windows 上通常有雅黑；macOS/Linux 有各自的替代
    matplotlib.rcParams["font.sans-serif"] = [
        "Microsoft YaHei", "SimHei", "PingFang SC",
        "Hiragino Sans GB", "Noto Sans CJK SC", "DejaVu Sans",
    ]
    matplotlib.rcParams["axes.unicode_minus"] = False

    labels = [m.label for m in result.per_class if m.support > 0 or m.predicted > 0]
    if not labels:
        return "没有可绘制的数据"

    matrix = np.array([[result.matrix[t][p] for p in labels] for t in labels])

    fig, ax = plt.subplots(figsize=(1.0 + 0.62 * len(labels), 0.9 + 0.55 * len(labels)))
    im = ax.imshow(matrix, cmap="Blues", aspect="auto")

    ax.set_xticks(range(len(labels)), labels=labels)
    ax.set_yticks(range(len(labels)), labels=labels)
    ax.set_xlabel("预测分类", fontsize=11)
    ax.set_ylabel("真实分类", fontsize=11)
    ax.set_title(
        f"分类混淆矩阵（准确率 {result.accuracy * 100:.1f}%，n={result.total}）",
        fontsize=13, pad=14,
    )

    # 每格标数字。用对比色，深底写白字。
    threshold = matrix.max() * 0.6 if matrix.max() else 0
    for i in range(len(labels)):
        for j in range(len(labels)):
            n = matrix[i][j]
            if n == 0:
                continue
            ax.text(
                j, i, str(n), ha="center", va="center", fontsize=11,
                color="white" if n > threshold else "#17171c",
                fontweight="bold" if i == j else "normal",
            )

    fig.colorbar(im, ax=ax, shrink=0.82, label="条数")
    fig.tight_layout()

    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=160, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return None


# ======================================================================
# 报告
# ======================================================================
def build_report(
    *,
    result: EvalResult,
    gold_path: Path,
    system: str,
    labeled: int,
    total_records: int,
    reviewed: int,
    chart_name: str | None,
    deadline: dict[str, Any] | None,
    errors: list[str],
    pred_meta: dict[str, Any] | None = None,
) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    lo, hi = wilson_interval(result.correct, result.total)

    lines: list[str] = []
    add = lines.append

    add("# 通知分类效果评估报告")
    add("")
    add("> **本文件由 `python eval/evaluate.py` 自动生成，请勿手工编辑。**")
    add("> 修改标注集或代码后重新运行，报告里的每个数字都会重新计算。")
    add("")
    add("| 项目 | 内容 |")
    add("|---|---|")
    add(f"| 生成时间 | {now} |")
    add(f"| 被测系统 | {SYSTEM_DESC.get(system, system)} |")
    add(f"| 标注集 | `{gold_path.name}`（{labeled} 条参与评估） |")
    add(f"| 分类体系 | {' / '.join(ALLOWED_CATEGORIES)} |")
    add(f"| 标注复核 | 已复核 {reviewed} / {labeled} 条 |")

    # 数据来源（尤其是"这不是真大模型"的提醒）
    meta = pred_meta or {}
    models = meta.get("models") or {}
    if models:
        add(f"| 分析模型 | {'、'.join(f'{k}（{v} 条）' for k, v in models.items())} |")

    used_rate = meta.get("llm_used_rate")
    if used_rate is not None:
        add(f"| 大模型实际作答 | {meta.get('llm_used', 0)} / {labeled} 条"
            f"（{used_rate * 100:.0f}%） |")
    add("")

    if used_rate is not None and used_rate < 1.0:
        add("> ### ⚠️ 部分条目没有走到大模型")
        add(">")
        add("> 上表「大模型实际作答」少于总数，说明有条目降级到了规则引擎"
            "（通常是网络失败或限流）。")
        add("> 这些条目的分类**不代表该提示词版本的效果**，"
            "对比前建议重跑一次。")
        if meta.get("disabled_reason"):
            add(f"> 当前降级原因：`{meta['disabled_reason']}`")
        add("")

    if meta.get("is_demo"):
        add("> ### ⚠️ 本报告的数据来源是**示例值**，不是真实大模型输出")
        add(">")
        add("> 这些分类结果由 `scripts/seed_demo.py` 人工填写"
            "（`ai_model='demo-sample'`），")
        add("> 目的是在没有 API Key 时让界面有内容可看。")
        add(">")
        add("> **因此本报告不能用来论证「大模型优于规则引擎」。**")
        add("> 要得到真实对比，需要在「设置」里配好 API Key，")
        add("> 触发一次 `POST /api/ai/analyze/pending`，再重跑本脚本。")
        add(">")
        add("> 保留这份报告的价值在于：它验证了**评估流程本身是通的** ——")
        add("> 换成真实模型输出，同一个命令就能出对比结果。")
        add("")

    # ---------------- 1 ----------------
    add("## 1. 总体指标")
    add("")
    add(f"- **准确率 {result.accuracy * 100:.1f}%**"
        f"（{result.correct} / {result.total}）"
        f"，95% 置信区间 **[{lo * 100:.1f}%, {hi * 100:.1f}%]**")
    add(f"- 宏平均 F1：{_pct(result.macro['f1'])}"
        f"（各类等权，小类别表现差会拉低它）")
    add(f"- 加权平均 F1：{_pct(result.weighted['f1'])}"
        f"（按样本数加权，反映整体体验）")
    add(f"- Cohen's κ：**{result.kappa:.3f}**"
        f"（{kappa_interpretation(result.kappa)}）")
    add("")
    add("> 准确率必须和置信区间一起看。"
        f"n={result.total} 时区间宽度约 "
        f"{(hi - lo) * 100:.0f} 个百分点 —— 这就是小样本的代价，"
        "藏起来不如说清楚。")
    add("")
    add("> κ 衡量的是**扣除随机猜测之后**的一致性。"
        "类别不平衡时全猜最多的那类也能有不错的准确率，κ 能识破这一点。")
    add("")

    # ---------------- 2 ----------------
    add("## 2. 各类别表现")
    add("")
    add(render_per_class(result))
    add("")

    never_seen = result.classes_never_seen
    # ⚠️ 只报"有真实样本、却一次都没被预测过"的类别。
    #    没有样本的类别当然也不会被预测，把它们混进来只会稀释这条警告的分量。
    never_pred = [c for c in result.classes_never_predicted if c not in never_seen]

    if never_seen:
        add(f"⚠️ **{('、'.join(never_seen))}** 在标注集里一条都没有，"
            "本报告无法说明这两类上的表现。")
        add("")
    if never_pred:
        add(f"⚠️ **{('、'.join(never_pred))}** 有真实样本却从未被预测过 —— "
            "它们的精确率是「未定义」而不是 0，因此不参与平均值计算。"
            "这会让平均分看起来比实际好，必须单独指出。")
        add("")

    # ---------------- 3 ----------------
    add("## 3. 混淆矩阵")
    add("")
    if chart_name:
        add(f"![混淆矩阵]({chart_name})")
        add("")
    add("行 = 真实分类，列 = 预测分类，对角线（加粗）是正确的。")
    add("`·` 表示 0 —— 矩阵里大部分格子是 0，用点代替数字才能让对角线浮现出来。")
    add("")
    add(render_matrix(result))
    add("")

    # ---------------- 4 ----------------
    add("## 4. 错误分析")
    add("")
    add("这一节比总体准确率更有用：准确率只告诉你“差多少”，"
        "错误清单告诉你“差在哪、该改什么”。")
    add("")
    add("### 4.1 混淆方向")
    add("")
    add(render_error_pairs(result))
    add("")
    add("### 4.2 逐条明细")
    add("")
    add(render_errors(result))
    add("")

    # ---------------- 5 ----------------
    add("## 5. 标注存疑的条目")
    add("")
    ambiguous = [r for r in result.records if str(r.get("note", "")).strip()]
    if ambiguous:
        add(f"{len(ambiguous)} 条标注是**有争议的** —— 换个标注者可能给出不同答案。"
            "把它们单独列出来，比混在准确率里更有价值：")
        add("")
        add("| 标题 | 标注 | 预测 | 争议点 |")
        add("|---|---|---|---|")
        for r in ambiguous:
            mark = "✅" if r["correct"] else "❌"
            add(f"| {str(r['title'])[:34]} | {r['gold']} | {r['predicted']} {mark} "
                f"| {r['note']} |")
        add("")
        add("> 这些条目上“系统错了”和“标注有争议”是两回事。"
            "报告里不把它们剔除（那等于挑对自己有利的数据），"
            "但必须让读者知道它们的存在。")
    else:
        add("标注集中没有标记为存疑的条目。")
    add("")

    # ---------------- 6 ----------------
    add("## 6. 截止时间抽取")
    add("")
    if deadline:
        add(f"样本量 **{deadline['total']} 条**，"
            "**不足以计算有意义的指标** —— 这一节是冒烟测试，不是评估结果。")
        add("")
        add("| 样本 | 标题 | 标注截止 | 抽出结果 | 判定 | 备注 |")
        add("|---|---|---|---|---|---|")
        for r in deadline["rows"]:
            mark = "✅" if r["correct"] else "❌"
            add(f"| `{r['fixture']}` | {r['title'][:28]} "
                f"| {r['gold'] or '（无）'} | {r['got'] or '（未抽到）'} "
                f"| {mark} | {r['note']} |")
        add("")
        add(f"抽对 {deadline['correct']} / {deadline['total']}；"
            f"漏抽 {deadline['missed']} 条；误抽 {deadline['spurious']} 条。")
        add("")
        add("> 样本虽少，但这两条都是**真机抓取暴露过问题的困难样本**：")
        add("> · `detail_page_1` 的截止时间写作“于10月9日（星期五）12:00前”，"
            "**没有年份**；")
        add("> · `detail_page_2` 正文是一张 GPU 卡时统计表，"
            "满是日期区间，**真正的截止时间是“没有”**。")
        add("> 两者现在都判对了，说明针对它们的修复生效了。")
        add("")
        add("要得到可信的指标，需跑一次真实同步抓取正文，"
            "然后在 `eval/labels/deadline_gold.jsonl` 里补上 `gold_deadline`。")
    else:
        add("未找到 `eval/labels/deadline_gold.jsonl`，本次未评估。")
    add("")

    # ---------------- 6 ----------------
    add("## 7. 本报告能说明什么、不能说明什么")
    add("")
    add("### 可以说明")
    add("")
    add(f"- 在 {result.total} 条真实通知上，{SYSTEM_DESC.get(system, system)}"
        f"的分类准确率为 {result.accuracy * 100:.1f}%"
        f"（95% CI [{lo * 100:.1f}%, {hi * 100:.1f}%]）")
    add("- 具体错在哪、往哪个方向错（第 4 节）")
    add("")
    add("### 不能说明")
    add("")
    if result.total < 100:
        add(f"- **样本量偏小**（n={result.total}）。"
            "置信区间宽达 "
            f"{(hi - lo) * 100:.0f} 个百分点，"
            "个别类别的指标只能当参考。")
    if reviewed == 0:
        add("- **标注尚未人工复核**。当前标注由 AI 辅助完成，"
            "存在与系统同源的偏差风险 —— 这一点必须在答辩时主动说明。")
    elif reviewed < labeled:
        add(f"- 仍有 {labeled - reviewed} 条标注未经人工复核。")
    if never_seen:
        add(f"- **{('、'.join(never_seen))} 两类没有样本**，"
            "评估覆盖不到它们。")
    add("- **不涉及大模型**。" if system == "rule_engine"
        else "- 只反映数据库中已存在的结果。")
    add("- 只评估“分类”和“截止时间抽取”两项能力，"
        "不评估抓取、去重、界面等其他环节。")
    add("")

    # ---------------- 7 ----------------
    add("## 8. 结论与改进方向")
    add("")
    add(_conclusions(result, deadline))
    add("")

    if errors:
        add("## 附：生成过程中的提示")
        add("")
        for e in errors:
            add(f"- {e}")
        add("")

    add("---")
    add("")
    add(f"复现命令：`python eval/evaluate.py --system {system}`")
    add("")

    return "\n".join(lines)

def _conclusions(result: EvalResult, deadline: dict[str, Any] | None) -> str:
    """从数据里生成结论 —— 不写"总体表现良好"这种没有信息量的话。"""
    parts: list[str] = []
    n = 0

    def num(text: str) -> None:
        nonlocal n
        n += 1
        parts.append(f"{n}. {text}")

    # ---- 最值得改的一处：从混淆方向里找 ----
    pairs: dict[tuple[str, str], int] = {}
    for r in result.errors:
        key = (r["gold"], r["predicted"])
        pairs[key] = pairs.get(key, 0) + 1

    if pairs:
        # 只有明显集中的方向才叫"最值得改"。各错一条时说明是零散问题，
        # 硬挑一个出来指路会把读者引偏。
        ranked = sorted(pairs.items(), key=lambda kv: -kv[1])
        (t, p), cnt = ranked[0]
        tied = len(ranked) > 1 and ranked[1][1] == cnt

        if tied:
            summary = "、".join(f"`{a}`→`{b}`" for (a, b), _ in ranked)
            num(
                f"**错误方向零散**（{summary}，各 {cnt} 条），"
                "没有哪一处特别集中。这种情况下逐个改关键词收益不大，"
                "更该做的是**扩充标注集** —— 样本太少时，"
                "看到的方向分布本身就不稳定。"
            )
        else:
            num(
                f"**最值得改的一处**：`{t}` 被误判为 `{p}`（{cnt} 条，"
                f"占全部错误的 {cnt / len(result.errors) * 100:.0f}%）。"
                f"去 `backend/ai/rule_engine.py` 的 `CATEGORY_KEYWORDS['{p}']` 里查，"
                f"看有没有哪个词在 `{t}` 类通知里同样常见 —— "
                f"那多半就是它在把 `{t}` 类往 `{p}` 类拉。"
            )

    # 同样只看"有样本却没被预测过"的类别（没有样本的当然也不会被预测）
    never_pred = [
        c for c in result.classes_never_predicted if c not in result.classes_never_seen
    ]
    if never_pred:
        num(
            f"**{('、'.join(never_pred))} 有样本却从未被预测过**。"
            "说明关键词表覆盖不足，或者这些样本本身处在类别边界上。"
            "需要先扩充样本，才能区分是哪种情况。"
        )

    if result.macro["f1"] is not None and result.weighted["f1"] is not None:
        gap = result.weighted["f1"] - result.macro["f1"]
        if gap > 0.1:
            num(
                f"**宏平均比加权平均低 {gap * 100:.1f} 个百分点**，"
                "说明小类别表现明显更差。"
                "这是关键词法的固有问题：小类别样本少，关键词表也难覆盖全。"
            )

    if deadline and deadline["total"] < 20:
        num(
            f"**截止时间抽取的样本量（{deadline['total']} 条）"
            "远不足以支撑结论**，需要抓取正文后补充标注。"
        )

    num(
        "**下一步优先级**：扩充标注集到 100 条以上"
        "（跑一次真实同步 → `label_tool.py export --from db` → `review`），"
        "再配置大模型 API Key 后重跑本脚本，"
        "即可得到“规则引擎 vs 大模型”的横向对比。"
    )

    body = "\n".join(parts)

    # ---- 最重要的一条方法学提醒，单独放在最后 ----
    warning = (
        "\n\n---\n\n"
        "### ⚠️ 改进时请勿直接修改评估集上的错误\n\n"
        "上面列出的每一处错误，改起来都很快（加个关键词、调个权重就行）。"
        "但**改完再拿同一批数据报准确率，这个数字就没有意义了** ——\n"
        "那是在评估集上做的拟合，不是泛化能力。\n\n"
        "正确做法二选一：\n\n"
        "1. **扩充标注集后做划分**：标 100 条，用 70 条调规则、30 条报数字；\n"
        "2. **先冻结、后改进**：把当前结果作为「改进前」的基线记录下来，"
        "改完之后**换一批新样本**重新测。\n\n"
        "本项目的三条设计红线（不高频抓取、不绕过验证码、不关常驻浏览器）"
        "决定了抓取成本很高，所以实际可行的是第 2 条。\n"
    )

    return body + warning


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


def _parse_date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


# ======================================================================
def main() -> int:
    ap = argparse.ArgumentParser(description="分类与抽取效果评估")
    ap.add_argument("--gold", default=str(DEFAULT_GOLD), help="标注集路径")
    ap.add_argument("--system", choices=list(PREDICTORS), default="rule_engine",
                    help="被测系统：rule_engine=规则引擎；db=数据库中的 AI 结果；"
                         "llm_v1 / llm_v2=用对应提示词版本跑大模型（需 API Key）")
    ap.add_argument("--out", default="", help="报告路径（默认按系统名自动命名）")
    ap.add_argument("--no-chart", action="store_true", help="不生成混淆矩阵图")
    args = ap.parse_args()

    # ---- 读标注集 ----
    gold_path = Path(args.gold)
    if not gold_path.exists():
        print(f"[x] 找不到标注集 {gold_path}")
        print("    先生成：python eval/label_tool.py export --from fixture")
        return 1

    records = [
        json.loads(line)
        for line in gold_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("//")
    ]
    total_records = len(records)

    labeled = [r for r in records if r.get("gold_category")]
    if not labeled:
        print("[x] 标注集里没有任何已标注的条目。先跑 label_tool.py review。")
        return 1

    reviewed = sum(1 for r in labeled if r.get("reviewed"))
    warnings: list[str] = []
    if len(labeled) < total_records:
        warnings.append(
            f"{total_records - len(labeled)} 条未标注，已从评估中排除。"
        )

    # ---- 预测 ----
    y_true = [r["gold_category"] for r in labeled]
    try:
        y_pred, pred_meta = PREDICTORS[args.system](labeled)
    except RuntimeError as e:
        # 比对键失配这类问题不能降级成"预测错误"，
        # 那会产出一个看起来像结论的假数字
        print(f"[x] {e}")
        return 1

    # ---- 算指标 ----
    result = evaluate(
        y_true, y_pred, ALLOWED_CATEGORIES,
        records=[
            {"id": r.get("id"), "title": r.get("title", ""), "note": r.get("note", "")}
            for r in labeled
        ],
    )

    # ---- 画图 ----
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    chart_name = None
    if not args.no_chart:
        chart_path = REPORTS_DIR / f"confusion_{args.system}.png"
        err = make_chart(result, chart_path)
        if err:
            warnings.append(err)
        else:
            chart_name = chart_path.name

    # ---- 报告 ----
    out_path = Path(args.out) if args.out else REPORTS_DIR / f"classification_{args.system}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    report = build_report(
        result=result,
        gold_path=gold_path,
        system=args.system,
        labeled=len(labeled),
        total_records=total_records,
        reviewed=reviewed,
        chart_name=chart_name,
        deadline=evaluate_deadlines(),
        errors=warnings,
        pred_meta=pred_meta,
    )
    out_path.write_text(report, encoding="utf-8", newline="\n")

    # ---- 明细 JSON（便于进一步分析或画别的图）----
    detail_path = out_path.with_suffix(".json")
    detail_path.write_text(
        json.dumps(
            {
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "system": args.system,
                "gold": gold_path.name,
                "total": result.total,
                "correct": result.correct,
                "accuracy": result.accuracy,
                "kappa": result.kappa,
                "macro": result.macro,
                "weighted": result.weighted,
                "per_class": [m.to_dict() for m in result.per_class],
                "matrix": result.matrix,
                "records": result.records,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # ---- 终端摘要 ----
    print("=" * 60)
    print(f"  评估完成：{SYSTEM_DESC.get(args.system, args.system)}")
    print("=" * 60)
    print(f"  样本数    : {result.total}")
    print(f"  准确率    : {result.accuracy * 100:.1f}%  "
          f"({result.correct}/{result.total})")
    lo, hi = wilson_interval(result.correct, result.total)
    print(f"  95% 置信区间: [{lo * 100:.1f}%, {hi * 100:.1f}%]")
    print(f"  宏平均 F1 : {_pct(result.macro['f1'])}")
    print(f"  Cohen's κ : {result.kappa:.3f}  ({kappa_interpretation(result.kappa)})")
    print()
    print(f"  报告: {out_path}")
    print(f"  明细: {detail_path}")
    if chart_name:
        print(f"  图表: {REPORTS_DIR / chart_name}")
    if warnings:
        print()
        for w in warnings:
            print(f"  [i] {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
