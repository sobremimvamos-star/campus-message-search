#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""标注工具 —— 建立评估用的"标准答案"（ground truth）。

=====================================================================
为什么需要一个专门的标注工具
=====================================================================

评估结论的可信度**完全取决于标注集的质量**。随手标 20 条然后报个准确率，
和被问"这 20 条谁标的、标得对不对、覆盖了哪些类别"时答不上来，
是两回事。所以把标注做成一个有记录、可校验、可复现的流程：

    · 每条都记录 labeled_by 与 reviewed，能说清"谁标的"
    · 抽样带随机种子，同样的命令得到同样的样本 → 可复现
    · validate 会挡住体系外的类别，不让脏数据进评估

=====================================================================
四个子命令
=====================================================================

    export    从数据库（或离线样本）导出候选，生成待标注文件
    review    交互式逐条标注
    validate  校验：类别是否合法、是否还有没标的、有没有重复
    stats     看类别分布，判断标注集是否均衡

=====================================================================
⚠️ 关于"提示"（hint）
=====================================================================

`review` 默认**不显示**系统的预测结果。这不是省事，是方法学要求：

    先看到系统答案再打标签 = 锚定效应（anchoring）
    标出来的"标准答案"会系统性地偏向系统，准确率被高估。

需要看预测时用 `--hint` 显式打开 —— 那适合"复核"场景
（已经有初标，只是核对），不适合"从零标注"。

用法：
    python eval/label_tool.py export --from fixture --out eval/labels/gold_v1.jsonl
    python eval/label_tool.py review eval/labels/gold_v1.jsonl
    python eval/label_tool.py validate eval/labels/gold_v1.jsonl
    python eval/label_tool.py stats eval/labels/gold_v1.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from datetime import date
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.ai.schema import ALLOWED_CATEGORIES  # noqa: E402

DEFAULT_LABELS_DIR = PROJECT_ROOT / "eval" / "labels"
DEFAULT_GOLD = DEFAULT_LABELS_DIR / "gold_v1.jsonl"


# ======================================================================
# 读写
# ======================================================================
def load_gold(path: Path) -> list[dict[str, Any]]:
    """读标注文件（JSONL，一行一条）。"""
    if not path.exists():
        return []

    records: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}:{lineno} JSON 解析失败：{e}") from e
    return records


