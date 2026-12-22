"""把一个微信聊天（群或单聊）导出成项目内的数据文件。

用法（在项目根目录）：
    python scripts/wechat_export_chat.py --chat "示例班群"
    python scripts/wechat_export_chat.py --chat "示例班群" --since 2025-09-01
    python scripts/wechat_export_chat.py --chat "示例班群" --max 500

产物（data/ 已 gitignore）：
    data/wechat_exports/<聊天名>/
        messages.jsonl   一行一条：{time, sender, content}
        chat.md          人可读的时间线
        manifest.json    这次导出的元信息

为什么用文件而不是直接写 campus.db
----------------------------------
通知库的 schema 是围绕"公告"设计的（标题/单位/截止日/正文），群消息没有这些字段。
硬塞进去要么加一堆可空列，要么另建表 + 迁移 —— 那是另一件事。
先把聊天落成独立文件：能全文搜索、能做评测语料、也不影响现有库结构。
以后确实要给助手做"群消息 RAG"，再单独设计表。

增量语义：重复运行会**合并去重**（键 = 时间+发言人+内容），不会翻倍。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import settings  # noqa: E402
from backend.services.wechat import service as wechat_service  # noqa: E402
from backend.services.wechat.cli import run_cli  # noqa: E402

PAGE = 500          # wechat-cli 单次上限 500
EXPORT_ROOT = settings.data_dir / "wechat_exports"


def safe_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")
    return cleaned or "chat"


def _slim(msg: dict) -> dict:
    """落盘只留三个字段：raw 是同一份内容的重复，不写第二遍。"""
    return {
        "time": msg.get("time", ""),
        "sender": msg.get("sender", ""),
        "content": msg.get("content", ""),
    }


def _key(msg: dict) -> str:
    return "\x1f".join([msg.get("time", ""), msg.get("sender", ""), msg.get("content", "")])


def fetch_all(chat: str, *, since: str = "", until: str = "", max_n: int | None = None) -> list[dict]:
    """按 offset 翻页拉全部消息（wechat-cli 单次最多 500 条）。"""
    collected: dict[str, dict] = {}
    offset = 0
    while True:
        args = ["history", chat, "--limit", str(PAGE), "--offset", str(offset)]
        if since:
            args += ["--start-time", since]
        if until:
            args += ["--end-time", until]
        data = run_cli(args)
        if not isinstance(data, dict):
            break

        raw = data.get("messages") or []
        for line in raw:
            entry = wechat_service._parse_entry(line, has_chat=False)
            collected.setdefault(_key(entry), entry)

        print(f"  offset={offset:>5}  本页 {len(raw):>3} 条  累计 {len(collected)} 条", flush=True)

        if len(raw) < PAGE:
            break
        offset += PAGE
        if max_n and len(collected) >= max_n:
            break

    rows = list(collected.values())
    # 时间格式固定为 YYYY-MM-DD HH:MM，字典序即时间序
    rows.sort(key=lambda m: m.get("time", ""))
    return rows


def write_outputs(chat: str, rows: list[dict], *, username: str, since: str, until: str) -> Path:
    out_dir = EXPORT_ROOT / safe_name(chat)
    out_dir.mkdir(parents=True, exist_ok=True)

    jsonl = out_dir / "messages.jsonl"
    existing: dict[str, dict] = {}
    if jsonl.exists():
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            existing.setdefault(_key(msg), _slim(msg))

    before = len(existing)
    for msg in rows:
        existing.setdefault(_key(msg), _slim(msg))
    merged = sorted(existing.values(), key=lambda m: m.get("time", ""))
    added = len(merged) - before

    with open(jsonl, "w", encoding="utf-8") as f:
        for msg in merged:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")

    with open(out_dir / "chat.md", "w", encoding="utf-8") as f:
        f.write(f"# {chat}\n\n")
        f.write(f"- 消息数：{len(merged)}\n")
        if merged:
            f.write(f"- 时间范围：{merged[0].get('time')} ~ {merged[-1].get('time')}\n")
        f.write(f"- 导出时间：{datetime.now().isoformat(timespec='seconds')}\n\n---\n\n")
        for msg in merged:
            who = f"{msg.get('sender')}: " if msg.get("sender") else ""
            f.write(f"[{msg.get('time')}] {who}{msg.get('content')}\n\n")

    from backend.services.wechat import state

    manifest = {
        "chat": chat,
        "username": username,
        "messages": len(merged),
        "added_this_run": added,
        "first_time": merged[0].get("time") if merged else "",
        "last_time": merged[-1].get("time") if merged else "",
        "since": since,
        "until": until,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "source_db_dir": state.effective_db_dir(),
        "use_snapshot": state.use_snapshot(),
    }

    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return out_dir


def main() -> int:
    ap = argparse.ArgumentParser(description="导出某个微信聊天到 data/wechat_exports/")
    ap.add_argument("--chat", required=True, help="群名 / 备注名 / wxid")
    ap.add_argument("--since", default="", help="起始时间 YYYY-MM-DD")
    ap.add_argument("--until", default="", help="结束时间 YYYY-MM-DD")
    ap.add_argument("--max", type=int, default=None, help="最多拉多少条（调试用）")
    args = ap.parse_args()

    ready, reason = wechat_service.status()
    if not ready:
        print(f"[x] 微信读取不可用：{reason}", file=sys.stderr)
        return 1

    print(f"[*] 导出「{args.chat}」...")
    rows = fetch_all(args.chat, since=args.since, until=args.until, max_n=args.max)
    if not rows:
        print("[x] 没读到消息（名字对不上，或该会话没有消息）", file=sys.stderr)
        return 1

    # 取 wxid 便于后续程序引用（history 返回里带）
    meta = run_cli(["history", args.chat, "--limit", "1"])
    username = (meta or {}).get("username", "") if isinstance(meta, dict) else ""

    out_dir = write_outputs(args.chat, rows, username=username, since=args.since, until=args.until)
    print(f"\n[+] 完成：{len(rows)} 条")
    print(f"    {out_dir / 'messages.jsonl'}")
    print(f"    {out_dir / 'chat.md'}")
    print(f"    {out_dir / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
