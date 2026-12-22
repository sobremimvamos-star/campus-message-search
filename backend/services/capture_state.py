"""全局信息截取开关与桌面托盘桥接状态。

同时被桌面壳（托盘右键菜单 + 剪贴板监听线程）和 FastAPI 路由读写，
用线程锁保证跨线程安全。
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Callable


class CaptureWatcherState:
    """信息截取模式的实时状态与回调通知。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled: bool = False
        self._desktop_attached: bool = False
        self._last_captured_at: str = ""
        self._last_message: str = ""
        self._on_toggle: Callable[[bool], None] | None = None
        self._on_captured: Callable[[list[dict[str, Any]]], None] | None = None

    def attach_desktop(
        self,
        *,
        on_toggle: Callable[[bool], None] | None = None,
        on_captured: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        with self._lock:
            self._desktop_attached = True
            self._on_toggle = on_toggle
            self._on_captured = on_captured

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, value: bool) -> bool:
        cb: Callable[[bool], None] | None = None
        with self._lock:
            self._enabled = bool(value)
            cb = self._on_toggle
        if cb is not None:
            try:
                cb(bool(value))
            except Exception:
                pass
        return bool(value)

    def notify_captured(self, tasks: list[dict[str, Any]]) -> None:
        if not tasks:
            return
        cb: Callable[[list[dict[str, Any]]], None] | None = None
        with self._lock:
            self._last_captured_at = datetime.now().isoformat(timespec="seconds")
            first = tasks[0].get("title", "新任务")
            self._last_message = (
                f"已捕获「{first}」"
                if len(tasks) == 1
                else f"已拆解捕获 {len(tasks)} 条任务（{first} 等）"
            )
            cb = self._on_captured
        if cb is not None:
            try:
                cb(tasks)
            except Exception:
                pass

    def snapshot(self, *, pending_count: int = 0) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "desktop_attached": self._desktop_attached,
                "pending_count": pending_count,
                "last_captured_at": self._last_captured_at,
                "last_message": self._last_message,
            }


capture_state = CaptureWatcherState()
