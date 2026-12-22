"""烟测：走助手工具层真实读一次微信，看模型会拿到什么。

用法：
    python scripts/wechat_smoke.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.services.assistant import tools  # noqa: E402
from backend.services.wechat import status  # noqa: E402


def show(tool: str, args: dict) -> dict | None:
    result = tools.execute(tool, args)
    print("=" * 70)
    print(f"{tool}{args}  -> ok={result.ok}")
    print(result.to_model_text())
    return result.data if result.ok and isinstance(result.data, dict) else None


def main() -> int:
    parser = argparse.ArgumentParser(description="只读烟测：通过助手工具层验证微信读取")
    parser.add_argument("--chat", default="", help="指定要测试 history 的会话名（留空自动选首个会话）")
    parser.add_argument("--query", default="截止", help="全局搜索测试关键词")
    args = parser.parse_args()

    st = status()
    print("微信读取状态:", st)
    if not st["ready"]:
        return 1

    chats_data = show("list_wechat_chats", {"limit": 3})
    show("search_wechat_messages", {"query": args.query, "limit": 3})
    target_chat = args.chat.strip()
    if not target_chat and chats_data:
        items = chats_data.get("chats") or []
        if items:
            target_chat = str(items[0].get("chat") or "").strip()
    if target_chat:
        show("get_wechat_history", {"chat": target_chat, "limit": 3})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
