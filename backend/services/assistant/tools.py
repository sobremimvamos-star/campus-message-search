"""助手能调用的工具 —— 它和普通聊天机器人的区别就在这里。

=====================================================================
为什么"工具"是这个功能的核心
=====================================================================

一个通用聊天机器人也能聊校园通知，但它只能靠**编**。
这里的价值是：助手能**真的去查这个数据库**，然后把真实结果告诉你，
并且给出通知编号让你点进去核对。

所以「专属」= 工具集。模型负责理解意图和措辞，
数据一律来自工具返回，不来自模型记忆。

=====================================================================
设计约束
=====================================================================

**1. 工具必须是"窄"的**

每个工具只做一件事、参数有限。宽泛的工具有两个问题：
模型容易填错参数，以及出错时无法判断是哪一步错了。

**2. 读操作和写操作分开**

读工具直接执行（查列表、看详情），写工具**不执行**，
只返回一个"待确认动作"交给前端 —— 见 `MUTATING_TOOLS`。

理由：模型可能误解意图。它说"我帮你把这些标为已读"，
但用户说的是"哪些是未读的" —— 直接执行就删掉了用户的信息。
所有改动都要用户点一下确认。

**3. 返回值要"小"**

工具结果会进模型的上下文，所以只给必要字段。
200 条通知的完整记录塞进去既贵又没必要 —— 助手需要的是
"有哪些、叫什么、什么时候截止"，不是全部正文。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from ...ai.schema import ALLOWED_CATEGORIES
from ...repository.calendar_repo import calendar_repo
from ...repository.capture_repo import capture_repo
from ...repository.notice_repo import NoticeQuery, notice_repo
from .. import wechat as wechat_service

# 单次工具调用最多返回多少条（进上下文的部分）
MAX_TOOL_RESULTS = 20


# ======================================================================
# 工具定义（给模型看的说明书）
# ======================================================================
@dataclass(frozen=True, slots=True)
class ToolSpec:
    """一个工具的说明书。"""

    name: str
    description: str
    parameters: dict[str, str]
    mutating: bool = False

    def to_prompt_line(self) -> str:
        params = "、".join(f"{k}（{v}）" for k, v in self.parameters.items())
        return f"- {self.name}: {self.description}\n    参数：{params or '无'}"


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="search_notices",
        description="按关键词搜索通知（标题、发布单位、正文），可叠加筛选条件",
        parameters={
            "query": "关键词，可空",
            "category": f"分类，取值：{'、'.join(ALLOWED_CATEGORIES)}",
            "unread_only": "只要未读，true/false",
            "starred_only": "只要收藏，true/false",
            "deadline_within": "N 天内截止的（整数，如 7）",
            "limit": f"最多返回几条，默认 10，上限 {MAX_TOOL_RESULTS}",
        },
    ),
    ToolSpec(
        name="get_notice",
        description="取某条通知的完整内容（含正文）",
        parameters={"notice_id": "通知编号"},
    ),
    ToolSpec(
        name="get_overview",
        description="看整体情况：总条数、未读数、各分类数量、几天内截止的有几条",
        parameters={},
    ),
    ToolSpec(
        name="get_calendar_tasks",
        description="查看日历任务和待分配池摘要（支持按日期区间查询个人任务与公文通截止项）",
        parameters={
            "start_date": "起始日期 YYYY-MM-DD，可空",
            "end_date": "结束日期 YYYY-MM-DD，可空",
        },
    ),
    # ---- 微信（本地只读，走 wechat-cli） ---------------------------------
    ToolSpec(
        name="list_wechat_chats",
        description="列出最近的微信会话（群/单聊），含未读数与最后一条消息；用户问「微信有什么消息」时先看这个",
        parameters={"limit": f"最多返回几个会话，默认 10，上限 {MAX_TOOL_RESULTS}"},
    ),
    ToolSpec(
        name="search_wechat_messages",
        description="按关键词搜索本地微信聊天记录，可限定某个群或联系人",
        parameters={
            "query": "搜索关键词",
            "chat": "限定聊天对象（群名/备注名/wxid），可空表示全局搜",
            "limit": f"最多返回几条，默认 10，上限 {MAX_TOOL_RESULTS}",
        },
    ),
    ToolSpec(
        name="get_wechat_history",
        description="读取某个微信聊天（群或单聊）的最近消息",
        parameters={
            "chat": "聊天对象（群名/备注名/wxid）",
            "limit": f"最多返回几条，默认 20，上限 {MAX_TOOL_RESULTS}",
        },
    ),
    ToolSpec(
        name="mark_read",
        description="把若干条通知标记为已读",
        parameters={"notice_ids": "通知编号数组"},
        mutating=True,
    ),
    ToolSpec(
        name="set_category",
        description="修正某条通知的分类（会触发偏好学习）",
        parameters={
            "notice_id": "通知编号",
            "category": f"新分类，取值：{'、'.join(ALLOWED_CATEGORIES)}",
        },
        mutating=True,
    ),
    ToolSpec(
        name="star_notice",
        description="收藏或取消收藏某条通知",
        parameters={"notice_id": "通知编号", "starred": "true 收藏 / false 取消"},
        mutating=True,
    ),
    ToolSpec(
        name="add_calendar_task",
        description="把通知或待办事项加入指定日期的日历提醒",
        parameters={
            "title": "日程标题（传了 notice_id 时可省略）",
            "task_date": "日期 YYYY-MM-DD（可空，默认通知截止日或今天）",
            "due_time": "时间 HH:MM（可空）",
            "notice_id": "关联的通知编号（可空）",
            "category": f"分类，可选：{'、'.join(ALLOWED_CATEGORIES)}、个人",
        },
        mutating=True,
    ),
    ToolSpec(
        name="sync_wechat_tasks",
        description="从指定微信群提取近期通知与截止任务，放入待分配池（可选将有截止日的直达日历）",
        parameters={
            "chat": "微信群名或备注名",
            "auto_assign": "有明确截止日期时是否直接加入日历，true/false，默认 true",
        },
        mutating=True,
    ),
)

TOOLS_BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOL_SPECS}
MUTATING_TOOLS: frozenset[str] = frozenset(t.name for t in TOOL_SPECS if t.mutating)


def tools_prompt() -> str:
    """把工具清单渲染成提示词里的一段。"""
    return "\n".join(t.to_prompt_line() for t in TOOL_SPECS)


# ======================================================================
# 工具执行
# ======================================================================
@dataclass(slots=True)
class ToolResult:
    """一次工具调用的结果。"""

    tool: str
    ok: bool
    data: Any = None
    error: str = ""
    # 写操作不直接执行，而是把"要做什么"放在这里等前端确认
    pending_action: dict[str, Any] | None = None

    def to_model_text(self, *, limit: int = MAX_TOOL_RESULTS) -> str:
        """给模型看的文本形式。只给必要字段，控制上下文长度。"""
        if not self.ok:
            return f"[{self.tool}] 失败：{self.error}"

        if self.pending_action:
            return (
                f"[{self.tool}] 需要用户确认后才会执行："
                f"{json.dumps(self.pending_action, ensure_ascii=False)}"
            )

        return f"[{self.tool}] {_summarize(self.data, limit=limit)}"


def _summarize(data: Any, *, limit: int) -> str:
    """把工具返回值压成紧凑文本。"""
    if data is None:
        return "（无结果）"

    if isinstance(data, dict):
        return json.dumps(data, ensure_ascii=False)

    if isinstance(data, list):
        if not data:
            return "（没有匹配的通知）"
        lines = []
        for item in data[:limit]:
            if isinstance(item, dict):
                bits = [f"#{item.get('id')}", item.get("title", "")]
                if item.get("ai_category") or item.get("site_category"):
                    bits.append(f"[{item.get('ai_category') or item.get('site_category')}]")
                if item.get("department"):
                    bits.append(str(item["department"]))
                if item.get("ai_deadline"):
                    bits.append(f"截止{item['ai_deadline']}")
                if item.get("user_status") and item["user_status"] != "unread":
                    bits.append(f"({item['user_status']})")
                lines.append(" ".join(str(b) for b in bits if b))
            else:
                lines.append(str(item))
        more = f"\n（另有 {len(data) - limit} 条未列出）" if len(data) > limit else ""
        return "\n".join(lines) + more

    return str(data)


# ----------------------------------------------------------------------
# 只读工具
# ----------------------------------------------------------------------
def _search_notices(
    *,
    query: str = "",
    category: str = "",
    unread_only: bool = False,
    starred_only: bool = False,
    deadline_within: int | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 10), MAX_TOOL_RESULTS))

    # 分类不在枚举里时忽略它，而不是报错 ——
    # 模型偶尔会造分类，直接失败会让整轮对话卡住
    cat = category if category in ALLOWED_CATEGORIES else None

    q = NoticeQuery(
        category=cat,
        search=(query.strip() if isinstance(query, str) else "") or None,
        unread_only=bool(unread_only),
        starred_only=bool(starred_only),
        deadline_within_days=int(deadline_within) if deadline_within else None,
        # 有截止时间筛选时按截止时间排（用户问"要交什么"，最近的最相关）
        sort="deadline" if deadline_within else "publish_date",
        order="asc" if deadline_within else "desc",
        page=1,
        page_size=limit,
    )
    rows, _ = notice_repo.list(q)

    return [
        {
            "id": r["id"],
            "title": r["title"],
            "ai_category": r.get("ai_category") or r.get("site_category"),
            "department": r.get("department"),
            "ai_deadline": r.get("ai_deadline"),
            "publish_date": r.get("publish_date"),
            "user_status": r.get("user_status"),
            "ai_summary": r.get("ai_summary"),
        }
        for r in rows
    ]


def _get_notice(*, notice_id: int) -> dict[str, Any]:
    row = notice_repo.get(int(notice_id))
    if row is None:
        raise ValueError(f"通知 #{notice_id} 不存在")

    text = row.get("content_text") or ""
    return {
        "id": row["id"],
        "title": row["title"],
        "ai_category": row.get("ai_category") or row.get("site_category"),
        "department": row.get("department"),
        "publish_date": row.get("publish_date"),
        "ai_deadline": row.get("ai_deadline"),
        "ai_summary": row.get("ai_summary"),
        "ai_target_audience": row.get("ai_target_audience"),
        "user_status": row.get("user_status"),
        "url": row.get("url"),
        # 正文截断进上下文：助手要能回答"报名要交什么材料"这类问题，
        # 但整篇塞进去太贵。1200 字够覆盖绝大多数通知的要点。
        "content": text[:1200] + ("…（正文已截断）" if len(text) > 1200 else ""),
        "has_content": bool(text),
    }


def _get_overview() -> dict[str, Any]:
    """整体情况。

    键名用英文，与其余工具保持一致 —— 工具返回的是**数据**，
    「怎么讲给用户听」是渲染层的事（`intent.render_overview_reply`）。
    混用中英键会让调用方猜不到该用哪个。
    """
    s = notice_repo.stats()
    return {
        "total": s["total"],
        "unread": s["unread"],
        "starred": s["starred"],
        "due_within_7_days": s["due_soon"],
        "by_category": {c["category"]: c["count"] for c in s["by_category"]},
        "pending_captures": capture_repo.count_pending(),
        "today": date.today().isoformat(),
    }


def _get_calendar_tasks(
    *,
    start_date: str = "",
    end_date: str = "",
) -> dict[str, Any]:
    from datetime import timedelta

    today = date.today()
    s_date = (start_date or "").strip() or today.isoformat()
    e_date = (end_date or "").strip() or (today + timedelta(days=7)).isoformat()
    tasks = calendar_repo.list_range(s_date, e_date)
    return {
        "start_date": s_date,
        "end_date": e_date,
        "pending_captures": capture_repo.count_pending(),
        "tasks": [
            {
                "id": t["id"],
                "title": t["title"],
                "task_date": t["task_date"],
                "due_time": t["due_time"],
                "status": t["status"],
                "source_type": t["source_type"],
            }
            for t in tasks[:MAX_TOOL_RESULTS]
        ],
    }


# ----------------------------------------------------------------------
# 微信工具（只读，走本地 wechat-cli；不可用时明确告诉模型原因）
# ----------------------------------------------------------------------
def _compact_messages(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只留进上下文需要的字段，丢掉 raw（同一个信息不重复占 token）。"""
    return [
        {
            "time": r.get("time", ""),
            "chat": r.get("chat", ""),
            "sender": r.get("sender", ""),
            "content": (r.get("content") or "")[:300],
        }
        for r in rows
    ]


