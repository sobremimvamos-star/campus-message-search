"""临期日程主动桌面提醒服务。

结合定时任务（每 10 分钟 + 启动后 6 秒）与托盘通知能力：
    · 扫描今明两天未完成的日历任务和未忽略的公文通截止项
    · 通过 settings 表记录今日已播报过的键，避免同一事项重复弹窗打扰
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any, Callable

from ..repository.settings_repo import settings_repo
from .calendar_service import calendar_service

_NOTIFIED_KEY = "reminder_notified_keys"


class ReminderService:
    """无状态持久化去重 + 可选桌面托盘弹窗推送。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._notifier: Callable[[str, str], None] | None = None

    def attach_notifier(self, fn: Callable[[str, str], None] | None) -> None:
        with self._lock:
            self._notifier = fn

    def _load_seen(self) -> list[str]:
        raw = settings_repo.get(_NOTIFIED_KEY, "") or ""
        if not raw:
            return []
        try:
            data = json.loads(raw)
            return [str(x) for x in data if isinstance(x, str)]
        except ValueError:
            return []

    def _save_seen(self, keys: list[str]) -> None:
        # 仅保留最近 120 条通知记录，避免设置表无限增长
        settings_repo.set(_NOTIFIED_KEY, json.dumps(keys[-120:], ensure_ascii=False))

    def check_and_notify(self, *, days_ahead: int = 1, now: datetime | None = None) -> dict[str, Any]:
        snap = calendar_service.upcoming_reminders(days_ahead=days_ahead, now=now)
        items = snap["items"]
        if not items:
            return {"checked": True, "notified": 0, "pending": 0}

        with self._lock:
            notifier = self._notifier
            seen = self._load_seen()
            seen_set = set(seen)
            fresh: list[dict[str, Any]] = []

            for item in items:
                stage = "soon" if ("即将于" in item["due_label"]) else ("today" if item["days_left"] == 0 else "tomorrow")
                dedup_key = f"{item['key']}:{stage}"
                if dedup_key not in seen_set:
                    fresh.append({**item, "_dedup_key": dedup_key})

            if fresh and notifier is not None:
                first = fresh[0]
                if len(fresh) == 1:
                    title = f"日程提醒 · {first['due_label']}"
                    body = first["title"]
                else:
                    title = f"日程提醒 · 近 {days_ahead + 1} 天有 {len(fresh)} 项截止"
                    body = f"最紧急：{first['title']}（{first['due_label']}）"

                try:
                    notifier(title, body)
                    for it in fresh:
                        seen.append(it["_dedup_key"])
                    self._save_seen(seen)
                    return {"checked": True, "notified": len(fresh), "pending": len(items), "title": title, "body": body}
                except Exception as e:
                    return {"checked": True, "notified": 0, "pending": len(items), "error": str(e)}

        return {"checked": True, "notified": 0, "pending": len(items)}


reminder_service = ReminderService()
