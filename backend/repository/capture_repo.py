"""待分配任务池数据访问层。

对应托盘“信息截取”开启后从剪贴板 / 截图 OCR / 手动输入拆解出的任务：
    pending   -> 等待用户分配到日历或合并、撤回
    retracted -> 截错/误触发已撤回（支持短暂恢复）
    merged    -> 已被用户拼成了一条新任务
    assigned  -> 已分配到日历（及可选同步到收件箱）
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..db.database import get_connection, transaction


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for key in ("image_paths", "merged_from"):
        raw = d.get(key)
        if isinstance(raw, str):
            try:
                d[key] = json.loads(raw)
            except ValueError:
                d[key] = []
        elif raw is None:
            d[key] = []
    return d


class CaptureRepository:
    """captured_tasks 表的 CRUD。"""

    def create(
        self,
        *,
        title: str,
        content: str = "",
        source_type: str = "clipboard_text",
        source_label: str = "剪贴板文本",
        deadline: str | None = None,
        due_time: str = "",
        suggested_category: str = "其他",
        image_paths: list[str] | None = None,
        content_hash: str = "",
        batch_id: str = "",
        merged_from: list[int] | None = None,
    ) -> dict[str, Any]:
        imgs = json.dumps(image_paths or [], ensure_ascii=False)
        merged = json.dumps(merged_from or [], ensure_ascii=False)
        with transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO captured_tasks (
                    title, content, source_type, source_label,
                    deadline, due_time, suggested_category,
                    image_paths, content_hash, batch_id, merged_from
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title.strip()[:200],
                    content.strip(),
                    source_type,
                    source_label,
                    deadline or None,
                    due_time or "",
                    suggested_category or "其他",
                    imgs,
                    content_hash,
                    batch_id,
                    merged,
                ),
            )
            new_id = cur.lastrowid
        return self.get(int(new_id))  # type: ignore[return-value]

    def get(self, capture_id: int) -> dict[str, Any] | None:
        row = get_connection().execute(
            "SELECT * FROM captured_tasks WHERE id = ?",
            (int(capture_id),),
        ).fetchone()
        return _row_to_dict(row) if row else None

    def list(self, *, status: str = "pending", limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 300))
        conn = get_connection()
        if status == "all":
            rows = conn.execute(
                "SELECT * FROM captured_tasks ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM captured_tasks WHERE status = ? ORDER BY created_at DESC, id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def count_pending(self) -> int:
        row = get_connection().execute(
            "SELECT COUNT(*) AS c FROM captured_tasks WHERE status = 'pending'"
        ).fetchone()
        return int(row["c"]) if row else 0

    def has_hash(self, content_hash: str) -> bool:
        """检查相同内容哈希是否已在待分配池或已入日历中（跨时间持久去重）。"""
        if not content_hash:
            return False
        row = get_connection().execute(
            """
            SELECT 1 FROM captured_tasks
            WHERE content_hash = ?
              AND status IN ('pending', 'assigned')
            LIMIT 1
            """,
            (content_hash,),
        ).fetchone()
        return row is not None

    def has_recent_hash(self, content_hash: str, *, within_seconds: int = 120) -> bool:
        if not content_hash:
            return False
        row = get_connection().execute(
            """
            SELECT 1 FROM captured_tasks
            WHERE content_hash = ?
              AND status IN ('pending', 'assigned')
              AND created_at >= datetime('now', ?)
            LIMIT 1
            """,
            (content_hash, f"-{int(within_seconds)} seconds"),
        ).fetchone()
        return row is not None

    def update(self, capture_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title",
            "content",
            "deadline",
            "due_time",
            "suggested_category",
            "status",
            "assigned_calendar_id",
            "assigned_notice_id",
        }
        updates: list[str] = []
        values: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            updates.append(f"{k} = ?")
            values.append(v)
        if not updates:
            return self.get(capture_id)
        updates.append("updated_at = CURRENT_TIMESTAMP")
        values.append(int(capture_id))
        with transaction() as conn:
            conn.execute(
                f"UPDATE captured_tasks SET {', '.join(updates)} WHERE id = ?",
                values,
            )
        return self.get(capture_id)

    def set_status_bulk(self, capture_ids: list[int], status: str) -> int:
        if not capture_ids:
            return 0
        placeholders = ",".join("?" for _ in capture_ids)
        with transaction() as conn:
            cur = conn.execute(
                f"""
                UPDATE captured_tasks
                SET status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id IN ({placeholders})
                """,
                [status, *[int(i) for i in capture_ids]],
            )
            return cur.rowcount


capture_repo = CaptureRepository()
