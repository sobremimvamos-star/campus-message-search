#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
界面原型启动器
==============

启动一个本地静态服务器并自动打开浏览器，展示三个界面风格原型。

【运行】
    python run_prototype.py

【为什么需要服务器】
    直接双击 HTML 文件也能看，但某些浏览器对 file:// 协议有限制。
    用本地服务器最稳妥，且方便以后加入真实数据接口。

【停止】
    在终端按 Ctrl+C
"""

import http.server
import socketserver
import threading
import webbrowser
import socket
import sys
import time
from pathlib import Path

PORT_CANDIDATES = [8765, 8766, 8767, 8888, 9000]
ROOT = Path(__file__).parent
PAGE = "prototypes/prototype.html"


def find_free_port():
    for port in PORT_CANDIDATES:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return None


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    """静默处理器：只打印错误，不刷屏"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):
        status = args[1] if len(args) > 1 else ""
        if str(status).startswith(("4", "5")):
            print(f"  [HTTP {status}] {args[0]}")

    def end_headers(self):
        # 避免浏览器缓存，改完 HTML 刷新即可见
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        super().end_headers()


def main():
    if not (ROOT / PAGE).exists():
        print(f"❌ 找不到原型文件: {ROOT / PAGE}")
        sys.exit(1)

    port = find_free_port()
    if port is None:
        print("❌ 找不到可用端口，请关闭其他占用 8765~9000 的程序")
        sys.exit(1)

    url = f"http://127.0.0.1:{port}/{PAGE}"

    print()
    print("=" * 62)
    print("  校园消息检索 · 界面原型")
    print("=" * 62)
    print()
    print(f"  地址: {url}")
    print()
    print("  浏览器将自动打开。若没有，请手动复制上面的地址。")
    print()
    print("  ── 怎么用 ──────────────────────────────────────")
    print("   顶部右侧  [A 工作台] [B 卡片流] [C 邮件三栏] [D 登录引导]")
    print("             点一下即可切换四种界面风格")
    print()
    print("   顶部右侧  [跟随系统] [浅色] [深色]")
    print("             切换配色主题")
    print()
    print("   任意通知卡片 → 点击可看详情（右侧抽屉滑出）")
    print("   搜索框 → 输入「奖学金」「科研」试试筛选")
    print("   [全部] [未读] [即将截止] → 切换筛选")
    print()
    print("  ── 说明 ────────────────────────────────────────")
    print("   数据：2026-10-01 从深技大公文通真实抓取的 20 条通知")
    print("   真实：标题 / 发布单位 / 日期 / 栏目")
    print("   示意：AI 摘要与截止时间（大模型尚未接入）")
    print()
    print("  按 Ctrl+C 停止服务器")
    print("=" * 62)
    print()

    handler = QuietHandler
    with socketserver.TCPServer(("127.0.0.1", port), handler) as httpd:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n已停止。")


if __name__ == "__main__":
    main()
