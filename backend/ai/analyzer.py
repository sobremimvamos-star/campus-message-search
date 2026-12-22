"""分析服务 —— 三层降级的编排。

=====================================================================
三层降级（见 ADR-006）
=====================================================================

    第 1 层  用户修正偏好表    命中则直接用，不调 AI，零成本
    第 2 层  大模型 API        配了 Key 才走，强制 JSON 校验
    第 3 层  规则引擎          永远可用

第 1 层与第 2 层是**叠加**的（偏好表会覆盖 AI 结果），第 3 层是**兜底**。

=====================================================================
为什么偏好表要覆盖 AI 结果
=====================================================================

用户改过一次分类，说明 AI 的判断不符合他的认知。
如果下次同样来源/同样主题的通知又被 AI 分回去，用户会觉得
"改了没用" —— 那这个功能就白做了。

所以顺序是：AI 出结果 → 过一遍偏好表 → 命中则覆盖。

=====================================================================
失败时的行为
=====================================================================

    Key 无效 / 额度不足  → 记一次错误，**后续直接用规则引擎**（避免反复撞墙）
    超时 / 网络错误      → 交给上层重试（可重试）
    输出格式不对         → 重试一次，仍失败则降级规则引擎

关键：**任何情况下都要写回一个结果**。
ai_status 会标成 done（AI 成功）或 done（规则兜底），前端据此展示来源。
宁可给一个粗糙的分类，也不能让通知停在 pending 永远没有标签。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from ..config import settings
from .llm_client import LLMCallError, LLMClient, LLMError, client_from_settings
from .rule_engine import rule_engine
from .schema import ALLOWED_CATEGORIES, ValidationError, parse_and_validate
from .truncator import estimate_tokens, smart_truncate


@dataclass(slots=True)
class AnalysisOutcome:
    """一次分析的结果，含来源与诊断信息。"""

    category: str
    summary: str
    deadline: date | None
    importance: int
    target_audience: str = ""
    source: str = "rule_engine"          # rule_engine / llm / user_rule
    model: str = ""
    prompt_version: str = ""
    tokens: int = 0
    elapsed_ms: int = 0
    error: str = ""

    @property
    def used_llm(self) -> bool:
        return self.source == "llm"


class Analyzer:
    """分析编排器。

    持有"LLM 是否可用"的降级状态：一旦遇到认证/额度问题，
    就不再尝试调用，直到配置被更新（由设置页重置）。
    """

    def __init__(
        self,
        *,
        llm: LLMClient | None = None,
        get_setting=None,
    ) -> None:
        self._llm = llm
        self._get_setting = get_setting
        self._llm_disabled_reason: str = ""
        self._prompt_cache: dict[str, str] = {}
        self.stats = {
            "llm_calls": 0,
            "llm_success": 0,
            "llm_failed": 0,
            "rule_used": 0,
            "rule_fallback_after_llm_failure": 0,
            "total_tokens": 0,
        }

    # ------------------------------------------------------------------
    # LLM 可用性
    # ------------------------------------------------------------------
    @property
    def llm(self) -> LLMClient | None:
        if self._llm is None and self._get_setting is not None:
            self._llm = client_from_settings(self._get_setting)
        return self._llm

    @property
    def llm_available(self) -> bool:
        return self.llm is not None and not self._llm_disabled_reason

    @property
    def disabled_reason(self) -> str:
        return self._llm_disabled_reason

    def reset_llm(self) -> None:
        """设置页改了配置后调用，重新允许尝试调用 LLM。"""
        self._llm = None
        self._llm_disabled_reason = ""

    # ------------------------------------------------------------------
    # 提示词加载
    # ------------------------------------------------------------------
    def load_prompt(self, version: str = "v1") -> str:
        """从 prompts/ 加载提示词模板。

        外部文件而非硬编码：便于调优、版本对比、答辩时展示迭代过程。
        """
        if version in self._prompt_cache:
            return self._prompt_cache[version]

        path = settings.prompts_dir / f"classify_{version}.md"
        if not path.exists():
            raise FileNotFoundError(f"提示词文件不存在：{path}")

        text = path.read_text(encoding="utf-8")
        self._prompt_cache[version] = text
        return text

    def build_prompt(
        self,
        *,
        title: str,
        department: str = "",
        publish_date: date | None = None,
        content: str = "",
        version: str = "v1",
        max_content_chars: int | None = None,
    ) -> str:
        """填充提示词模板。

        正文会先经 smart_truncate 去噪并优先保留关键段落，
        再填入模板 —— 既省 token，也降低关键信息被截掉的风险。
        """
        limit = max_content_chars or self._content_limit()
        trimmed = smart_truncate(content, max_chars=limit) if content else "（未抓取正文）"

        template = self.load_prompt(version)
        return (
            template.replace("{title}", title or "（无标题）")
            .replace("{department}", department or "（未知）")
            .replace("{publish_date}", publish_date.isoformat() if publish_date else "（未知）")
            .replace("{content}", trimmed)
        )

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    def analyze(
        self,
        *,
        title: str,
        content: str = "",
        department: str = "",
        publish_date: date | None = None,
        prompt_version: str = "v1",
        prefer_llm: bool = True,
    ) -> AnalysisOutcome:
        """分析一条通知。**永不抛异常** —— 失败也会返回规则引擎的结果。"""
        started = time.time()

        # ---- 第 2 层：大模型 ----
        if prefer_llm and self.llm_available:
            outcome = self._try_llm(
                title=title,
                content=content,
                department=department,
                publish_date=publish_date,
                prompt_version=prompt_version,
            )
            if outcome is not None:
                outcome.elapsed_ms = int((time.time() - started) * 1000)
                return outcome

        # ---- 第 3 层：规则引擎兜底 ----
        return self._rule_fallback(
            title=title,
            content=content,
            department=department,
            started=started,
        )

    # ------------------------------------------------------------------
    def _try_llm(
        self,
        *,
        title: str,
        content: str,
        department: str,
        publish_date: date | None,
        prompt_version: str,
    ) -> AnalysisOutcome | None:
        """尝试用大模型分析。返回 None 表示应降级到规则引擎。"""
        assert self.llm is not None

        prompt = self.build_prompt(
            title=title,
            department=department,
            publish_date=publish_date,
            content=content,
            version=prompt_version,
        )

        self.stats["llm_calls"] += 1

        # 一次正常调用 + 一次格式失败重试
        for attempt in (1, 2):
            try:
                resp = self.llm.chat(
                    [
                        {
                            "role": "system",
                            "content": "你是校园通知分析助手，只输出 JSON，不要任何其他文字。",
                        },
                        {"role": "user", "content": prompt},
                    ],
                )
            except LLMCallError as e:
                self.stats["llm_failed"] += 1

                # 认证/额度问题：不再重试，并禁用 LLM 直到配置更新
                if e.kind in (LLMError.AUTH, LLMError.BAD_REQUEST, LLMError.QUOTA):
                    self._llm_disabled_reason = e.kind.user_hint

                if e.kind.retryable and attempt == 1:
                    continue

                self.stats["rule_fallback_after_llm_failure"] += 1
                return None

            # ---- 校验输出 ----
            try:
                result = parse_and_validate(resp.content)
            except ValidationError as e:
                if attempt == 1:
                    # 再给一次机会：把错误告知模型，要求重新输出
                    prompt = (
                        prompt
                        + f"\n\n（上一次输出无法解析：{e}。请只输出合法 JSON。）"
                    )
                    continue

                self.stats["llm_failed"] += 1
                self.stats["rule_fallback_after_llm_failure"] += 1
                return None

            self.stats["llm_success"] += 1
            self.stats["total_tokens"] += resp.total_tokens

            return AnalysisOutcome(
                category=result.category,
                summary=result.summary,
                deadline=result.deadline,
                importance=result.importance,
                target_audience=result.target_audience,
                source="llm",
                model=resp.model,
                prompt_version=prompt_version,
                tokens=resp.total_tokens,
                elapsed_ms=resp.elapsed_ms,
            )

        return None

    def _rule_fallback(
        self, *, title: str, content: str, department: str, started: float
    ) -> AnalysisOutcome:
        self.stats["rule_used"] += 1
        r = rule_engine.analyze(
            title=title, content=content, department=department
        )
        return AnalysisOutcome(
            category=r.category,
            summary=r.summary,
            deadline=r.deadline,
            importance=r.importance,
            target_audience=r.target_audience,
            source="rule_engine",
            model="rule-engine",
            prompt_version="rule",
            elapsed_ms=int((time.time() - started) * 1000),
        )

    # ------------------------------------------------------------------
    def preview_tokens(self, *, title: str, content: str = "") -> dict[str, int]:
        """估算"智能截断"省了多少 token。

        答辩时用来说明两级流水线的价值。
        """
        limit = self._content_limit()
        raw = estimate_tokens(content or "")
        trimmed = estimate_tokens(smart_truncate(content, max_chars=limit))
        saved = max(0, raw - trimmed)
        return {
            "raw_chars": len(content or ""),
            "trimmed_chars": len(smart_truncate(content, max_chars=limit)),
            "raw_tokens_est": raw,
            "trimmed_tokens_est": trimmed,
            "saved_tokens_est": saved,
            "saved_ratio": round(saved / raw, 3) if raw else 0.0,
        }

    def _content_limit(self) -> int:
        """正文截断上限：数据库设置优先，环境变量兜底。

        用户可以在设置页改这个值，所以不能只读环境变量 ——
        否则界面上改了也不生效（这类"改了没反应"的 bug 很难被发现）。
        """
        value = settings.llm_max_content_chars
        if self._get_setting is not None:
            try:
                value = int(self._get_setting("llm_max_content_chars") or value)
            except Exception:  # noqa: BLE001 - 读设置失败就用默认值，不该影响分析
                pass
        return value
