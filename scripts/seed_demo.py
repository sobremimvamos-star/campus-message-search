#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""开发用：把真实抓取的样本数据灌入数据库。

用途：在没有登录、拿不到实时数据的情况下，让界面/接口有真实内容可看。

数据来源：probe_output/ 下 2026-10-01 从深技大公文通抓取的 20 条通知。
**这不是伪造数据** —— 标题、发布单位、日期、栏目都来自真实页面，
只有 AI 摘要与截止时间是示例值（大模型尚未接入），且会被显式标记。

用法：
    python scripts/seed_demo.py            # 灌入样本
    python scripts/seed_demo.py --clear    # 清空通知后重灌
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.collector.types import RawNotice  # noqa: E402
from backend.config import settings  # noqa: E402
from backend.db import database  # noqa: E402
from backend.repository.notice_repo import notice_repo  # noqa: E402
from backend.repository.source_repo import HealthStatus, source_repo  # noqa: E402

FIXTURE = PROJECT_ROOT / "probe_output" / "parsed_20261001_135558.json"
BASE_URL = "https://nbw.sztu.edu.cn/"

# 示例 AI 结果：真实抓取时还没有接入大模型，
# 这里根据标题手工给出合理的分类/摘要/截止时间，让界面效果完整。
# 界面上会标注"示例"，答辩时须说明。
DEMO_AI: list[tuple[str, str | None, str, int]] = [
    ("科研", None, "征集「十五五」智慧水网重点专项 2026 年度项目申报指南意见。", 1),
    ("科研", None, "征集「创新药品与医疗器械监管科学」重点专项申报指南意见。", 1),
    ("科研", None, "汇总国家自然科学基金近期申报信息，9 月 30 日有更新。", 0),
    ("行政", None, "选派干部对口帮扶连平、陆河，符合条件的教职工可报名。", 1),
    ("奖学金", "+4", "健康与环境工程学院国家奖学金拟推荐人选公示，公示期内可反馈。", 1),
    ("教务", None, "2026 届研究生学位论文送审及评阅工作安排提示。", 1),
    ("活动", "+19", "征集高校廉洁教育系列活动作品，面向全校师生。", 1),
    ("教务", "+14", "2027 寒假西澳大学访学项目报名，含批判性思维与学术技能训练。", 1),
    ("行政", None, "2026 年下半年教师参加国际学术会议资助申请。", 0),
    ("奖学金", None, "集成电路与光电芯片学院国家奖学金拟推荐人选公示。", 1),
    ("奖学金", None, "工程物理学院国家奖学金初评结果公示。", 0),
    ("行政", None, "2026 年 10 月主题党日活动安排提示。", 0),
    ("行政", None, "领军教授聘期考核通知（202609 批次）。", 1),
    ("行政", None, "2026 年 10 月基层党建工作重点任务指引。", 0),
    ("奖学金", None, "新材料与新能源学院国家奖学金初评结果公示。", 1),
    ("行政", None, "假期防诈骗提醒，注意人身财产安全。", 1),
    ("活动", None, "我校定向越野队在全国定向锦标赛中取得优异成绩。", 0),
    ("行政", "+11", "转发「鹏城卓越工程师」评选推荐工作通知。", 1),
    ("竞赛", "+11", "遴选广东高校共青团主题团课说课比赛项目。", 1),
    ("教务", "+9", "公布本科生学业预警结果，请相关同学关注。", 1),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clear", action="store_true", help="先清空通知再灌入")
    args = ap.parse_args()

    if not FIXTURE.exists():
        print(f"[x] 找不到样本文件: {FIXTURE}")
        print("    请先运行 probe_sztu.py 抓取，或确认 probe_output/ 目录存在。")
        return 1

    settings.ensure_dirs()
    database.init_db()

    from backend.db.database import get_connection, transaction

    if args.clear:
        with transaction() as conn:
            conn.execute("DELETE FROM notices")
        print("[db] 已清空通知表")

    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    notices = [
        RawNotice(
            title=r["title"],
            url=BASE_URL + r["url"],
            site_category=r["category"],
            department=r["department"],
            publish_date=date.fromisoformat(r["date"]),
            has_attachment=r["has_attachment"],
        )
        for r in raw
    ]

    inserted, skipped = notice_repo.insert_many(source_id=1, notices=notices)
    print(f"[db] 新增 {inserted} 条，跳过重复 {skipped} 条")

    # 写入示例 AI 结果
    rows = get_connection().execute(
        "SELECT id FROM notices WHERE ai_status = 'pending' ORDER BY id"
    ).fetchall()

    today = date.today()
    applied = 0
    for row, (cat, delta, summary, unread) in zip(rows, DEMO_AI):
        deadline = today + timedelta(days=int(delta.lstrip("+"))) if delta else None
        notice_repo.save_ai_result(
            row["id"],
            category=cat,
            summary=summary,
            deadline=deadline,
            importance=3,
            target_audience="全校师生",
            model="demo-sample",
            prompt_version="demo",
        )
        if not unread:
            notice_repo.set_user_status(row["id"], "read")
        applied += 1

    print(f"[ai] 写入示例分析结果 {applied} 条（model=demo-sample）")

    # 让源健康看板显示为正常
    source_repo.set_health(1, HealthStatus.HEALTHY, "示例数据已就绪")
    source_repo.record_sync_start(1)

    s = notice_repo.stats()
    print()
    print("=" * 52)
    print(f"  通知总数 : {s['total']}")
    print(f"  未读     : {s['unread']}")
    print(f"  已分析   : {s['ai_done']}")
    print(f"  7 天内截止: {s['due_soon']}")
    print(f"  数据库   : {settings.db_path}")
    print("=" * 52)
    print()
    print("  下一步： python run_backend.py")
    print("  然后访问 http://127.0.0.1:8000/docs 试接口")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
