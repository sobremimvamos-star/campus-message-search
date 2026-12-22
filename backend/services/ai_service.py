"""AI 服务 —— 把分析器、任务队列、偏好学习串起来。

=====================================================================
职责边界
=====================================================================

    analyzer.py      单条通知怎么分析（三层降级）
    task_queue.py    任务怎么排队、重试、恢复
    ai_service.py    两者怎么配合 + 偏好学习 + 状态查询   ← 本模块

=====================================================================
偏好学习的应用时机（见 ADR-006）
=====================================================================

用户手动改过一次分类，说明 AI 的判断不符合他的认知。
如果下次同类通知又被分回去，用户会觉得"改了没用"。

所以顺序是：AI/规则出结果 → 过一遍偏好表 → 命中则覆盖。

偏好规则从哪来：用户在详情页改分类时，系统记录
    (来源, 匹配方式, 匹配值) → 目标分类
例如：用户在"科研与校企合作部"发的通知上把分类改成"科研"，
      就记下一条 (source=1, department="科研与校企合作部", target="科研")。

下次遇到同一单位的通知，直接判为"科研"，连 AI 都不用调 —— 又快又准。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from ..ai.analyzer import Analyzer, AnalysisOutcome
from ..db.database import get_connection, transaction
from ..repository.notice_repo import notice_repo
from ..repository.settings_repo import settings_repo
from ..tasks.task_queue import AIWorker, task_queue


@dataclass(slots=True)
class PreferenceMatch:
    """命中的用户偏好规则。"""

    rule_id: int
    category: str
    match_type: str
    match_value: str


class PreferenceService:
    """用户分类修正偏好。"""

    def find(self, source_id: int, title: str, department: str) -> PreferenceMatch | None:
        """查找是否有命中的偏好规则。

        优先级：发布单位精确匹配 > 标题关键词匹配。
        单位匹配更可靠（标题关键词容易误伤）。
        """
        conn = get_connection()

        if department:
            row = conn.execute(
                """
                SELECT * FROM category_rules
                 WHERE enabled = 1 AND match_type = 'department'
                   AND match_value = ?
                   AND (source_id IS NULL OR source_id = ?)
                 ORDER BY hit_count DESC LIMIT 1
                """,
                (department, source_id),
            ).fetchone()
            if row:
                return PreferenceMatch(
                    row["id"], row["target_category"], row["match_type"], row["match_value"]
                )

        # 标题关键词：取最长的匹配（越长越具体，误伤越少）
        rules = conn.execute(
            """
            SELECT * FROM category_rules
             WHERE enabled = 1 AND match_type = 'title_keyword'
               AND (source_id IS NULL OR source_id = ?)
            """,
            (source_id,),
        ).fetchall()

        best = None
        for r in rules:
            kw = r["match_value"]
            if kw and kw in title:
                if best is None or len(kw) > len(best["match_value"]):
                    best = r

        if best:
            return PreferenceMatch(
                best["id"], best["target_category"], best["match_type"], best["match_value"]
            )
        return None

    def record_hit(self, rule_id: int) -> None:
        """累加命中次数（用于统计与展示）。"""
        with transaction() as conn:
            conn.execute(
                "UPDATE category_rules SET hit_count = hit_count + 1 WHERE id = ?",
                (rule_id,),
            )

    # 同一单位被修正多少次后，才值得建立"单位级"规则。
    #
    # 为什么需要这个阈值：
    #   单位级规则覆盖面很广 —— 一旦建立，该部门**以后所有**通知都会
    #   被归到这个分类。用户只改了一条通知，却影响整个部门，
    #   下次看到"为什么这条也变了"会感到困惑和不信任。
    #
    #   所以：改一条 → 只学标题关键词（精确、影响面小）
    #         改两条以上同一单位 → 才学单位规则（高置信、覆盖面大）
    DEPARTMENT_RULE_THRESHOLD = 2

    def learn(
        self,
        *,
        source_id: int,
        title: str,
        department: str,
        target_category: str,
    ) -> list[int]:
        """从一次手动修正中学习。

        学习策略：
            1. 标题关键词 → 目标分类（总是学，精确、影响面小）
            2. 发布单位   → 目标分类（同一单位被改满 N 次才学，避免过度泛化）

        返回新建/更新的规则 id 列表。
        """
        created: list[int] = []

        # ---- 规则 1：标题关键词（低风险，立即生效）----
        keyword = self._extract_keyword(title)
        if keyword:
            rid = self._upsert(source_id, "title_keyword", keyword, target_category)
            if rid:
                created.append(rid)

        # ---- 规则 2：发布单位（需重复证据）----
        if department and len(department) >= 3:
            if self._department_correction_count(source_id, department) >= (
                self.DEPARTMENT_RULE_THRESHOLD
            ):
                rid = self._upsert(source_id, "department", department, target_category)
                if rid:
                    created.append(rid)

        return created

    def _department_correction_count(self, source_id: int, department: str) -> int:
        """统计该单位下有多少条通知被用户手动改过分类。

        包含本次（调用方已先把 category_fixed 置 1）。
        """
        row = get_connection().execute(
            """
            SELECT COUNT(*) AS n FROM notices
             WHERE source_id = ? AND department = ? AND category_fixed = 1
            """,
            (source_id, department),
        ).fetchone()
        return int(row["n"]) if row else 0

    @staticmethod
    def _extract_keyword(title: str) -> str:
        """从标题里提取一个可用于匹配的关键词。

        策略：去掉常见的前缀套话，取剩下部分的前 4~8 个字。

        "关于组织遴选2026年广东高校共青团主题团课说课比赛项目的通知"
            → 去掉"关于"和"的通知" → "组织遴选2026年广东高校…"
            → 取前 6 字 → "组织遴选"（不够有区分度）
        所以改为取**去掉年份和数字后**最长的连续中文串的前 6 字。
        """
        t = title.strip()
        for prefix in ("关于", "转发", "关于开展", "关于组织"):
            if t.startswith(prefix):
                t = t[len(prefix):]
                break
        for suffix in ("的通知", "公告", "公示", "的公示", "通知"):
            if t.endswith(suffix):
                t = t[: -len(suffix)]
                break

        # 去掉数字和年份，取最长中文串
        chunks = re.findall(r"[一-鿿]{4,}", t)
        if not chunks:
            return ""
        longest = max(chunks, key=len)
        return longest[:6]

    def _upsert(
        self, source_id: int, match_type: str, match_value: str, category: str
    ) -> int | None:
        now = datetime.now().isoformat(timespec="seconds")
        with transaction() as conn:
            conn.execute(
                """
                INSERT INTO category_rules
                    (source_id, match_type, match_value, target_category, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_id, match_type, match_value)
                DO UPDATE SET target_category = excluded.target_category,
                              enabled = 1
                """,
                (source_id, match_type, match_value, category, now),
            )
            row = conn.execute(
                "SELECT id FROM category_rules WHERE source_id = ? "
                "AND match_type = ? AND match_value = ?",
                (source_id, match_type, match_value),
            ).fetchone()
        return row["id"] if row else None

    def list_all(self) -> list[dict[str, Any]]:
        rows = get_connection().execute(
            "SELECT * FROM category_rules ORDER BY hit_count DESC, id DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def delete(self, rule_id: int) -> bool:
        with transaction() as conn:
            cur = conn.execute("DELETE FROM category_rules WHERE id = ?", (rule_id,))
        return cur.rowcount > 0

    def toggle(self, rule_id: int, enabled: bool) -> bool:
        with transaction() as conn:
            cur = conn.execute(
                "UPDATE category_rules SET enabled = ? WHERE id = ?",
                (1 if enabled else 0, rule_id),
            )
        return cur.rowcount > 0


class AIService:
    """AI 分析服务的对外门面。"""

    def __init__(self) -> None:
        self.analyzer = Analyzer(get_setting=settings_repo.get)
        self.preferences = PreferenceService()
        self.worker: AIWorker | None = None
        self._started_at: str = ""

    # ------------------------------------------------------------------
    # 单条分析
    # ------------------------------------------------------------------
    def analyze_notice(self, notice_id: int, *, force: bool = False) -> bool:
        """分析一条通知并写回数据库。

        Returns:
            True 表示成功（无论走的是 LLM 还是规则引擎）
        """
        row = notice_repo.get(notice_id)
        if row is None:
            return False

        # 已经分析过且不是强制重跑，就跳过
        if not force and row.get("ai_status") == "done":
            return True

        title = row.get("title") or ""
        department = row.get("department") or ""
        content = row.get("content_text") or ""

        # ---- 第 1 层：用户偏好 ----
        pref = self.preferences.find(
            int(row.get("source_id") or 0), title, department
        )

        use_llm = settings_repo.get_bool("ai_enabled", True)
        outcome = self.analyzer.analyze(
            title=title,
            content=content,
            department=department,
            publish_date=row.get("publish_date"),
            prompt_version=settings_repo.get("prompt_version", "v1"),
            prefer_llm=use_llm,
        )

        # ---- 偏好覆盖 ----
        if pref is not None:
            outcome = AnalysisOutcome(
                category=pref.category,
                summary=outcome.summary,
                deadline=outcome.deadline,
                importance=outcome.importance,
                target_audience=outcome.target_audience,
                source="user_rule",
                model=outcome.model,
                prompt_version=outcome.prompt_version,
                tokens=outcome.tokens,
                elapsed_ms=outcome.elapsed_ms,
            )
            self.preferences.record_hit(pref.rule_id)

        notice_repo.save_ai_result(
            notice_id,
            category=outcome.category,
            summary=outcome.summary,
            deadline=outcome.deadline,
            importance=outcome.importance,
            target_audience=outcome.target_audience,
            model=outcome.model or "unknown",
            prompt_version=outcome.prompt_version or "v1",
            status="done",
        )
        return True

    def correct_category(self, notice_id: int, category: str) -> dict[str, Any]:
        """用户手动修正分类 —— 同时触发偏好学习。"""
        row = notice_repo.get(notice_id)
        if row is None:
            raise ValueError("通知不存在")

        with transaction() as conn:
            conn.execute(
                """
                UPDATE notices
                   SET ai_category = ?, category_fixed = 1, updated_at = ?
                 WHERE id = ?
                """,
                (category, datetime.now().isoformat(timespec="seconds"), notice_id),
            )

        learned = self.preferences.learn(
            source_id=int(row.get("source_id") or 0),
            title=row.get("title") or "",
            department=row.get("department") or "",
            target_category=category,
        )

        return {
            "notice_id": notice_id,
            "category": category,
            "learned_rules": learned,
            "message": "已记住这个偏好，下次同类通知会自动归到该分类",
        }

    # ------------------------------------------------------------------
    # 批量
    # ------------------------------------------------------------------
    def enqueue_all_pending(self, limit: int = 500, *, all_notices: bool = False) -> int:
        return task_queue.enqueue_pending_notices(limit=limit, all_notices=all_notices)

    def analyze_sync(self, notice_ids: list[int]) -> dict[str, Any]:
        """同步分析一批（阻塞）。用于"立即分析"按钮和小批量场景。"""
        done = failed = 0
        for nid in notice_ids:
            try:
                if self.analyze_notice(nid, force=True):
                    done += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
        return {"done": done, "failed": failed}

    # ------------------------------------------------------------------
    # Worker 生命周期
    # ------------------------------------------------------------------
    def start_worker(self) -> bool:
        """启动后台分析 worker。应用启动时调用。"""
        if self.worker is not None and self.worker.is_running:
            return False

        self.worker = AIWorker(
            queue=task_queue,
            analyze_fn=lambda nid: self._worker_analyze(nid),
        )
        self.worker.start()
        self._started_at = datetime.now().isoformat(timespec="seconds")
        return True

    async def stop_worker(self) -> None:
        if self.worker is not None:
            await self.worker.stop()
            self.worker = None

    def _worker_analyze(self, notice_id: int) -> tuple[bool, str]:
        try:
            ok = self.analyze_notice(notice_id)
            return (ok, "" if ok else "分析失败")
        except Exception as e:
            return (False, f"{type(e).__name__}: {str(e)[:200]}")

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        q = task_queue.stats()
        return {
            "ai_enabled": settings_repo.get_bool("ai_enabled", True),
            "llm": settings_repo.llm_summary(),
            "llm_available": self.analyzer.llm_available,
            "disabled_reason": self.analyzer.disabled_reason,
            "prompt_version": settings_repo.get("prompt_version", "v1"),
            "queue": q,
            "worker_running": bool(self.worker and self.worker.is_running),
            "worker_started_at": self._started_at,
            "stats": dict(self.analyzer.stats),
        }

    def reload_llm(self) -> None:
        """设置页改了 LLM 配置后调用。"""
        self.analyzer.reset_llm()

    def token_preview(self, notice_id: int) -> dict[str, Any]:
        """估算某条通知的 token 消耗（用来说明智截断的价值）。"""
        row = notice_repo.get(notice_id)
        if row is None:
            raise ValueError("通知不存在")
        return self.analyzer.preview_tokens(
            title=row.get("title") or "",
            content=row.get("content_text") or "",
        )


# 全局单例
ai_service = AIService()