def _list_wechat_chats(*, limit: int = 10) -> dict[str, Any]:
    data = wechat_service.list_chats(limit)
    return {
        "count": data.get("count", 0),
        "chats": data.get("chats", []),
    }


def _search_wechat_messages(
    *, query: str = "", chat: str = "", limit: int = 10
) -> dict[str, Any]:
    data = wechat_service.search_messages(query, chat=chat, limit=limit)
    return {
        "scope": data.get("scope", ""),
        "keyword": data.get("keyword", ""),
        "count": data.get("count", 0),
        "messages": _compact_messages(data.get("messages", [])),
        "failures": data.get("failures"),
    }


def _get_wechat_history(*, chat: str = "", limit: int = 20) -> dict[str, Any]:
    data = wechat_service.chat_history(chat, limit=limit)
    return {
        "chat": data.get("chat", ""),
        "count": data.get("count", 0),
        "messages": _compact_messages(data.get("messages", [])),
        "failures": data.get("failures"),
    }


# ----------------------------------------------------------------------
# 写工具 —— 只生成"待确认动作"，不执行
# ----------------------------------------------------------------------
def _pending_mark_read(*, notice_ids: list[int]) -> dict[str, Any]:
    ids = [int(i) for i in (notice_ids or [])]
    if not ids:
        raise ValueError("没有指定要标记的通知")

    rows = [notice_repo.get(i) for i in ids]
    titles = [r["title"] for r in rows if r]
    if not titles:
        raise ValueError("这些通知都不存在")

    return {
        "kind": "mark_read",
        "notice_ids": [i for i in ids if notice_repo.get(i)],
        "summary": (
            f"把「{titles[0][:30]}」标记为已读"
            if len(titles) == 1
            else f"把 {len(titles)} 条标记为已读"
        ),
        "titles": titles[:5],
    }


