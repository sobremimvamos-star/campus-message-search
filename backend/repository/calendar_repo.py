"""日历日程任务数据访问层。

统一管理两类日程展示：
    1. calendar_tasks 表：用户在某天写下的任务、或从待分配任务池分配过来的任务
    2. notices 表里带有 ai_deadline 的公文通截止项（只读叠加到日历格子上）
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..db.database import get_connection, transaction


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    raw_imgs = d.get("image_paths")
    if isinstance(raw_imgs, str):
        try:
            d["image_paths"] = json.loads(raw_imgs)
        except ValueError:
            d["image_paths"] = []
    elif raw_imgs is None:
        d["image_paths"] = []
    return d


class CalendarRepository:
    """calendar_tasks 表的 CRUD 与范围查询。"""

    def create(
        self,
        *,
        title: str,
        task_date: str,
        description: str = "",
        due_time: str = "",
        category: str = "个人",
        priority: str = "normal",
        status: str = "todo",
        source_type: str = "manual",
        capture_id: int | None = None,
        notice_id: int | None = None,
        image_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        imgs = json.dumps(image_paths or [], ensure_ascii=False)
        with transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO calendar_tasks (
                    title, description, task_date, due_time, category,
                    priority, status, source_type, capture_id, notice_id, image_paths
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title.strip()[:200],
                    description.strip(),
                    task_date,
                    due_time or "",
                    category or "个人",
                    priority if priority in ("normal", "high") else "normal",
                    status if status in ("todo", "done") else "todo",
                    source_type,
                    capture_id,
                    notice_id,
                    imgs,
                ),
            )
            new_id = cur.lastrowid
        return self.get(int(new_id))  # type: ignore[return-value]

    def get(self, task_id: int) -> dict[str, Any] | None:
        row = get_connection().execute(
            "SELECT * FROM calendar_tasks WHERE id = ?",
            (int(task_id),),
        ).fetchone()
        return _row_to_dict(row) if row else None

    def list_range(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        rows = get_connection().execute(
            """
            SELECT * FROM calendar_tasks
            WHERE task_date BETWEEN ? AND ?
            ORDER BY task_date ASC,
                     CASE status WHEN 'todo' THEN 0 ELSE 1 END,
                     CASE due_time WHEN '' THEN '99:99' ELSE due_time END ASC,
                     id ASC
            """,
            (start_date, end_date),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def list_by_date(self, task_date: str) -> list[dict[str, Any]]:
        return self.list_range(task_date, task_date)

    def list_portal_deadlines(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        """把收件箱里带有 ai_deadline 的公文通通知查出来叠加到日历上。"""
        rows = get_connection().execute(
            """
            SELECT id, title, ai_category, site_category, department,
                   ai_deadline, ai_summary, user_status, ai_importance
            FROM notices
            WHERE ai_deadline BETWEEN ? AND ?
              AND user_status != 'ignored'
            ORDER BY ai_deadline ASC, ai_importance DESC, id DESC
            """,
            (start_date, end_date),
        ).fetchall()
        return [dict(r) for r in rows]

    def update(self, task_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title",
            "description",
            "task_date",
            "due_time",
            "category",
            "priority",
            "status",
        }
        updates: list[str] = []
        values: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            updates.append(f"{k} = ?")
            values.append(v)
        if not updates:
            return self.get(task_id)
        updates.append("updated_at = CURRENT_TIMESTAMP")
        values.append(int(task_id))
        with transaction() as conn:
            conn.execute(
                f"UPDATE calendar_tasks SET {', '.join(updates)} WHERE id = ?",
                values,
            )
        return self.get(task_id)

    def delete(self, task_id: int) -> bool:
        with transaction() as conn:
            cur = conn.execute("DELETE FROM calendar_tasks WHERE id = ?", (int(task_id),))
            return cur.rowcount > 0


calendar_repo = CalendarRepository()
