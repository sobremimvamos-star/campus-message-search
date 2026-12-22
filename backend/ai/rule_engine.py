"""规则引擎 —— 无大模型时的兜底分类与抽取。

=====================================================================
为什么必须有这一层（见 ADR-006）
=====================================================================

目标用户是学生，不一定有 API Key，也可能网络不通、额度耗尽。
如果软件离了大模型就不能用，那「信息不遗漏」这个定位就是空话。

因此采用三层降级：
    1. 用户修正偏好表（命中则直接用，零成本）
    2. 大模型 API（配了 Key 才走）
    3. **规则引擎**（本模块）—— 永远可用

规则引擎的能力上限不高（关键词匹配 + 正则），但它保证：
    · 没有 Key 也能分类、抽截止时间、生成摘要
    · 答辩演示不会因网络或额度问题翻车
    · 可以和 AI 结果做对比，量化 AI 带来的提升

=====================================================================
设计取舍
=====================================================================

分类用**加权关键词打分**而不是简单命中：
    "关于国家奖学金评选工作的通知" 里"奖学金"和"评选"都命中，
    简单命中会平票；加权后"奖学金"权重更高，结果更准。

截止时间用**多模式正则**而不是单一模式：
    中文通知的表述非常多样（"请于X前""截止时间为X""X前提交"），
    单一模式漏检率很高。

不确定时**宁可不填**：
    抽错截止时间比抽不到更糟 —— 用户会按错误的时间行动。
    因此只在高置信模式下才返回结果。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

# ======================================================================
# 分类关键词表
# ======================================================================
# 权重说明：
#   3 = 该词几乎只出现在这一类里（强特征）
#   2 = 常见但非专属
#   1 = 弱相关，仅作辅助
CATEGORY_KEYWORDS: dict[str, dict[str, int]] = {
    "奖学金": {
        "奖学金": 3, "助学金": 3, "国家奖学金": 3, "励志奖学金": 3,
        "评奖": 2, "评优": 2, "资助": 2, "困难认定": 3, "助学贷款": 3,
        "公示": 1, "拟推荐": 2, "获奖": 1,
    },
    "竞赛": {
        "竞赛": 3, "大赛": 3, "挑战杯": 3, "选拔赛": 3, "参赛": 2,
        "创新创业": 2, "学科竞赛": 3, "队伍": 1,
        "赛区": 2, "决赛": 2, "初赛": 2, "获奖名单": 2,
        # "遴选""说课"实测需要：主题团课说课比赛被误分到"活动"
        "遴选": 2, "说课": 3, "比赛": 1,
    },
    "讲座": {
        "讲座": 3, "学术报告": 3, "报告会": 3, "论坛": 2, "研讨会": 2,
        "沙龙": 2, "主讲人": 3, "学术交流": 2, "前沿": 1,
    },
    "教务": {
        "选课": 3, "考试": 3, "成绩": 2, "学籍": 3, "培养方案": 3,
        "毕业": 2, "学分": 3, "课程": 2, "教学": 2, "学位": 2,
        "论文": 2, "答辩": 2, "预警": 2, "转专业": 3, "辅修": 3,
        "四六级": 3, "缓考": 3, "重修": 3,
        # 访学/交流项目属于教务（实测"西澳大学访学项目"被误分到"活动"）
        "访学": 3, "交换生": 3, "留学": 3, "交流项目": 2, "培养": 1,
    },
    "科研": {
        "科研": 3, "项目申报": 3, "立项": 3, "基金": 2, "课题": 3,
        "自然科学基金": 3, "研发计划": 3, "专项": 2, "申报指南": 3,
        "征求意见": 1, "成果": 2, "专利": 3, "重点实验室": 3,
    },
    "就业": {
        "招聘": 3, "实习": 3, "宣讲会": 3, "就业": 3, "求职": 3,
        "简历": 3, "双选会": 3, "用人单位": 3, "岗位": 2, "面试": 2,
    },
    "活动": {
        "活动": 2, "演出": 3, "晚会": 3, "社团": 3,
        "运动会": 3, "文艺": 2, "征集": 2, "作品": 2, "志愿服务": 3,
        "喜报": 2, "斩获": 2, "佳绩": 2,
    },
    "行政": {
        "维护": 2, "系统": 1, "校园卡": 3, "后勤": 3, "财务": 2,
        "放假": 3, "假期": 2, "值班": 2, "会议": 2, "聘任": 2,
        "考核": 2, "党建": 3, "党日": 3, "干部": 2, "评选推荐": 1,
        "诈骗": 2, "安全": 1, "报销": 3, "资产": 2,
    },
}

# ======================================================================
# 截止时间模式
# ======================================================================
# 按置信度分组：只有高置信度模式才直接采用。
# 每组第一个捕获组是年（可缺失），第二/三是月、日。
_DEADLINE_PATTERNS: list[tuple[str, str]] = [
    # ---- 高置信度：明确表达"截止"语义 ----
    (r"截止(?:日期|时间)?[为是：:\s]*(\d{4})?[年\-/](\d{1,2})[月\-/](\d{1,2})", "high"),
    (r"(\d{4})[年\-/](\d{1,2})[月\-/](\d{1,2})日?\s*(?:前|之前)\s*(?:提交|报送|报名|申请|完成|截止)", "high"),
    (r"请于\s*(\d{4})?[年\-/]?(\d{1,2})[月\-/](\d{1,2})日?\s*(?:前|之前)", "high"),
    (r"于\s*(\d{4})?[年\-/]?(\d{1,2})[月\-/](\d{1,2})日?\s*(?:前|之前)\s*(?:将|把)", "high"),
    (r"(\d{4})?[年\-/]?(\d{1,2})[月\-/](\d{1,2})日?\s*(?:前|之前)\s*(?:提交|报送|报名|申请|反馈)", "high"),
    (r"报名(?:截止|时间)[为是：:\s]*(\d{4})?[年\-/]?(\d{1,2})[月\-/](\d{1,2})", "high"),
    # 容忍日期与"前"之间插入的内容（实测教训，2026-10-06）：
    #   "请符合条件人员于10月9日（星期五）12:00前将《报名表》报送..."
    # 中间夹了"（星期五）12:00"，上面几个模式都匹配不到。
    # 用 [^。；] 限制在同一句内，避免跨句误匹配。
    (r"[于在]\s*(\d{4})?[年\-/]?(\d{1,2})[月\-/](\d{1,2})日[^。；;]{0,20}?前", "high"),
    # ---- 中置信度：有日期但语义不够明确 ----
    (r"(\d{4})[年\-/](\d{1,2})[月\-/](\d{1,2})日", "medium"),
]

# 相对时间：N 个工作日内 / N 天内
_RELATIVE_PATTERNS: list[tuple[str, str]] = [
    (r"(\d{1,2})\s*个工作日内", "workday"),
    (r"(\d{1,2})\s*个工作日后", "workday_after"),
    (r"(\d{1,2})\s*(?:个)?(?:自然)?日内", "day"),
]

# 判定"这是自然语言而非表格数据"时，中文数量的下界。
#
# 真正的表格行（"已完成作业GPU卡时12926"）中文通常不到 8 个字；
# 而人话即使数字再多，中文也远超这个数。
_MIN_CHINESE_FOR_PROSE = 10

# 触发"这条有时限"的上下文词。用于判断是否值得抽日期。
_DEADLINE_CONTEXT = (
    "截止", "前提交", "前报送", "前将", "前完成", "报名", "申请",
    "请于", "日期", "时间", "期限内", "工作日",
)

# ⚠️ 比上面更严格的一组：**明确表达"截止"语义**的词。
#
# 为什么需要两组（实测教训，2026-10-06）：
#   中置信度模式（任意 `YYYY年M月D日`）如果只要求"全文任何地方有语境词"，
#   就会把正文表格里的**历史数据日期**当成截止时间。
#   实测中一条"算力中心公示"的正文是 GPU 时长清单，
#   里面全是 `2025年11月24日-2025年12月29日` 这类区间，
#   规则引擎抽出了 `2025-11-24` —— 完全错误，用户会按错误时间行动。
#
# 所以中置信度要求日期**附近**出现这些词，而不是全文任意位置。
# 注意这里刻意**不含**"时间""日期"这类宽泛词。
_STRONG_DEADLINE_CONTEXT = (
    "截止", "前提交", "前报送", "前将", "前完成", "前反馈",
    "报名", "请于", "期限内", "之前提交",
)

# 日期区间的分隔符。出现在日期后面说明这是区间起点，不是截止时间。
_DATE_RANGE_SEPARATORS = ("-", "—", "~", "至", "到")

# ======================================================================
# 重要度启发式
# ======================================================================
# 出现这些词说明影响面大（国家级项目、全校范围、强制要求）
_IMPORTANCE_HIGH = (
    "国家奖学金", "国家自然科学基金", "国家重点研发", "紧急", "重要",
    "全校", "全体", "必须", "务必",
)


@dataclass(slots=True)
class RuleResult:
    """规则引擎的分析结果。

    `source` 字段标明这条结果来自哪一层，便于：
      · 界面区分展示（AI 结果 vs 规则结果）
      · 评估时对比两层的准确率
    """

    category: str = "其他"
    summary: str = ""
    deadline: date | None = None
    importance: int = 3
    target_audience: str = ""
    source: str = "rule_engine"
    confidence: float = 0.0
    matched_keywords: list[str] = field(default_factory=list)
    deadline_confidence: str = ""


class RuleEngine:
    """关键词分类 + 正则抽取。无状态，可安全复用。"""

    def __init__(self, today: date | None = None) -> None:
        # 允许注入"今天"，让测试可复现
        self._today = today

    @property
    def today(self) -> date:
        return self._today or date.today()

    # ------------------------------------------------------------------
    def analyze(
        self,
        title: str,
        content: str = "",
        *,
        department: str = "",
        publish_date: date | None = None,
    ) -> RuleResult:
        """对一条通知做完整分析。"""
        # 标题权重高于正文：标题是作者对内容的高度概括
        text = f"{title} {title} {content[:800]}"

        category, score, matched = self.classify(text)
        deadline, dl_conf = self.extract_deadline(content or title)

        return RuleResult(
            category=category,
            summary=self.make_summary(title, content),
            deadline=deadline,
            importance=self.estimate_importance(title, department, deadline),
            target_audience=self.guess_audience(text),
            confidence=score,
            matched_keywords=matched,
            deadline_confidence=dl_conf,
        )

    # ------------------------------------------------------------------
    # 分类
    # ------------------------------------------------------------------
    def classify(self, text: str) -> tuple[str, float, list[str]]:
        """加权关键词分类。

        Returns:
            (类别, 得分, 命中的关键词列表)
        """
        scores: dict[str, float] = {}
        matched: dict[str, list[str]] = {}

        for category, keywords in CATEGORY_KEYWORDS.items():
            total = 0.0
            hits: list[str] = []
            for word, weight in keywords.items():
                count = text.count(word)
                if count:
                    # 同一关键词出现多次略微加成，但设上限避免长文主导
                    total += weight * min(count, 3)
                    hits.append(word)
            if total > 0:
                scores[category] = total
                matched[category] = hits

        if not scores:
            return "其他", 0.0, []

        best = max(scores, key=lambda c: scores[c])
        return best, scores[best], matched[best]

    # ------------------------------------------------------------------
    # 截止时间
    # ------------------------------------------------------------------
    def extract_deadline(self, text: str) -> tuple[date | None, str]:
        """抽取截止日期。

        返回 (日期, 置信度)。置信度为 "" 表示没抽到。

        ⚠️ 抽错比抽不到更糟 —— 用户会按错误的时间行动。
        因此只在能明确判断时返回。
        """
        if not text:
            return None, ""

        # 先看有没有"截止"语义的上下文，没有就不必费力抽日期
        has_context = any(k in text for k in _DEADLINE_CONTEXT)

        # 相对时间优先（"3 个工作日内"语义明确）
        for pattern, kind in _RELATIVE_PATTERNS:
            m = re.search(pattern, text)
            if m:
                n = int(m.group(1))
                if kind == "workday":
                    return self._add_workdays(n), "high"
                if kind == "day":
                    return self.today + timedelta(days=n), "high"

        candidates: list[tuple[date, str]] = []

        for pattern, confidence in _DEADLINE_PATTERNS:
            for m in re.finditer(pattern, text):
                d = self._build_date(m)
                if d is None:
                    continue

                # 中置信度要过两道额外检查，避免把正文里的
                # 普通日期（表格数据、活动时间）误当成截止时间
                # 落款日期不是截止时间（任何置信度都要排除）
                if self._looks_like_signature(text, m.start(), m.end()):
                    continue

                if confidence == "medium":
                    if self._in_date_range(text, m.start(), m.end()):
                        continue
                    if not self._has_local_context(text, m.start(), m.end()):
                        continue

                candidates.append((d, confidence))

        if not candidates:
            return None, ""

        # 高置信度优先；同为高置信度时取最近的未来日期
        high = [c for c in candidates if c[1] == "high"]
        pool = high or candidates

        future = [c for c in pool if c[0] >= self.today]
        chosen = min(future, key=lambda c: c[0]) if future else min(pool, key=lambda c: c[0])

        # 兜底：中置信度且全文都没有截止语境时，宁可不填
        if chosen[1] == "medium" and not has_context:
            return None, ""

        return chosen[0], chosen[1]

    @staticmethod
    def _looks_like_signature(text: str, start: int, end: int) -> bool:
        """判断该日期是否是**落款日期**（发文单位 + 日期）。

        实测教训（2026-10-06）：
            通知末尾常有
                "党委组织部
