"""全局剪贴板监听（信息截取模式）。

设计要点：
    1. 默认关闭，只有用户在右下角托盘右键或软件界面开启「信息截取」后才监听。
    2. 用 Win32 GetClipboardSequenceNumber() 检测变化：剪贴板没动时不加锁、零打扰。
    3. 开启瞬间先记录当前序列号作为基线，不把开启前旧剪贴板里的东西误吸进来。
    4. 同时支持文字（Ctrl+C）与图片（微信 Alt+A / Win+Shift+S 截图），图片走本地离线 OCR。
"""

from __future__ import annotations

import ctypes
import io
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from backend.services.capture_service import capture_service
from backend.services.capture_state import capture_state

CF_UNICODETEXT = 13
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


def _get_clipboard_seq() -> int:
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except Exception:
        return 0


def _read_clipboard_text() -> str:
    """安全读取剪贴板中的纯文本（Win32 CF_UNICODETEXT）。"""
    if sys.platform != "win32":
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return ""
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        kernel32.GlobalLock.restype = ctypes.c_void_p
        ptr = kernel32.GlobalLock(ctypes.c_void_p(handle))
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr) or ""
        finally:
            kernel32.GlobalUnlock(ctypes.c_void_p(handle))
    except Exception:
        return ""
    finally:
        user32.CloseClipboard()


def _read_clipboard_image_bytes() -> bytes | None:
    """读取剪贴板截图（或单个复制的图片文件）并转成 PNG 字节。"""
    try:
        from PIL import Image, ImageGrab
    except ImportError:
        return None

    try:
        clip = ImageGrab.grabclipboard()
    except Exception:
        return None

    if isinstance(clip, Image.Image):
        buf = io.BytesIO()
        clip.save(buf, format="PNG")
        return buf.getvalue()

    if isinstance(clip, list) and len(clip) == 1:
        p = Path(str(clip[0]))
        if p.is_file() and p.suffix.lower() in _IMAGE_EXTS and p.stat().st_size <= 10 * 1024 * 1024:
            try:
                return p.read_bytes()
            except OSError:
                return None
    return None


class ClipboardWatcher:
    """后台守护线程：仅在信息截取开关打开时采集剪贴板变化。"""

    def __init__(self, *, poll_interval: float = 0.55) -> None:
        self._poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._was_enabled = False
        self._last_seq = _get_clipboard_seq()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="clipboard-watcher",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            enabled = capture_state.enabled
            if not enabled:
                self._was_enabled = False
                self._stop_event.wait(self._poll_interval)
                continue

            if not self._was_enabled:
                # 刚开启截取模式：记录基线序列号，避免把开启前旧内容吸进来
                self._last_seq = _get_clipboard_seq()
                self._was_enabled = True
                self._stop_event.wait(self._poll_interval)
                continue

            seq = _get_clipboard_seq()
            if seq != self._last_seq:
                self._last_seq = seq
                # 给来源软件 ~100ms 把完整格式写入剪贴板
                time.sleep(0.1)
                self._process_clipboard()

            self._stop_event.wait(self._poll_interval)

    def _process_clipboard(self) -> None:
        img_bytes = _read_clipboard_image_bytes()
        if img_bytes:
            capture_service.ingest_image_bytes(
                img_bytes,
                source_type="clipboard_image",
                source_label="截图 OCR",
                skip_dedup=False,
            )
            return

        text = _read_clipboard_text()
        if text and len(text.strip()) >= 2:
            capture_service.ingest_text(
                text,
                source_type="clipboard_text",
                source_label="剪贴板文本",
                skip_dedup=False,
            )
