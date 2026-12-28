"""信息截取、离线 OCR、多任务拆解、自由合并、撤回与分配服务。"""

from __future__ import annotations

import hashlib
import io
import re
import sys
import threading
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from ..ai.llm_client import LLMCallError, LLMClient, client_from_settings
from ..ai.rule_engine import RuleEngine
from ..ai.schema import ALLOWED_CATEGORIES, extract_json
from ..collector.types import RawNotice
from ..config import settings
from ..repository.calendar_repo import calendar_repo
from ..repository.capture_repo import capture_repo
from ..repository.notice_repo import notice_repo
from ..repository.settings_repo import settings_repo
from .capture_state import capture_state

_ocr_lock = threading.Lock()
_ocr_engine: Any = None

# 微信截图/聊天复制里常见的时间戳、系统杂音行
_NOISE_LINE_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}|昨天\s*\d{1,2}:\d{2}|星期[一二三四五六日天]|以上是打招呼的内容|\[图片\]|\[表情\])$"
)
# 多条任务序号前缀：1. / 1、/ (1) / ① / - / * / 任务1：
_BULLET_START_RE = re.compile(
    r"^\s*(?:任务\s*\d+\s*[:：]|(?:\(\d+\)|\d+[.、)）]|[①②③④⑤⑥⑦⑧⑨⑩]|[-*•]))\s+"
)
_TIME_RE = re.compile(r"(\d{1,2}[:：]\d{2})")
_WEEKDAY_MAP = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
}


def _get_ocr_engine():
    """惰性加载 RapidOCR（离线可用，并兼容 PyInstaller 打包后的动态导入路径）。"""
    global _ocr_engine
    with _ocr_lock:
        if _ocr_engine is None:
            import rapidocr_onnxruntime.ch_ppocr_v2_cls as _cls
            import rapidocr_onnxruntime.ch_ppocr_v3_det as _det
            import rapidocr_onnxruntime.ch_ppocr_v3_rec as _rec
            from rapidocr_onnxruntime import RapidOCR

            # RapidOCR 内部用 importlib.import_module("ch_ppocr_v3_det")；
            # 冻结到 PyInstaller _MEIPASS 时显式挂载模块别名，防止命中空数据目录。
            sys.modules.setdefault("ch_ppocr_v2_cls", _cls)
            sys.modules.setdefault("ch_ppocr_v3_det", _det)
            sys.modules.setdefault("ch_ppocr_v3_rec", _rec)

            _ocr_engine = RapidOCR()
        return _ocr_engine


def _extract_ocr_text(image_bytes: bytes) -> str:
    """对剪贴板或上传的截图跑本地离线 OCR。"""
    import numpy as np
    from PIL import Image

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    arr = np.asarray(img)
    engine = _get_ocr_engine()
    result, _ = engine(arr)
    if not result:
        return ""

    # RapidOCR 每条结构为 [box, text, score]，按中心 y 坐标分组拼成自然行
    items: list[tuple[float, float, str]] = []
    for row in result:
        box, text, score = row[0], str(row[1]).strip(), float(row[2])
        if not text or score < 0.35:
            continue
        ys = [pt[1] for pt in box]
        xs = [pt[0] for pt in box]
        items.append((sum(ys) / len(ys), min(xs), text))

    if not items:
        return ""

    items.sort(key=lambda t: (round(t[0] / 14), t[1]))
    lines: list[str] = []
    cur_y = items[0][0]
    cur_parts: list[str] = []
    for y, _x, txt in items:
        if abs(y - cur_y) > 16 and cur_parts:
            lines.append(" ".join(cur_parts))
            cur_parts = [txt]
            cur_y = y
        else:
            cur_parts.append(txt)
    if cur_parts:
        lines.append(" ".join(cur_parts))
    return "\n".join(lines).strip()


def _clean_text(raw: str) -> str:
    lines = []
    for line in (raw or "").replace("\r\n", "\n").splitlines():
        s = line.strip()
        if not s or _NOISE_LINE_RE.match(s):
            continue
        lines.append(s)
    return "\n".join(lines).strip()


