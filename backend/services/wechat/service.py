"""微信消息的只读查询层（给助手工具用）。

wechat-cli 的 `search` / `history` 返回的是**已排版好的一行行文本**
（`[2026-12-14 01:46] 同学A: 明天见`），不是结构化记录。
这里把它解析回字段，同时保留原文 —— 解析失败的条目不会被丢掉，
助手仍然能看到原句。

为什么不自己解密数据库
--------------------
解密 + 消息表解析 + zstd 内容解压 + 群成员昵称解析 这一整条链路
wechat-cli 已经做对了。这里再实现一遍只会引入两套口径。
"""

from __future__ import annotations

import glob
import os
import re
import time
from typing import Any

from .cli import WechatCliError, is_ready, run_cli

_SESSION_CACHE: dict[str, Any] = {"ts": 0.0, "rows": []}
_SESSION_CACHE_TTL = 60.0

# 单次最多返回多少条（进模型上下文的部分，与 assistant.MAX_TOOL_RESULTS 对齐）
MAX_ROWS = 20

# `[时间] [聊天名] 发送者: 正文`（search）/ `[时间] 发送者: 正文`（history）
#
# 两种格式必须以命令来源区分：history 的正文本身就可能是 `[表情]`、`[图片]`
# 这类带方括号的内容，若统一按 search 解析会把正文误当聊天名。
_ENTRY_RE = re.compile(
    r"^\[(?P<time>[^\]]{4,20})\](?: \[(?P<chat>[^\]]+)\])? ?(?P<rest>.*)$",
    re.S,
)
_ENTRY_NO_CHAT_RE = re.compile(r"^\[(?P<time>[^\]]{4,20})\] ?(?P<rest>.*)$", re.S)
# 正文里 `名字: 内容` —— 名字不含空白、不超过 32 字，避免把整句话误切成发送者
_WHO_RE = re.compile(r"^(?P<who>[^:\s]{1,32}): (?P<text>.*)$", re.S)


def _parse_entry(line: str, *, has_chat: bool = False) -> dict[str, Any]:
    """把一行排版文本拆成 {time, chat, sender, content}，并保留原文。

    has_chat=True 用于 `search` 的输出（第二段是聊天名），
    False 用于 `history`（没有聊天名段）。
    """
    entry: dict[str, Any] = {
        "time": "",
        "chat": "",
        "sender": "",
        "content": line,
        "raw": line,
    }
    m = (_ENTRY_RE if has_chat else _ENTRY_NO_CHAT_RE).match(line or "")
    if not m:
        return entry

    entry["time"] = (m.group("time") or "").strip()
    entry["chat"] = (m.group("chat") or "").strip() if has_chat else ""
    rest = (m.group("rest") or "").strip()

    who = _WHO_RE.match(rest)
    if who:
        entry["sender"] = who.group("who")
        entry["content"] = who.group("text").strip()
    else:
        entry["content"] = rest
    return entry


def _clamp(limit: Any, default: int = 10) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, MAX_ROWS))


def status() -> dict[str, Any]:
    """微信读取是否可用；给界面/自检用。"""
    ok, reason = is_ready()
    return {"ready": ok, "reason": reason}


def detect_db_dir() -> str | None:
    """从 `%APPDATA%\\Tencent\\xwechat\\config\\*.ini` 找微信数据根目录。

    ini 里写的是"微信数据根"，例如 `D:\\WeChatData`；真正的库在
    `<根>\\xwechat_files\\<wxid>_<suffix>\\db_storage`。
    多账号时按 session 目录的修改时间挑最近用过的那个。
    """
    appdata = os.environ.get("APPDATA", "")
    config_dir = os.path.join(appdata, "Tencent", "xwechat", "config")
    if not os.path.isdir(config_dir):
        return None

    roots: list[str] = []
    for ini in glob.glob(os.path.join(config_dir, "*.ini")):
        try:
            text = open(ini, "r", encoding="utf-8", errors="ignore").read(1024).strip()
        except OSError:
            continue
        if text and os.path.isdir(text) and not any(c in text for c in "\n\r\x00"):
            roots.append(text)

    candidates: list[str] = []
    for root in roots:
        candidates.extend(
            p
            for p in glob.glob(os.path.join(root, "xwechat_files", "*", "db_storage"))
            if os.path.isdir(p)
        )
    if not candidates:
        return None

    def latest(path: str) -> float:
        try:
            return os.path.getmtime(os.path.join(path, "session"))
        except OSError:
            return 0.0

    candidates.sort(key=latest, reverse=True)
    return candidates[0]


