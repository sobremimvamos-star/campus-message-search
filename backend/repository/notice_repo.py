"""通知数据访问层。

包含本项目的检索核心：**混合全文搜索**。

背景（实测结论）：
    SQLite 内置 unicode61 分词器不切分中文，搜"奖学金"命中 0 条。
    trigram 分词器按三字符滑窗建索引，中文子串检索可用，
    但要求查询词 >= 3 个字符 —— 1~2 字查询会静默返回空结果
    （不报错，只是没有匹配）。

因此采用混合策略：
    >= 3 字  → FTS5 trigram（走索引，快）
    <  3 字  → LIKE 回退（全表扫描，但 1.5 万条量级下仍在毫秒级）

这个回退不是可选项：中文里两个字的高频词极多（选课、考试、讲座、
报名、论文……），只做 FTS5 会让用户以为"搜不到就是没有"。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable, Literal

from ..collector.fingerprint import fingerprint as make_fingerprint
from ..collector.types import RawNotice
from ..db.database import get_connection, transaction

SortKey = Literal["publish_date", "deadline", "importance", "created_at"]
UserStatus = Literal["unread", "read", "starred", "ignored"]

# trigram 分词器的最小查询长度
_MIN_FTS_QUERY_LEN = 3

# ======================================================================
# "今天"必须用**本地**日期，不能用 SQLite 的 date('now')
# ======================================================================
#
# ⚠️ SQLite 的 `date('now')` 返回的是 **UTC** 日期，不是本地日期。
#    东八区的话，本地 00:00~08:00 这段时间里 UTC 还停在前一天 ——
#    于是所有涉及"今天"的判断都差一天，而且**只在凌晨发作**，
#    白天怎么测都发现不了。
#
# 这个坑与前端那个 `new Date('2026-10-05')` 被当成 UTC 解析（HANDOFF 坑 #25）
# 是同一个问题的两半：**跨时区做日期比较，两边都得说清用的是哪个时区**。
#
# 实际后果（2026-10-10 凌晨 01:19 实测）：
#     date('now')            → 2026-10-09   （错，UTC）
#     date('now','localtime')→ 2026-10-10   （对，本地）
#     → 昨天刚过期的通知被判成"今天截止"，仍然出现在「即将截止」里
#
# 修法：显式加 'localtime' 修饰符。SQLite 会按系统时区换算。
_TODAY = "date('now', 'localtime')"


@dataclass(slots=True)
class NoticeQuery:
    """列表查询条件。全部可选，组合成 AND 条件。"""

    source_id: int | None = None
    category: str | None = None
    status: UserStatus | None = None
    unread_only: bool = False
    starred_only: bool = False
    deadline_within_days: int | None = None
    search: str | None = None
    sort: SortKey = "publish_date"
    order: Literal["asc", "desc"] = "desc"
    page: int = 1
    page_size: int = 20

    @property
    def offset(self) -> int:
        return max(0, (self.page - 1) * self.page_size)


def _fts_quote(raw: str) -> str:
    """把用户输入转成 FTS5 的字面量查询串。

    直接用用户输入做 MATCH 会因引号、连字符等触发语法错误，
    因此整体包成双引号字符串（FTS5 的字符串字面量），
    内部的 " 用 "" 转义。
    """
    return '"' + raw.replace('"', '""') + '"'


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for key in ("publish_date", "ai_deadline"):
        if key in d and isinstance(d[key], str):
            try:
                d[key] = date.fromisoformat(d[key])
            except ValueError:
                d[key] = None
    return d


class NoticeRepository:
    """通知表的数据访问。"""

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def insert_many(
        self,
        source_id: int,
        notices: Iterable[RawNotice],
        *,
        return_ids: bool = False,
    ) -> tuple[int, int] | tuple[int, int, list[int]]:
        """批量入库，按指纹去重。

        Args:
            return_ids: 为 True 时额外返回新插入记录的 id 列表。
                        同步服务用它把新通知立刻排入 AI 分析队列。

        Returns:
            (新增条数, 因重复而跳过条数) 或
            (新增条数, 跳过条数, 新记录 id 列表)
        """
        inserted = skipped = 0
        new_ids: list[int] = []
        now = datetime.now().isoformat(timespec="seconds")

        with transaction() as conn:
            for n in notices:
                fp = make_fingerprint(n.url, n.title, n.publish_date)
                try:
                    cur = conn.execute(
                        """
                        INSERT INTO notices (
                            source_id, fingerprint, title, url,
                            site_category, department, publish_date,
                            has_attachment, ai_status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                        """,
                        (
                            source_id,
                            fp,
                            n.title,
                            n.url or None,
                            n.site_category or None,
                            n.department or None,
                            n.publish_date.isoformat() if n.publish_date else None,
                            1 if n.has_attachment else 0,
                            now,
                            now,
                        ),
                    )
                    inserted += 1
                    if return_ids:
                        new_ids.append(int(cur.lastrowid))
                except sqlite3.IntegrityError:
                    # fingerprint UNIQUE 冲突 = 已存在，属正常情况
                    skipped += 1

        if return_ids:
            return inserted, skipped, new_ids
        return inserted, skipped

    def exists(self, fp: str) -> bool:
        row = get_connection().execute(
            "SELECT 1 FROM notices WHERE fingerprint = ? LIMIT 1", (fp,)
        ).fetchone()
        return row is not None

    def count(self, source_id: int | None = None) -> int:
        sql = "SELECT COUNT(*) AS c FROM notices"
        params: tuple = ()
        if source_id is not None:
            sql += " WHERE source_id = ?"
            params = (source_id,)
        return get_connection().execute(sql, params).fetchone()["c"]

    def is_empty(self) -> bool:
        return self.count() == 0

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    def get(self, notice_id: int) -> dict[str, Any] | None:
        row = get_connection().execute(
            "SELECT * FROM notices WHERE id = ?", (notice_id,)
        ).fetchone()
        return _row_to_dict(row) if row else None

    def list(self, q: NoticeQuery) -> tuple[list[dict[str, Any]], int]:
        """按条件查询，返回 (当页数据, 总条数)。"""
        where: list[str] = []
        params: list[Any] = []

        if q.source_id is not None:
            where.append("source_id = ?")
            params.append(q.source_id)

        if q.category:
            # AI 分类优先，未分析时回退站点栏目，这样 AI 还没跑也能按分类筛选
            where.append("COALESCE(ai_category, site_category) = ?")
            params.append(q.category)

        if q.status:
            where.append("user_status = ?")
            params.append(q.status)
        if q.unread_only:
            where.append("user_status = 'unread'")
        if q.starred_only:
            where.append("user_status = 'starred'")

        if q.deadline_within_days is not None:
            # ⚠️ 必须同时有下界和上界。
            #
            # 第一版只写了 `<= date('now', '+7 days')`，结果**一年前过期的通知
            # 也会出现在「即将截止」里** —— 而这个功能的全部意义就是
            # "别漏掉截止时间"，混进已过期的条目正好把最该看的东西淹掉。
            #
            # 侧栏的 due_soon 计数（stats()）一直是有下界的，
            # 所以还出现了"侧栏说 2 条、列表给 4 条"的不一致。
            #
            # ⚠️ `date('now')` 是 **UTC** 日期，不是本地日期（见 _NOW）。
            where.append(
                "ai_deadline IS NOT NULL "
                f"AND date(ai_deadline) >= {_TODAY} "
                f"AND date(ai_deadline) <= date({_TODAY}, ?)"
            )
            params.append(f"+{q.deadline_within_days} days")

        if q.search:
            clause, sp = self._search_clause(q.search)
            if clause:
                where.append(clause)
                params.extend(sp)

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""

        conn = get_connection()
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM notices{where_sql}", params
        ).fetchone()["c"]

        # 排序：白名单校验，防止 SQL 注入（列名不能用参数占位符）
        allowed_sorts = {"publish_date", "deadline", "importance", "created_at"}
        sort = q.sort if q.sort in allowed_sorts else "publish_date"
        order = "ASC" if q.order.lower() == "asc" else "DESC"

        if sort == "deadline":
            # 有截止时间的排前面，且按临近程度升序；无截止时间的排最后
            order_sql = (
                "CASE WHEN ai_deadline IS NULL THEN 1 ELSE 0 END, "
                f"ai_deadline {order}"
            )
        elif sort == "importance":
            order_sql = f"COALESCE(ai_importance, 0) {order}"
        elif sort == "created_at":
            order_sql = f"created_at {order}"
        else:
            order_sql = f"COALESCE(publish_date, '0000-00-00') {order}, id {order}"

        rows = conn.execute(
            f"SELECT * FROM notices{where_sql} "
            f"ORDER BY {order_sql} LIMIT ? OFFSET ?",
            [*params, q.page_size, q.offset],
        ).fetchall()

        return [_row_to_dict(r) for r in rows], total

    def _search_clause(self, raw: str) -> tuple[str, list[Any]]:
        """构造搜索条件，返回 (SQL 片段, 参数)。"""
        term = raw.strip()
        if not term:
            return "", []

        if len(term) >= _MIN_FTS_QUERY_LEN:
            # 走 FTS5 trigram 索引
            return (
                "id IN (SELECT rowid FROM notices_fts WHERE notices_fts MATCH ?)",
                [_fts_quote(term)],
            )

        # 1~2 字：trigram 无法索引，回退 LIKE
        like = f"%{term}%"
        return (
            "(title LIKE ? OR department LIKE ? OR COALESCE(content_text,'') LIKE ?)",
            [like, like, like],
        )

    # ------------------------------------------------------------------
    # 更新
    # ------------------------------------------------------------------
    def set_user_status(self, notice_id: int, status: UserStatus) -> bool:
        with transaction() as conn:
            cur = conn.execute(
                "UPDATE notices SET user_status = ?, updated_at = ? WHERE id = ?",
                (status, datetime.now().isoformat(timespec="seconds"), notice_id),
            )
        return cur.rowcount > 0

    def set_user_status_bulk(self, ids: list[int], status: UserStatus) -> int:
        if not ids:
            return 0
        placeholders = ",".join("?" * len(ids))
        with transaction() as conn:
            cur = conn.execute(
                f"UPDATE notices SET user_status = ?, updated_at = ? "
                f"WHERE id IN ({placeholders})",
                [status, datetime.now().isoformat(timespec="seconds"), *ids],
            )
        return cur.rowcount

    def save_content(
        self,
        notice_id: int,
        content_html: str,
        content_text: str,
        *,
        attachments: list[dict[str, str]] | None = None,
    ) -> None:
        """保存正文。

        ⚠️ content_text 写入后，FTS5 触发器会自动更新索引，
        所以新抓的正文立刻可被搜索到。
        """
        with transaction() as conn:
            conn.execute(
                """
                UPDATE notices
                   SET content_html = ?, content_text = ?,
                       attachments = ?,
                       content_fetched = 1, content_attempts = 0,
                       updated_at = ?
                 WHERE id = ?
                """,
                (
                    content_html,
                    content_text,
                    json.dumps(attachments, ensure_ascii=False) if attachments else None,
                    datetime.now().isoformat(timespec="seconds"),
                    notice_id,
                ),
            )

    def record_content_failure(self, notice_id: int, error: str) -> int:
        """记录一次正文抓取失败，返回累计失败次数。

        连续失败多次后就不再重试（见 design 的抓取预算控制）——
        反复请求同一个坏链接既浪费时间，也可能触发风控。
        """
        with transaction() as conn:
            conn.execute(
                """
                UPDATE notices
                   SET content_attempts = content_attempts + 1,
                       ai_error = ?, updated_at = ?
                 WHERE id = ?
                """,
                (error[:300], datetime.now().isoformat(timespec="seconds"), notice_id),
            )
            row = conn.execute(
                "SELECT content_attempts FROM notices WHERE id = ?", (notice_id,)
            ).fetchone()
        return int(row["content_attempts"]) if row else 0

    def list_without_content(
        self, *, limit: int = 50, max_attempts: int = 3, newest_first: bool = True
    ) -> list[dict[str, Any]]:
        """找出还没抓正文的通知，供正文抓取任务使用。

        Args:
            max_attempts: 失败超过这个次数的就跳过（不再浪费时间）
            newest_first: 优先抓最新的（用户最可能关心）
        """
        order = "DESC" if newest_first else "ASC"
        rows = get_connection().execute(
            f"""
            SELECT * FROM notices
             WHERE content_fetched = 0
               AND content_attempts < ?
               AND url IS NOT NULL AND url != ''
             ORDER BY COALESCE(publish_date, '0000-00-00') {order}, id {order}
             LIMIT ?
            """,
            (max_attempts, limit),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def content_stats(self) -> dict[str, int]:
        """正文抓取进度（供界面展示"抓取详情进度"）。"""
        row = get_connection().execute(
            """
            SELECT
                COUNT(*)                                          AS total,
                SUM(CASE WHEN content_fetched = 1 THEN 1 ELSE 0 END) AS fetched,
                SUM(CASE WHEN content_fetched = 0
                          AND content_attempts > 0 THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN content_fetched = 0
                          AND content_attempts = 0 THEN 1 ELSE 0 END) AS pending
              FROM notices
            """
        ).fetchone()
        return {
            "total": row["total"] or 0,
            "fetched": row["fetched"] or 0,
            "failed": row["failed"] or 0,
            "pending": row["pending"] or 0,
        }

    def save_ai_result(
        self,
        notice_id: int,
        *,
        category: str | None,
        summary: str | None,
        deadline: date | None,
        importance: int | None,
        target_audience: str | None,
        model: str,
        prompt_version: str,
        status: str = "done",
    ) -> None:
        with transaction() as conn:
            conn.execute(
                """
                UPDATE notices
                   SET ai_category = ?, ai_summary = ?, ai_deadline = ?,
                       ai_importance = ?, ai_target_audience = ?,
                       ai_model = ?, ai_prompt_version = ?, ai_status = ?,
                       updated_at = ?
                 WHERE id = ?
                """,
                (
                    category,
                    summary,
                    deadline.isoformat() if deadline else None,
                    importance,
                    target_audience,
                    model,
                    prompt_version,
                    status,
                    datetime.now().isoformat(timespec="seconds"),
                    notice_id,
                ),
            )

    def mark_ai_failed(self, notice_id: int, error: str) -> None:
        with transaction() as conn:
            conn.execute(
                "UPDATE notices SET ai_status = 'failed', ai_error = ? WHERE id = ?",
                (error[:500], notice_id),
            )

    # ------------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------------
    def data_revision(self) -> str:
        """数据版本：一个"通知内容变了没有"的廉价判据。

        =================================================================
        为什么需要它
        =================================================================

        前端轮询时要知道"要不要重新拉列表"。最初的判据是**通知总数**，
        但那只覆盖了"同步抓到了新通知"这一种情况 ——

            抓正文完成   不改变总数
            AI 分析完成  不改变总数

        结果：同步之后卡片先出现（总数变了 → 刷新），
        但 AI 摘要**永远不会自己补上**，用户必须手动切筛选或刷新才能看到。
        这正好破坏了 DESIGN.md 9.2 承诺的「AI 标签淡入」。

        =================================================================
        为什么不用 updated_at
        =================================================================

        `updated_at` 在**标记已读时也会变**（set_user_status 会更新它）。
        拿它当判据，用户每点开一条通知都会触发整表刷新 ——
        列表会不停跳动，而数据其实没变。

        所以这里只用三个"内容真的变了才会动"的计数：
            总数        ← 同步 / 导入带来新通知
            ai_done     ← AI 分析完成
            with_content← 正文抓取完成

        标记已读、收藏都不影响这三个数 —— 那些操作前端已经本地改过了，
        不需要再拉一次。
        """
        row = get_connection().execute(
            """
            SELECT
                COUNT(*)                                              AS total,
                SUM(CASE WHEN ai_status = 'done' THEN 1 ELSE 0 END)    AS ai_done,
                SUM(CASE WHEN content_fetched = 1 THEN 1 ELSE 0 END)   AS with_content
              FROM notices
            """
        ).fetchone()

        return f"{row['total'] or 0}:{row['ai_done'] or 0}:{row['with_content'] or 0}"

    def stats(
        self, *, due_within_days: int = 7, urgent_within_days: int = 3
    ) -> dict[str, Any]:
        """统计概览。

        Args:
            due_within_days: "即将截止"的窗口。侧栏徽标用默认的 7 天；
                             传别的值时，结果应与列表接口的
                             `deadline_within` 一致（两边口径必须相同，
                             否则用户会看到两个对不上的数字）。
            urgent_within_days: "紧急"的窗口，默认 3 天。

        为什么要分两档：界面上的紧迫度本来就是两级的
        （≤3 天红、≤7 天黄，见 DESIGN.md 9.3）。
        只给一个 7 天的数字，公仔就分不清"还有 2 天"和"还有 6 天"——
        两者都会被标成"着急"，而实际紧迫程度差一倍。
        """
        conn = get_connection()
        row = conn.execute(
            """
            SELECT
                COUNT(*)                                        AS total,
                SUM(CASE WHEN user_status='unread'  THEN 1 ELSE 0 END) AS unread,
                SUM(CASE WHEN user_status='starred' THEN 1 ELSE 0 END) AS starred,
                SUM(CASE WHEN ai_status='pending'   THEN 1 ELSE 0 END) AS ai_pending,
                SUM(CASE WHEN ai_status='done'      THEN 1 ELSE 0 END) AS ai_done,
                SUM(CASE WHEN ai_deadline IS NOT NULL
                          AND date(ai_deadline) >= {today}
                          AND date(ai_deadline) <= date({today}, ?)
                         THEN 1 ELSE 0 END)                     AS due_soon,
                SUM(CASE WHEN ai_deadline IS NOT NULL
                          AND date(ai_deadline) >= {today}
                          AND date(ai_deadline) <= date({today}, ?)
                         THEN 1 ELSE 0 END)                     AS due_urgent
            FROM notices
            """.format(today=_TODAY),
            (f"+{due_within_days} days", f"+{urgent_within_days} days"),
        ).fetchone()

        by_cat = conn.execute(
            """
            SELECT COALESCE(ai_category, site_category, '未分类') AS category,
                   COUNT(*) AS count
              FROM notices
             GROUP BY category
             ORDER BY count DESC
            """
        ).fetchall()

        return {
            "total": row["total"] or 0,
            "unread": row["unread"] or 0,
            "starred": row["starred"] or 0,
            "ai_pending": row["ai_pending"] or 0,
            "ai_done": row["ai_done"] or 0,
            "due_soon": row["due_soon"] or 0,
            "due_urgent": row["due_urgent"] or 0,
            "by_category": [dict(r) for r in by_cat],
        }

    def recent_fingerprints(self, source_id: int, limit: int = 60) -> set[str]:
        """取最近若干条的指纹。

        增量同步用它判断"是否遇到已知记录"从而提前停止翻页。
        取一页多一点的量（默认 60 = 3 页），保证跨页判断不会漏。
        """
        rows = get_connection().execute(
            "SELECT fingerprint FROM notices WHERE source_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (source_id, limit),
        ).fetchall()
        return {r["fingerprint"] for r in rows}


# 全局单例
notice_repo = NoticeRepository()
