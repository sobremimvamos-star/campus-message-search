"""手动粘贴导入 —— 保底通道（见 DESIGN.md 7.1.1）。

**为什么必须有**：aTrust 认证可能失效、WAF 可能拦截、学校可能改版。
无论哪种情况，**用户手动粘贴的内容都必须能进入系统**。
这是「信息不遗漏」定位的最后防线，也是答辩时"健壮性设计"的实证。

=====================================================================
设计要点：不写第二套解析逻辑
=====================================================================

用户从浏览器复制的整页源码，和 Playwright 抓到的 HTML **结构完全一致**
（都是博达 CMS 渲染出来的同一张页面）。所以 HTML 输入直接喂给
`BodaCMSParser`，与自动抓取走同一条代码路径 —— 解析规则只有一份，
站点改版时只需要改一个地方。

纯文本输入才需要启发式解析（见 `_parse_text_list`）。

=====================================================================
三种输入格式（自动识别，用户不需要选）
=====================================================================

    HTML 源码（列表页）  → BodaCMSParser.parse_list
    HTML 源码（详情页）  → BodaCMSParser.parse_detail（能拿到正文和附件）
    列表文本（含日期）   → 启发式：按日期切分记录，再猜标题/单位/栏目
    其他纯文本           → 作为单条通知，标题取首行

⚠️ 启发式解析的固有局限
    纯文本复制丢失了 DOM 结构，标题与单位只能靠"谁更长""谁以'部/院/处'
    结尾"来猜。猜错时标题仍然完整可读，只是单位可能为空 ——
    这比拒绝导入要好：用户的目的是"这条别丢"，不是"元数据必须完美"。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from ..collector.parsers.boda_cms import BodaCMSParser
from ..collector.types import RawNotice

# 站点自带栏目（公文通聚合页的五个子栏目）
_SITE_CATEGORIES = {"教务", "科研", "行政", "学工", "校园"}

# 单位名结尾特征
_UNIT_SUFFIX = re.compile(
    r"(部|院|处|中心|室|委|会|馆|公司|集团|学院|办公室|校区|系|所|站|队|组)$"
)

# 完整日期：2026-09-30 / 2026/9/30 / 2026年9月30日
_DATE_RE = re.compile(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?")

# 以日期**结尾**的单元格 —— 只有这种才当作"列表行的日期列"。
#
# ⚠️ 为什么必须锚定行尾：
#     标题里经常带日期，例如
#         "关于2026年9月30日前提交材料的通知"
#     如果不锚定，这个标题会被当成日期列，整行被拦腰截断，
#     还会多出一条由残渣（"前提交材料的通知"）拼成的假通知。
_DATE_AT_END_RE = re.compile(
    r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?\s*$"
)

# 单元格切分：换行、制表符、两个以上空格都当分隔符
_CELL_SPLIT_RE = re.compile(r"[\n\r\t]+|\s{2,}")

# 以日期结尾的行 —— 这是"复制来的列表行"最可靠的签名
_LINE_ENDS_WITH_DATE_RE = re.compile(
    r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?\s*$"
)

# 以句末标点结尾的行 = 散文（通知正文），而不是列表行
_PROSE_ENDINGS = ("。", "！", "？", "；", "!", "?", ";")

# 行首的栏目标记："[科研] xxx" / "【科研】xxx"
_LEADING_BRACKET_RE = re.compile(r"^[\[【]\s*([^\]】]{1,6})\s*[\]】]\s*")

# 详情页 HTML 的特征容器
_DETAIL_MARKERS = ('v_news_content', 'vsb_content')
# 列表页 HTML 的特征容器
_LIST_MARKERS = ('news-ul', 'width04', 'clearfix')


@dataclass(slots=True)
class ImportItem:
    """单条导入结果。"""

    title: str
    status: str = "imported"      # imported / duplicate / invalid
    url: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"title": self.title, "status": self.status, "url": self.url}


@dataclass(slots=True)
class ImportResult:
    imported: int = 0
    skipped: int = 0
    detected_format: str = "unknown"
    detail: list[ImportItem] = field(default_factory=list)
    notices: list[RawNotice] = field(default_factory=list)
    """解析出的通知（尚未入库）。入库由调用方负责 —— 服务层不碰数据库。"""

    content_text: str = ""
    """整段正文。只有 single / html_detail 两种格式会产生（用户直接贴了正文），
    此时粘贴的内容本身就是正文，不需要再去抓。其余格式留空。"""

    def to_dict(self, *, detail_limit: int = 50) -> dict:
        return {
            "imported": self.imported,
            "skipped": self.skipped,
            "detected_format": self.detected_format,
            "detail": [d.to_dict() for d in self.detail[:detail_limit]],
            "detail_truncated": len(self.detail) > detail_limit,
            "has_content": bool(self.content_text),
        }


# ======================================================================
# 格式识别
# ======================================================================
def detect_format(raw_text: str) -> str:
    """判断用户贴的是哪一种内容。

    返回：html_list / html_detail / text_list / single

    ⚠️ 区分「列表文本」和「通知正文」的判据，比看上去微妙：

        列表行以**日期结尾**   —— 关于XXX的通知 <tab> 校团委 <tab> 2026-09-30
        通知正文以**句号结尾** —— 现将有关事项通知如下。

    只看"有没有日期"是不够的：通知正文末尾的落款日期（"党委组织部\\n
    2026年9月30日"）也会命中，那样整篇正文会被拆成一条条假通知。
    所以两个条件一起用：有行以日期结尾，**且**没有行以句末标点结尾。
    """
    text = raw_text.strip()
    if not text:
        return "empty"

    lowered = text.lower()

    # HTML：标签特征比"含 < >"更可靠（正文里也可能出现书名号般的尖括号）
    looks_html = "<li" in lowered or "<div" in lowered or "<html" in lowered
    if looks_html:
        if any(m in lowered for m in _DETAIL_MARKERS):
            return "html_detail"
        if any(m in lowered for m in _LIST_MARKERS):
            return "html_list"
        # 是 HTML 但认不出结构 —— 交给解析器试，失败了再退文本
        return "html_unknown"

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "single"

    has_prose = any(ln.endswith(_PROSE_ENDINGS) for ln in lines)
    has_date_row = any(_LINE_ENDS_WITH_DATE_RE.search(ln) for ln in lines)

    if has_date_row and not has_prose:
        return "text_list"

    return "single"


# ======================================================================
# 纯文本列表解析（启发式）
# ======================================================================
def _match_date(cell: str) -> date | None:
    """单元格里任意位置的日期。非法日期（2026-13-45）当作没有，而不是抛异常。"""
    m = _DATE_RE.search(cell)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _cell_date(cell: str) -> date | None:
    """只有日期**在单元格末尾**时才返回它 —— 这才算"日期列"。

    区分这两种单元格是本模块最容易出错的地方：
        "2026-10-08"                      → 日期列 ✓
        "关于2026年9月30日前提交材料的通知"  → 标题（日期在中间）✗
    """
    m = _DATE_AT_END_RE.search(cell)
    if not m:
        return None
    return _match_date(m.group(0))


def _looks_like_unit(cell: str) -> bool:
    if not (2 <= len(cell) <= 30):
        return False
    if _match_date(cell):
        return False
    return bool(_UNIT_SUFFIX.search(cell))


def _split_cells(text: str) -> list[str]:
    """把粘贴的文本切成"单元格"。

    浏览器复制博达列表时，每行的分类/单位/标题/日期可能被换成
    换行、制表符或连续空格 —— 三种都当分隔符，避免依赖某一种。

    另外还要把「标题 … 2026-09-30」这种粘在一起的单元格拆开：
    日期**在末尾**时切成两段，日期单独成一个单元格。
    （锚定末尾的原因见 _DATE_AT_END_RE 的注释）
    """
    raw = [c.strip() for c in _CELL_SPLIT_RE.split(text) if c.strip()]
    out: list[str] = []

    for cell in raw:
        m = _DATE_AT_END_RE.search(cell)
        if m and m.start() > 0:
            prefix = cell[: m.start()].strip()
            if prefix:
                # 前缀里可能还挤着栏目/单位（用连续空格分开）
                parts = [p.strip() for p in _CELL_SPLIT_RE.split(prefix) if p.strip()]
                out.extend(parts or [prefix])
            out.append(m.group(0).strip())
        else:
            out.append(cell)

    return out


def _build_record(cells: list[str]) -> RawNotice | None:
    """把一组单元格拼成一条通知。"""
    cells = [c for c in cells if c]
    if not cells:
        return None

    publish_date: date | None = None
    rest: list[str] = []

    for c in cells:
        if publish_date is None:
            d = _cell_date(c)
            if d is not None:
                publish_date = d
                continue
        rest.append(c)

    if not rest:
        return None

    # 栏目：行首的 "[科研] xxx" 标记，或恰好等于栏目名的单元格
    category = next((c for c in rest if c in _SITE_CATEGORIES), "")
    for i, c in enumerate(rest):
        m = _LEADING_BRACKET_RE.match(c)
        if m and not category:
            category = m.group(1).strip()
        if m:
            stripped = _LEADING_BRACKET_RE.sub("", c).strip()
            if stripped:
                rest[i] = stripped
            else:
                rest.pop(i)
            break

    if not rest:
        return None

    # 标题 = 最长的那个单元格（标题永远比单位名长）
    title = max(rest, key=len)
    if len(title) < 4:
        return None

    # 单位 = 像单位名、且不是标题/栏目的那个
    department = next(
        (c for c in rest if c != title and c != category and _looks_like_unit(c)),
        "",
    )

    return RawNotice(
        title=title,
        url="",
        site_category=category,
        department=department,
        publish_date=publish_date,
    )


def _parse_text_list(raw_text: str) -> list[RawNotice]:
    """启发式解析纯文本列表。

    算法：把文本切成单元格 → 遇到日期单元格就"收尾一条记录"，
    期间积累的单元格都属于同一条通知。
    """
    cells = _split_cells(raw_text)
    records: list[RawNotice] = []
    buf: list[str] = []

    for cell in cells:
        if _cell_date(cell) is not None:
            rec = _build_record([*buf, cell])
            if rec:
                records.append(rec)
            buf = []
        else:
            buf.append(cell)

    # 收尾：最后一段没有日期，但内容够长，也当成一条（否则用户会以为丢了一条）
    if buf:
        rec = _build_record(buf)
        if rec and len(rec.title) >= 8:
            records.append(rec)

    return records


def _parse_single(raw_text: str) -> list[RawNotice]:
    """纯文本段落 → 一条通知，标题取首行。"""
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if not lines:
        return []

    # 标题：首行；过长时截断（数据库列没有硬限制，但界面显示不下）
    title = lines[0][:200]
    return [RawNotice(title=title, url="")]


# ======================================================================
# 服务
# ======================================================================
class ImportService:
    """粘贴导入。

    刻意**不碰数据库** —— 解析与入库分离，和采集层保持同一套约定
    （见 DESIGN.md 5.1：解析器是纯函数，可用离线样本测试）。
    入库由 API 层调用 `notice_repo.insert_many` 完成，
    这样去重指纹、AI 排队这些逻辑与自动抓取完全一致。
    """

    def __init__(self) -> None:
        self._parser = BodaCMSParser()

    def parse(self, raw_text: str, *, base_url: str = "") -> ImportResult:
        """解析粘贴内容，返回尚未入库的通知列表。"""
        fmt = detect_format(raw_text)
        result = ImportResult(detected_format=fmt)

        if fmt == "empty":
            return result

        # ---- HTML：复用自动抓取的那一套解析器 ----
        if fmt in ("html_list", "html_detail", "html_unknown"):
            notices, content = self._parse_html(raw_text, base_url)
            if notices:
                result.notices = notices
                result.content_text = content
                return result
            # HTML 没解析出来（可能是残缺的片段）→ 退到文本启发式
            notices = _parse_text_list(raw_text)
            if notices:
                result.detected_format = "text_list"
                result.notices = notices
                return result

        # ---- 文本列表 ----
        if fmt == "text_list":
            notices = _parse_text_list(raw_text)
            if notices:
                result.notices = notices
                return result

        # ---- 兜底：单条 ----
        # 用户贴的是正文本身，所以粘贴内容就是 content_text ——
        # 不需要再去详情页抓一次（也抓不到：这里没有 URL）。
        result.detected_format = "single"
        result.notices = _parse_single(raw_text)
        result.content_text = raw_text.strip()
        return result

    def _parse_html(self, html: str, base_url: str) -> tuple[list[RawNotice], str]:
        """HTML 输入：列表页走 parse_list，详情页走 parse_detail。

        Returns:
            (通知列表, 正文)。正文只在详情页输入时非空。
        """
        lowered = html.lower()

        # 详情页：能拿到正文和附件，转成一条通知
        if any(m in lowered for m in _DETAIL_MARKERS):
            detail = self._parser.parse_detail(html, base_url)
            if detail.content_text or detail.title:
                title = detail.title or detail.content_text[:80]
                notice = RawNotice(
                    title=title[:200],
                    url=base_url,
                    publish_date=detail.publish_date,
                    has_attachment=bool(detail.attachments),
                )
                return [notice], detail.content_text

        # 列表页
        parsed = self._parser.parse_list(html, base_url)
        return list(parsed.notices), ""


# 全局单例
import_service = ImportService()
