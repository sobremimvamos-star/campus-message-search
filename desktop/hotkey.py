"""Windows 全局热键监听：
    · Ctrl + Alt + C：切换信息截取模式
    · Ctrl + Alt + X：一键撤回最近一条误截的待分配任务

使用 Win32 RegisterHotKey + PeekMessageW 非阻塞轮询实现，无需第三方全局钩子库。
"""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Callable

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_C = 0x43
VK_X = 0x58
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001
HOTKEY_TOGGLE_ID = 1001
HOTKEY_RETRACT_ID = 1002


class GlobalHotkeyListener:
    """后台线程监听全局快捷热键。"""

    def __init__(
        self,
        on_trigger: Callable[[], None],
        on_retract_latest: Callable[[], None] | None = None,
    ) -> None:
        self._on_trigger = on_trigger
        self._on_retract_latest = on_retract_latest
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="global-hotkey",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        ok_toggle = user32.RegisterHotKey(
            None, HOTKEY_TOGGLE_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_C
        )
        ok_retract = (
            user32.RegisterHotKey(
                None, HOTKEY_RETRACT_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_X
            )
            if self._on_retract_latest is not None
            else False
        )
        if not ok_toggle and not ok_retract:
            return
        msg = wintypes.MSG()
        try:
            while not self._stop_event.is_set():
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_HOTKEY:
                        if msg.wParam == HOTKEY_TOGGLE_ID:
                            try:
                                self._on_trigger()
                            except Exception:
                                pass
                        elif msg.wParam == HOTKEY_RETRACT_ID and self._on_retract_latest is not None:
                            try:
                                self._on_retract_latest()
                            except Exception:
                                pass
                self._stop_event.wait(0.08)
        finally:
            if ok_toggle:
                try:
                    user32.UnregisterHotKey(None, HOTKEY_TOGGLE_ID)
                except Exception:
                    pass
            if ok_retract:
                try:
                    user32.UnregisterHotKey(None, HOTKEY_RETRACT_ID)
                except Exception:
                    pass
