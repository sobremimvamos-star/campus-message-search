"""导出脚本测试：去重、增量、产物结构。

`scripts/` 不是包，所以用 importlib 按文件路径加载模块。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def exporter(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "wechat_export_chat", ROOT / "scripts" / "wechat_export_chat.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "EXPORT_ROOT", tmp_path / "exports")
    return module


def _rows(texts: list[str], sender: str = "同学A") -> list[dict]:
    return [
        {"time": "2026-12-14 18:07", "sender": sender, "content": t, "raw": "x"}
        for t in texts
    ]


def test_export_writes_three_files_and_strips_raw(exporter):
    out = exporter.write_outputs(
        "示例班群", _rows(["a", "b"]), username="12345678901@chatroom", since="", until=""
    )

    jsonl = out / "messages.jsonl"
    assert jsonl.exists()
    lines = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert set(lines[0]) == {"time", "sender", "content"}  # raw 不该落盘
    assert (out / "chat.md").exists()
    assert (out / "manifest.json").exists()


def test_export_is_incremental_and_deduped(exporter):
    first = exporter.write_outputs(
        "群A", _rows(["a", "b"]), username="gid", since="", until=""
    )
    manifest = json.loads((first / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["messages"] == 2
    assert manifest["added_this_run"] == 2

    # 同一批再导一次：不应翻倍，added 应为 0
    second = exporter.write_outputs("群A", _rows(["a", "b"]), username="gid", since="", until="")
    manifest2 = json.loads((second / "manifest.json").read_text(encoding="utf-8"))
    assert manifest2["messages"] == 2
    assert manifest2["added_this_run"] == 0

    # 新增一条：只多 1
    exporter.write_outputs("群A", _rows(["c"]), username="gid", since="", until="")
    manifest3 = json.loads((second / "manifest.json").read_text(encoding="utf-8"))
    assert manifest3["messages"] == 3
    assert manifest3["added_this_run"] == 1


def test_export_sorts_by_time(exporter):
    rows = [
        {"time": "2026-12-14 18:07", "sender": "b", "content": "later"},
        {"time": "2025-09-09 10:29", "sender": "a", "content": "earlier"},
    ]
    out = exporter.write_outputs("群B", rows, username="gid", since="", until="")
    lines = (out / "messages.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["content"] == "earlier"


def test_safe_name_strips_separators(exporter):
    assert exporter.safe_name('a/b:c d') == "a_b_c_d"
    assert exporter.safe_name("示例班群") == "示例班群"
