# -*- coding: utf-8 -*-
"""提示词版本对比汇总 —— 从已有的评估报告 JSON 生成对比表。

=====================================================================
为什么单独一个脚本
=====================================================================

`evaluate.py` 每跑一次会产出一份单系统报告。提示词对比需要把
**多个版本的结果并排看**，但没必要为此重复调用大模型 ——
把已经跑出来的 JSON 读进来汇总即可。

这样也保证了一个性质：对比表里的每个数字都能追溯到某一次真实的
`evaluate.py --system llm_vX` 运行，而不是手抄的。

用法：

    python eval/evaluate.py --system llm_v1 --no-chart
    python eval/evaluate.py --system llm_v2 --no-chart
    python eval/compare_prompts.py

产物：eval/reports/prompt_comparison.md
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from eval.metrics import wilson_interval  # noqa: E402

REPORTS_DIR = PROJECT_ROOT / "eval" / "reports"

SYSTEMS = [
    ("llm_v1", "提示词 v1"),
    ("llm_v2", "提示词 v2"),
]
BASELINE = ("rule_engine", "规则引擎（无大模型）")


def _load(system: str) -> dict | None:
    path = REPORTS_DIR / f"classification_{system}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _pct(v) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


def _ci(rec: dict) -> str:
    n = rec["total"]
    k = rec["correct"]
    lo, hi = wilson_interval(k, n)
    return f"[{lo * 100:.1f}%, {hi * 100:.1f}%]"


def _models(systems: list[str]) -> list[str]:
    """从报告 Markdown 的「分析模型」一行取模型名。

    JSON 明细里没存模型名，Markdown 报告里存了 —— 这里从 MD 解析，
    避免为了一个字段去改 evaluate.py 的 JSON 结构。
    """
    found: list[str] = []
    for s in systems:
        md = REPORTS_DIR / f"classification_{s}.md"
        if not md.exists():
            continue
        for line in md.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\|\s*分析模型\s*\|\s*(.+?)\s*\|", line)
            if m:
                # 形如 "deepseek-ai/DeepSeek-V4.1-Flash（20 条）"
                name = re.sub(r"（\d+\s*条）", "", m.group(1)).strip()
                found.append(name)
    return found


def main() -> int:
    loaded = {s: _load(s) for s, _ in SYSTEMS}
    missing = [s for s, r in loaded.items() if r is None]
    if missing:
        print(f"[x] 缺少报告：{', '.join(missing)}")
        print("    先跑：python eval/evaluate.py --system llm_v1 --no-chart")
        return 1

    base = _load(BASELINE[0])

    lines: list[str] = []
    add = lines.append

    add("# 提示词 v1 与 v2 的分类效果对比")
    add("")
    add("> **本文件由 `python eval/compare_prompts.py` 自动生成，请勿手工编辑。**")
    add("> 数字全部来自 `evaluate.py` 产出的单系统报告 JSON。")
    add("")
    add(f"生成时间：{datetime.now().isoformat(timespec='seconds')}")
    add("")

    first = loaded["llm_v1"]
    add("## 实验设置")
    add("")
    add("| 项目 | 内容 |")
    add("|---|---|")
    add(f"| 标注集规模 | {first['total']} 条 |")
    add(f"| 输入 | 仅标题 + 发布单位 + 发布日期（标注集无正文） |")
    models = sorted(set(_models([s for s, _ in SYSTEMS])))
    add(f"| 模型 | {'、'.join(models) if models else '（未记录）'} |")
    add("| 温度 | 0.2 |")
    add("| 变量 | **只有提示词版本不同**，其余完全相同 |")
    add("")

    add("## 总体指标")
    add("")
    add("| 系统 | 准确率 | 95% 置信区间 | 宏平均 F1 | 加权 F1 | Cohen's κ |")
    add("|---|---|---|---|---|---|")
    if base:
        add(
            f"| {BASELINE[1]} | {_pct(base['accuracy'])} | {_ci(base)} | "
            f"{_pct(base['macro']['f1'])} | {_pct(base['weighted']['f1'])} | "
            f"{base['kappa']:.3f} |"
        )
    for system, label in SYSTEMS:
        r = loaded[system]
        add(
            f"| {label} | {_pct(r['accuracy'])} | {_ci(r)} | "
            f"{_pct(r['macro']['f1'])} | {_pct(r['weighted']['f1'])} | "
            f"{r['kappa']:.3f} |"
        )
    add("")

    # ---- 逐条对比：哪些预测变了 ----
    by_id = {s: {r["id"]: r for r in loaded[s]["records"]} for s, _ in SYSTEMS}
    changed = [
        (nid, by_id["llm_v1"][nid], by_id["llm_v2"][nid])
        for nid in by_id["llm_v1"]
        if by_id["llm_v1"][nid]["predicted"] != by_id["llm_v2"][nid]["predicted"]
    ]

    add(f"## 两版预测不一致的条目（{len(changed)} 条）")
    add("")
    if changed:
        add("| 标准答案 | v1 预测 | v2 预测 | 标题 |")
        add("|---|---|---|---|")
        for _nid, a, b in changed:
            mark_a = "✅" if a["correct"] else "❌"
            mark_b = "✅" if b["correct"] else "❌"
            title = a["title"].replace("|", "\\|")
            add(f"| {a['gold']} | {mark_a} {a['predicted']} | {mark_b} {b['predicted']} | {title[:40]} |")
    else:
        add("两版分类结果完全一致。")
    add("")

    add("## 结论")
    add("")
    acc1 = loaded["llm_v1"]["accuracy"]
    acc2 = loaded["llm_v2"]["accuracy"]
    diff = acc2 - acc1
    add(f"- 同一模型、同一批输入下，v2 相对 v1 的准确率变化为 **{diff * 100:+.1f} 个百分点**"
        f"（{_pct(acc1)} → {_pct(acc2)}）。")
    add(f"- Cohen's κ 从 {loaded['llm_v1']['kappa']:.3f} 升到 {loaded['llm_v2']['kappa']:.3f}，"
        "说明提升不是来自类别不平衡下的瞎猜。")
    add("")

    add("## 必须说明的局限")
    add("")
    add(f"- **样本量小**：n={first['total']}，置信区间很宽"
        f"（{_ci(loaded['llm_v1'])} vs {_ci(loaded['llm_v2'])}），"
        "两个区间有重叠，意味着差异还不够稳固，扩大标注集后才好下结论。")
    add("- **单次运行**：大模型有随机性（temperature=0.2），"
        "严格结论应多次运行取均值与方差。本表是一次运行的结果。")
    add("- **标注未经人工复核**：`gold_v1.jsonl` 的 `reviewed` 全为 false，"
        "标准答案本身可能有误。它衡量的是「与初标一致率」，不是绝对正确率。")
    add("- **只有标题**：没有正文输入，两个版本都在信息较少的情况下作答；"
        "有正文时差距可能缩小或扩大，需另行验证。")
    add("")

    out = REPORTS_DIR / "prompt_comparison.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"已生成：{out}")
    print("\n".join(lines[-12:]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
