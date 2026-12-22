"""标注工具的测试。

标注集是评估的地基 —— 标注工具出问题，整份报告的结论就不可信。
所以这里重点测**校验与解析**，那两处出错的后果最严重：

    · validate 放过体系外的类别 → 混淆矩阵会凭空多一列
    · 类别解析把输入认错      → 标准答案被悄悄改掉，而且改错了没人发现

不测交互式的 `review`（要模拟 stdin，收益低），
但把里面用到的解析函数单独拎出来测。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

import pytest

from backend.ai.schema import ALLOWED_CATEGORIES
from eval.label_tool import (
    _id_from_url,
    _is_iso_date,
    _resolve_category,
    candidates_from_db,
    candidates_from_fixture,
    load_gold,
    save_gold,
)


# ======================================================================
# 读写
# ======================================================================
def test_db_candidates_exclude_demo_predictions(seeded_db):
    from backend.db.database import get_connection

    get_connection().execute(
        "UPDATE notices SET ai_model = 'demo-sample' WHERE id = 1"
    )

    candidates = candidates_from_db()

    assert len(candidates) == 19
    assert all(item["id"] != "1" for item in candidates)


class TestGoldIO:
    def test_roundtrip(self, tmp_path):
        path = tmp_path / "gold.jsonl"
        records = [
            {"id": "1", "title": "通知一", "gold_category": "教务"},
            {"id": "2", "title": "通知二", "gold_category": "科研"},
        ]
        save_gold(path, records)
        assert load_gold(path) == records

    def test_written_as_utf8_not_escaped(self, tmp_path):
        """中文直接写进去，不转成 \\uXXXX。

        标注文件是要给人看、给别的工具读的，
        满屏转义序列既没法 review 也没法 diff。
        """
        path = tmp_path / "gold.jsonl"
        save_gold(path, [{"id": "1", "title": "关于奖学金的通知"}])

        raw = path.read_text(encoding="utf-8")
        assert "关于奖学金的通知" in raw
        assert "\\u" not in raw

    def test_missing_file_returns_empty(self, tmp_path):
        assert load_gold(tmp_path / "nope.jsonl") == []

    def test_blank_lines_and_comments_are_skipped(self, tmp_path):
        path = tmp_path / "gold.jsonl"
        path.write_text(
            '// 这是注释\n'
            "\n"
            '{"id": "1", "title": "通知", "gold_category": "教务"}\n'
            "   \n",
            encoding="utf-8",
        )
        assert len(load_gold(path)) == 1

    def test_broken_json_reports_line_number(self, tmp_path):
        """解析失败要指出行号 —— 标注文件有几百行时这是唯一能定位的线索。"""
        path = tmp_path / "gold.jsonl"
        path.write_text(
            '{"id": "1", "title": "好的"}\n'
            '{"id": "2", 坏掉了}\n',
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match=":2"):
            load_gold(path)


# ======================================================================
# 类别解析 —— 标准答案的入口，认错就全错
# ======================================================================
class TestResolveCategory:
    def test_by_index(self):
        for i, cat in enumerate(ALLOWED_CATEGORIES, 1):
            assert _resolve_category(str(i)) == cat

    def test_index_out_of_range(self):
        assert _resolve_category("0") is None
        assert _resolve_category("99") is None

    def test_by_full_name(self):
        for cat in ALLOWED_CATEGORIES:
            assert _resolve_category(cat) == cat

    def test_by_unique_prefix(self):
        assert _resolve_category("奖") == "奖学金"
        assert _resolve_category("竞") == "竞赛"
        assert _resolve_category("讲") == "讲座"

    def test_category_set_has_no_ambiguous_prefixes(self):
        """前缀匹配之所以安全，是因为**没有两个类别共享前缀**。

        这是一条关于分类体系的不变量，不是关于函数的。放在这里是因为：
        将来有人往 ALLOWED_CATEGORIES 里加了一个与已有类别同前缀的名字
        （比如加一个"教科"），前缀匹配就会开始猜错 ——
        而猜错的后果是标准答案被悄悄改掉，不会报任何错。
        这条测试会在那一刻失败，提醒去改 _resolve_category。
        """
        prefixes: dict[str, list[str]] = {}
        for cat in ALLOWED_CATEGORIES:
            for n in range(1, len(cat) + 1):
                prefixes.setdefault(cat[:n], []).append(cat)

        ambiguous = {p: cats for p, cats in prefixes.items() if len(cats) > 1}
        assert not ambiguous, (
            f"分类体系里出现了共享前缀 {ambiguous}，"
            "前缀匹配会变得不可靠，需要改 _resolve_category 的解析策略"
        )

    def test_unknown_returns_none(self):
        assert _resolve_category("体育") is None
        assert _resolve_category("不存在的前缀") is None

    def test_whitespace_is_stripped(self):
        assert _resolve_category("  教务  ") == "教务"


# ======================================================================
# 候选来源
# ======================================================================
class TestCandidates:
    def test_fixture_gives_20_real_notices(self):
        items = candidates_from_fixture()
        assert len(items) == 20
        for it in items:
            assert it["title"]
            assert it["id"]
            assert it["publish_date"]

    def test_ids_are_stable_and_readable(self):
        """id 从 URL 里取编号，比自增主键稳定（清库重灌也不变），也比哈希好读。"""
        items = candidates_from_fixture()
        assert "52416" in {it["id"] for it in items}

    def test_id_from_url(self):
        assert _id_from_url("https://nbw.sztu.edu.cn/info/1019/52416.htm") == "52416"

    def test_id_is_stable_across_processes(self):
        """⚠️ id 必须跨进程稳定，否则标注文件在两次运行之间就对不上了。

        Python 对字符串的内置 `hash()` 每进程随机（PYTHONHASHSEED），
        所以这里刻意不用它，改用 sha1。这条测试锁住这一点：
        换个进程（子进程）算出来的 id 必须一样。
        """
        import subprocess

        url = "https://nbw.sztu.edu.cn/list.jsp?wbtreeid=1029"
        code = (
            "import sys; sys.path.insert(0, '.');"
            "from eval.label_tool import _id_from_url;"
            f"print(_id_from_url({url!r}))"
        )
        # 两次都强制开启随机哈希，模拟两次独立运行
        outs = [
            subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True, text=True, encoding="utf-8",
                cwd=str(Path(__file__).resolve().parent.parent),
                env={**os.environ, "PYTHONHASHSEED": "random"},
            ).stdout.strip()
            for _ in range(2)
        ]
        assert outs[0] == outs[1], f"id 不稳定：{outs}"
        assert outs[0] == _id_from_url(url)

    def test_non_article_urls_get_distinct_ids(self):
        """非文章链接不能都退化成同一个 id。

        `Path(".../list.jsp?wbtreeid=1029").stem` 是 "list"，
        所有列表页都会得到同一个 "list" —— 那会让 validate 误报重复，
        更糟的是可能把两条不同的通知当成一条。
        """
        a = _id_from_url("https://nbw.sztu.edu.cn/list.jsp?wbtreeid=1029")
        b = _id_from_url("https://nbw.sztu.edu.cn/list.jsp?wbtreeid=1018")

        assert a != b
        assert a != "list"
        assert a.startswith("u")

    def test_empty_url_does_not_crash(self):
        assert _id_from_url("").startswith("u")

    def test_database_dates_are_exported_as_iso_strings(self, monkeypatch):
        from backend.config import settings
        from backend.db import database
        from backend.repository.notice_repo import notice_repo
        from eval.label_tool import candidates_from_db

        monkeypatch.setattr(settings, "ensure_dirs", lambda: None)
        monkeypatch.setattr(database, "init_db", lambda: None)
        monkeypatch.setattr(
            notice_repo,
            "list",
            lambda query: ([{
                "id": 1,
                "title": "Test notice",
                "publish_date": date(2026, 11, 17),
                "url": "https://example.com/info/1.htm",
            }], 1),
        )

        records = candidates_from_db()

        assert records[0]["publish_date"] == "2026-11-17"
        json.dumps(records, ensure_ascii=False)


# ======================================================================
# 日期校验
# ======================================================================
class TestIsoDate:
    def test_valid(self):
        assert _is_iso_date("2026-10-09")

    def test_invalid(self):
        assert not _is_iso_date("2026/10/09")
        assert not _is_iso_date("2026-13-45")
        assert not _is_iso_date("下周三")
        assert not _is_iso_date("")


# ======================================================================
# 端到端：导出 → 校验 的衔接
# ======================================================================
class TestExportValidateFlow:
    def test_review_marks_human_label_as_reviewed(self, tmp_path, monkeypatch):
        from eval.label_tool import cmd_review
        import argparse

        path = tmp_path / "gold.jsonl"
        save_gold(path, [{
            "id": "1", "title": "通知", "gold_category": "",
            "reviewed": False, "labeled_by": "",
        }])
        monkeypatch.setattr("builtins.input", lambda _: "2")

        rc = cmd_review(argparse.Namespace(
            path=str(path), all=False, hint=False, labeler="tester",
        ))

        assert rc == 0
        record = load_gold(path)[0]
        assert record["gold_category"] == ALLOWED_CATEGORIES[1]
        assert record["reviewed"] is True
        assert record["labeled_by"] == "tester"

    def test_exported_file_passes_validation_after_labeling(self, tmp_path, capsys):
        """导出的候选标完之后，必须能通过校验 —— 两个子命令的约定要一致。"""
        from eval.label_tool import cmd_export, cmd_validate
        import argparse

        path = tmp_path / "gold.jsonl"
        rc = cmd_export(
            argparse.Namespace(
                source="fixture", out=str(path), limit=0,
                sample=0, seed=1, force=True,
            )
        )
        assert rc == 0

        # 未标注时校验应该失败（并逐条列出）
        rc = cmd_validate(argparse.Namespace(path=str(path)))
        assert rc == 1
        out = capsys.readouterr().out
        assert "还没标注" in out

        # 全部标注后通过
        records = load_gold(path)
        for i, r in enumerate(records):
            r["gold_category"] = ALLOWED_CATEGORIES[i % len(ALLOWED_CATEGORIES)]
        save_gold(path, records)

        rc = cmd_validate(argparse.Namespace(path=str(path)))
        assert rc == 0
        assert "全部合法" in capsys.readouterr().out

    def test_validation_catches_out_of_taxonomy_category(self, tmp_path, capsys):
        """⚠️ 最关键的一条：体系外的类别必须被挡住。

        放过去的话，混淆矩阵会因为未知标签直接抛异常，
        或者（如果用了宽松的取值）在报告里凭空多出一列，
        而准确率被悄悄算错。
        """
        from eval.label_tool import cmd_validate
        import argparse

        path = tmp_path / "gold.jsonl"
        save_gold(path, [
            {"id": "1", "title": "通知", "gold_category": "体育"},
        ])

        rc = cmd_validate(argparse.Namespace(path=str(path)))
        assert rc == 1
        assert "不在分类体系中" in capsys.readouterr().out

    def test_validation_catches_duplicate_ids(self, tmp_path, capsys):
        from eval.label_tool import cmd_validate
        import argparse

        path = tmp_path / "gold.jsonl"
        save_gold(path, [
            {"id": "1", "title": "甲", "gold_category": "教务"},
            {"id": "1", "title": "乙", "gold_category": "科研"},
        ])

        rc = cmd_validate(argparse.Namespace(path=str(path)))
        assert rc == 1
        assert "id 重复" in capsys.readouterr().out

    def test_validation_catches_bad_deadline(self, tmp_path, capsys):
        from eval.label_tool import cmd_validate
        import argparse

        path = tmp_path / "gold.jsonl"
        save_gold(path, [
            {"id": "1", "title": "甲", "gold_category": "教务",
             "gold_deadline": "2026/10/09"},
        ])

        rc = cmd_validate(argparse.Namespace(path=str(path)))
        assert rc == 1
        assert "YYYY-MM-DD" in capsys.readouterr().out

    def test_export_refuses_to_overwrite_without_force(self, tmp_path, capsys):
        """手一抖冲掉辛苦标好的文件，是最容易发生也最痛的失误。"""
        from eval.label_tool import cmd_export
        import argparse

        path = tmp_path / "gold.jsonl"
        path.write_text('{"id": "1", "title": "辛苦标好的"}\n', encoding="utf-8")

        rc = cmd_export(argparse.Namespace(
            source="fixture", out=str(path), limit=0, sample=0, seed=1, force=False,
        ))
        assert rc == 1
        assert "--force" in capsys.readouterr().out

        # 原文件必须原封不动
        assert "辛苦标好的" in path.read_text(encoding="utf-8")


# ======================================================================
# 抽样可复现性
# ======================================================================
class TestSampling:
    def test_same_seed_gives_same_sample(self, tmp_path):
        """评估结果要能复现，抽样就不能每次不一样。"""
        from eval.label_tool import cmd_export
        import argparse

        ids = []
        for seed in (7, 7, 8):
            path = tmp_path / f"gold_{seed}_{len(ids)}.jsonl"
            cmd_export(argparse.Namespace(
                source="fixture", out=str(path), limit=0,
                sample=8, seed=seed, force=True,
            ))
            ids.append([r["id"] for r in load_gold(path)])

        assert ids[0] == ids[1], "同一种子必须给出同一批样本"
        assert ids[0] != ids[2], "不同种子应该给出不同样本"