def _pending_set_category(*, notice_id: int, category: str) -> dict[str, Any]:
    if category not in ALLOWED_CATEGORIES:
        raise ValueError(
            f"分类「{category}」不在允许的取值里：{'、'.join(ALLOWED_CATEGORIES)}"
        )
    row = notice_repo.get(int(notice_id))
    if row is None:
        raise ValueError(f"通知 #{notice_id} 不存在")

    return {
        "kind": "set_category",
        "notice_id": int(notice_id),
        "category": category,
        "summary": f"把「{row['title'][:30]}」的分类改为「{category}」",
        "titles": [row["title"]],
        "note": "同时会记住这个偏好，之后同类通知自动归到该分类",
    }


def _pending_star(*, notice_id: int, starred: bool = True) -> dict[str, Any]:
    row = notice_repo.get(int(notice_id))
    if row is None:
        raise ValueError(f"通知 #{notice_id} 不存在")

    return {
        "kind": "set_status",
        "notice_id": int(notice_id),
        "status": "starred" if starred else "read",
        "summary": f"{'收藏' if starred else '取消收藏'}「{row['title'][:30]}」",
        "titles": [row["title"]],
    }


def _pending_add_calendar_task(
    *,
    title: str = "",
    task_date: str = "",
    due_time: str = "",
    notice_id: int | None = None,
    category: str = "",
) -> dict[str, Any]:
    final_title = (title or "").strip()
    final_cat = (category or "").strip()
    final_date = (task_date or "").strip()
    nid: int | None = int(notice_id) if notice_id is not None else None

    if nid is not None:
        row = notice_repo.get(nid)
        if row is None:
            raise ValueError(f"通知 #{nid} 不存在")
        if not final_title:
            final_title = row["title"]
        if not final_date:
            final_date = str(row.get("ai_deadline") or "")
        if not final_cat:
            final_cat = str(row.get("ai_category") or row.get("site_category") or "公文通")

    if not final_title:
        raise ValueError("需要给出要加入日历的任务标题或通知编号")

    if not final_date:
        final_date = date.today().isoformat()
    else:
        try:
            final_date = date.fromisoformat(final_date[:10]).isoformat()
        except ValueError as e:
            raise ValueError(f"日期格式应为 YYYY-MM-DD：{final_date}") from e

    if not final_cat:
        final_cat = "个人"

    return {
        "kind": "add_calendar_task",
        "title": final_title[:200],
        "task_date": final_date,
        "due_time": (due_time or "").strip()[:20],
        "category": final_cat[:20],
        "notice_id": nid,
        "summary": f"把「{final_title[:28]}」加入 {final_date} 的日历",
        "titles": [final_title],
    }


