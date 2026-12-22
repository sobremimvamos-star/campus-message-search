"""规则式意图解析 —— 没配 API Key 时助手的大脑。

=====================================================================
为什么值得做这一层
=====================================================================

本项目从头到尾的原则是「没 API Key 也能用」（三层降级）。
对话助手本来是这个原则的唯一例外 —— 没有哪条规则能回答自由提问。

但**大部分真实提问其实是有结构的**：

    "这周有什么要交的"     → 7 天内截止
    "奖学金有哪些"         → 分类=奖学金
    "未读的"               → 未读
    "关于实习的通知"       → 关键词搜索

这些不需要模型。把用户的自然语言映射到 `NoticeQuery` 的字段上，
就能给出**真实、准确**的答案 —— 而且是秒回的，不花一分钱。

真正需要模型的是"帮我看看这几条哪个更急""这篇通知到底要我做什么"
这类需要理解和概括的问题。所以两层是互补的，不是"降级将就"。

=====================================================================
诚实的边界
=====================================================================

解析不出来时**明确说"我没听懂"**，而不是硬猜一个筛选条件返回结果 ——
猜错的结果看起来像答案，用户会信，比直接说不知道糟得多。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ...ai.schema import ALLOWED_CATEGORIES

# ======================================================================
# 时间表达 → 天数窗口
# ======================================================================
# 顺序有讲究：更具体的写在前面，避免"这周"被"周"先匹配掉。
_TIME_PATTERNS: tuple[tuple[str, int, str], ...] = (
    # (正则, 天数, 给用户看的说法)
    (r"今天|今日|当天", 1, "今明两天"),
    (r"明天|明日", 1, "今明两天"),
    (r"这两天|近两天", 2, "两天内"),
    (r"三天内|3天内|三日内", 3, "三天内"),
    (r"一周内|一星期内|7天内|七天内", 7, "一周内"),
    (r"这周|本周|这个星期|这星期", 7, "本周"),
    (r"下周|下个星期", 14, "两周内"),
    (r"半个月内|两周内|2周内", 14, "两周内"),
    (r"这个月|本月|30天内|一个月内", 30, "本月内"),
    (r"最近|近期|近来", 7, "最近一周"),
)

# 表达"要看截止时间"的意图词
_DEADLINE_INTENT = (
    "要交", "截止", "到期", "什么时候", "什么时候截止", "来不及",
    "紧迫", "紧急", "快到期", "ddl", "DDL", "due",
)

# 表达"看整体"的意图词
_OVERVIEW_INTENT = (
    "多少条", "几条", "统计", "概况", "总览", "整体", "有多少",
    "什么情况", "分布",
)

# 状态词
_STATUS_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"未读|没读|没看过|新的", "unread"),
    (r"已读|看过了|读过的", "read"),
    (r"收藏|星标|标星", "starred"),
)

# 寒暄与致谢 —— 不是查询，别拿整句去搜（"你好"搜出 0 条像在装傻）
_GREETING_RE = re.compile(
    r"^(你好|您好|哈喽|嗨|hi|hello|在吗|小通|早上好|中午好|晚上好)[\s!！。,.~～]*$",
    re.IGNORECASE,
)
_THANKS_RE = re.compile(
    r"^(谢谢|多谢|感谢|谢了|thanks|thank you)[\s!！。,.~～]*$", re.IGNORECASE
)

# 与筛选无关的填充词，做关键词搜索前先剔掉，
# 否则 "这周有什么要交的" 会拿整句去搜，命中 0 条
_STOPWORDS = (
    "这周", "本周", "今天", "明天", "最近", "近期", "这个月", "本月",
    "有什么", "有哪些", "是什么", "有哪些通知", "的", "吗", "呢", "吧",
    "帮我", "看看", "查一下", "查查", "找找", "有没有", "哪些", "什么",
    "通知", "要交", "截止", "到期", "几条", "多少条", "情况", "怎么样",
    # 公文标题的常见前缀。剔掉它们能提高召回：
    # 搜"实习"能匹配到"关于实习的通知"，也能匹配到"实习岗位招聘"
    "关于", "有关", "对于", "针对",
)


@dataclass(slots=True)
class Intent:
    """解析出的查询意图。"""

    kind: str = "search"          # search / overview / wechat / unknown / greeting / thanks
    query: str = ""               # 关键词
    chat: str = ""                # 微信聊天对象（群名/备注名/wxid）
    category: str = ""
    unread_only: bool = False
    starred_only: bool = False
    deadline_within: int | None = None
    window_label: str = ""        # "本周" 这类给用户看的说法
    matched: list[str] = field(default_factory=list)
    # 内部用：实际匹配到的状态词（"未读""收藏"），要从关键词里剔掉
    _status_words: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        """没有任何筛选条件 —— 等于"给我看全部"，通常说明没听懂。"""
        return not any(
            (self.query, self.category, self.unread_only,
             self.starred_only, self.deadline_within)
        )

    def describe(self) -> str:
        """把条件说成人话，用于回复里说明"我是按什么找的"。"""
        parts = []
        if self.window_label:
            parts.append(self.window_label)
        if self.category:
            parts.append(f"「{self.category}」类")
        if self.unread_only:
            parts.append("未读")
        if self.starred_only:
            parts.append("已收藏")
        if self.query:
            parts.append(f"含「{self.query}」")
        return " + ".join(parts) if parts else "全部"


# ======================================================================
# 微信意图
# ======================================================================
#
# 规则模式（没配 LLM）也要能查微信，否则用户问「微信有什么消息」只会得到
# "没听懂"。这里只覆盖最直白的几种说法，复杂提问交给模型模式。
_WECHAT_RE = re.compile(r"微信")

# 这些词是"说话的 scaffolding"，不是要搜的关键词
_WECHAT_NOISE_RE = re.compile(
    r"微信|聊天记录|聊天|消息|记录|最近|最新|我的|里面|里|有没有|有什么|"
    r"说了什么|说什么|聊了什么|聊什么|怎么说|内容|帮我看看|帮我|看看|"
    r"搜一下|搜索|搜|查一下|查查|找一下|一下|吗|呢"
)
_QUOTED_RE = re.compile(r"[「\"“](.+?)[」\"”]")
_ASK_CHAT_RE = re.compile(r"说了什么|说什么|聊了什么|聊什么|内容|记录|怎么说")
_SEARCH_RE = re.compile(r"搜|查|找")
_PUNCT_RE = re.compile(r"[\s，。、？！:：「」\"“”'（）()]+")


def _parse_wechat(raw: str) -> Intent:
    """把「微信里 XX 说了什么」拆成（聊天对象, 关键词）。

    引号里的内容按动词判断归属：问「说了什么」→ 聊天名；说「搜/查」→ 关键词。
    剩下的正文再剔掉 scaffolding 词，剩下的才算关键词。
    """
    intent = Intent(kind="wechat")

    if "未读" in raw:
        intent.unread_only = True

    quoted = _QUOTED_RE.search(raw)
    qtext = quoted.group(1).strip() if quoted else ""
    if qtext:
        if _SEARCH_RE.search(raw) and not _ASK_CHAT_RE.search(raw):
            intent.query = qtext
        else:
            intent.chat = qtext

    body = _QUOTED_RE.sub(" ", raw)
    body = _WECHAT_NOISE_RE.sub(" ", body)
    body = body.replace("未读", " ")
    body = _PUNCT_RE.sub(" ", body).strip()

    if not intent.chat and not intent.query:
        intent.query = body[:40]
    return intent


# ======================================================================
# 解析
# ======================================================================
def parse(text: str) -> Intent:
    """把一句中文映射成查询条件。

    这是**启发式**，不追求理解所有说法 —— 目标是覆盖学生最常问的那几类。
    解析不出来时返回 kind="unknown"，由调用方决定怎么回应。
    """
    raw = (text or "").strip()
    if not raw:
        return Intent(kind="unknown")

    # 寒暄直接短接，别进入后面的筛选解析
    if _GREETING_RE.match(raw):
        return Intent(kind="greeting")
    if _THANKS_RE.match(raw):
        return Intent(kind="thanks")

    # 微信相关问法单独走一条路（数据源是本地微信，不是通知库）
    if _WECHAT_RE.search(raw):
        return _parse_wechat(raw)

    intent = Intent()

    # ---- 1. 分类 ----
    for cat in ALLOWED_CATEGORIES:
        if cat in raw:
            intent.category = cat
            intent.matched.append(cat)
            break

    # ---- 2. 状态 ----
    for pattern, status in _STATUS_PATTERNS:
        m = re.search(pattern, raw)
        if m:
            if status == "unread":
                intent.unread_only = True
            elif status == "starred":
                intent.starred_only = True
            intent.matched.append(status)
            # ⚠️ 记下**实际匹配到的那个词**，稍后要从关键词里剔掉。
            #    不剔的话，"未读的通知" 会变成
            #    `unread_only=True AND search="未读"` → 0 条。
            #    （这里不能用 `status` 去 replace —— 那是内部值 "unread"，
            #      原文里根本没有这个英文单词。）
            intent._status_words.append(m.group(0))
            break

    # ---- 3. 时间窗口 ----
    for pattern, days, label in _TIME_PATTERNS:
        if re.search(pattern, raw):
            intent.deadline_within = days
            intent.window_label = label
            intent.matched.append(f"{days}天")
            break

    # ---- 4. 关键词 ----
    # 先剥掉所有已识别的表达，剩下的才是要搜的词
    residue = raw
    for _, _, label in _TIME_PATTERNS:
        residue = residue.replace(label, " ")
    for word in _STOPWORDS:
        residue = residue.replace(word, " ")
    if intent.category:
        residue = residue.replace(intent.category, " ")
    # 状态词也要剔掉（"未读的通知"里的"未读"）
    for word in intent._status_words:
        residue = residue.replace(word, " ")
    residue = re.sub(r"[，,。？?！!、\s]+", " ", residue).strip()

    # 剩下的还得够长才当关键词，否则"要交的"这种残渣会搜出 0 条
    if len(residue) >= 2:
        intent.query = residue
        intent.matched.append(f"关键词:{residue}")

    # ---- 5. 判断意图类型 ----
    if any(k in raw for k in _OVERVIEW_INTENT):
        intent.kind = "overview"

    # "要交什么"这类问法没提到时间也默认看一周内 —— 用户的潜台词是"近期"
    if not intent.deadline_within and any(k in raw for k in _DEADLINE_INTENT):
        intent.deadline_within = 7
        intent.window_label = "本周"

    if intent.kind == "search" and intent.is_empty:
        intent.kind = "unknown"

    return intent


# ======================================================================
# 写操作意图 —— 没配 Key 时也能改数据
# ======================================================================
#
# 为什么规则层必须支持写操作：
#   用户要的能力是「问答 + 执行操作」。如果写操作只在模型模式可用，
#   那么"没配 Key 也能用"这条底线在助手这里就破了 ——
#   而大多数常见操作（标记已读、收藏、改分类）根本不需要理解语义。
#
# ⚠️ 这里只**生成待确认动作**，绝不直接执行。
#    真正的写入仍走 /api/assistant/action，由用户点确认后触发。

_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

# "第 1 条" / "第一条" / "第 1、2 条"
_ORDINAL_RE = re.compile(r"第\s*(\d+|[一二两三四五六七八九十])\s*条")
# 指代当前打开的那条
_PRONOUN_RE = re.compile(r"这条|该条|当前这条|这条通知|这一条|它")
# 直接写编号
_HASH_ID_RE = re.compile(r"(?:#|编号\s*[:：]?\s*)(\d+)")

# 动词。⚠️ 顺序有意义：先认否定式，再认肯定式
_MARK_READ_RE = re.compile(
    r"标记为?已读|标为已读|设为已读|改成已读|改为已读|标成已读|置为已读"
    r"|设为已阅|标为已阅|标记已读"
)
_UNSTAR_RE = re.compile(r"取消收藏|取消星标|取消标星|去掉收藏|取消标记")
_STAR_RE = re.compile(r"收藏|星标|标星")
_CAT_VERB_RE = re.compile(r"设为|改成|改为|归到|归为|归入|分类到|分类改成")
_ADD_CAL_RE = re.compile(r"(?:加入?|加到|放进|添加到|写入|记入|提醒我).{0,10}(?:日历|日程|待办)")
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


@dataclass(slots=True)
class ActionIntent:
    """一条写操作意图。

    tool 为空 + error 非空 = 听出了要改东西，但定位不到改哪条。
    """

    tool: str = ""              # mark_read / set_category / star_notice
    args: dict = field(default_factory=dict)
    error: str = ""


def _to_int(s: str) -> int:
    return int(s) if s.isdigit() else _CN_NUM.get(s, 0)


def _resolve_ids(raw: str, context: dict | None) -> tuple[list[int], str]:
    """找出这句话要操作的通知编号。

    Returns:
        (ids, error)
        - ids 非空 → 定位成功
        - ids 空 & error 非空 → 有目标指代但解析不了（要告诉用户原因）
        - 两者都空 → 压根没提目标（交给调用方决定是不是写操作）
    """
    ctx = context or {}
    citations = [int(c) for c in (ctx.get("citations") or []) if str(c).isdigit()]

    ords = _ORDINAL_RE.findall(raw)
    if ords:
        ids: list[int] = []
        for s in ords:
            n = _to_int(s)
            if not (1 <= n <= len(citations)):
                head = (
                    f"我只记得最近一次回答里的 {len(citations)} 条通知"
                    if citations
                    else "我还没给你列过通知"
                )
                return [], f"{head}，没有第 {n} 条。先问一句（比如「奖学金有哪些」）再按编号操作。"
            ids.append(citations[n - 1])
        return ids, ""

    if _PRONOUN_RE.search(raw):
        nid = ctx.get("notice_id")
        if nid:
            return [int(nid)], ""
        return [], "现在没有打开某条通知。先让我列出一组，再说「第几条」。"

    m = _HASH_ID_RE.search(raw)
    if m:
        return [int(m.group(1))], ""

    return [], ""


def parse_action(text: str, context: dict | None = None) -> ActionIntent | None:
    """识别写操作意图。

    返回 None 表示这句不是写操作 —— 交给查询解析（
    例如「收藏的通知」是筛选收藏，不是去收藏某一条）。
    """
    raw = (text or "").strip()
    if not raw:
        return None

    # ---- 1. 先认动词 ----
    if _MARK_READ_RE.search(raw):
        tool, base = "mark_read", {}
    elif _UNSTAR_RE.search(raw):
        tool, base = "star_notice", {"starred": False}
    elif _STAR_RE.search(raw):
        tool, base = "star_notice", {"starred": True}
    else:
        tool, base = "", {}

    # 改分类：要同时有"分类变更动词"和一个合法分类词。
    # ⚠️ 必须要求合法分类词，否则「把第 1 条改为已读」会被误判成改分类。
    cat = next((c for c in ALLOWED_CATEGORIES if c in raw), "")
    if _CAT_VERB_RE.search(raw) and cat:
        tool, base = "set_category", {"category": cat}
    elif _ADD_CAL_RE.search(raw):
        tool, base = "add_calendar_task", {}

    if not tool:
        return None

    # ---- 2. 定位目标 ----
    ids, err = _resolve_ids(raw, context)
    if err:
        return ActionIntent(error=err)

    if tool == "add_calendar_task":
        from datetime import date, timedelta

        task_date = ""
        dm = _ISO_DATE_RE.search(raw)
        if dm:
            task_date = dm.group(1)
        elif "今天" in raw or "今日" in raw:
            task_date = date.today().isoformat()
        elif "明天" in raw or "明日" in raw:
            task_date = (date.today() + timedelta(days=1)).isoformat()
        elif "后天" in raw:
            task_date = (date.today() + timedelta(days=2)).isoformat()

        if ids:
            if len(ids) != 1:
                return ActionIntent(error="一次只能把一条通知加入日历，请指定其中一条。")
            args: dict = {"notice_id": ids[0]}
            if task_date:
                args["task_date"] = task_date
            return ActionIntent(tool=tool, args=args)

        # 允许无通知关联时直接提取自定义日程标题（例如 "把交实验报告加入明天日历"）
        m_title = re.search(r"(?:把|将)(.+?)(?:加入?|加到|放进|添加到|写入|记入)", raw)
        custom_title = m_title.group(1).strip("「」\"' ") if m_title else ""
        if custom_title:
            args = {"title": custom_title}
            if task_date:
                args["task_date"] = task_date
            return ActionIntent(tool=tool, args=args)
        return None

    if not ids:
        # 有动词却没提目标 → 不当写操作。否则「收藏的通知」会被吃掉。
        return None

    # ---- 3. 组装参数（与工具层签名一致）----
    if tool == "mark_read":
        return ActionIntent(tool=tool, args={"notice_ids": ids})
    if len(ids) != 1:
        return ActionIntent(error="一次只能改一条的分类或收藏状态，请指定其中一条。")
    return ActionIntent(tool=tool, args={"notice_id": ids[0], **base})


# ======================================================================
# 回复渲染
# ======================================================================
def render_search_reply(intent: Intent, rows: list[dict], total: int) -> str:
    """把查询结果说成人话。"""
    if not rows:
        # 「这周要交什么」时说"没有找到本周的通知"读起来像"这周没通知"，
        # 其实用户问的是"这周有没有要截止的" —— 措辞要贴住问题本身。
        if intent.deadline_within and not intent.query and not intent.category:
            return f"{intent.window_label or '近期'}没有要截止的通知。"
        return f"没有找到{intent.describe()}的通知。"

    lines = [f"找到 **{total}** 条{intent.describe()}的通知："]

    for r in rows[:8]:
        bits = [f"**{r['title'][:40]}**"]
        meta = []
        if r.get("ai_deadline"):
            meta.append(f"截止 {r['ai_deadline']}")
        cat = r.get("ai_category") or r.get("site_category")
        if cat:
            meta.append(cat)
        if r.get("department"):
            meta.append(str(r["department"])[:14])
        if meta:
            bits.append("　" + " · ".join(meta))
        lines.append("- " + "\n  ".join(bits))

    if total > len(rows):
        lines.append(f"\n（另有 {total - len(rows)} 条，可以在收件箱里看到）")

    # ⚠️ 文案必须和行为一致：标题本身不可点，可点的是下面的编号按钮。
    #    第一版写的是"点上面的标题可以直接打开"——标题根本没有绑定点击，
    #    用户点了没反应，比不提示还糟。
    lines.append("\n点下面的编号可以打开对应通知。")
    return "\n".join(lines)


def render_overview_reply(stats: dict) -> str:
    """整体情况。

    ⚠️ 工具的返回值是**数据**（英文键），这里是**讲给人听**的那一层。
    两者分开，是因为同一个工具结果既要给模型看（`to_model_text`），
    也要给用户看（这里），两边的措辞需求不一样。
    """
    lines = [
        f"目前一共 **{stats.get('total', 0)}** 条通知，"
        f"其中未读 **{stats.get('unread', 0)}** 条、"
        f"收藏 {stats.get('starred', 0)} 条。",
    ]

    due = stats.get("due_within_7_days", 0)
    if due:
        lines.append(f"\n⏰ **{due} 条**将在 7 天内截止，别忘了看。")
    else:
        lines.append("\n7 天内没有要截止的。")

    cats = stats.get("by_category") or {}
    if cats:
        top = "、".join(f"{k} {v}" for k, v in list(cats.items())[:6])
        lines.append(f"\n分类分布：{top}")

    return "\n".join(lines)


# 没听懂时给的建议 —— 直接列例子比说"我不理解"有用
UNKNOWN_REPLY = """没太听懂这句。可以试试这样问：