2026年9月30日"
            这不是截止时间。但它附近可能出现"报名表"这类词，
            导致被误判为截止时间 —— 用户会以为要在这天之前行动。

        判定依据（满足其一）：
          1. 前面紧跟中文单位名（以 部/院/处/室/中心/委员会 等结尾）
          2. 位于正文最后 60 字内，且前面没有强截止语境
        """
        # 取日期前的短片段
        before = text[max(0, start - 20) : start].strip()

        # 依据 1：前面紧跟发文单位名
        if re.search(r"[一-鿿]{2,15}(?:部|院|处|室|中心|委员会|党委|团委|办公室)$", before):
            return True

        # 依据 2：位于正文末尾且附近无强截止语境
        if start > len(text) * 0.85:
            nearby = text[max(0, start - 40) : min(len(text), end + 20)]
            if not any(k in nearby for k in _STRONG_DEADLINE_CONTEXT):
                return True

        return False

    @staticmethod
    def _in_date_range(text: str, start: int, end: int) -> bool:
        """判断该日期是否属于一个**日期区间**（如 2025年11月24日-2025年12月29日）。

        区间里的日期是"统计口径""服务周期"之类的数据，
        不是用户要行动的截止时间。
        """
        after = text[end : end + 3].strip()
        before = text[max(0, start - 3) : start].strip()

        for sep in _DATE_RANGE_SEPARATORS:
            # 日期后面紧跟分隔符 → 区间起点
            if after.startswith(sep):
                return True
            # 日期前面紧跟分隔符 → 区间终点
            if before.endswith(sep):
                return True
        return False

    @staticmethod
    def _has_local_context(
        text: str, start: int, end: int, *, window: int = 40
    ) -> bool:
        """判断日期**附近**是否出现明确的截止语义词。

        为什么要局部而不是全文（实测教训）：
            一条通知的正文可能几千字，全文任意位置出现"报名"，
            就让所有中置信度日期都被采用 —— 表格数据也会中招。
        """
        nearby = text[max(0, start - window) : min(len(text), end + window)]
        return any(k in nearby for k in _STRONG_DEADLINE_CONTEXT)

    def _build_date(self, m: re.Match) -> date | None:
        """从正则匹配构造日期，处理年份缺失的情况。"""
        groups = m.groups()
        if len(groups) < 3:
            return None

        year_s, month_s, day_s = groups[0], groups[1], groups[2]
        try:
            month, day = int(month_s), int(day_s)
        except (TypeError, ValueError):
            return None

        if not (1 <= month <= 12 and 1 <= day <= 31):
            return None

        if year_s:
            year = int(year_s)
        else:
            # 缺年份：默认今年；若已过去则认为是明年
            # （通知里"12月1日前"在 10 月发布时，指的是今年）
            year = self.today.year
            try:
                if date(year, month, day) < self.today:
                    # 只在不合理时才跳到明年（超过 6 个月的历史日期更可能是明年）
                    if (self.today - date(year, month, day)).days > 180:
                        year += 1
            except ValueError:
                return None

        try:
            return date(year, month, day)
        except ValueError:
            return None

    def _add_workdays(self, n: int) -> date:
        """N 个工作日后的日期（跳过周末；不考虑法定节假日）。"""
        d = self.today
        added = 0
        while added < n:
            d += timedelta(days=1)
            if d.weekday() < 5:
                added += 1
        return d

    # ------------------------------------------------------------------
    # 摘要与重要度
    # ------------------------------------------------------------------
    def make_summary(self, title: str, content: str = "", *, max_len: int = 60) -> str:
        """生成摘要。

        规则引擎**没有概括能力**，所以这里做的是"挑一句最像概括的话"，
        而不是真的总结。目标是把信息量从"标题复述"提升到"正文里最有用的一句"。

        选句规则（按顺序）：
          1. 跳过抬头（"全校各单位："）与分项条款（"（一）……"）
          2. 跳过表格数据行
          3. 取第一句够长的自然语言句子
          4. **太长的不跳过，而是剥离引用后自然截断**

        ⚠️ 第 4 条是 2026-10-11 补的，之前是"太长就跳过"，实测会挑错：

            正文第 1 句（170 字，理想答案）
                "为贯彻落实《…决定》以及《…实施方案》等部署要求，
                 组织开展"双百行动"帮扶干部新一轮选派工作，现拟选派2人…"
                → 因为超过 120 字被跳过 ✗

            正文第 4 句（31 字，被选中）
                "（一）政治立场坚定，敢于担当尽责，工作作风务实，专业能力过硬；"
                → 这是资格条款的第一项，完全不是摘要 ✗

        跳过"太长"的句子等于**惩罚信息量最大的那句** ——
        公文的第一段往往很长，因为它要把依据、目的、事项都交代清楚。

        ⚠️ 表格行判定也放宽了（同一轮修复）：
            原来的判据是"数字占比 > 25%"，但
                "自2025年11月24日…已稳定运营311天，平均使用率61%"
            数字占比 33%，被误判成表格行而跳过 —— 它明明是句人话。
            现在加一条：中文够多的句子不算表格行。
        """
        if content:
            for raw in re.split(r"[。！？\n]", content):
                sentence = raw.strip()
                if len(sentence) < 12:
                    continue
                if self._looks_like_list_item(sentence):
                    continue
                if self._looks_like_table_row(sentence):
                    continue

                cleaned = self._truncate_natural(sentence, max_len)
                if len(cleaned) >= 12:
                    return cleaned

        return title[:max_len]

    # ------------------------------------------------------------------
    # 摘要的辅助判定
    # ------------------------------------------------------------------
    # 分项条款的编号开头：公文的"一、二、三"和"（一）（二）"都是条目，
    # 不是概括。它们出现在正文里，但拿来做摘要毫无意义。
    _LIST_ITEM_RE = re.compile(
        r"^\s*(?:"
        r"[（(]\s*[一二三四五六七八九十百\d]+\s*[)）]"     # （一）(1)
        r"|[一二三四五六七八九十]+\s*[、.．]"                # 一、 二.
        r"|\d+\s*[、.．)）]"                                 # 1. 2、
        r"|[①②③④⑤⑥⑦⑧⑨⑩]"                              # ①
        r"|第\s*[一二三四五六七八九十\d]+\s*[，,、]"          # 第一，
        r"|[一二三四五六七八九十]+\s*是[，,]"                # 一是，
        r")"
    )

    # 书名号、引号、发文字号括号 —— 出现在小句里说明它在"列依据文件"
    _CITATION_MARKERS = ("《", "》", "〈", "〉", "〔", "〕")

    # 小句切分：逗号、顿号、分号
    _CLAUSE_SPLIT_RE = re.compile(r"[，,；;]")

    @classmethod
    def _looks_like_list_item(cls, sentence: str) -> bool:
        """判断是否是以编号开头的分项条款。"""
        return bool(cls._LIST_ITEM_RE.match(sentence))

    @classmethod
    def _informative_clauses(cls, sentence: str) -> list[str]:
        """按逗号切分，丢掉"列依据文件"那一类小句。

        为什么按小句处理而不是整句正则替换：

            公文开头的依据引用经常是**嵌套且不规范**的，实测遇到：

                《…印发〈关于开展…行动的实施方案》的通知》（粤委办〔2023〕10号）

            注意里面的 〈 是被 》 关掉的（原文如此，不规范）。
            用 `《[^》]*》` 去替换，只能吃掉到第一个 》 为止，
            会剩下 "的通知》" 这种碎片 —— 摘要里出现这个就很难看。

        换成按逗号切分后，整个"为贯彻落实《…》《…》（…号）等部署要求"
        是一个小句，**整句丢掉**，不会留下任何碎片。
        """
        out: list[str] = []
        for clause in cls._CLAUSE_SPLIT_RE.split(sentence):
            clause = clause.strip()
            if not clause:
                continue
            # 含书名号/发文字号 → 这是在列依据，不是内容
            if any(m in clause for m in cls._CITATION_MARKERS):
                continue
            out.append(clause)
        return out

    @classmethod
    def _truncate_natural(cls, sentence: str, max_len: int) -> str:
        """把长句压缩到 max_len 以内，优先保留有信息量的小句。

        步骤：
          1. 丢掉"列依据文件"的小句
          2. 剩余小句按顺序拼接，直到放不下为止
          3. 一个小句都留不下时，退回硬截

        拼接而不是硬截，是为了保证结果读起来是完整的短语，
        不会出现 "…帮扶干部新一轮选" 这种断在半截词上的结果。
        """
        clauses = cls._informative_clauses(sentence)

        if not clauses:
            # 整句都在列依据 —— 退回硬截，至少给点东西
            return re.sub(r"\s+", "", sentence)[:max_len]

        result = ""
        for clause in clauses:
            candidate = f"{result}，{clause}" if result else clause
            if len(candidate) > max_len:
                break
            result = candidate

        # 第一个小句就超长：单独截它
        if not result:
            result = clauses[0][:max_len]

        return result.strip("，,、；;：: 　")

    @staticmethod
    def _looks_like_table_row(sentence: str) -> bool:
        """判断这段文字是否像表格数据而非自然语言。

        依据（任一命中即算）：
          1. 含日期区间（"2025年11月24日-2025年12月29日"这类统计口径）
          2. 数字占比过高，**且中文很少**

        ⚠️ 第 2 条必须同时看"中文有多少"，只看数字占比会误伤。

        实测（2026-10-11）：

            "自2025年11月24日正式开通校级算力平台用户试用以来，
              截至2026年10月1日已稳定运营311天，算力平台平均使用率61%"

            数字占比 33% > 25% → 被判为表格行 ✗

        但它明明是一句完整的人话，只是数字多了点。
        真正的表格行（"已完成作业GPU卡时12926"）中文通常不到 8 个字。
        所以加一条中文数量的下界，两者一起判。
        """
        if not sentence:
            return True

        # 日期区间：统计口径的典型特征，单独命中就算
        #
        # ⚠️ 结尾的 `日?` 不能省（2026-10-11 发现）。
        #    中文日期区间的**最常见写法**是带"日"的：
        #        2025年11月24日-2025年12月29日
        #    原正则写成 `\d{1,2}\s*[-~至到]`，要求数字后面**直接**跟分隔符，
        #    于是这个格式一直匹配不到 —— 它靠后面的"数字占比"兜住了，
        #    所以没人发现。等数字占比的判据一放宽，漏洞就露出来了。
        if re.search(
            r"\d{4}\s*[年\-/]\s*\d{1,2}\s*[月\-/]\s*\d{1,2}\s*日?"
            r"\s*[-~至到]\s*"
            r"\d{4}\s*[年\-/]\s*\d{1,2}",
            sentence,
        ):
            return True

        digits = sum(c.isdigit() for c in sentence)
        chinese = sum("一" <= c <= "鿿" for c in sentence)

        # 中文够多就是人话，数字多也不影响
        if chinese >= _MIN_CHINESE_FOR_PROSE:
            return False

        return digits / len(sentence) > 0.25

    def estimate_importance(
        self, title: str, department: str = "", deadline: date | None = None
    ) -> int:
        """启发式重要度（1-5）。

        判断依据：全校性 > 学院性；有时限 > 无时限；强关键词加分。
        """
        score = 3

        # 强特征词（"国家奖学金""国家重点研发"等）说明影响面大
        if any(k in title for k in _IMPORTANCE_HIGH):
            score += 1

        # 有时限的通知更需要用户关注
        if deadline is not None:
            score += 1
            # 三天内截止的再提一级
            if (deadline - self.today).days <= 3:
                score += 1

        return max(1, min(5, score))

    # 面向对象的判定词。**顺序即优先级**：从具体到宽泛。
    #
    # ⚠️ 原来把"全体/全校/各单位"放在最前面，结果
    #    《关于选派对口帮扶连平、陆河干部的通知》正文以"全校各单位："开头，
    #    直接被判成"全校师生" —— 而它实际面向的是管理干部。
    #    学生看到"面向：全校师生"会以为跟自己有关，这是误导。
    #
    #    通用教训：**宽泛的兜底规则必须放在最后**。
    #    放在前面会把后面所有更具体的规则都遮住，
    #    而且表现是"总有输出"，看起来还挺正常，很难发现。
    _AUDIENCE_STAFF = ("教职工", "教师", "干部", "职称", "聘期", "人才", "辅导员")
    _AUDIENCE_PARTY = ("党员", "党组织", "党支部", "党务")
    _AUDIENCE_STUDENT = ("学生", "同学", "学籍")
    _AUDIENCE_ALL = ("全体", "全校", "各单位", "各学院", "各部门")

    def guess_audience(self, text: str) -> str:
        """猜测面向对象（粗粒度）。

        宁可返回空（界面就不显示这一行），也不要给一个错的 ——
        这个字段的用途是让用户快速判断"这条跟我有关吗"，
        说错了比不说更糟。
        """
        if not text:
            return ""

        has_ug = "本科生" in text or "本科" in text
        has_pg = "研究生" in text

        # 本硕都提到 → 不硬选一个
        if has_ug and has_pg:
            return "学生"
        if has_pg:
            return "研究生"
        if has_ug:
            return "本科生"

        for keywords, label in (
            (self._AUDIENCE_STAFF, "教职工"),
            (self._AUDIENCE_PARTY, "党员"),
            (self._AUDIENCE_STUDENT, "学生"),
        ):
            if any(k in text for k in keywords):
                return label

        # 兜底放最后：只有前面都没命中，才认为是对全校说的
        if any(k in text for k in self._AUDIENCE_ALL):
            return "全校师生"
        return ""


# 全局单例（无状态，可复用）
rule_engine = RuleEngine()