def split_raw_text_into_chunks(raw_text: str, *, max_items: int = 8) -> list[str]:
    """把一段文本智能拆成 1 条或多条待分配任务文本。"""
    cleaned = _clean_text(raw_text)
    if not cleaned:
        return []

    lines = cleaned.splitlines()

    # 1) 优先按序号列表切分（例如 "1. 交实验报告\n2. 报名比赛"）
    bullet_chunks: list[str] = []
    current: list[str] = []
    bullet_hits = 0
    for line in lines:
        if _BULLET_START_RE.match(line):
            bullet_hits += 1
            if current:
                bullet_chunks.append("\n".join(current).strip())
            current = [_BULLET_START_RE.sub("", line, count=1).strip()]
        else:
            current.append(line)
    if current:
        bullet_chunks.append("\n".join(current).strip())

    if bullet_hits >= 2:
        non_empty = [c for c in bullet_chunks if len(c) >= 4]
        if len(non_empty) >= 2:
            return non_empty[:max_items]

    # 2) 按空行切分多段（例如群里连续复制的两条独立消息）
    paragraphs = [
        p.strip()
        for p in re.split(r"\n\s*\n+", (raw_text or "").replace("\r\n", "\n"))
        if len(_clean_text(p)) >= 6
    ]
    if 2 <= len(paragraphs) <= max_items:
        return [_clean_text(p) for p in paragraphs]

    return [cleaned]


def _extract_relative_cn_date(text: str, today: date) -> date | None:
    if "今天" in text or "今日" in text or "今晚" in text:
        return today
    if "明天" in text or "明日" in text:
        return today + timedelta(days=1)
    if "后天" in text:
        return today + timedelta(days=2)

    m = re.search(r"(这周|本周|下周)?(?:周|星期)([一二三四五六日天])", text)
    if m:
        prefix, wd_ch = m.group(1), m.group(2)
        target_wd = _WEEKDAY_MAP[wd_ch]
        cur_wd = today.weekday()
        if prefix == "下周":
            delta = (7 - cur_wd) + target_wd
        else:
            delta = (target_wd - cur_wd) % 7
        return today + timedelta(days=delta)

    # 微信口语里常见 "5月12日前" / "12月8日截止"（无年份、无严格句型）
    m2 = re.search(r"(\d{1,2})[月./-](\d{1,2})日?", text)
    if m2:
        month, day = int(m2.group(1)), int(m2.group(2))
        try:
            d = date(today.year, month, day)
            if (today - d).days > 180:
                d = date(today.year + 1, month, day)
            return d
        except ValueError:
            return None
    return None


_MENTION_ONLY_RE = re.compile(
    r"^(?:@(?:所有人|全体成员|all)\s*[,，:：!！。、]*)+$",
    re.IGNORECASE,
)
_MENTION_PREFIX_RE = re.compile(
    r"^(?:@(?:所有人|全体成员|all)\s*[,，:：!！。、]*)+",
    re.IGNORECASE,
)


def _derive_task_fields(chunk: str, *, today: date | None = None) -> dict[str, Any]:
    ref_today = today or date.today()
    lines = [l.strip() for l in chunk.splitlines() if l.strip()]
    first = ""
    for line in lines:
        if _MENTION_ONLY_RE.match(line):
            continue
        cleaned_line = _MENTION_PREFIX_RE.sub("", line).strip()
        if cleaned_line:
            first = cleaned_line
            break
    if not first:
        first = lines[0] if lines else chunk.strip()
    title = re.split(r"[。！？!?；;]", first, maxsplit=1)[0].strip() or first
    if len(title) > 48:
        title = title[:47] + "…"

    engine = RuleEngine(today=ref_today)
    rule_res = engine.analyze(title, chunk)
    dl = rule_res.deadline or _extract_relative_cn_date(chunk, ref_today)
    time_m = _TIME_RE.search(chunk)
    due_time = time_m.group(1).replace("：", ":") if time_m else ""

    return {
        "title": title,
        "content": chunk,
        "deadline": dl.isoformat() if dl else None,
        "due_time": due_time,
        "suggested_category": rule_res.category or "其他",
    }


