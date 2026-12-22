"""助手编排 —— 规则式查询与模型对话的统一入口。

=====================================================================
两条路径，一个出口
=====================================================================

    没配 Key  →  intent.parse()  →  tools.execute()  →  render_*()
    配了 Key  →  模型选工具 → tools.execute() → 模型总结

两条路径**共用同一套工具**（`tools.py`）。这不是巧合，是刻意的：
无论走哪条路，答案都来自同一个真实数据源，
不会出现"配了 Key 之后数据口径变了"这种问题。

=====================================================================
为什么模型走"JSON 动作"而不是原生 function calling
=====================================================================

本项目面向 [OI] 兼容接口，而**不是所有兼容端点都支持原生工具调用**。
硬依赖它会让一部分用户直接不可用。

改成"让模型输出一个 JSON 动作，由我们来执行"——
本质上是同一件事，但**任何能返回 JSON 的模型都能用**。
这与项目里分类提示词的做法一致（强制 JSON Schema + 宽容解析 + 严格校验）。

代价是模型看不到工具的原生 schema，只能看提示词里的文字说明，
所以参数填错要多一次往返。用 `MAX_STEPS` 限制住成本。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ...ai.llm_client import LLMCallError, client_from_settings
from ...ai.schema import extract_json
from ...config import settings
from ...repository.settings_repo import settings_repo
from . import intent as intent_mod
from . import tools as tools_mod

# 一次对话最多几次工具往返。超过就强制收尾 —— 控制 token 成本。
MAX_STEPS = 3

# 助手提示词版本（与分类提示词分开管理）
DEFAULT_PROMPT_VERSION = "v1"

# 保留多少轮历史进上下文。太长既贵又容易让模型跑偏。
MAX_HISTORY_TURNS = 8


@dataclass(slots=True)
class AssistantReply:
    """一次助手回复。"""

    reply: str
    mode: str = "rules"                  # rules / llm
    citations: list[int] = field(default_factory=list)
    pending_action: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    tokens: int = 0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "reply": self.reply,
            "mode": self.mode,
            "citations": self.citations,
            "pending_action": self.pending_action,
            "steps": self.steps,
            "tokens": self.tokens,
            "error": self.error,
        }


class AssistantService:
    """助手。"""

    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """助手当前可用哪种模式。"""
        client = client_from_settings(settings_repo.get)
        configured = bool(client and client.configured)
        return {
            "available": True,               # 规则模式永远可用
            "mode": "llm" if configured else "rules",
            "llm_configured": configured,
            "prompt_version": DEFAULT_PROMPT_VERSION,
            "max_steps": MAX_STEPS,
            "tools": [t.name for t in tools_mod.TOOL_SPECS],
            "hint": (
                "已接入大模型，可以自由提问"
                if configured
                else "未配置大模型，当前支持结构化提问"
                "（如「这周要交什么」「奖学金有哪些」），"
                "也能帮你标记已读、收藏、改分类"
            ),
        }

    # ------------------------------------------------------------------
    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        context: dict[str, Any] | None = None,
    ) -> AssistantReply:
        """处理一轮对话。

        Args:
            messages: 完整对话历史，最后一条是用户这次说的话
            context: 界面上下文，如 {"notice_id": 42}（用户正打开某条通知）
        """
        messages = [m for m in (messages or []) if m.get("content")]
        if not messages:
            return AssistantReply(reply="想问我点什么？", mode="rules")

        client = client_from_settings(settings_repo.get)
        if client and client.configured:
            try:
                return self._chat_llm(client, messages, context=context)
            except LLMCallError as e:
                # 模型挂了就退回规则模式，而不是整个功能不可用
                fallback = self._chat_rules(messages[-1]["content"], context=context)
                fallback.reply = (
                    f"{fallback.reply}\n\n"
                    f"*（大模型暂时不可用：{e.kind.user_hint}，"
                    f"已用内置规则回答）*"
                )
                return fallback

        return self._chat_rules(messages[-1]["content"], context=context)

    # ==================================================================
    # 规则模式（无需 API Key）
    # ==================================================================
    def _chat_rules(self, text: str, *, context: dict[str, Any] | None = None) -> AssistantReply:
        # ---- 0. 写操作：只生成待确认动作，不动数据 ----
        action = intent_mod.parse_action(text, context)
        if action is not None:
            if action.error:
                return AssistantReply(reply=action.error, mode="rules")
            result = tools_mod.execute(action.tool, action.args)
            if not result.ok:
                return AssistantReply(
                    reply=f"这个操作没做成：{result.error}",
                    mode="rules",
                    error=result.error,
                )
            pa = result.pending_action
            if pa:
                return AssistantReply(
                    reply=f"我需要确认一下：**{pa.get('summary')}**\n\n确认后我就照做。",
                    mode="rules",
                    pending_action=pa,
                    steps=[{"tool": action.tool, "args": action.args}],
                )
            return AssistantReply(reply="好的。", mode="rules")

        parsed = intent_mod.parse(text)

        if parsed.kind == "greeting":
            return AssistantReply(reply=intent_mod.render_greeting_reply(), mode="rules")
        if parsed.kind == "thanks":
            return AssistantReply(reply="不客气，需要再查什么随时说。", mode="rules")

        if parsed.kind == "overview":
            stats = tools_mod.execute("get_overview").data or {}
            return AssistantReply(
                reply=intent_mod.render_overview_reply(stats),
                mode="rules",
                steps=[{"tool": "get_overview", "args": {}}],
            )

        if parsed.kind == "wechat":
            return self._chat_wechat_rules(parsed)

        if parsed.kind == "unknown":
            return AssistantReply(
                reply=intent_mod.render_unknown_reply(),
                mode="rules",
            )

        args: dict[str, Any] = {"limit": 10}
        if parsed.query:
            args["query"] = parsed.query
        if parsed.category:
            args["category"] = parsed.category
        if parsed.unread_only:
            args["unread_only"] = True
        if parsed.starred_only:
            args["starred_only"] = True
        if parsed.deadline_within:
            args["deadline_within"] = parsed.deadline_within

        result = tools_mod.execute("search_notices", args)
        if not result.ok:
            return AssistantReply(
                reply=f"查询出错了：{result.error}", mode="rules", error=result.error
            )

        rows = result.data or []
        # 单独查一次总数（工具返回的是截断后的列表）
        total = len(rows)
        if rows:
            from ...repository.notice_repo import NoticeQuery, notice_repo

            q = NoticeQuery(
                category=parsed.category or None,
                search=parsed.query or None,
                unread_only=parsed.unread_only,
                starred_only=parsed.starred_only,
                deadline_within_days=parsed.deadline_within,
                page=1,
                page_size=1,
            )
            _, total = notice_repo.list(q)

        return AssistantReply(
            reply=intent_mod.render_search_reply(parsed, rows, total),
            mode="rules",
            citations=[r["id"] for r in rows[:8]],
            steps=[{"tool": "search_notices", "args": args}],
        )

    def _chat_wechat_rules(self, parsed) -> AssistantReply:
        """规则模式下的微信查询：按（聊天对象 / 关键词 / 全部）三选一。"""
        from ..wechat import is_ready

        ok, reason = is_ready()
        if not ok:
            return AssistantReply(
                reply=f"微信读取还没打通：{reason}",
                mode="rules",
                error=reason,
            )

        if parsed.chat:
            tool, args = "get_wechat_history", {"chat": parsed.chat, "limit": 10}
        elif parsed.query:
            tool, args = "search_wechat_messages", {"query": parsed.query, "limit": 10}
        else:
            tool, args = "list_wechat_chats", {"limit": 10}

        result = tools_mod.execute(tool, args)
        if not result.ok:
            return AssistantReply(
                reply=f"查微信出错了：{result.error}", mode="rules", error=result.error
            )

        data = result.data or {}
        # 「微信未读消息」——只是要未读的会话，就地过滤，不必再查一次
        if tool == "list_wechat_chats" and getattr(parsed, "unread_only", False):
            chats = [c for c in (data.get("chats") or []) if c.get("unread")]
            data = {"count": len(chats), "chats": chats}

        return AssistantReply(
            reply=intent_mod.render_wechat_reply(parsed, data),
            mode="rules",
            steps=[{"tool": tool, "args": args}],
        )

    # ==================================================================
    # 模型模式
    # ==================================================================
    def _chat_llm(
        self,
        client,
        messages: list[dict[str, str]],
        *,
        context: dict[str, Any] | None,
    ) -> AssistantReply:
        convo: list[dict[str, str]] = [
            {"role": "system", "content": self._system_prompt(context=context)}
        ]
        # 只带最近若干轮，且必须保证第一条是 user
        history = messages[-MAX_HISTORY_TURNS * 2 :]
        while history and history[0].get("role") != "user":
            history = history[1:]
        convo.extend(
            {"role": m["role"], "content": m["content"]} for m in history
        )

        steps: list[dict[str, Any]] = []
        total_tokens = 0
        last_error = ""

        for step_idx in range(MAX_STEPS + 1):
            resp = client.chat(convo, temperature=0.2, max_tokens=700, json_mode=True)
            total_tokens += int(getattr(resp, "total_tokens", 0) or 0)

            action = self._parse_action(resp.content)
            if action is None:
                text = (resp.content or "").strip()
                # 只有"明显不是 JSON / 工具标记"的纯文本才当答案收下。
                # ⚠️ 实测模型会吐出 `{"}` 或 `<｜DSML｜ calls>` 这类结构化片段 ——
                #    直接把原文当答案，用户就看到一串乱码。宁可让它重写一次。
                looks_like_structured = (
                    text.startswith("{")
                    or text.startswith("[")
                    or text.startswith("```")
                    or '"action"' in text
                    or "DSML" in text
                    or "<tool_call>" in text
                )
                if text and not looks_like_structured:
                    return AssistantReply(
                        reply=text, mode="llm", steps=steps, tokens=total_tokens
                    )
                last_error = "模型返回了无法解析的内容"
                convo.append({"role": "assistant", "content": resp.content or ""})
                convo.append(
                    {
                        "role": "user",
                        "content": (
                            '请只输出一个合法 JSON 对象，例如 '
                            '{"action":"answer","text":"...","citations":[]}。'
                        ),
                    }
                )
                continue

            if action.get("action") == "answer":
                return AssistantReply(
                    reply=str(action.get("text") or "").strip() or "（没有内容）",
                    mode="llm",
                    citations=self._clean_citations(action.get("citations")),
                    steps=steps,
                    tokens=total_tokens,
                )

            if step_idx >= MAX_STEPS:
                last_error = f"查了 {MAX_STEPS} 次还没得出结论"
                break

            # ---- 工具调用 ----
            tool = str(action.get("action") or "")
            args = action.get("args") if isinstance(action.get("args"), dict) else {}
            result = tools_mod.execute(tool, args)

            steps.append(
                {
                    "tool": tool,
                    "args": args,
                    "ok": result.ok,
                    "error": result.error,
                }
            )

            if result.pending_action:
                # 写操作：不执行，直接把确认卡交给用户。
                # 不再让模型继续说话 —— 它已经说明了要做什么。
                return AssistantReply(
                    reply=(
                        f"我需要确认一下：**{result.pending_action.get('summary')}**"
                    ),
                    mode="llm",
                    citations=[],
                    pending_action=result.pending_action,
                    steps=steps,
                    tokens=total_tokens,
                )

            # 把工具结果喂回去，让模型继续
            convo.append({"role": "assistant", "content": resp.content})
            tool_msg = result.to_model_text()
            if step_idx == MAX_STEPS - 1:
                tool_msg += (
                    '\n\n（注意：工具调用次数已满，下一条请直接用 '
                    '{"action":"answer","text":"...","citations":[...]} 给出最终答复，不要再调用工具。）'
                )
            convo.append({"role": "user", "content": tool_msg})
        else:
            last_error = f"查了 {MAX_STEPS} 次还没得出结论"

        # 循环用尽 / 出错：退回规则模式，至少给用户一个有用的答案
        fallback = self._chat_rules(messages[-1]["content"], context=context)
        fallback.steps = steps
        fallback.tokens = total_tokens
        if last_error:
            fallback.reply = f"{fallback.reply}\n\n*（{last_error}）*"
        return fallback

    # ------------------------------------------------------------------
    def _system_prompt(self, *, context: dict[str, Any] | None) -> str:
        path = settings.prompts_dir / f"assistant_{DEFAULT_PROMPT_VERSION}.md"
        try:
            template = path.read_text(encoding="utf-8")
        except OSError:
            template = "你是校园消息检索的助手。可用工具：\n{{TOOLS}}"

        prompt = (
            template.replace("{{TOOLS}}", tools_mod.tools_prompt())
            .replace("{{TODAY}}", date.today().isoformat())
        )

        # 界面上下文：用户正打开某条通知时，让助手知道"这条"指什么
        notice_id = (context or {}).get("notice_id")
        if notice_id:
            row = tools_mod.execute("get_notice", {"notice_id": int(notice_id)})
            if row.ok:
                prompt += (
                    f"\n\n## 当前上下文\n\n"
                    f"用户此刻正在看这条通知（他说「这条」时指的就是它）：\n"
                    f"{row.to_model_text()}"
                )

        # 上一次回答列出的编号 —— 「第 N 条」要靠它映射到真实 id。
        # ⚠️ 不给这份表，模型会把"第 1 条"当成公告编号 id=1，
        #    实测就出过这个错：它去操作了 id=1 而不是结果里的第一条。
        citations = [c for c in ((context or {}).get("citations") or [])
                     if str(c).isdigit()]
        if citations:
            lines = []
            for i, cid in enumerate(citations[:20], 1):
                row = tools_mod.execute("get_notice", {"notice_id": int(cid)})
                title = (row.data or {}).get("title", "") if row.ok else ""
                lines.append(f"{i}. id={int(cid)} {title[:40]}")
            prompt += (
                "\n\n## 最近一次回答列出的通知\n\n"
                "用户说「第 N 条」时，指的是下面序号 N 对应的 **id**：\n"
                + "\n".join(lines)
            )
        return prompt

    # ------------------------------------------------------------------
    @staticmethod
    def _parse_action(raw: str) -> dict[str, Any] | None:
        """解析模型输出的 JSON 动作（并兼容 DeepSeek 系列偶发的 `<｜DSML｜ invoke>` 工具标记）。

        宽容解析：模型经常包 ```json 代码块、加解释性前缀，或在兼容模型中输出 DSML XML，
        这与分类提示词那边踩过的坑一样（见 HANDOFF 坑 #13）。
        """
        if not raw:
            return None
        try:
            obj = extract_json(raw)
        except Exception:  # noqa: BLE001 - 解析失败不是异常情况，是要处理的情况
            obj = None
        if isinstance(obj, dict) and obj.get("action"):
            return obj

        # 兼容 DeepSeek `<｜DSML｜ invoke name="...">...</｜DSML｜ invoke>` 标记
        dsml_match = re.search(
            r"<[｜|]DSML[｜|]\s*invoke\s+name=[\"']([^\"']+)[\"'][^>]*>(.*?)</[｜|]DSML[｜|]\s*invoke>",
            raw,
            re.DOTALL,
        )
        if dsml_match:
            tool_name = dsml_match.group(1).strip()
            body = dsml_match.group(2)
            args: dict[str, Any] = {}
            for pm in re.finditer(
                r"<[｜|]DSML[｜|]\s*parameter\s+name=[\"']([^\"']+)[\"'](?:\s+string=[\"']([^\"']*)[\"'])?[^>]*>(.*?)</[｜|]DSML[｜|]\s*parameter>",
                body,
                re.DOTALL,
            ):
                pname = pm.group(1).strip()
                is_str_flag = (pm.group(2) or "").strip().lower()
                pval_raw = pm.group(3).strip()
                val: Any = pval_raw
                if is_str_flag == "false":
                    low = pval_raw.lower()
                    if low == "true":
                        val = True
                    elif low == "false":
                        val = False
                    elif re.fullmatch(r"-?\d+", pval_raw):
                        val = int(pval_raw)
                    elif pval_raw.startswith("[") or pval_raw.startswith("{"):
                        try:
                            val = json.loads(pval_raw)
                        except ValueError:
                            pass
                args[pname] = val
            if tool_name:
                return {"action": tool_name, "args": args}

        return None

    @staticmethod
    def _clean_citations(value: Any) -> list[int]:
        """清洗引用编号。

        ⚠️ 模型可能编出不存在的编号 —— 前端会拿它去跳转，
        编号错了就是一次误导。所以这里**逐个核对是否真实存在**。
        """
        if not isinstance(value, (list, tuple)):
            return []

        from ...repository.notice_repo import notice_repo

        out: list[int] = []
        for v in value:
            try:
                nid = int(v)
            except (TypeError, ValueError):
                continue
            if nid in out:
                continue
            if notice_repo.get(nid) is not None:
                out.append(nid)
        return out[:10]

    # ==================================================================
    # 执行用户确认过的写操作
    # ==================================================================
    def execute_action(self, action: dict[str, Any]) -> dict[str, Any]:
        """执行前端确认过的写操作。

        ⚠️ 参数一律**重新校验**，不信任前端传来的内容 ——
        前端传来的东西和模型输出一样，都是不可信输入。
        """
        kind = (action or {}).get("kind")
        from ...repository.notice_repo import notice_repo

        if kind == "mark_read":
            ids = [
                int(i)
                for i in (action.get("notice_ids") or [])
                if str(i).isdigit() and notice_repo.get(int(i)) is not None
            ]
            if not ids:
                return {"ok": False, "message": "没有有效的通知编号"}
            n = notice_repo.set_user_status_bulk(ids, "read")
            return {"ok": True, "message": f"已把 {n} 条标记为已读", "affected": n}

        if kind == "set_category":
            nid = int(action.get("notice_id") or 0)
            cat = str(action.get("category") or "")
            from ...ai.schema import ALLOWED_CATEGORIES

            if cat not in ALLOWED_CATEGORIES:
                return {"ok": False, "message": f"分类「{cat}」不合法"}
            if notice_repo.get(nid) is None:
                return {"ok": False, "message": f"通知 #{nid} 不存在"}

            from ..ai_service import ai_service

            res = ai_service.correct_category(nid, cat)
            return {
                "ok": True,
                "message": f"已改为「{cat}」",
                "affected": 1,
                "learned_rules": res.get("learned_rules", []),
            }

        if kind == "set_status":
            nid = int(action.get("notice_id") or 0)
            status = str(action.get("status") or "")
            if status not in ("unread", "read", "starred", "ignored"):
                return {"ok": False, "message": f"状态「{status}」不合法"}
            if not notice_repo.set_user_status(nid, status):
                return {"ok": False, "message": f"通知 #{nid} 不存在"}
            label = {"starred": "已收藏", "read": "已取消收藏"}.get(status, "已更新")
            return {"ok": True, "message": label, "affected": 1}

        if kind == "add_calendar_task":
            from ...repository.calendar_repo import calendar_repo

            title = str(action.get("title") or "").strip()
            task_date = str(action.get("task_date") or "").strip() or date.today().isoformat()
            due_time = str(action.get("due_time") or "").strip()
            cat = str(action.get("category") or "个人").strip() or "个人"
            nid = action.get("notice_id")
            if nid is not None:
                nid = int(nid)
                row = notice_repo.get(nid)
                if row is None:
                    return {"ok": False, "message": f"通知 #{nid} 不存在"}
                if not title:
                    title = row["title"]
            if not title:
                return {"ok": False, "message": "缺少日程标题"}
            try:
                task_date = date.fromisoformat(task_date[:10]).isoformat()
            except ValueError:
                return {"ok": False, "message": f"日期格式无效：{task_date}"}

            task = calendar_repo.create(
                title=title,
                task_date=task_date,
                due_time=due_time,
                category=cat,
                source_type="notice" if nid else "manual",
                notice_id=nid,
            )
            return {
                "ok": True,
                "message": f"已将「{title[:24]}」加入 {task_date} 的日历",
                "affected": 1,
                "task": task,
            }

        if kind == "sync_wechat_tasks":
            chat_name = str(action.get("chat") or "").strip()
            if not chat_name:
                return {"ok": False, "message": "缺少微信群或联系人名称"}

            from ..wechat import WechatCliError, ingest_chat_to_captures

            auto_flag = bool(action.get("auto_assign", True))
            try:
                res = ingest_chat_to_captures(
                    chat_name,
                    only_actionable=True,
                    auto_assign=auto_flag,
                )
            except (WechatCliError, ValueError) as e:
                return {"ok": False, "message": f"同步失败：{e}"}

            created_n = res["created_count"]
            assigned_n = res["assigned_count"]
            dup_n = res["skipped_duplicates"]
            if created_n == 0:
                msg = (
                    f"已检查「{res['chat']}」（{dup_n} 条已在工作台，其余为日常闲聊）"
                    if dup_n
                    else f"在「{res['chat']}」近 {res['fetched_count']} 条消息里未发现新的待办通知"
                )
            else:
                msg = f"已从「{res['chat']}」提取 {created_n} 条待办（{assigned_n} 条有截止日已直达日历）"
            return {
                "ok": True,
                "message": msg,
                "affected": created_n,
                "sync": res,
            }

        return {"ok": False, "message": f"不认识的操作：{kind}"}


# 全局单例
assistant_service = AssistantService()
