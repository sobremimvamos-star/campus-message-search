"""助手接口 —— 界面里的「小通」。

设计要点：

**1. 对话历史由前端保管**

后端**不存**对话历史，每次请求带上完整消息列表。
为什么：这是个单机桌面应用，用户就一个；
把历史放后端意味着要建表、要处理并发、要考虑清理策略，
而前端本来就持有这份数据（要渲染出来）。少一层状态少一类 bug。

代价是每轮都要把历史发上来 —— 但历史很短（前端只保留最近若干轮），
而且省掉的那次数据库往返正好抵掉。

**2. 写操作分两步**

`/chat` 返回的 `pending_action` 只是"我打算这么做"，
真正执行要再调 `/action`。中间隔着用户点确认。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..services.assistant.service import assistant_service

router = APIRouter(prefix="/api/assistant", tags=["助手"])


# ======================================================================
# 请求 / 响应
# ======================================================================
class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class ChatRequest(BaseModel):
    messages: list[Message] = Field(min_length=1, max_length=40)
    context: dict[str, Any] | None = Field(
        None,
        description="界面上下文。传 notice_id 表示用户正打开某条通知，"
                    "助手说「这条」时指的就是它",
    )


class ActionRequest(BaseModel):
    """用户确认后要执行的写操作。"""

    kind: Literal["mark_read", "set_category", "set_status", "add_calendar_task", "sync_wechat_tasks"]
    notice_ids: list[int] = Field(default_factory=list, max_length=200)
    notice_id: int | None = None
    category: str | None = None
    status: Literal["unread", "read", "starred", "ignored"] | None = None
    title: str | None = None
    task_date: str | None = None
    due_time: str | None = None
    chat: str | None = Field(default=None, max_length=100)
    auto_assign: bool = True


# ======================================================================
# 接口
# ======================================================================
@router.get("/status", summary="助手状态")
def status() -> dict[str, Any]:
    """助手当前是哪种模式。

    没配 API Key 时 `mode` 为 `rules` —— 仍然可用，
    支持「这周要交什么」「奖学金有哪些」这类结构化提问。
    """
    return assistant_service.status()


@router.post("/chat", summary="跟助手说话")
def chat(body: ChatRequest) -> dict[str, Any]:
    """处理一轮对话。

    - 配了 API Key：自由提问，助手会自己决定查什么
    - 没配：走规则式解析，支持结构化提问

    返回里的 `pending_action` 非空时，表示助手想做一次修改，
    需要前端弹确认框，用户同意后再调 `POST /api/assistant/action`。
    """
    messages = [m.model_dump() for m in body.messages]
    reply = assistant_service.chat(messages, context=body.context)
    return reply.to_dict()


@router.post("/action", summary="执行助手提议的操作")
def execute_action(body: ActionRequest) -> dict[str, Any]:
    """执行用户在确认框里点过"确定"的操作。

    ⚠️ 这里会**重新校验**参数，不信任请求内容 ——
    前端传来的和模型输出的同样不可信。
    """
    result = assistant_service.execute_action(body.model_dump(exclude_none=True))
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "操作失败")
    return result


@router.get("/tools", summary="助手能用的工具")
def list_tools() -> dict[str, Any]:
    """给调试和答辩演示用：看看助手到底能做什么。"""
    from ..services.assistant import tools as tools_mod

    return {
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
                "mutating": t.mutating,
            }
            for t in tools_mod.TOOL_SPECS
        ]
    }