def _llm_refine_tasks(raw_text: str, *, today: date | None = None) -> list[dict[str, Any]] | None:
    """当用户配置了大模型时，尝试对微信杂音/OCR文本做结构化拆解与日期推算；未配置或失败时返回 None 回退规则。"""
    cleaned = _clean_text(raw_text)
    if len(cleaned) < 8:
        return None
    base_client = client_from_settings(settings_repo.get)
    if not base_client or not base_client.configured:
        return None

    ref_today = today or date.today()
    fast_client = LLMClient(
        base_url=base_client.base_url,
        api_key=base_client.api_key,
        model=base_client.model,
        timeout=min(float(base_client.timeout or 60.0), 12.0),
        max_retries=1,
    )
    cats = "、".join(ALLOWED_CATEGORIES)
    prompt = (
        f"今天是 {ref_today.isoformat()}。\n"
        "请将下面截取的微信群消息/OCR截图文本拆解为 1~5 条清晰可执行的待办任务，忽略“收到请回复/谢谢”等纯礼貌确认语，返回严格 JSON：\n"
        '{"tasks":[{"title":"简明标题(<=40字)","content":"完整必要详情","deadline":"YYYY-MM-DD或null","due_time":"HH:MM或空串","category":"分类"}]}\n'
        f"分类只能从 [{cats}] 选择。若出现相对时间如“下周三/明晚”，请推算为准确 YYYY-MM-DD。\n\n"
        f"原文：\n{cleaned[:3000]}"
    )
    try:
        resp = fast_client.chat(
            [{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=700,
            json_mode=True,
        )
        obj = extract_json(resp.content)
        raw_tasks = obj.get("tasks") if isinstance(obj, dict) else None
        if not isinstance(raw_tasks, list) or not raw_tasks:
            return None

        out: list[dict[str, Any]] = []
        for item in raw_tasks[:8]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()[:60]
            if not title:
                continue
            content = str(item.get("content") or cleaned).strip()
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
                    "title": title,
                    "content": content,
                    "deadline": dl_val,
                    "due_time": due_val,
                    "suggested_category": cat,
                }
            )
        return out or None
    except (LLMCallError, ValueError, TypeError, AttributeError):
        return None


