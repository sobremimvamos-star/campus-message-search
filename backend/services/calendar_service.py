"""日历业务编排服务：聚合日历任务、公文通截止、临期提醒扫描与 .ics 导出。"""

from __future__ import annotations

import calendar as std_calendar
from datetime import date, datetime, timedelta, timezone
from typing import Any

from ..repository.calendar_repo import calendar_repo


def month_bounds(month_str: str | None = None) -> tuple[str, str, str]:
    """把 'YYYY-MM' 转成 (月起日期, 月末日期, 规范月份串)。"""
    today = date.today()
    if month_str:
        parts = month_str.split("-")
        year, month = int(parts[0]), int(parts[1])
    else:
        year, month = today.year, today.month
    _, last_day = std_calendar.monthrange(year, month)
    start = date(year, month, 1).isoformat()
    end = date(year, month, last_day).isoformat()
    return start, end, f"{year:04d}-{month:02d}"


def _escape_ics(text: str) -> str:
    """按照 RFC 5545 转义特殊字符。"""
    s = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    return s


class CalendarService:
    """统一聚合日历任务与公文通截止通知。"""

    def overview(
        self,
        *,
        month: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        if start and end:
            s_date, e_date = start, end
            month_label = start[:7]
        else:
            s_date, e_date, month_label = month_bounds(month)

        tasks = calendar_repo.list_range(s_date, e_date)
        notices = calendar_repo.list_portal_deadlines(s_date, e_date)
        return {
            "month": month_label,
            "start": s_date,
            "end": e_date,
            "tasks": tasks,
            "portal_notices": notices,
        }

    def upcoming_reminders(
        self,
        *,
        days_ahead: int = 1,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """扫描未来 N 天内未完成的日历任务和未忽略的公文通截止项。"""
        cur_dt = now or datetime.now()
        today = cur_dt.date()
        end = today + timedelta(days=max(0, int(days_ahead)))
        start_iso = today.isoformat()
        end_iso = end.isoformat()

        tasks = calendar_repo.list_range(start_iso, end_iso)
        notices = calendar_repo.list_portal_deadlines(start_iso, end_iso)

        items: list[dict[str, Any]] = []

        for t in tasks:
            if t.get("status") == "done":
                continue
            d_str = str(t.get("task_date") or "")
            if not d_str:
                continue
            try:
                d_obj = date.fromisoformat(d_str)
            except ValueError:
                continue
            diff = (d_obj - today).days
            due_time = str(t.get("due_time") or "").strip()
            urgent_soon = False
            label = "今天截止" if diff == 0 else ("明天截止" if diff == 1 else f"{diff} 天后截止")

            if diff == 0 and len(due_time) == 5 and ":" in due_time:
                try:
                    hh, mm = map(int, due_time.split(":"))
                    due_dt = datetime(today.year, today.month, today.day, hh, mm)
                    mins_left = (due_dt - cur_dt).total_seconds() / 60.0
                    if -15 <= mins_left <= 90:
                        urgent_soon = True
                        label = f"即将于 {due_time} 截止"
                except ValueError:
                    pass

            items.append(
                {
                    "key": f"task:{t['id']}:{d_str}",
                    "kind": "task",
                    "id": t["id"],
                    "title": t["title"],
                    "date": d_str,
                    "due_time": due_time,
                    "category": t.get("category") or "个人",
                    "priority": t.get("priority") or "normal",
                    "days_left": diff,
                    "urgent_soon": urgent_soon or diff == 0,
                    "due_label": label,
                }
            )

        for n in notices:
            d_str = str(n.get("ai_deadline") or "")
            if not d_str:
                continue
            try:
                d_obj = date.fromisoformat(d_str)
            except ValueError:
                continue
            diff = (d_obj - today).days
            label = "今天截止" if diff == 0 else ("明天截止" if diff == 1 else f"{diff} 天后截止")
            items.append(
                {
                    "key": f"notice:{n['id']}:{d_str}",
                    "kind": "notice",
                    "id": n["id"],
                    "title": n["title"],
                    "date": d_str,
                    "due_time": "",
                    "category": n.get("ai_category") or n.get("site_category") or "公文通",
                    "priority": "high" if (n.get("ai_importance") or 3) >= 4 else "normal",
                    "days_left": diff,
                    "urgent_soon": diff == 0,
                    "due_label": label,
                }
            )

        items.sort(key=lambda x: (x["days_left"], 0 if x["due_time"] else 1, x["due_time"], -int(x["priority"] == "high")))
        return {"count": len(items), "items": items}

    def export_ics(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        include_notices: bool = True,
    ) -> str:
        """将日历任务与公文通截止导出为标准 RFC 5545 .ics 文本。"""
        today = date.today()
        s_date = start or (today - timedelta(days=30)).isoformat()
        e_date = end or (today + timedelta(days=180)).isoformat()

        tasks = calendar_repo.list_range(s_date, e_date)
        notices = calendar_repo.list_portal_deadlines(s_date, e_date) if include_notices else []
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Campus Message Search//Schedule 1.0//ZH",
            "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH",
            "X-WR-CALNAME:校园消息与个人日程",
            "X-WR-TIMEZONE:Asia/Shanghai",
        ]

        def append_event(
            uid: str,
            title: str,
            d_iso: str,
            due_time: str = "",
            desc: str = "",
            cat: str = "",
            done: bool = False,
        ) -> None:
            compact_d = d_iso.replace("-", "")
            if len(compact_d) != 8:
                return
            lines.append("BEGIN:VEVENT")
            lines.append(f"UID:{uid}@campus-notice.local")
            lines.append(f"DTSTAMP:{stamp}")
            if due_time and len(due_time) == 5 and ":" in due_time:
                hhmm = due_time.replace(":", "") + "00"
                try:
                    dt_start = datetime.strptime(f"{compact_d}{hhmm}", "%Y%m%d%H%M%S")
                    dt_end = dt_start + timedelta(hours=1)
                    lines.append(f"DTSTART;TZID=Asia/Shanghai:{dt_start.strftime('%Y%m%dT%H%M%S')}")
                    lines.append(f"DTEND;TZID=Asia/Shanghai:{dt_end.strftime('%Y%m%dT%H%M%S')}")
                    alarm_trigger = "-PT1H"
                except ValueError:
                    lines.append(f"DTSTART;VALUE=DATE:{compact_d}")
                    alarm_trigger = "-PT2H"
            else:
                lines.append(f"DTSTART;VALUE=DATE:{compact_d}")
                next_day = (date.fromisoformat(d_iso) + timedelta(days=1)).strftime("%Y%m%d")
                lines.append(f"DTEND;VALUE=DATE:{next_day}")
                alarm_trigger = "-PT12H"

            prefix = "[已完成] " if done else ""
            lines.append(f"SUMMARY:{_escape_ics(prefix + title)}")
            if desc:
                lines.append(f"DESCRIPTION:{_escape_ics(desc[:1500])}")
            if cat:
                lines.append(f"CATEGORIES:{_escape_ics(cat)}")
            lines.append(f"STATUS:{'COMPLETED' if done else 'CONFIRMED'}")
            if not done:
                lines.extend(
                    [
                        "BEGIN:VALARM",
                        "ACTION:DISPLAY",
                        f"DESCRIPTION:{_escape_ics('日程提醒：' + title)}",
                        f"TRIGGER:{alarm_trigger}",
                        "END:VALARM",
                    ]
                )
            lines.append("END:VEVENT")

        for t in tasks:
            append_event(
                uid=f"task-{t['id']}",
                title=t["title"],
                d_iso=t["task_date"],
                due_time=t.get("due_time") or "",
                desc=t.get("description") or "",
                cat=t.get("category") or "",
                done=t.get("status") == "done",
            )

        for n in notices:
            if not n.get("ai_deadline"):
                continue
            append_event(
                uid=f"notice-{n['id']}",
                title=f"[公文截止] {n['title']}",
                d_iso=n["ai_deadline"],
                desc=n.get("ai_summary") or "",
                cat=n.get("ai_category") or "公文通",
            )

        lines.append("END:VCALENDAR")
        return "\r\n".join(lines) + "\r\n"


calendar_service = CalendarService()