- 这周有什么要交的
- 奖学金有哪些
- 未读的通知
- 关于实习的通知
- 一共多少条

也可以直接在输入框里打字搜索。"""


GREETING_REPLY = """我是小通，你的通知助手。

可以问我：
- 这周有什么要交的
- 奖学金有哪些
- 未读的通知

也能帮你操作（我会先请你确认）：
- 把第 1 条标记为已读
- 收藏第 2 条
- 把第 1 条改成竞赛"""


def render_wechat_reply(intent: Intent, data: dict) -> str:
    """把微信查询结果说成人话。

    数据来自本地微信库，**不编内容** —— 只列工具真的读到的条目。
    """
    chats = data.get("chats")
    if chats is not None:
        if not chats:
            return "最近没有读到微信会话。"
        lines = [f"最近 {len(chats)} 个微信会话："]
        for c in chats:
            unread = f"（{c.get('unread')} 条未读）" if c.get("unread") else ""
            sender = f"{c.get('sender')}: " if c.get("sender") else ""
            last = (c.get("last_message") or "").replace("\n", " ")[:60]
            lines.append(f"- [{c.get('time')}] {c.get('chat')}{unread} {sender}{last}")
        return "\n".join(lines)

    messages = data.get("messages") or []
    if not messages:
        target = intent.chat or intent.query
        return f"没在微信里找到{'含「' + target + '」的' if target else ''}消息。"

    if intent.query:
        head = f"在微信里找到 {len(messages)} 条含「{intent.query}」的消息："
    elif intent.chat:
        head = f"「{intent.chat}」最近 {len(messages)} 条消息："
    else:
        head = f"最近 {len(messages)} 条微信消息："

    lines = [head]
    for m in messages:
        chat = f"[{m.get('chat')}] " if m.get("chat") else ""
        who = f"{m.get('sender')}: " if m.get("sender") else ""
        content = (m.get("content") or "").replace("\n", " ")[:100]
        lines.append(f"- [{m.get('time')}] {chat}{who}{content}")
    return "\n".join(lines)


def render_greeting_reply() -> str:
    return GREETING_REPLY


def render_unknown_reply() -> str:
    return UNKNOWN_REPLY