def _pending_sync_wechat_tasks(*, chat: str, auto_assign: bool = True) -> dict[str, Any]:
    chat_name = (chat or "").strip()
    if not chat_name:
        raise ValueError("需要指定微信群或联系人名称")

    from ..wechat import is_ready

    ok, reason = is_ready()
    if not ok:
        raise ValueError(f"微信读取未就绪：{reason}")

    auto_flag = bool(auto_assign)
    mode_note = "有明确截止日将直达日历，其余进入待分配池" if auto_flag else "全部放入待分配池"
    return {
        "kind": "sync_wechat_tasks",
        "chat": chat_name[:100],
        "auto_assign": auto_flag,
        "summary": f"从微信「{chat_name[:24]}」同步提取群通知（{mode_note}）",
        "titles": [f"微信群：{chat_name}"],
    }


# ----------------------------------------------------------------------
# 执行
# ----------------------------------------------------------------------
_READ_TOOLS: dict[str, Callable[..., Any]] = {
    "search_notices": _search_notices,
    "get_notice": _get_notice,
    "get_overview": _get_overview,
    "get_calendar_tasks": _get_calendar_tasks,
    "list_wechat_chats": _list_wechat_chats,
    "search_wechat_messages": _search_wechat_messages,
    "get_wechat_history": _get_wechat_history,
}