def save_gold(path: Path, records: list[dict[str, Any]]) -> None:
    """写标注文件。`ensure_ascii=False` 让中文直接可读 —— 标注文件是要给人看的。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ======================================================================
# 候选来源
# ======================================================================
def candidates_from_fixture() -> list[dict[str, Any]]:
    """从离线样本（真实抓取的列表页）取候选。

    不需要登录、不需要数据库 —— 这是最省事的起点。
    """
    from backend.collector.parsers.boda_cms import BodaCMSParser

    fixture = PROJECT_ROOT / "tests" / "fixtures" / "list_page.html"
    if not fixture.exists():
        raise FileNotFoundError(f"找不到离线样本：{fixture}")

    parsed = BodaCMSParser().parse_list(
        fixture.read_text(encoding="utf-8"), "https://nbw.sztu.edu.cn/"
    )

    return [
        {
            "id": _id_from_url(n.url),
            "title": n.title,
            "department": n.department,
            "site_category": n.site_category,
            "publish_date": n.publish_date.isoformat() if n.publish_date else None,
            "url": n.url,
        }
        for n in parsed.notices
    ]


def candidates_from_db(limit: int = 0) -> list[dict[str, Any]]:
    """从数据库取候选（跑过一次真实同步后，这里就有几百条）。"""
    from backend.config import settings
    from backend.db import database
    from backend.repository.notice_repo import notice_repo

    settings.ensure_dirs()
    database.init_db()

    rows, _ = notice_repo.list(_all_notices_query(limit))

    return [
        {
            "id": str(r["id"]),
            "title": r["title"],
            "department": r.get("department") or "",
            "site_category": r.get("site_category") or "",
            "publish_date": _normalize_date(r.get("publish_date")),
            "url": r.get("url") or "",
            # 数据库里的 AI 结果只作参考，不作为标准答案
            "_ai_category": r.get("ai_category"),
        }
        for r in rows
        if r.get("ai_model") != "demo-sample"
    ]


def _normalize_date(value: Any) -> str | None:
    """Convert database date values to the JSONL representation."""
    if isinstance(value, date):
        return value.isoformat()
    return str(value) if value else None


def _all_notices_query(limit: int):
    from backend.repository.notice_repo import NoticeQuery

    return NoticeQuery(page=1, page_size=limit or 1000, sort="publish_date", order="desc")


def _id_from_url(url: str) -> str:
    """从博达的文章 URL 里取编号当 id：info/1019/52416.htm → 52416。

    比数据库自增 id 更稳定（清库重灌也不会变），也比哈希好读。

    ⚠️ 两个坑，都踩过：

    1. **不能用内置 `hash()`**。Python 对字符串的 `hash()` 每进程随机
       （PYTHONHASHSEED），同一个 URL 两次运行会得到不同 id ——
       那样标注文件在两次运行之间就对不上了。必须用 sha1。

    2. **非文章 URL 要有兜底**。`Path(".../list.jsp?wbtreeid=1029").stem`
       会得到 "list"，而所有列表页都会得到同一个 "list"，
       于是不同通知共用 id —— validate 会误报重复，
       更糟的是可能把两条不同的通知当成一条。
       所以只在取到**纯数字**时才用它。
    """
    if url:
        stem = Path(url).stem
        if stem.isdigit():
            return stem

    # 兜底：对完整 URL 取 sha1 前 8 位。稳定、无碰撞风险。
    digest = hashlib.sha1((url or "").encode("utf-8")).hexdigest()[:8]
    return f"u{digest}"


# ======================================================================
# export
# ======================================================================
def cmd_export(args: argparse.Namespace) -> int:
    if args.source == "fixture":
        items = candidates_from_fixture()
    else:
        items = candidates_from_db(args.limit)

    if not items:
        print("[x] 没有取到任何候选。数据库是空的？先跑一次同步或 seed_demo.py。")
        return 1

    available = len(items)
    # 可复现抽样：同一种子 → 同一批样本。
    # 评估结果要能被复现，抽样就不能每次不一样。
    if args.sample and args.sample < len(items):
        rng = random.Random(args.seed)
        items = rng.sample(items, args.sample)

    records = [
        {
            **item,
            "gold_category": "",      # 待标注
            "gold_deadline": None,    # 可选：只有拿到正文才标得动
            "note": "",
            "labeled_by": "",
            "reviewed": False,
        }
        for item in items
    ]

    out = Path(args.out)
    if out.exists() and not args.force:
        print(f"[x] {out} 已存在。加 --force 覆盖，或换 --out。")
        print("    （避免手一抖把辛苦标好的文件冲掉）")
        return 1

    save_gold(out, records)

    print(f"[OK] 导出 {len(records)} 条候选 → {out}")
    if args.sample:
        note = f"，数据库共 {available} 条，已全部导出" if available < args.sample else ""
        print(f"     抽样目标 {args.sample} 条，实际导出 {len(records)} 条，种子 {args.seed}{note}")
    print()
    print("  下一步：")
    print(f"    python eval/label_tool.py review {out}")
    return 0


# ======================================================================
# review —— 交互式标注
# ======================================================================
HELP_TEXT = """
  输入类别名或序号  → 设置该条的标注
  s                 → 跳过（留空）
  b                 → 回退到上一条
  d                 → 显示系统预测（提示，会锚定你的判断，慎用）
  q                 → 保存并退出
  ?                 → 显示本帮助