def list_chats(limit: int = 10) -> dict[str, Any]:
    """最近的微信会话（含未读数、最后一条消息）。"""
    n = _clamp(limit)
    rows = run_cli(["sessions", "--limit", str(n)])
    if not isinstance(rows, list):
        raise WechatCliError("sessions 返回格式不符合预期")

    chats = [
        {
            "chat": r.get("chat") or "",
            "username": r.get("username") or "",
            "is_group": bool(r.get("is_group")),
            "unread": int(r.get("unread") or 0),
            "last_message": (r.get("last_message") or "")[:200],
            "msg_type": r.get("msg_type") or "",
            "sender": r.get("sender") or "",
            "time": r.get("time") or "",
        }
        for r in rows[:n]
    ]
    return {"count": len(chats), "chats": chats}


def find_chats(query: str = "", limit: int = 20) -> dict[str, Any]:
    """按关键词筛选微信群聊与联系人（输入自动补全用）。

    只看最近 12 条会话会漏掉稍早的群（例如输入 "LLM" 找不到未进前几的群）；
    这里同时查最近会话（前 50 条）与 contacts（--query），群聊优先、按 username 去重。
    """
    q = (query or "").strip()
    n = max(1, min(int(limit or 20), 40))
    if not q:
        return list_chats(limit=min(n, MAX_ROWS))

    q_lower = q.lower()
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(username: str, display: str, *, is_group: bool, time_str: str = "", last_msg: str = "") -> None:
        uname = (username or "").strip()
        name = (display or "").strip()
        if not name or uname.startswith("gh_"):
            return
        key = uname or name
        if key in seen:
            return
        seen.add(key)
        merged.append({
            "chat": name,
            "username": uname,
            "is_group": is_group,
            "time": time_str,
            "last_message": last_msg[:120],
        })

    # 1) 最近会话中命中的（60 秒内复用缓存，避免每敲一个字都重读 DB）
    now = time.monotonic()
    if now - _SESSION_CACHE["ts"] < _SESSION_CACHE_TTL and _SESSION_CACHE["rows"]:
        sess_rows = _SESSION_CACHE["rows"]
    else:
        try:
            sess_rows = run_cli(["sessions", "--limit", "50"])
        except WechatCliError:
            sess_rows = []
        if isinstance(sess_rows, list):
            _SESSION_CACHE["ts"] = now
            _SESSION_CACHE["rows"] = sess_rows
    if isinstance(sess_rows, list):
        for r in sess_rows:
            name = str(r.get("chat") or "")
            uname = str(r.get("username") or "")
            if q_lower in name.lower() or q_lower in uname.lower():
                _add(
                    uname,
                    name,
                    is_group=bool(r.get("is_group")) or "@chatroom" in uname,
                    time_str=str(r.get("time") or ""),
                    last_msg=str(r.get("last_message") or ""),
                )

    # 2) 联系人/群聊库中命中的（补齐不在最近 50 条里的群）
    try:
        contact_rows = run_cli(["contacts", "--query", q, "--limit", "40"])
    except WechatCliError:
        contact_rows = []
    if isinstance(contact_rows, list):
        for c in contact_rows:
            uname = str(c.get("username") or "")
            display = str(c.get("remark") or c.get("nick_name") or uname)
            _add(uname, display, is_group="@chatroom" in uname)

    # 群聊排前面，其次保留原有顺序
    merged.sort(key=lambda x: 0 if x["is_group"] else 1)
    sliced = merged[:n]
    return {"query": q, "count": len(sliced), "chats": sliced}


def search_messages(keyword: str, chat: str = "", limit: int = 10) -> dict[str, Any]:
    """按关键词搜微信消息，可限定某个聊天对象。"""
    kw = (keyword or "").strip()
    if not kw:
        raise ValueError("需要给出搜索关键词")

    n = _clamp(limit)
    args = ["search", kw, "--limit", str(n)]
    if (chat or "").strip():
        args += ["--chat", chat.strip()]

    data = run_cli(args)
    if not isinstance(data, dict):
        raise WechatCliError("search 返回格式不符合预期")

    messages = [_parse_entry(line, has_chat=True) for line in (data.get("results") or [])]
    return {
        "scope": data.get("scope") or "",
        "keyword": kw,
        "count": len(messages),
        "messages": messages[:n],
        "failures": data.get("failures") or None,
    }


def chat_history(chat: str, limit: int = 20) -> dict[str, Any]:
    """读某个聊天对象的最近消息。"""
    name = (chat or "").strip()
    if not name:
        raise ValueError("需要给出聊天对象名称或 wxid")

    n = _clamp(limit)
    data = run_cli(["history", name, "--limit", str(n)])
    if not isinstance(data, dict):
        raise WechatCliError("history 返回格式不符合预期")

    messages = [_parse_entry(line) for line in (data.get("messages") or [])]
    return {
        "chat": data.get("chat") or name,
        "username": data.get("username") or "",
        "count": len(messages),
        "messages": messages[:n],
        "failures": data.get("failures") or None,
    }
