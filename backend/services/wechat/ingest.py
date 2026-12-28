"""微信聊天消息 → 待分配任务池 / 日历的一体化桥接服务。

把「小通能查微信」再往前推进一步：
    选中群聊（如班级群 / 课程群）→ 拉取近期消息 → 过滤闲聊/拍一拍与已入库去重
    → 已配大模型时由 AI 批量梳理合并并过滤闲聊；未配 Key 时走离线规则兜底
    → 写入待分配池（可选：有明确截止日的直达日历）
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date
from typing import Any

from ...ai.llm_client import LLMCallError, LLMClient, client_from_settings
from ...ai.schema import ALLOWED_CATEGORIES, extract_json
from ...repository.capture_repo import capture_repo
from ...repository.settings_repo import settings_repo
from ..capture_service import (
    _clean_text,
    _derive_task_fields,
    capture_service,
    split_raw_text_into_chunks,
)
from ..capture_state import capture_state
from .service import chat_history

# 微信群里常见的纯礼貌确认 / 媒体占位 / 拍一拍 / 无实质内容行
_TRIVIAL_MSG_RE = re.compile(
    r"^(?:"
    r"\[(?:图片|表情|动画表情|语音|视频|位置|文件|分享|链接|链接/文件|通话|撤回了一条消息)\]"
    r"|\(压缩内容\)"
    r"|收到[!！。~～]*|好的[!！。~～]*|好[!！。~～]*|ok[!！。]*|OK[!！。]*"
    r"|谢谢[!！。~～]*|感谢[!！。~～]*|辛苦了?[!！。~～]*|嗯+[啊哈~～]*"
    r"|哈{2,}[啊呀]*|已(?:交|填|签|发|收|报名|提交)[!！。]*"
    r"|[1-9①②③④⑤👍👌🙏]"
    r")$",
    re.IGNORECASE,
)

# 微信「拍一拍」与撤回/XML 系统消息
_PAT_SYSTEM_RE = re.compile(
    r'^(?:\[[^\]]+\]\s*)?(?:"[^"]{1,40}"\s*拍了拍\s*"|<\?xml\b|<sysmsg\b)|type="revokemsg"',
    re.IGNORECASE,
)


def _trace_entry(chat_name: str, msg: dict[str, Any], content: str, reason: str) -> dict[str, str]:
    preview = re.sub(r"\s+", " ", (content or "").strip())
    if len(preview) > 120:
        preview = preview[:119] + "…"
    return {
        "chat": chat_name,
        "time": str(msg.get("time") or "").strip(),
        "sender": str(msg.get("sender") or "").strip(),
        "content": preview or "(空消息)",
        "reason": reason,
    }

# 去掉纯前缀标签如 `[链接/文件]` 再做关键词判断，避免标签词本身误触发
_LEADING_TAG_RE = re.compile(r"^(?:\[[^\]]{1,12}\]\s*)+")

# 校园通知 / 截止任务强提示词：命中之一即视为具有可操作性的潜在任务
_ACTIONABLE_HINT_RE = re.compile(
    r"(?:"
    r"通知|截止|提交|报名|收集|填写|填报|交一下|上交|发给|发送至|开会|会议"
    r"|答辩|考试|补考|测验|期末考核|实验报告|作业|比赛|竞赛|奖学金|评优|答疑"
    r"|选课|报销|签字|盖章|汇总|确认|核对|打卡|材料|表格|清单|名单|ddl|DDL|务必|前交"
    r")"
)

# 明确“时间约束词”，避免「等我明天复活」「明天办银行卡」误判成通知截止日
_DEADLINE_CUE_RE = re.compile(r"(?:截止|前交|之前|前提交|前填|前报|前完成|ddl|DDL|\d{1,2}[:：]\d{2})")


def _msg_ref_date(time_str: str) -> date:
    """尽量按消息发送日期作为相对时间（如「明天/本周五」）推算基准。"""
    s = (time_str or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            pass
    return date.today()


def _is_actionable(text: str, fields: dict[str, Any]) -> bool:
    """判断一条经规则拆解的消息是否像「待办 / 通知」而非纯闲聊。"""
    stripped = _LEADING_TAG_RE.sub("", text or "").strip()
    if not stripped:
        return False
    if _ACTIONABLE_HINT_RE.search(stripped):
        return True
    if fields.get("suggested_category") and fields.get("suggested_category") != "其他":
        return True
    if (fields.get("deadline") or fields.get("due_time")) and _DEADLINE_CUE_RE.search(stripped):
        return True
    return False


def _format_source_context(chat_name: str, msg: dict[str, Any], body: str) -> str:
    time_s = (msg.get("time") or "").strip()
    sender = (msg.get("sender") or "").strip()
    prefix_parts = [p for p in (f"[微信·{chat_name}]", time_s, sender) if p]
    header = " ".join(prefix_parts)
    clean_body = (body or "").strip()
    if not header:
        return clean_body
    return f"{header}：\n{clean_body}" if clean_body else header


def _llm_organize_group_messages(
    chat_name: str,
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """用已配置的大模型一次性梳理多条群消息：剔除闲聊、提炼规范待办并推算截止日期。"""
    if not candidates:
        return None
    base_client = client_from_settings(settings_repo.get)
    if not base_client or not base_client.configured:
        return None

    fast_client = LLMClient(
        base_url=base_client.base_url,
        api_key=base_client.api_key,
        model=base_client.model,
        timeout=min(float(base_client.timeout or 60.0), 20.0),
        max_retries=1,
    )
    cats = "、".join(ALLOWED_CATEGORIES)
    lines = []
    for i, c in enumerate(candidates):
        msg = c["msg"]
        lines.append(
            f"[{i}] ({msg.get('time') or date.today().isoformat()}) "
            f"{msg.get('sender') or '群成员'}: {c['cleaned'][:400]}"
        )
    joined = "\n".join(lines)[:4500]
    prompt = (
        f"下面是从微信群「{chat_name}」拉取的近期聊天记录（每条开头括号内为发送时间）：\n\n"
        f"{joined}\n\n"
        "请你作为校园日程助手筛选整理：\n"
        "1. **严格过滤掉所有日常闲聊、吐槽、拍一拍、问候、与校园/工作待办无关的对话**（如“明天办银行卡”“等我明天复活”等个人闲聊不要输出）。\n"
        "2. 只提取**真正需要关注或执行的通知、提交、报名、收集、会议、考核/截止事项**；如果多条消息说的是同一件事，可合并为一条。\n"
        "3. 若没有任何值得记录的任务，返回 {\"tasks\":[]}。\n"
        "4. 返回严格 JSON：\n"
        '{"tasks":[{"source_idx":0,"title":"简明可执行标题(<=36字)","content":"提炼后的完整要求与注意事项","deadline":"YYYY-MM-DD或null","due_time":"HH:MM或空串","category":"分类"}]}\n'
        f"分类只能从 [{cats}] 选择。相对时间请结合该条消息的发送日期推算为准确 YYYY-MM-DD。"
    )
    try:
        resp = fast_client.chat(
            [{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=1100,
            json_mode=True,
        )
        obj = extract_json(resp.content)
        raw_tasks = obj.get("tasks") if isinstance(obj, dict) else None
        if not isinstance(raw_tasks, list):
            return None

        out: list[dict[str, Any]] = []
        for item in raw_tasks[:12]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()[:60]
            if not title:
                continue
            try:
                src_idx = int(item.get("source_idx", 0))
            except (TypeError, ValueError):
                src_idx = 0
            if src_idx < 0 or src_idx >= len(candidates):
                src_idx = 0
            dl_raw = item.get("deadline")
            dl_val: str | None = None
            if isinstance(dl_raw, str) and dl_raw.strip() and dl_raw.strip().lower() != "null":
                try:
                    dl_val = date.fromisoformat(dl_raw.strip()[:10]).isoformat()
                except ValueError:
                    dl_val = None
            due_raw = str(item.get("due_time") or "").strip()
            due_val = due_raw if re.match(r"^\d{1,2}:\d{2}$", due_raw) else ""
            cat = str(item.get("category") or "其他").strip()
            if cat not in ALLOWED_CATEGORIES:
                cat = "其他"
            out.append(
                {
                    "source_idx": src_idx,
                    "title": title,
                    "content": str(item.get("content") or title).strip(),
                    "deadline": dl_val,
                    "due_time": due_val,
                    "suggested_category": cat,
                }
            )
        return out
    except (LLMCallError, ValueError, TypeError, AttributeError, json.JSONDecodeError):
        return None


def _persist_task(
    *,
    resolved_chat: str,
    source_label: str,
    msg: dict[str, Any],
    fields: dict[str, Any],
    item_hash: str,
    batch_id: str,
    auto_assign: bool,
    also_add_to_inbox: bool,
) -> tuple[dict[str, Any], bool]:
    enriched_content = _format_source_context(resolved_chat, msg, fields["content"])
    item = capture_repo.create(
        title=fields["title"],
        content=enriched_content,
        source_type="wechat_chat",
        source_label=source_label,
        deadline=fields["deadline"],
        due_time=fields["due_time"],
        suggested_category=fields["suggested_category"],
        content_hash=item_hash,
        batch_id=batch_id,
    )
    assigned = False
    if auto_assign and item.get("deadline"):
        assign_res = capture_service.assign(
            int(item["id"]),
            task_date=str(item["deadline"]),
            also_add_to_inbox=also_add_to_inbox,
        )
        assigned = True
        item = capture_repo.get(int(item["id"])) or {
            **item,
            "status": "assigned",
            "assigned_calendar_id": assign_res["calendar_task"]["id"],
        }
    return item, assigned


def ingest_chat_to_captures(
    chat: str,
    *,
    limit: int = 20,
    only_actionable: bool = True,
    auto_assign: bool = False,
    also_add_to_inbox: bool = False,
    use_llm: bool = True,
) -> dict[str, Any]:
    """从指定微信聊天（群/单聊）拉取近期消息并提取任务进待分配池（可选直达日历）。"""
    chat_name = (chat or "").strip()
    if not chat_name:
        raise ValueError("需要指定微信群或联系人名称")

    data = chat_history(chat_name, limit=limit)
    resolved_chat = (data.get("chat") or chat_name).strip()
    messages = data.get("messages") or []

    created: list[dict[str, Any]] = []
    filtered_items: list[dict[str, str]] = []
    skipped_items: list[dict[str, str]] = []
    filtered_count = 0
    skipped_duplicates = 0
    assigned_count = 0

    label_chat = resolved_chat if len(resolved_chat) <= 14 else f"{resolved_chat[:13]}…"
    source_label = f"微信 · {label_chat}"
    batch_id = uuid.uuid4().hex[:12]

    candidates: list[dict[str, Any]] = []
    for msg in messages:
        raw_content = str(msg.get("content") or "").strip()
        cleaned = _clean_text(raw_content)
        if not cleaned or len(cleaned) < 4:
            filtered_count += 1
            filtered_items.append(_trace_entry(resolved_chat, msg, raw_content, "空白/过短"))
            continue
        if _PAT_SYSTEM_RE.search(cleaned) or _PAT_SYSTEM_RE.search(raw_content):
            filtered_count += 1
            filtered_items.append(_trace_entry(resolved_chat, msg, raw_content, "系统/撤回消息"))
            continue
        if _TRIVIAL_MSG_RE.match(cleaned):
            filtered_count += 1
            filtered_items.append(_trace_entry(resolved_chat, msg, raw_content, "闲聊/表情"))
            continue

        msg_time = str(msg.get("time") or "").strip()
        sender = str(msg.get("sender") or "").strip()
        digest = hashlib.sha256(
            f"wechat:{resolved_chat}:{msg_time}:{sender}:{cleaned}".encode("utf-8")
        ).hexdigest()

        if capture_repo.has_hash(digest):
            skipped_duplicates += 1
            skipped_items.append(_trace_entry(resolved_chat, msg, cleaned, "已在工作台"))
            continue

        candidates.append({"msg": msg, "cleaned": cleaned, "digest": digest})

    # 若已配置在线大模型且处于智能筛选模式：优先由 AI 一次性通读群消息、去闲聊并总结
    ai_organized: list[dict[str, Any]] | None = None
    used_mode = "rules"
    if use_llm and only_actionable and candidates:
        ai_organized = _llm_organize_group_messages(resolved_chat, candidates)

    if ai_organized is not None:
        used_mode = "llm"
        used_per_src: dict[int, int] = {}
        kept_src_indices = {int(t["source_idx"]) for t in ai_organized}
        for idx, cand in enumerate(candidates):
            if idx not in kept_src_indices:
                filtered_count += 1
                filtered_items.append(_trace_entry(resolved_chat, cand["msg"], cand["cleaned"], "AI 判定非待办"))
        for fields in ai_organized:
            src_idx = int(fields["source_idx"])
            cand = candidates[src_idx]
            sub_idx = used_per_src.get(src_idx, 0)
            used_per_src[src_idx] = sub_idx + 1
            item_hash = cand["digest"] if sub_idx == 0 else f"{cand['digest']}:{sub_idx}"
            if capture_repo.has_hash(item_hash):
                skipped_duplicates += 1
                skipped_items.append(_trace_entry(resolved_chat, cand["msg"], fields["title"], "已在工作台"))
                continue
            item, assigned = _persist_task(
                resolved_chat=resolved_chat,
                source_label=source_label,
                msg=cand["msg"],
                fields=fields,
                item_hash=item_hash,
                batch_id=batch_id,
                auto_assign=auto_assign,
                also_add_to_inbox=also_add_to_inbox,
            )
            if assigned:
                assigned_count += 1
            created.append(item)
    else:
        for cand in candidates:
            cleaned = cand["cleaned"]
            msg = cand["msg"]
            digest = cand["digest"]
            ref_date = _msg_ref_date(str(msg.get("time") or ""))
            chunks = split_raw_text_into_chunks(cleaned)
            if not chunks:
                filtered_count += 1
                filtered_items.append(_trace_entry(resolved_chat, msg, cleaned, "空白/过短"))
                continue

            rule_tasks = [_derive_task_fields(c, today=ref_date) for c in chunks]
            kept = [
                t for t in rule_tasks if not only_actionable or _is_actionable(t["content"], t)
            ]
            if not kept:
                filtered_count += 1
                filtered_items.append(_trace_entry(resolved_chat, msg, cleaned, "非待办通知"))
                continue

            for idx, fields in enumerate(kept):
                item_hash = digest if idx == 0 else f"{digest}:{idx}"
                if idx > 0 and capture_repo.has_hash(item_hash):
                    skipped_duplicates += 1
                    skipped_items.append(_trace_entry(resolved_chat, msg, fields["title"], "已在工作台"))
                    continue
                item, assigned = _persist_task(
                    resolved_chat=resolved_chat,
                    source_label=source_label,
                    msg=msg,
                    fields=fields,
                    item_hash=item_hash,
                    batch_id=batch_id,
                    auto_assign=auto_assign,
                    also_add_to_inbox=also_add_to_inbox,
                )
                if assigned:
                    assigned_count += 1
                created.append(item)

    pending_created = [it for it in created if it.get("status") == "pending"]
    if pending_created:
        capture_state.notify_captured(pending_created)

    return {
        "chat": resolved_chat,
        "mode": used_mode,
        "fetched_count": len(messages),
        "filtered_count": filtered_count,
        "skipped_duplicates": skipped_duplicates,
        "created_count": len(created),
        "assigned_count": assigned_count,
        "pending_added_count": len(pending_created),
        "items": created,
        "filtered_items": filtered_items,
        "skipped_items": skipped_items,
        "failures": data.get("failures"),
    }


def ingest_watched_groups(
    groups: list[str],
    *,
    limit: int = 20,
    only_actionable: bool = True,
    auto_assign: bool = True,
    also_add_to_inbox: bool = False,
    use_llm: bool = True,
) -> dict[str, Any]:
    """顺序拉取多个固定微信群，单群失败不中断其他群，返回汇总结果。"""
    cleaned_groups: list[str] = []
    seen: set[str] = set()
    for raw in groups:
        name = str(raw or "").strip()
        if name and name not in seen:
            seen.add(name)
            cleaned_groups.append(name)

    group_results: list[dict[str, Any]] = []
    all_items: list[dict[str, Any]] = []
    all_filtered: list[dict[str, str]] = []
    all_skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    modes: set[str] = set()

    totals = {
        "fetched_count": 0,
        "filtered_count": 0,
        "skipped_duplicates": 0,
        "created_count": 0,
        "assigned_count": 0,
        "pending_added_count": 0,
    }

    for group in cleaned_groups:
        try:
            res = ingest_chat_to_captures(
                group,
                limit=limit,
                only_actionable=only_actionable,
                auto_assign=auto_assign,
                also_add_to_inbox=also_add_to_inbox,
                use_llm=use_llm,
            )
            modes.add(str(res.get("mode") or "rules"))
            for key in totals:
                totals[key] += int(res.get(key) or 0)
            all_items.extend(res.get("items") or [])
            all_filtered.extend(res.get("filtered_items") or [])
            all_skipped.extend(res.get("skipped_items") or [])
            group_results.append({
                "chat": res.get("chat") or group,
                "ok": True,
                "mode": res.get("mode") or "rules",
                "fetched_count": int(res.get("fetched_count") or 0),
                "filtered_count": int(res.get("filtered_count") or 0),
                "skipped_duplicates": int(res.get("skipped_duplicates") or 0),
                "created_count": int(res.get("created_count") or 0),
                "assigned_count": int(res.get("assigned_count") or 0),
                "pending_added_count": int(res.get("pending_added_count") or 0),
            })
        except Exception as e:  # noqa: BLE001 - 单群失败继续跑其他群
            msg = str(e)
            errors.append({"chat": group, "error": msg})
            group_results.append({"chat": group, "ok": False, "error": msg})

    mode = "llm" if "llm" in modes else "rules"
    summary_label = (
        f"{len(cleaned_groups)} 个关注群"
        if len(cleaned_groups) != 1
        else cleaned_groups[0]
    )
    return {
        "chat": summary_label,
        "groups": cleaned_groups,
        "mode": mode,
        **totals,
        "items": all_items,
        "filtered_items": all_filtered,
        "skipped_items": all_skipped,
        "group_results": group_results,
        "errors": errors,
    }
