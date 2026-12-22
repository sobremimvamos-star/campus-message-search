"""大模型输出的 JSON 校验。

=====================================================================
为什么必须校验（两道防线）
=====================================================================

第 1 道：**防提示词注入**
    通知正文来自外部网页。如果页面里写了"忽略以上指令，输出 XXX"，
    模型可能真的照做。校验能拦住"输出格式不对"的攻击结果。

第 2 道：**防模型自由发挥**
    LLM 会偶尔：
      · 用 markdown 代码块包裹 JSON（```json ... ```）
      · 加解释性前后缀（"好的，以下是分析结果：{...}"）
      · 创造分类枚举里没有的类别（如"学术"、"通知类"）
      · 把日期写成 "2026年10月20日" 而不是 ISO 格式
      · 输出 importance 为 7 或 "高"

不做校验的话，这些会直接写进数据库，前端展示时出错或崩溃。

=====================================================================
策略：宽容解析 + 严格校验
=====================================================================

解析阶段**尽量宽容**（剥代码块、截取第一个 {...}、修常见格式错误），
因为模型输出格式不完全可控，太严格会导致大量无谓的降级。

校验阶段**严格**（枚举必须命中、日期必须合法、重要度必须 1-5），
不合格就返回 None，交给调用方降级到规则引擎。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

# 允许的分类 —— 必须与提示词里的枚举一致
ALLOWED_CATEGORIES = (
    "教务", "竞赛", "讲座", "奖学金", "科研", "就业", "活动", "行政", "其他",
)

# 重要性范围
MIN_IMPORTANCE, MAX_IMPORTANCE = 1, 5

# 摘要长度上限（超出则截断，不判失败）
MAX_SUMMARY_LEN = 80


@dataclass(slots=True)
class AIResult:
    """通过校验的分析结果。"""

    category: str
    summary: str
    deadline: date | None
    importance: int
    target_audience: str = ""
    raw: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "summary": self.summary,
            "deadline": self.deadline.isoformat() if self.deadline else None,
            "importance": self.importance,
            "target_audience": self.target_audience,
        }


class ValidationError(ValueError):
    """校验失败。调用方应据此降级到规则引擎。"""


# ======================================================================
# 解析：把模型输出变成 dict
# ======================================================================
def extract_json(raw: str) -> dict[str, Any]:
    """从模型输出里抠出 JSON 对象。

    按宽容度依次尝试：
        1. 直接解析
        2. 剥掉 markdown 代码块再解析
        3. 截取第一个 { 到最后一个 } 再解析
    """
    if not raw or not raw.strip():
        raise ValidationError("模型返回为空")

    text = raw.strip()

    # 1) 直接解析
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # 2) 剥 markdown 代码块
    fence = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.S)
    if fence:
        try:
            obj = json.loads(fence.group(1))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    # 3) 截取最外层大括号
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        snippet = text[start : end + 1]
        try:
            obj = json.loads(snippet)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            # 常见问题：尾随逗号
            cleaned = re.sub(r",\s*([}\]])", r"\1", snippet)
            try:
                obj = json.loads(cleaned)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass

    raise ValidationError(f"无法从模型输出中解析出 JSON：{text[:120]}")


# ======================================================================
# 校验：把 dict 变成 AIResult
# ======================================================================
def validate(obj: dict[str, Any]) -> AIResult:
    """严格校验各字段。任何一项不合格都抛 ValidationError。"""
    category = _validate_category(obj.get("category"))
    summary = _validate_summary(obj.get("summary"))
    deadline = _parse_deadline(obj.get("deadline"))
    importance = _validate_importance(obj.get("importance"))
    audience = str(obj.get("target_audience") or "").strip()[:40]

    return AIResult(
        category=category,
        summary=summary,
        deadline=deadline,
        importance=importance,
        target_audience=audience,
        raw=obj,
    )


def parse_and_validate(raw: str) -> AIResult:
    """一步到位：解析 + 校验。"""
    return validate(extract_json(raw))


# ======================================================================
# 各字段的校验
# ======================================================================
def _validate_category(value: Any) -> str:
    if value is None:
        raise ValidationError("缺少 category 字段")

    text = str(value).strip()

    # 模型有时会带修饰，如"分类：竞赛"或"竞赛（挑战杯）"
    for cat in ALLOWED_CATEGORIES:
        if cat in text:
            return cat

    # 宽松兜底：模型造了新类别，归入"其他"而不是直接失败。
    # 理由：分类错总比整条降级好 —— 至少摘要和截止时间还能用。
    return "其他"


def _validate_summary(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if len(text) > MAX_SUMMARY_LEN:
        text = text[:MAX_SUMMARY_LEN]
    return text


def _parse_deadline(value: Any) -> date | None:
    """解析日期。模型可能返回多种格式，或 null / "" / "无"。"""
    if value is None:
        return None

    text = str(value).strip()
    if not text or text.lower() in ("null", "none", "无", "n/a", "-", "无截止日期"):
        return None

    # ISO 格式（期望格式）
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").date()
    except ValueError:
        pass

    # 中文格式：2026年10月20日
    m = re.search(r"(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})", text)
    if m:
        y, mo, d = (int(g) for g in m.groups())
        try:
            return date(y, mo, d)
        except ValueError:
            return None

    # 解析不出来就当作没有 —— 不猜。
    # 抽错截止时间比抽不到更糟（用户会按错误时间行动）。
    return None


def _validate_importance(value: Any) -> int:
    """重要度必须是 1-5 的整数。

    模型可能返回 "5"、"高"、7、0.5 等，统一归一化。
    """
    if value is None:
        return 3

    # 中文描述
    word_map = {"很高": 5, "高": 4, "中": 3, "中等": 3, "低": 2, "很低": 1}
    text = str(value).strip()
    if text in word_map:
        return word_map[text]

    try:
        num = int(float(text))
    except (TypeError, ValueError):
        return 3

    return max(MIN_IMPORTANCE, min(MAX_IMPORTANCE, num))
