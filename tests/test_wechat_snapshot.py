"""快照与编排层测试。

这两个模块都不碰真实微信：用临时目录 + monkeypatch 替换掉
"扫内存取密钥"和"调 wechat-cli"，验证副作用都落在该落的文件上。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.services.wechat import snapshot as snapshot_mod
from backend.services.wechat import state as wechat_state


# ======================================================================
# 快照
# ======================================================================
def _fake_db_tree(root: Path) -> None:
    (root / "message").mkdir(parents=True)
    (root / "contact").mkdir()
    (root / "message" / "message_0.db").write_bytes(b"x" * 100)
    (root / "message" / "message_0.db-wal").write_bytes(b"w" * 20)
    (root / "message" / "message_0.db-shm").write_bytes(b"s" * 10)
    (root / "contact" / "contact.db").write_bytes(b"c" * 50)
    # 非库文件不该被复制
    (root / "contact" / "notes.txt").write_text("skip me", encoding="utf-8")


def test_build_snapshot_copies_only_db_files(tmp_path):
    src = tmp_path / "live"
    dst = tmp_path / "snap"
    _fake_db_tree(src)

    seen: list[int] = []
    meta = snapshot_mod.build_snapshot(
        src, dst, progress=lambda pct, _msg: seen.append(pct)
    )

    assert (dst / "message" / "message_0.db").read_bytes() == b"x" * 100
    assert (dst / "message" / "message_0.db-wal").exists()
    assert (dst / "message" / "message_0.db-shm").exists()
    assert (dst / "contact" / "contact.db").exists()
    assert not (dst / "contact" / "notes.txt").exists()

    assert meta["files"] == 4
    assert meta["bytes"] == 180
    assert (dst / "meta.json").exists()
    assert seen and seen[-1] == 100


def test_build_snapshot_rebuilds_stale_dir(tmp_path):
    """旧快照里已删除的库不能残留，否则会读到过时数据。"""
    src = tmp_path / "live"
    dst = tmp_path / "snap"
    _fake_db_tree(src)
    dst.mkdir()
    (dst / "obsolete.db").write_bytes(b"old")

    snapshot_mod.build_snapshot(src, dst)

    assert not (dst / "obsolete.db").exists()
    assert (dst / "meta.json").exists()


def test_build_snapshot_rejects_empty_source(tmp_path):
    src = tmp_path / "live"
    src.mkdir()
    with pytest.raises(RuntimeError):
        snapshot_mod.build_snapshot(src, tmp_path / "snap")


# ======================================================================
# 状态解析
# ======================================================================
def test_effective_db_dir_prefers_snapshot(monkeypatch, tmp_path):
    live = tmp_path / "live"
    snap = tmp_path / "snap"
    live.mkdir()
    snap.mkdir()
    (snap / "meta.json").write_text(json.dumps({"files": 1}), encoding="utf-8")

    monkeypatch.setattr(wechat_state, "live_db_dir", lambda: str(live))
    monkeypatch.setattr(wechat_state, "snapshot_dir", lambda: snap)
    monkeypatch.setattr(wechat_state, "use_snapshot", lambda: True)
    assert wechat_state.effective_db_dir() == str(snap)

    monkeypatch.setattr(wechat_state, "use_snapshot", lambda: False)
    assert wechat_state.effective_db_dir() == str(live)


def test_effective_db_dir_falls_back_when_snapshot_missing(monkeypatch, tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setattr(wechat_state, "live_db_dir", lambda: str(live))
    monkeypatch.setattr(wechat_state, "snapshot_dir", lambda: tmp_path / "gone")
    monkeypatch.setattr(wechat_state, "use_snapshot", lambda: True)
    assert wechat_state.effective_db_dir() == str(live)


def test_remove_snapshot(tmp_path, monkeypatch):
    snap = tmp_path / "snap"
    (snap / "message").mkdir(parents=True)
    (snap / "message" / "a.db").write_bytes(b"1")
    (snap / "meta.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(wechat_state, "snapshot_dir", lambda: snap)

    wechat_state.remove_snapshot()
    assert not snap.exists()


# ======================================================================
# 编排层：初始化 / 快照
# ======================================================================
@pytest.fixture
def wechat_paths(monkeypatch, tmp_path, temp_db):
    """把微信状态目录整体搬到临时目录，并让 settings 跟着走。"""
    from backend.config import settings

    state_dir = tmp_path / "wechat"
    state_dir.mkdir()
    monkeypatch.setattr(settings, "wechat_state_dir", state_dir)
    monkeypatch.setattr(settings, "wechat_config_path", state_dir / "config.json")
    monkeypatch.setattr(settings, "wechat_keys_path", state_dir / "all_keys.json")
    return state_dir


def test_run_init_writes_keys_and_enables(monkeypatch, tmp_path, wechat_paths):
    from backend.services.wechat import keyscan, manager
    from backend.repository.settings_repo import settings_repo

    live = tmp_path / "live"
    live.mkdir()
    (live / "contact.db").write_bytes(b"c" * 16)

    monkeypatch.setattr(
        keyscan, "extract_keys",
        lambda db_dir, log=print: {"contact.db": {"enc_key": "ab" * 32, "salt": "cd" * 8, "size_mb": 0.0}},
    )
    monkeypatch.setattr(manager, "run_cli", lambda args: [{"chat": "测试群", "time": "12-15 01:00"}])

    job = manager.Job(id="t", kind="init")
    manager.wechat_manager._run_init(job, str(live))

    assert json.loads((wechat_paths / "config.json").read_text(encoding="utf-8"))["db_dir"] == str(live)
    assert (wechat_paths / "all_keys.json").exists()
    cli_cfg = json.loads((wechat_paths / "cli_config.json").read_text(encoding="utf-8"))
    assert cli_cfg["db_dir"] == str(live)
    assert settings_repo.get("wechat_enabled") == "1"
    assert any("自检通过" in line for line in job.log)


def test_run_snapshot_switches_to_snapshot(monkeypatch, tmp_path, wechat_paths):
    from backend.services.wechat import manager

    live = tmp_path / "live"
    live.mkdir()
    (live / "session.db").write_bytes(b"s" * 32)
    (wechat_paths / "config.json").write_text(
        json.dumps({"db_dir": str(live)}), encoding="utf-8"
    )

    monkeypatch.setattr(manager, "run_cli", lambda args: [{"chat": "测试"}])

    job = manager.Job(id="t", kind="snapshot")
    manager.wechat_manager._run_snapshot(job)

    snap = wechat_paths / "snapshot"
    assert (snap / "session.db").exists()
    assert json.loads((wechat_paths / "cli_config.json").read_text(encoding="utf-8"))["db_dir"] == str(snap)
    assert any("快照自检通过" in line for line in job.log)