_MUTATING_TOOLS: dict[str, Callable[..., dict[str, Any]]] = {
    "mark_read": _pending_mark_read,
    "set_category": _pending_set_category,
    "star_notice": _pending_star,
    "add_calendar_task": _pending_add_calendar_task,
    "sync_wechat_tasks": _pending_sync_wechat_tasks,
}


def execute(tool: str, args: dict[str, Any] | None = None) -> ToolResult:
    """执行一次工具调用。

    未知工具、参数错误都不抛异常，而是返回 ok=False 的结果 ——
    模型看到错误信息后会自己改正重试，比整轮对话崩掉好。
    """
    args = args or {}

    if tool in _READ_TOOLS:
        try:
            return ToolResult(tool=tool, ok=True, data=_READ_TOOLS[tool](**args))
        except TypeError as e:
            return ToolResult(tool=tool, ok=False, error=f"参数不对：{e}")
        except Exception as e:  # noqa: BLE001 - 工具失败不该中断整轮对话
            return ToolResult(tool=tool, ok=False, error=f"{type(e).__name__}: {e}")

    if tool in _MUTATING_TOOLS:
        try:
            return ToolResult(
                tool=tool, ok=True, pending_action=_MUTATING_TOOLS[tool](**args)
            )
        except TypeError as e:
            return ToolResult(tool=tool, ok=False, error=f"参数不对：{e}")
        except Exception as e:  # noqa: BLE001
            return ToolResult(tool=tool, ok=False, error=f"{type(e).__name__}: {e}")

    return ToolResult(
        tool=tool,
        ok=False,
        error=f"没有这个工具。可用工具：{'、'.join(TOOLS_BY_NAME)}",
    )
