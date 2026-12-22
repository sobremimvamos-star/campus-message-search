"""Windows 右下角系统托盘图标与右键菜单。

提供：
    · 右键「开启/关闭信息截取」（勾选状态实时同步）
    · 图标配色指示（默认蓝紫 / 开启信息截取时变为高亮翠绿）
    · 截取到新任务时右下角气泡提示
    · 一键唤起主窗口或直达「待分配任务」页
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from backend.services.capture_state import capture_state
from backend.services.reminder_service import reminder_service


def _draw_tray_icon(active: bool):
    from PIL import Image, ImageDraw

    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    bg = (16, 185, 129, 255) if active else (91, 91, 214, 255)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=bg)
    # 信封/任务框线条
    draw.rounded_rectangle((14, 18, 50, 46), radius=5, outline=(255, 255, 255, 255), width=4)
    draw.line((17, 22, 32, 34, 47, 22), fill=(255, 255, 255, 255), width=4)

    if active:
        # 截取开启角标红/黄高亮圆点
        draw.ellipse((43, 6, 58, 21), fill=(250, 204, 21, 255), outline=(255, 255, 255, 255), width=2)
    return img


class DesktopTray:
    """封装 pystray 托盘生命周期。"""

    def __init__(
        self,
        *,
        on_show_window: Callable[[str | None], None],
        on_exit: Callable[[], None],
    ) -> None:
        self._on_show_window = on_show_window
        self._on_exit = on_exit
        self._icon: Any = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        try:
            import pystray
        except ImportError:
            return False

        menu = pystray.Menu(
            pystray.MenuItem(
                "打开主窗口",
                lambda _icon, _item: self._on_show_window(None),
                default=True,
            ),
            pystray.MenuItem(
                lambda _item: "关闭信息截取（正在监听 · Ctrl+Alt+C）"
                if capture_state.enabled
                else "开启信息截取（Ctrl+Alt+C）",
                self._toggle_capture,
                checked=lambda _item: capture_state.enabled,
            ),
            pystray.MenuItem("撤回最近一条截取（Ctrl+Alt+X）", self._retract_latest),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("查看待分配任务", lambda _icon, _item: self._on_show_window("/captures")),
            pystray.MenuItem("查看日历任务", lambda _icon, _item: self._on_show_window("/calendar")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出程序", self._exit_clicked),
        )

        self._icon = pystray.Icon(
            "campus_notice_inbox",
            _draw_tray_icon(capture_state.enabled),
            "校园消息检索（右键可开启信息截取）",
            menu,
        )

        capture_state.attach_desktop(
            on_toggle=self._handle_state_toggle,
            on_captured=self._handle_captured,
        )
        reminder_service.attach_notifier(self.notify_toast)

        self._thread = threading.Thread(target=self._icon.run, name="desktop-tray", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None

    def _toggle_capture(self, _icon=None, _item=None) -> None:
        capture_state.set_enabled(not capture_state.enabled)

    def _retract_latest(self, _icon=None, _item=None) -> None:
        from backend.services.capture_service import capture_service

        item = capture_service.retract_latest_pending()
        if item:
            self.notify_toast("已撤回最近一条截取", f"「{item.get('title', '')[:32]}」（可到已撤回恢复）")
        else:
            self.notify_toast("暂无可撤回任务", "待分配池当前是空的")

    def _handle_state_toggle(self, enabled: bool) -> None:
        if self._icon is None:
            return
        try:
            self._icon.icon = _draw_tray_icon(enabled)
            self._icon.title = (
                "校园消息检索 [信息截取已开启]"
                if enabled
                else "校园消息检索（右键可开启信息截取）"
            )
            self._icon.update_menu()
        except Exception:
            pass

    def _handle_captured(self, tasks: list[dict[str, Any]]) -> None:
        if self._icon is None or not tasks:
            return
        first = tasks[0].get("title", "新任务")
        msg = (
            f"已拆解：{first}（截错可在「待分配」撤回）"
            if len(tasks) == 1
            else f"已拆解 {len(tasks)} 条任务（{first} 等），等待分配"
        )
        try:
            self._icon.notify(msg, "校园消息检索 · 已捕获信息")
        except Exception:
            pass

    def notify_toast(self, title: str, message: str) -> None:
        if self._icon is None:
            return
        try:
            self._icon.notify(message, title)
        except Exception:
            pass

    def _exit_clicked(self, _icon=None, _item=None) -> None:
        reminder_service.attach_notifier(None)
        self.stop()
        self._on_exit()