class CaptureService:
    """信息截取与待分配任务管理核心编排。"""

    def ingest_text(
        self,
        raw_text: str,
        *,
        source_type: str = "clipboard_text",
        source_label: str = "剪贴板文本",
        skip_dedup: bool = False,
    ) -> list[dict[str, Any]]:
        cleaned = _clean_text(raw_text)
        if not cleaned or len(cleaned) < 2:
            return []

        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        if not skip_dedup and capture_repo.has_recent_hash(digest, within_seconds=90):
            return []

        ai_items = _llm_refine_tasks(cleaned)
        if ai_items:
            derived_list = ai_items
        else:
            chunks = split_raw_text_into_chunks(raw_text)
            if not chunks:
                return []
            derived_list = [_derive_task_fields(chunk) for chunk in chunks]

        batch_id = uuid.uuid4().hex[:12]
        created: list[dict[str, Any]] = []
        for idx, fields in enumerate(derived_list):
            item = capture_repo.create(
                title=fields["title"],
                content=fields["content"],
                source_type=source_type,
                source_label=source_label,
                deadline=fields["deadline"],
                due_time=fields["due_time"],
                suggested_category=fields["suggested_category"],
                content_hash=digest if idx == 0 else f"{digest}:{idx}",
                batch_id=batch_id,
            )
            created.append(item)

        capture_state.notify_captured(created)
        return created

    def ingest_image_bytes(
        self,
        image_bytes: bytes,
        *,
        source_type: str = "clipboard_image",
        source_label: str = "截图 OCR",
        skip_dedup: bool = False,
    ) -> list[dict[str, Any]]:
        if not image_bytes:
            return []

        digest = hashlib.sha256(image_bytes).hexdigest()
        if not skip_dedup and capture_repo.has_recent_hash(digest, within_seconds=90):
            return []

        settings.ensure_dirs()
        filename = f"{uuid.uuid4().hex[:16]}.png"
        out_file = settings.captures_dir / filename

        # 统一规范保存为 PNG，便于前端查看原截图或合并展示
        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes))
        img.save(out_file, format="PNG")

        ocr_text = ""
        ocr_error = ""
        try:
            ocr_text = _extract_ocr_text(image_bytes)
        except Exception as e:  # noqa: BLE001 - OCR 失败也要保留截图，允许用户人工补充标题
            ocr_error = str(e)[:120]

        ai_items = _llm_refine_tasks(ocr_text) if ocr_text else None
        if ai_items:
            derived_list = ai_items
        else:
            chunks = split_raw_text_into_chunks(ocr_text) if ocr_text else []
            if not chunks:
                fallback_title = "截图任务（待补充标题）"
                fallback_body = ocr_text or (f"已保存截图（OCR 未识别出文字{'：' + ocr_error if ocr_error else ''}），可手动编辑后分配。")
                item = capture_repo.create(
                    title=fallback_title,
                    content=fallback_body,
                    source_type=source_type,
                    source_label=source_label,
                    image_paths=[filename],
                    content_hash=digest,
                    batch_id=uuid.uuid4().hex[:12],
                )
                capture_state.notify_captured([item])
                return [item]
            derived_list = [_derive_task_fields(chunk) for chunk in chunks]

        batch_id = uuid.uuid4().hex[:12]
        created: list[dict[str, Any]] = []
        for idx, fields in enumerate(derived_list):
            item = capture_repo.create(
                title=fields["title"],
                content=fields["content"],
                source_type=source_type,
                source_label=source_label,
                deadline=fields["deadline"],
                due_time=fields["due_time"],
                suggested_category=fields["suggested_category"],
                image_paths=[filename],
                content_hash=digest if idx == 0 else f"{digest}:{idx}",
                batch_id=batch_id,
            )
            created.append(item)

        capture_state.notify_captured(created)
        return created

    def retract(self, capture_id: int) -> dict[str, Any]:
        row = capture_repo.get(capture_id)
        if not row:
            raise ValueError(f"待分配任务 #{capture_id} 不存在")
        updated = capture_repo.update(capture_id, status="retracted")
        assert updated is not None
        return updated

    def retract_latest_pending(self) -> dict[str, Any] | None:
        """撤回最近一条待分配任务（供桌面快捷键 Ctrl+Alt+X 调用）。"""
        rows = capture_repo.list(status="pending", limit=1)
        if not rows:
            return None
        return self.retract(int(rows[0]["id"]))

    def restore(self, capture_id: int) -> dict[str, Any]:
        row = capture_repo.get(capture_id)
        if not row:
            raise ValueError(f"任务 #{capture_id} 不存在")
        updated = capture_repo.update(capture_id, status="pending")
        assert updated is not None
        return updated

    def merge_tasks(
        self,
        task_ids: list[int],
        *,
        title: str | None = None,
        content: str | None = None,
        deadline: str | None = None,
        due_time: str | None = None,
        category: str | None = None,
    ) -> dict[str, Any]:
        """按用户喜好把 2 个及以上待分配任务拼成 1 个任务。"""
        unique_ids: list[int] = []
        for tid in task_ids:
            i = int(tid)
            if i not in unique_ids:
                unique_ids.append(i)

        if len(unique_ids) < 2:
            raise ValueError("请至少选择 2 个任务进行合并")

        items: list[dict[str, Any]] = []
        for i in unique_ids:
            row = capture_repo.get(i)
            if not row or row["status"] != "pending":
                raise ValueError(f"任务 #{i} 不在待分配池中，无法合并")
            items.append(row)

        merged_title = (title or "").strip() or " + ".join(it["title"] for it in items[:2])
        if len(merged_title) > 120:
            merged_title = merged_title[:119] + "…"

        merged_content = (
            content.strip()
            if content is not None and content.strip()
            else "\n\n---\n\n".join(it["content"] or it["title"] for it in items)
        )

        chosen_deadline = deadline
        if chosen_deadline is None:
            deadlines = [it["deadline"] for it in items if it.get("deadline")]
            chosen_deadline = min(deadlines) if deadlines else None

        chosen_time = due_time if due_time is not None else next(
            (it["due_time"] for it in items if it.get("due_time")),
            "",
        )
        chosen_category = (
            category
            if category in ALLOWED_CATEGORIES
            else next((it["suggested_category"] for it in items if it.get("suggested_category") != "其他"), "其他")
        )

        all_images: list[str] = []
        for it in items:
            for img in it.get("image_paths") or []:
                if img not in all_images:
                    all_images.append(img)

        merged_item = capture_repo.create(
            title=merged_title,
            content=merged_content,
            source_type="merged",
            source_label=f"合并自 {len(items)} 条任务",
            deadline=chosen_deadline,
            due_time=chosen_time,
            suggested_category=chosen_category,
            image_paths=all_images,
            merged_from=unique_ids,
        )
        capture_repo.set_status_bulk(unique_ids, "merged")
        return merged_item

    def assign(
        self,
        capture_id: int,
        *,
        task_date: str,
        title: str | None = None,
        description: str | None = None,
        due_time: str | None = None,
        category: str | None = None,
        priority: str = "normal",
        also_add_to_inbox: bool = False,
    ) -> dict[str, Any]:
        """把待分配任务正式分配到日历具体日期下（并可选同步到收件箱）。"""
        row = capture_repo.get(capture_id)
        if not row or row["status"] != "pending":
            raise ValueError(f"待分配任务 #{capture_id} 不存在或已被处理")

        final_title = (title or row["title"]).strip()
        final_desc = (description if description is not None else row["content"]).strip()
        final_time = due_time if due_time is not None else (row.get("due_time") or "")
        final_cat = (category or row.get("suggested_category") or "个人").strip()

        notice_id: int | None = None
        if also_add_to_inbox:
            dl_date = None
            try:
                dl_date = date.fromisoformat(task_date)
            except ValueError:
                dl_date = None
            raw_notice = RawNotice(
                title=final_title,
                url=f"capture://task/{capture_id}",
                site_category=final_cat if final_cat in ALLOWED_CATEGORIES else "其他",
                department="信息截取",
                publish_date=date.today(),
            )
            _ins, _skip, inserted_ids = notice_repo.insert_many(
                source_id=1,
                notices=[raw_notice],
                return_ids=True,
            )
            if inserted_ids:
                notice_id = inserted_ids[0]
                notice_repo.save_content(notice_id, "", final_desc or final_title)
                notice_repo.save_ai_result(
                    notice_id,
                    category=final_cat if final_cat in ALLOWED_CATEGORIES else "其他",
                    summary=final_title[:80],
                    deadline=dl_date,
                    importance=4 if priority == "high" else 3,
                    target_audience="个人收集",
                    model="capture",
                    prompt_version="capture",
                )

        cal_task = calendar_repo.create(
            title=final_title,
            task_date=task_date,
            description=final_desc,
            due_time=final_time,
            category=final_cat,
            priority=priority,
            source_type="capture",
            capture_id=capture_id,
            notice_id=notice_id,
            image_paths=row.get("image_paths") or [],
        )
        capture_repo.update(
            capture_id,
            status="assigned",
            assigned_calendar_id=cal_task["id"],
            assigned_notice_id=notice_id,
        )
        return {
            "capture_id": capture_id,
            "calendar_task": cal_task,
            "notice_id": notice_id,
        }

    def reocr(self, capture_id: int) -> dict[str, Any]:
        """对已有截图的待分配任务重新跑一次 OCR 并刷新标题/日期/正文。"""
        row = capture_repo.get(capture_id)
        if not row:
            raise ValueError(f"任务 #{capture_id} 不存在")
        imgs = row.get("image_paths") or []
        if not imgs:
            raise ValueError("该任务没有关联截图")

        texts: list[str] = []
        for fn in imgs:
            path = self.image_file_path(fn)
            if path is None:
                continue
            txt = _extract_ocr_text(path.read_bytes())
            if txt:
                texts.append(txt)

        combined = "\n\n".join(texts).strip()
        if not combined:
            raise ValueError("图片中未检测到清晰文字")

        fields = (_llm_refine_tasks(combined) or [_derive_task_fields(combined)])[0]
        updated = capture_repo.update(
            capture_id,
            title=fields["title"],
            content=fields["content"],
            deadline=fields["deadline"],
            due_time=fields["due_time"],
            suggested_category=fields["suggested_category"],
        )
        assert updated is not None
        return updated

    def refine_with_ai(self, capture_id: int) -> dict[str, Any]:
        """手动用大模型或增强规则重新提炼某条待分配任务的标题、截止日期与分类。"""
        row = capture_repo.get(capture_id)
        if not row:
            raise ValueError(f"任务 #{capture_id} 不存在")
        source_text = (row.get("content") or row.get("title") or "").strip()
        if not source_text:
            raise ValueError("该任务没有可提炼的文字内容")
        refined = _llm_refine_tasks(source_text)
        if not refined:
            refined = [_derive_task_fields(source_text)]
        fields = refined[0]
        updated = capture_repo.update(
            capture_id,
            title=fields["title"],
            content=fields["content"],
            deadline=fields["deadline"],
            due_time=fields["due_time"],
            suggested_category=fields["suggested_category"],
        )
        assert updated is not None
        return updated

    def image_file_path(self, filename: str) -> Path | None:
        safe = Path(filename).name
        if not safe or safe != filename:
            return None
        path = settings.captures_dir / safe
        return path if path.is_file() else None


capture_service = CaptureService()