""".rstrip()


def _print_item(rec: dict, index: int, total: int, *, show_hint: bool) -> None:
    print()
    print("─" * 66)
    print(f"[{index + 1}/{total}] {rec['title']}")
    meta = []
    if rec.get("department"):
        meta.append(f"单位: {rec['department']}")
    if rec.get("site_category"):
        meta.append(f"站点栏目: {rec['site_category']}")
    if rec.get("publish_date"):
        meta.append(f"日期: {rec['publish_date']}")
    if meta:
        print("       " + "   ".join(meta))

    current = rec.get("gold_category") or "（空）"
    print(f"       当前标注: {current}")
    print("       可选: " + " ".join(
        f"{i + 1}.{c}" for i, c in enumerate(ALLOWED_CATEGORIES)
    ))

    if show_hint:
        from backend.ai.rule_engine import RuleEngine

        hint = RuleEngine().analyze(rec["title"], department=rec.get("department", ""))
        print(f"       [提示] 规则引擎猜: {hint.category}（置信度 {hint.confidence:.1f}）")


def _resolve_category(raw: str) -> str | None:
    """把用户输入解析成类别。支持序号、完整名、前缀。"""
    raw = raw.strip()
    if not raw:
        return None

    if raw.isdigit():
        idx = int(raw) - 1
        if 0 <= idx < len(ALLOWED_CATEGORIES):
            return ALLOWED_CATEGORIES[idx]
        return None

    if raw in ALLOWED_CATEGORIES:
        return raw

    # 前缀匹配（"奖" → 奖学金），唯一命中才接受
    hits = [c for c in ALLOWED_CATEGORIES if c.startswith(raw)]
    return hits[0] if len(hits) == 1 else None


def cmd_review(args: argparse.Namespace) -> int:
    path = Path(args.path)
    records = load_gold(path)
    if not records:
        print(f"[x] {path} 不存在或为空。先跑 export。")
        return 1

    todo = [i for i, r in enumerate(records) if not r.get("gold_category")]
    if not todo and not args.all:
        print(f"[OK] {len(records)} 条都已标注。要重标请加 --all。")
        return 0

    print("=" * 66)
    print("  标注：为每条通知选择正确的分类")
    print("=" * 66)
    print(HELP_TEXT)
    if args.hint:
        print()
        print("  ⚠️ --hint 已开启：会显示系统预测。这会锚定你的判断，")
        print("     让标准答案偏向系统，从而高估准确率。复核时才建议开。")

    order = list(range(len(records))) if args.all else todo
    i = 0
    changed = 0

    while i < len(order):
        idx = order[i]
        rec = records[idx]
        _print_item(rec, i, len(order), show_hint=args.hint)

        try:
            raw = input("       > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if raw == "q":
            break
        if raw == "?":
            print(HELP_TEXT)
            continue
        if raw == "s":
            i += 1
            continue
        if raw == "b":
            i = max(0, i - 1)
            continue
        if raw == "d":
            args.hint = True
            continue

        cat = _resolve_category(raw)
        if cat is None:
            print(f"       [x] 认不出 {raw!r}。输入序号、完整类别名，或 ? 看帮助。")
            continue

        rec["gold_category"] = cat
        if not rec.get("labeled_by"):
            rec["labeled_by"] = args.labeler
        rec["reviewed"] = True
        changed += 1
        i += 1

    save_gold(path, records)

    remaining = sum(1 for r in records if not r.get("gold_category"))
    print()
    print(f"[OK] 本次标注 {changed} 条，已保存 → {path}")
    print(f"     还剩 {remaining} 条未标注")
    return 0


# ======================================================================
# validate
# ======================================================================
def cmd_validate(args: argparse.Namespace) -> int:
    path = Path(args.path)
    records = load_gold(path)
    if not records:
        print(f"[x] {path} 不存在或为空。")
        return 1

    problems: list[str] = []
    seen_ids: dict[str, int] = {}

    for lineno, r in enumerate(records, 1):
        rid = str(r.get("id", ""))
        if not rid:
            problems.append(f"第 {lineno} 行：缺 id")
        elif rid in seen_ids:
            problems.append(f"第 {lineno} 行：id 重复（与第 {seen_ids[rid]} 行相同）")
        else:
            seen_ids[rid] = lineno

        if not r.get("title"):
            problems.append(f"第 {lineno} 行：缺标题")

        cat = r.get("gold_category")
        if not cat:
            problems.append(f"第 {lineno} 行：还没标注 —— {str(r.get('title'))[:40]}")
        elif cat not in ALLOWED_CATEGORIES:
            # 这一条最关键：体系外的类别会让混淆矩阵直接抛异常，
            # 或者在报告里凭空多出一列
            problems.append(f"第 {lineno} 行：类别 {cat!r} 不在分类体系中")

        deadline = r.get("gold_deadline")
        if deadline and not _is_iso_date(deadline):
            problems.append(f"第 {lineno} 行：截止日期格式应为 YYYY-MM-DD，实际 {deadline!r}")

    if problems:
        print(f"[x] 发现 {len(problems)} 个问题：")
        for p in problems[:40]:
            print(f"    · {p}")
        if len(problems) > 40:
            print(f"    …… 另有 {len(problems) - 40} 条")
        return 1

    reviewed = sum(1 for r in records if r.get("reviewed"))
    print(f"[OK] {len(records)} 条全部合法。")
    print(f"     已复核 {reviewed} 条，未复核 {len(records) - reviewed} 条")
    if reviewed < len(records):
        print("     ⚠️ 未复核的标注在报告里会被标注出来 —— 答辩时说得清比藏起来好。")
    return 0


def _is_iso_date(value: str) -> bool:
    from datetime import date

    try:
        date.fromisoformat(str(value))
        return True
    except ValueError:
        return False


# ======================================================================
# stats
# ======================================================================
def cmd_stats(args: argparse.Namespace) -> int:
    path = Path(args.path)
    records = load_gold(path)
    if not records:
        print(f"[x] {path} 不存在或为空。")
        return 1

    labeled = [r for r in records if r.get("gold_category")]
    counts: dict[str, int] = {}
    for r in labeled:
        counts[r["gold_category"]] = counts.get(r["gold_category"], 0) + 1

    print("=" * 56)
    print(f"  标注集：{path.name}")
    print("=" * 56)
    print(f"  总条数    : {len(records)}")
    print(f"  已标注    : {len(labeled)}")
    print(f"  已复核    : {sum(1 for r in records if r.get('reviewed'))}")
    print()

    if labeled:
        n = len(labeled)
        print("  类别分布：")
        for cat in ALLOWED_CATEGORIES:
            c = counts.get(cat, 0)
            bar = "█" * int(c / n * 40) if n else ""
            flag = "  ← 没有样本" if c == 0 else ""
            print(f"    {cat:<4} {c:>4}  {c / n * 100:>5.1f}%  {bar}{flag}")
        print()

        # 均衡性提醒：类别极不平衡时准确率会被大类主导
        if counts:
            top = max(counts.values())
            if top / n > 0.5:
                print(f"  ⚠️ 最多的类别占 {top / n * 100:.0f}%，评估会偏向它。")
                print("     报告里必须同时给宏平均，否则准确率会虚高。")

    print()
    print("  下一步：python eval/evaluate.py")
    return 0


# ======================================================================
def main() -> int:
    ap = argparse.ArgumentParser(
        description="评估标注工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export", help="导出候选")
    p_exp.add_argument("--from", dest="source", choices=["fixture", "db"], default="fixture",
                       help="fixture=离线样本（默认，无需登录）；db=数据库")
    p_exp.add_argument("--out", default=str(DEFAULT_GOLD))
    p_exp.add_argument("--limit", type=int, default=0, help="从数据库最多取多少条")
    p_exp.add_argument("--sample", type=int, default=0, help="随机抽多少条（0=全部）")
    p_exp.add_argument("--seed", type=int, default=20261006, help="抽样随机种子，保证可复现")
    p_exp.add_argument("--force", action="store_true", help="覆盖已存在的文件")
    p_exp.set_defaults(func=cmd_export)

    p_rev = sub.add_parser("review", help="交互式标注")
    p_rev.add_argument("path", nargs="?", default=str(DEFAULT_GOLD))
    p_rev.add_argument("--all", action="store_true", help="重标已标注的条目")
    p_rev.add_argument("--hint", action="store_true", help="显示系统预测（会锚定判断）")
    p_rev.add_argument("--labeler", default="human", help="标注者标识，写进文件")
    p_rev.set_defaults(func=cmd_review)

    p_val = sub.add_parser("validate", help="校验标注文件")
    p_val.add_argument("path", nargs="?", default=str(DEFAULT_GOLD))
    p_val.set_defaults(func=cmd_validate)

    p_st = sub.add_parser("stats", help="类别分布")
    p_st.add_argument("path", nargs="?", default=str(DEFAULT_GOLD))
    p_st.set_defaults(func=cmd_stats)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
