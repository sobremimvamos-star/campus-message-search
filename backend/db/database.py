"""数据库连接与初始化。

设计要点：
    · WAL 模式：后台同步（写）与界面查询（读）并发不阻塞
    · 连接按线程隔离：FastAPI 的同步依赖会跑在线程池里，
      而 sqlite3 连接不能跨线程共享
    · 建表用 IF NOT EXISTS，可重复执行
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..config import settings

SCHEMA_PATH = Path(__file__).parent / "schema.sql"

_local = threading.local()
_write_lock = threading.Lock()


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    """建立一个配置好的连接。"""
    path = db_path or settings.db_path
    conn = sqlite3.connect(
        str(path),
        timeout=15.0,
        # 允许在 SQL 里用 "column" 之外的方式访问列，便于 row["name"]
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")  # WAL 下兼顾安全与速度
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def get_connection() -> sqlite3.Connection:
    """取得当前线程的连接（惰性创建）。

    注意两点：
      1. sqlite3 连接不可跨线程共享，因此用 thread-local 保存。
      2. 若 settings.db_path 发生变化（测试里会切换到临时库），
         自动关闭旧连接并重连——否则测试之间会互相污染数据。
    """
    conn = getattr(_local, "conn", None)
    current_path = str(settings.db_path)

    if conn is not None and getattr(_local, "path", None) != current_path:
        conn.close()
        conn = None

    if conn is None:
        conn = _connect(settings.db_path)
        _local.conn = conn
        _local.path = current_path

    return conn


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """写事务。用进程内锁串行化写入，避免并发写冲突。

    SQLite 同一时刻只允许一个写事务；虽然 busy_timeout 会重试，
    但显式加锁能让行为更可预期（同步任务与 AI worker 会并发写）。
    """
    conn = get_connection()
    with _write_lock:
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def init_db(*, verbose: bool = False) -> None:
    """建库建表。幂等，可重复调用。"""
    conn = get_connection()
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(schema)
    conn.commit()

    if verbose:
        tables = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
        ]
        version = conn.execute(
            "SELECT MAX(version) AS v FROM schema_version"
        ).fetchone()["v"]
        print(f"[db] schema version = {version}")
        print(f"[db] tables: {', '.join(tables)}")


def seed_packaged_demo(seed_sql: Path) -> None:
    """Load fictional sample notices into an empty desktop database once."""
    with transaction() as conn:
        if conn.execute("SELECT 1 FROM notices LIMIT 1").fetchone():
            return
        if conn.execute("SELECT 1 FROM settings WHERE key = 'packaged_demo_seeded'").fetchone():
            return
        conn.execute(seed_sql.read_text(encoding="utf-8"))
        conn.execute("INSERT INTO settings(key, value) VALUES ('packaged_demo_seeded', '1')")


def reset_db() -> None:
    """删除数据库文件并重建。仅用于开发与测试。"""
    close_connection()
    for suffix in ("", "-wal", "-shm"):
        f = Path(str(settings.db_path) + suffix)
        if f.exists():
            f.unlink()
    init_db()


def close_connection() -> None:
    """关闭当前线程的连接。"""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None
        _local.path = None


def db_size_bytes() -> int:
    """数据库占用体积（含 WAL 文件），用于界面展示。"""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        f = Path(str(settings.db_path) + suffix)
        if f.exists():
            total += f.stat().st_size
    return total


def backup_sqlite_bytes() -> bytes:
    """使用 SQLite 在线热备份生成完整一致的 .db 快照字节。"""
    fd, tmp_name = tempfile.mkstemp(suffix=".db")
    import os
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        conn = get_connection()
        with _write_lock:
            dst = sqlite3.connect(str(tmp_path))
            try:
                conn.backup(dst)
            finally:
                dst.close()
        return tmp_path.read_bytes()
    finally:
        for s in ("", "-wal", "-shm"):
            p = Path(str(tmp_path) + s)
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass


def find_workspace_seed_db() -> Path | None:
    """在打包环境中定位并存的开发/工作区 data/campus.db（供首次无缝导入）。"""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir.parent / "data" / "campus.db")
        candidates.append(exe_dir / "data" / "campus.db")
    candidates.append(settings.project_root / "data" / "campus.db")

    active_resolved = settings.db_path.resolve()
    for cand in candidates:
        try:
            res = cand.resolve()
            if res != active_resolved and res.is_file() and res.stat().st_size > 4096:
                return res
        except OSError:
            continue
    return None


def merge_from_sqlite(src_path: Path, *, overwrite: bool = False) -> dict[str, Any]:
    """从另一个 SQLite 库文件无损合并或覆盖当前库。"""
    if not src_path.is_file():
        raise ValueError("导入文件不存在")
    head = src_path.read_bytes()[:16]
    if head != b"SQLite format 3\x00":
        raise ValueError("不是有效的 SQLite 数据库文件（.db）")

    src = sqlite3.connect(str(src_path))
    src.row_factory = sqlite3.Row
    try:
        tables = {
            r["name"]
            for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "notices" not in tables:
            raise ValueError("该数据库缺少 notices 表，无法识别")

        if overwrite:
            src.close()
            with _write_lock:
                close_connection()
                for suffix in ("", "-wal", "-shm"):
                    f = Path(str(settings.db_path) + suffix)
                    if f.exists():
                        f.unlink()
                import shutil
                shutil.copy2(src_path, settings.db_path)
            init_db()
            c = get_connection()
            return {
                "mode": "replace",
                "notices_imported": int(c.execute("SELECT COUNT(*) FROM notices").fetchone()[0]),
                "captures_imported": int(c.execute("SELECT COUNT(*) FROM captured_tasks").fetchone()[0]),
                "calendar_imported": int(c.execute("SELECT COUNT(*) FROM calendar_tasks").fetchone()[0]),
            }

        notice_rows = src.execute("SELECT * FROM notices").fetchall()
        capture_rows = src.execute("SELECT * FROM captured_tasks").fetchall() if "captured_tasks" in tables else []
        cal_rows = src.execute("SELECT * FROM calendar_tasks").fetchall() if "calendar_tasks" in tables else []
    finally:
        try:
            src.close()
        except Exception:
            pass

    notices_added = 0
    captures_added = 0
    calendar_added = 0

    with transaction() as conn:
        valid_sources = {
            int(r["id"])
            for r in conn.execute("SELECT id FROM sources").fetchall()
        }
        default_sid = min(valid_sources) if valid_sources else 1

        # 无损并入通知（按 fingerprint 去重，FTS 触发器会自动建索引）
        existing_fps = {
            r["fingerprint"] for r in conn.execute("SELECT fingerprint FROM notices").fetchall()
        }
        notice_cols = [
            "source_id", "fingerprint", "title", "url", "site_category",
            "department", "publish_date", "has_attachment", "content_html",
            "content_text", "content_fetched", "content_attempts", "attachments",
            "ai_category", "ai_summary", "ai_deadline", "ai_importance",
            "ai_target_audience", "ai_status", "ai_model", "ai_prompt_version",
            "ai_error", "user_status", "category_fixed",
        ]
        placeholders = ",".join("?" for _ in notice_cols)
        sql_notice = f"INSERT OR IGNORE INTO notices ({','.join(notice_cols)}) VALUES ({placeholders})"
        import hashlib
        for nr in notice_rows:
            d = dict(nr)
            fp = d.get("fingerprint") or hashlib.sha256(
                f"{d.get('url') or ''}|{d.get('title') or ''}".encode("utf-8")
            ).hexdigest()[:32]
            if fp in existing_fps:
                continue
            sid = int(d.get("source_id") or default_sid)
            if sid not in valid_sources:
                sid = default_sid
            d["source_id"] = sid
            d["fingerprint"] = fp
            d["has_attachment"] = int(d.get("has_attachment") or 0)
            d["content_fetched"] = int(d.get("content_fetched") or 0)
            d["content_attempts"] = int(d.get("content_attempts") or 0)
            d["ai_status"] = d.get("ai_status") or "pending"
            d["user_status"] = d.get("user_status") or "unread"
            d["category_fixed"] = int(d.get("category_fixed") or 0)
            cur = conn.execute(sql_notice, [d.get(k) for k in notice_cols])
            if cur.rowcount > 0:
                notices_added += 1
                existing_fps.add(fp)

        # 并入待分配捕获任务
        existing_caps = {
            (r["title"], r["content_hash"] or "")
            for r in conn.execute("SELECT title, content_hash FROM captured_tasks").fetchall()
        }
        cap_cols = [
            "title", "content", "source_type", "source_label",
            "deadline", "due_time", "suggested_category",
            "image_paths", "content_hash", "batch_id", "status", "merged_from",
        ]
        sql_cap = f"INSERT INTO captured_tasks ({','.join(cap_cols)}) VALUES ({','.join('?' for _ in cap_cols)})"
        for cr in capture_rows:
            d = dict(cr)
            c_hash = d.get("content_hash") or ""
            key = (d.get("title") or "", c_hash)
            if key in existing_caps:
                continue
            d["content"] = d.get("content") or ""
            d["source_type"] = d.get("source_type") or "clipboard_text"
            d["source_label"] = d.get("source_label") or "剪贴板文本"
            d["due_time"] = d.get("due_time") or ""
            d["suggested_category"] = d.get("suggested_category") or "其他"
            d["image_paths"] = d.get("image_paths") or "[]"
            d["content_hash"] = c_hash
            d["batch_id"] = d.get("batch_id") or ""
            d["status"] = d.get("status") or "pending"
            d["merged_from"] = d.get("merged_from") or "[]"
            conn.execute(sql_cap, [d.get(k) for k in cap_cols])
            captures_added += 1
            existing_caps.add(key)

        # 并入日历日程任务
        existing_cals = {
            (r["task_date"], r["title"])
            for r in conn.execute("SELECT task_date, title FROM calendar_tasks").fetchall()
        }
        cal_cols = [
            "title", "description", "task_date", "due_time", "category",
            "priority", "status", "source_type", "image_paths",
        ]
        sql_cal = f"INSERT INTO calendar_tasks ({','.join(cal_cols)}) VALUES ({','.join('?' for _ in cal_cols)})"
        for lr in cal_rows:
            d = dict(lr)
            key = (d.get("task_date") or "", d.get("title") or "")
            if key in existing_cals:
                continue
            d["description"] = d.get("description") or ""
            d["due_time"] = d.get("due_time") or ""
            d["category"] = d.get("category") or "个人"
            d["priority"] = d.get("priority") or "normal"
            d["status"] = d.get("status") or "todo"
            d["source_type"] = d.get("source_type") or "manual"
            d["image_paths"] = d.get("image_paths") or "[]"
            conn.execute(sql_cal, [d.get(k) for k in cal_cols])
            calendar_added += 1
            existing_cals.add(key)

    return {
        "mode": "merge",
        "notices_imported": notices_added,
        "captures_imported": captures_added,
        "calendar_imported": calendar_added,
    }


if __name__ == "__main__":
    settings.ensure_dirs()
    init_db(verbose=True)
    print(f"[db] 位置: {settings.db_path}")
