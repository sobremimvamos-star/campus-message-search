"""把微信真库复制一份快照（含 -wal / -shm）。

为什么需要快照
-------------
微信在运行期间持续写库。直接对它加密的 `.db` 逐页解密时，可能正好撞上
写到一半的页 —— 表现为解密出来的 SQLite 报
`database disk image is malformed`，或者消息比实际少。

复制一份再查就稳定了：复制过程中即使微信又写了，我们也只读到同一时刻的
文件内容（`-wal` 一并复制，未落盘的帧才不会丢）。

代价：占一份磁盘空间（本机 `db_storage` 约 1.2GB）。所以做成**可选**，
默认关闭，由用户在设置里打开。
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Callable

# 只复制这些；`-shm` 也要，否则 SQLite 可能重建 WAL 索引时出错
_COPY_SUFFIXES = (".db", ".db-wal", ".db-shm", ".kvdb", ".kvdb-wal", ".kvdb-shm")

Log = Callable[[str], None]
Progress = Callable[[int, str], None]

# 1.2GB 量级下，块大小 4MB 足够让进度看起来是连续走的
_CHUNK = 4 * 1024 * 1024


def _iter_files(source: Path) -> list[tuple[Path, int]]:
    out: list[tuple[Path, int]] = []
    for dirpath, _dirnames, filenames in os.walk(source):
        for name in filenames:
            if not name.endswith(_COPY_SUFFIXES):
                continue
            path = Path(dirpath) / name
            try:
                size = path.stat().st_size
            except OSError:
                continue
            out.append((path, size))
    out.sort(key=lambda item: str(item[0]))
    return out


def build_snapshot(
    source_dir,
    dest_dir,
    *,
    log: Log | None = None,
    progress: Progress | None = None,
) -> dict:
    """把 `source_dir` 下的库文件复制到 `dest_dir`，返回元信息。

    Args:
        source_dir: 微信 `db_storage` 目录
        dest_dir: 快照根目录（会清空重建，避免残留旧页面）
        log: 逐条日志回调
        progress: `(百分比, 说明)` 回调，用于界面进度条
    """
    log = log or (lambda _m: None)
    progress = progress or (lambda _p, _m: None)

    source = Path(source_dir)
    dest = Path(dest_dir)
    if not source.is_dir():
        raise RuntimeError(f"微信数据目录不存在：{source}")

    files = _iter_files(source)
    if not files:
        raise RuntimeError(f"{source} 下没有可复制的库文件")
    total_bytes = sum(size for _p, size in files)

    # 重建：先删旧的，否则已删除的库会残留在快照里
    if dest.exists():
        log("[快照] 清理旧快照 ...")
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)

    log(f"[快照] 复制 {len(files)} 个文件，共 {total_bytes / 1048576:.0f}MB")
    copied_bytes = 0
    copied_files = 0
    for src, size in files:
        rel = src.relative_to(source)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(src, "rb") as fin, open(target, "wb") as fout:
                while True:
                    chunk = fin.read(_CHUNK)
                    if not chunk:
                        break
                    fout.write(chunk)
                    copied_bytes += len(chunk)
                    if total_bytes:
                        progress(int(copied_bytes * 100 / total_bytes), f"复制 {rel.name}")
        except OSError as e:
            # 单个文件复制失败不该让整个快照失败（可能是刚被删的临时库）
            log(f"[快照] 跳过 {rel}（{e}）")
            continue
        copied_files += 1

    meta = {
        "source": str(source),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "files": copied_files,
        "bytes": copied_bytes,
        "app_version_dir": _install_version_hint(),
    }
    (dest / "meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    progress(100, "完成")
    log(f"[快照] 完成：{copied_files} 个文件，{copied_bytes / 1048576:.0f}MB")
    return meta


def _install_version_hint() -> str:
    """把微信安装版本也记进快照元信息，排查"密钥对不上"时有用。"""
    try:
        from .keyscan import detect_weixin_version

        return detect_weixin_version()
    except Exception:  # noqa: BLE001 - 只是诊断信息
        return ""
