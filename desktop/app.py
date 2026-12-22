#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""桌面应用入口 —— 打包成 exe 后的启动点。

=====================================================================
它做三件事
=====================================================================

    1. 在后台线程里启动 FastAPI（uvicorn）
    2. 等它真正能响应请求（不是"睡 3 秒碰运气"）
    3. 用 pywebview 打开一个原生窗口指向它

=====================================================================
为什么用"健康检查轮询"而不是固定 sleep
=====================================================================

不同机器上首启动耗时差别很大（数据库初始化、依赖导入、杀毒软件扫描）。
固定 sleep 要么太短（窗口开了但页面 404），要么太长（白等）。
轮询 `/api/health` 直到 200 —— 既准确又不浪费时间。

=====================================================================
端口被占用怎么办
=====================================================================

用户可能同时开着开发服务器。这里从 8000 开始往上找空端口，
而不是直接报错退出 —— 用户不该为了打开应用去手动杀进程。
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

# ---- 让 import backend 能找到包（与 run_backend.py 同样的理由）----
if getattr(sys, "frozen", False):
    # PyInstaller：模块已打包，_MEIPASS 在 sys.path 里
    PROJECT_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))


def _find_port(start: int = 8000, tries: int = 20) -> int:
    """从 start 开始找一个空闲端口。"""
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"从 {start} 起的 {tries} 个端口都被占用了")


def _wait_for_server(url: str, timeout: float = 60.0) -> bool:
    """轮询健康检查，直到服务真正可用。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as r:
                if r.status == 200:
                    return True
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        time.sleep(0.15)
    return False


def _start_server(port: int) -> threading.Thread:
    """在后台线程里跑 uvicorn。"""
    import uvicorn

    # ⚠️ 必须**直接导入 app 对象**，不能传给 uvicorn 一个字符串
    #    `"backend.main:app"`。
    #
    #    原因：打包后 PyInstaller 靠**静态分析**决定把哪些模块装进 exe。
    #    字符串形式的模块路径它看不到，于是 `backend` 整个包没被打进去 ——
    #    运行时报 `ModuleNotFoundError: No module named 'backend'`。
    #
    #    显式 import 之后，依赖关系在语法树里可见，打包器才知道要带上它。
    from backend.main import app

    def run() -> None:
        uvicorn.run(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",   # 桌面应用不该往控制台刷请求日志
            use_colors=False,
        )

    # daemon=True：主窗口关掉时进程能直接退出，不用等线程
    t = threading.Thread(target=run, name="uvicorn", daemon=True)
    t.start()
    return t


def _check_playwright() -> str | None:
    """检查 Playwright 的 Chromium 在不在。

    打包后的 exe 里不含浏览器二进制（太大），需要用户单独安装。
    返回一句可操作的提示；没问题时返回 None。

    ⚠️ 这个结果会通过 `/api/health` 暴露给前端，由界面显示提示条 ——
       控制台在打包后是隐藏的，打印出来用户根本看不到。
    """
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            path = Path(p.chromium.executable_path)
            if path.exists():
                return None
            if getattr(sys, "frozen", False):
                return "同步浏览器组件缺失，请重新安装 Windows 版。也可以先使用手动粘贴导入。"
            return (
                "还没安装 Chromium（真实抓取需要它）。"
                "在命令行运行一次：python -m playwright install chromium"
            )
    except Exception:
        # 检查本身失败就别吓唬用户
        return None


def main() -> int:
    # ⚠️ 必须在 _check_playwright() 之前导入 config。
    #    config 模块顶层会设置 PLAYWRIGHT_BROWSERS_PATH（浏览器装在 D 盘），
    #    而 _check_playwright 会 import playwright ——
    #    环境变量必须在 playwright 第一次被导入**之前**设好，否则白设。
    from backend.config import settings  # noqa: F401

    if sys.stdout is None or sys.stderr is None:
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        with (settings.log_dir / "desktop.log").open("w", encoding="utf-8", buffering=1) as log:
            with redirect_stdout(log), redirect_stderr(log):
                return _run_desktop()
    return _run_desktop()


def _run_desktop() -> int:
    port = _find_port()
    base = f"http://127.0.0.1:{port}"

    # 先检查浏览器，把结果记进环境变量，供 /api/health 读取
    warning = _check_playwright()
    if warning:
        os.environ["GL_NOTICE"] = warning
        print(f"[!] {warning}")

    print("正在启动…")
    _start_server(port)

    if not _wait_for_server(f"{base}/api/health"):
        print("[x] 服务启动失败。请检查 data/ 目录的权限，或看控制台输出。")
        return 1

    try:
        import webview
    except ImportError:
        # 没装 pywebview 就退回浏览器 —— 至少能用
        import webbrowser

        print(f"未安装 pywebview，改用默认浏览器打开：{base}")
        webbrowser.open(base)
        print("按 Ctrl+C 退出。")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return 0

    window = webview.create_window(
        "校园消息检索",
        base,
        width=1360,
        height=880,
        min_size=(980, 620),
        text_select=True,
    )

    from backend.services.capture_state import capture_state
    from desktop.clipboard_watcher import ClipboardWatcher
    from desktop.hotkey import GlobalHotkeyListener
    from desktop.tray import DesktopTray

    watcher = ClipboardWatcher()
    watcher.start()

    exiting_event = threading.Event()
    notified_hide = [False]

    def show_window(route_hash: str | None = None) -> None:
        try:
            window.show()
            window.restore()
            if route_hash:
                window.evaluate_js(f"window.location.hash = '#{route_hash}'")
        except Exception:
            pass

    def toggle_from_hotkey() -> None:
        enabled = capture_state.set_enabled(not capture_state.enabled)
        tray.notify_toast(
            "校园消息检索 · 热键切换 (Ctrl+Alt+C)",
            "已开启信息截取：去微信复制文字或截图即可自动收入"
            if enabled
            else "已关闭信息截取模式",
        )

    def retract_latest_from_hotkey() -> None:
        from backend.services.capture_service import capture_service

        item = capture_service.retract_latest_pending()
        if item:
            tray.notify_toast(
                "校园消息检索 · 快捷撤回 (Ctrl+Alt+X)",
                f"已撤回最近截取：「{item.get('title', '未命名')[:32]}」",
            )
        else:
            tray.notify_toast(
                "校园消息检索 · 快捷撤回 (Ctrl+Alt+X)",
                "当前待分配池为空，无需撤回",
            )

    hotkey = GlobalHotkeyListener(toggle_from_hotkey, retract_latest_from_hotkey)
    hotkey.start()

    def exit_app() -> None:
        exiting_event.set()
        hotkey.stop()
        watcher.stop()
        try:
            window.destroy()
        except Exception:
            pass

    tray = DesktopTray(on_show_window=show_window, on_exit=exit_app)
    tray_running = tray.start()

    def on_closing() -> bool:
        if exiting_event.is_set() or not tray_running:
            return True
        try:
            window.hide()
            if not notified_hide[0]:
                notified_hide[0] = True
                tray.notify_toast(
                    "校园消息检索",
                    "已最小化到右下角托盘继续待命（Ctrl+Alt+C 可开关截取，右键可完全退出）",
                )
        except Exception:
            return True
        return False

    def on_closed() -> None:
        hotkey.stop()
        watcher.stop()
        tray.stop()

    window.events.closing += on_closing
    window.events.closed += on_closed
    webview.start()          # 阻塞直到窗口真正销毁
    hotkey.stop()
    watcher.stop()
    tray.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
