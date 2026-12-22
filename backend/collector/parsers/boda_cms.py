"""西安博达（WbTree）CMS 解析器。

**纯函数模块：不做任何网络请求，不碰数据库。**
这样可以用离线 HTML 样本反复测试，不必每次登录（见 DESIGN.md 5.1）。

适用站点：深圳技术大学公文通（nbw.sztu.edu.cn），以及全国其他使用
博达 CMS 的高校站点——该 CMS 的页面结构在各校之间保持一致。

实测验证（2026-10-01）：列表页 20 条全部正确提取。

⚠️ 关键陷阱
    标题必须取 <a> 的 title 属性，不能用元素文本。
    页面用 CSS 类 txt-elise 把超长标题截断显示，且 <a> 内还嵌了一个
    用于悬挂缩进的 "." 装饰元素。用 get_text() 会得到 ". 半截标题…"。
    title 属性里才是完整标题。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from ..pagedetect import detect
from ..types import (
    Attachment,
    DetailResult,
    PageInfo,
    PageKind,
    ParseResult,
    RawNotice,
)


@dataclass(frozen=True)
class ListSelectors:
    """列表页选择器。做成可配置，站点改版时改配置而非改代码。"""

    container: str = "ul.news-ul"
    item: str = "li.clearfix"
    category: str = "div.width02 a"
    department: str = "div.width03 a"
    title_link: str = "div.width04 a"
    attachment: str = "div.width05 img"
    date: str = "div.width06"

    # 标题取值方式：优先 title 属性，回退到元素文本
    title_attr: str = "title"


@dataclass(frozen=True)
class DetailSelectors:
    """详情页选择器。"""

    content: str = "div.v_news_content"
    title: str = "h1, .article-title, title"


DEFAULT_LIST_SELECTORS = ListSelectors()
DEFAULT_DETAIL_SELECTORS = DetailSelectors()

# 博达的下载接口特征。
#
# ⚠️ 实测教训：附件链接**没有文件后缀**，长这样：
#     /system/_content/download.jsp?urltype=news.DownloadAttachUrl&wbfileid=6592842
# 所以不能靠 ".pdf/.docx" 判断，必须识别下载接口本身。
_DOWNLOAD_URL_PATTERNS = (
    "download.jsp",
    "downloadattachurl",
    "showdownload",
    "downloadfile",
    "/_content/download",
)

# 文档后缀（其他站点的附件可能直接给文件链接）
_DOC_EXTENSIONS = r"\.(pdf|docx?|xlsx?|pptx?|zip|rar|7z)(\?|$)"


def _normalize_spaces(text: str) -> str:
    """压缩空白，并把被 span 拆散的数字重新拼起来。

    实测教训（2026-10-06）：博达的正文里数字常被 <span> 包裹
    （用于局部字体样式），用空格连接会让

        "2025年11月24日"  →  "2 025 年 1 1 月 2 4 日"

    既影响阅读，也会让日期正则匹配失败。
    """
    if not text:
        return ""
    text = re.sub(r"[　\s]+", " ", text).strip()
    # 数字之间的单个空格多为 span 边界造成，拼回去。
    # 反复替换以处理 "1 1 月 2 4" 这类连续拆分。
    for _ in range(4):
        merged = re.sub(r"(?<=\d) (?=\d)", "", text)
        if merged == text:
            break
        text = merged
    return text


def _looks_like_download(href: str) -> bool:
    """判断链接是否指向附件下载。

    两条路径：
        1. 命中博达的下载接口特征（无后缀也能识别）
        2. 命中常见文档后缀（其他 CMS 可能直接给文件链接）
    """
    if not href:
        return False
    lowered = href.lower()
    if any(p in lowered for p in _DOWNLOAD_URL_PATTERNS):
        return True
    return bool(re.search(_DOC_EXTENSIONS, lowered))


class BodaCMSParser:
    """博达 CMS 页面解析器。

    无状态，可安全复用；也可按源传入不同的选择器配置。
    """

    def __init__(
        self,
        list_selectors: ListSelectors = DEFAULT_LIST_SELECTORS,
        detail_selectors: DetailSelectors = DEFAULT_DETAIL_SELECTORS,
        *,
        trust_selectors: bool = False,
    ) -> None:
        self.ls = list_selectors
        self.ds = detail_selectors
        # 见 parse_list 里的说明：用户显式配过选择器时，
        # 不再用"是不是博达的列表页"来拦解析。
        self.trust_selectors = trust_selectors

    # ------------------------------------------------------------------
    # 列表页
    # ------------------------------------------------------------------
    def parse_list(self, html: str, base_url: str = "") -> ParseResult:
        """解析列表页。

        Args:
            html: 页面 HTML
            base_url: 用于把相对链接转成绝对链接，如 "https://nbw.sztu.edu.cn/"

        Returns:
            ParseResult，含条目、分页信息与诊断信息
        """
        kind = detect(base_url, html)

        # =================================================================
        # ⚠️ 页面类型判断要不要拦住解析
        # =================================================================
        #
        # `detect()` 认的是**博达 CMS 的页面特征**（news-ul / width04 / clearfix）。
        # 站点改版、或者换成别的 CMS 之后，这些特征就没了，
        # detect() 会返回 UNKNOWN —— 于是解析**还没开始就被拦下**。
        #
        # 这正好毁掉可视化选择器的意义：用户辛辛苦苦点选出了正确的选择器，
        # 结果因为"这不是一个博达列表页"而拒绝解析。
        #
        # 所以：**用户显式配置过选择器时，跳过内容特征的要求**，
        # 直接按他给的选择器去解析。
        #
        # 但**负面状态仍然要拦**（登录页、拦截页）——
        # 那些不是"页面结构变了"，是"这次根本拿不到内容"，
        # 硬解析只会得到 0 条并误导用户。
        negative = (PageKind.LOGIN_REQUIRED, PageKind.WAF_CHALLENGE)

        if self.trust_selectors:
            if kind in negative:
                return ParseResult(
                    kind=kind,
                    diagnostics=f"页面类型为 {kind.value}，未尝试解析",
                )
        elif kind is not PageKind.LIST_OK:
            return ParseResult(
                kind=kind,
                diagnostics=f"页面类型为 {kind.value}，未尝试解析",
            )

        soup = BeautifulSoup(html, "lxml")

        container = soup.select_one(self.ls.container)
        if container is None:
            # 容器找不到，但页面被判定为 LIST_OK —— 说明结构变了
            return ParseResult(
                kind=PageKind.UNKNOWN,
                diagnostics=(
                    f"未找到列表容器 '{self.ls.container}'，"
                    "页面结构可能已改版"
                ),
            )

        rows = container.select(self.ls.item)
        if not rows:
            return ParseResult(
                kind=PageKind.UNKNOWN,
                diagnostics=(
                    f"容器 '{self.ls.container}' 内未找到条目 "
                    f"'{self.ls.item}'，页面结构可能已改版"
                ),
            )

        notices: list[RawNotice] = []
        skipped: list[str] = []

        for row in rows:
            notice = self._parse_row(row, base_url)
            if notice is None:
                skipped.append(self._row_signature(row))
                continue
            notices.append(notice)

        diagnostics = self._build_diagnostics(notices, skipped, rows)
        return ParseResult(
            notices=notices,
            page_info=self._parse_page_info(html, soup),
            kind=PageKind.LIST_OK,
            diagnostics=diagnostics,
        )

    # ------------------------------------------------------------------
    # 详情页
    # ------------------------------------------------------------------
    def parse_detail(self, html: str, url: str = "") -> DetailResult:
        """解析详情页正文。

        除了正文，还提取附件链接和发布日期 —— 这两项只有详情页才有，
        列表页只提供"有无附件"的标志位。
        """
        if not html:
            return DetailResult()

        soup = BeautifulSoup(html, "lxml")

        node = soup.select_one(self.ds.content)
        if node is None:
            # 回退：博达有时用 vsb_content（正文容器 id）
            node = soup.select_one("#vsb_content")
        if node is None:
            return DetailResult()

        content_html = node.decode_contents().strip()
        content_text = self._html_to_text(node)

        title = self._extract_title(soup, html)

        return DetailResult(
            title=title,
            content_html=content_html,
            content_text=content_text,
            publish_date=self._extract_detail_date(soup, html),
            attachments=self._extract_attachments(soup, url),
        )

    @staticmethod
    def _extract_title(soup: BeautifulSoup, html: str) -> str:
        """从详情页提取标题。

        博达的标题位置不太统一，按可靠性依次尝试。
        """
        for selector in (
            "h1.arti_title", ".article-title", "h1.articleTitle",
            "div.article h1", "h1",
        ):
            node = soup.select_one(selector)
            if node:
                text = node.get_text(strip=True)
                if text:
                    return BodaCMSParser._strip_site_suffix(text)

        # 最后退到 <title>
        if soup.title:
            return BodaCMSParser._strip_site_suffix(soup.title.get_text(strip=True))
        return ""

    @staticmethod
    def _strip_site_suffix(text: str) -> str:
        """去掉标题里的站点名后缀，如 "xxx - 深圳技术大学"。"""
        return re.sub(r"\s*[-—|·]\s*[^-—|·]{0,20}大学\s*$", "", text).strip()

    @staticmethod
    def _extract_detail_date(soup: BeautifulSoup, html: str) -> date | None:
        """从详情页提取发布日期。

        常见位置：
            <span class="arti_update">发布时间：2026-09-30</span>
            正文顶部的 "发布时间：..." 文本
        """
        for selector in (".arti_update", ".arti_metas", ".article-info", ".info"):
            node = soup.select_one(selector)
            if not node:
                continue
            d = BodaCMSParser._parse_date(node.get_text(" ", strip=True))
            if d:
                return d

        # 退到全文搜"发布时间"附近的日期
        m = re.search(r"发布时间[：:\s]*([\d\-/年月日]{8,12})", html)
        if m:
            return BodaCMSParser._parse_date(m.group(1))
        return None

    @staticmethod
    def _extract_attachments(soup: BeautifulSoup, base_url: str) -> list[Attachment]:
        """提取附件下载链接。

        实测结构（2026-10-06 真实详情页）：

            <div class="neirong">
              <ul class="fujian">
                <li>附件【<a href="/system/_content/download.jsp?urltype=news.
                    DownloadAttachUrl&owner=...&wbfileid=6592842">文件名.docx</a>】
                    下载次数：<span id="nattach6592842">27</span>次</li>
              </ul>
            </div>

        ⚠️ 两个坑（第一版都踩了）：
            1. 容器是 `ul.fujian`，不是常见的 arti_attach / article-attach
            2. **链接里没有文件后缀** —— 是 `download.jsp?...&wbfileid=xxx`，
               所以"按 .pdf/.docx 后缀找链接"的兜底策略完全失效
        """
        found: dict[str, Attachment] = {}

        # ---- 主路径：博达的附件容器 ----
        links: list[Tag] = []
        for selector in (
            "ul.fujian",              # ★ 实测的真实容器
            "[class*=fujian]",        # 兜底：class 里含 fujian 的
            ".arti_attach",
            ".article-attach",
            "#attach",
            ".fjxz",
        ):
            for node in soup.select(selector):
                links.extend(node.select("a[href]"))
            if links:
                break                 # 找到就不再往下试，避免重复

        # ---- 兜底：全文找下载接口或文档后缀 ----
        if not links:
            for a in soup.select("a[href]"):
                href = (a.get("href") or "")
                if _looks_like_download(href):
                    links.append(a)

        for a in links:
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("javascript:", "#", "mailto:")):
                continue

            # 文件名优先取链接文字；取不到再从 URL 或 title 推断
            name = a.get_text(strip=True) or a.get("title") or ""
            name = re.sub(r"\s+", " ", name).strip()

            if not name:
                # download.jsp 这类接口的 URL 里没有文件名，
                # 只能靠 wbfileid 之类的标识凑一个
                m = re.search(r"(?:wbfileid|fileid|id)=([\w\-]+)", href)
                name = f"附件{m.group(1)}" if m else href.rsplit("/", 1)[-1][:60]

            url = urljoin(base_url, href)
            if url not in found:
                found[url] = Attachment(name=name[:120], url=url)

        return list(found.values())

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def _parse_row(self, row: Tag, base_url: str) -> RawNotice | None:
        """解析单个 <li>，失败返回 None。"""
        link = row.select_one(self.ls.title_link)
        if link is None:
            return None

        # ⚠️ 优先 title 属性；元素文本被 CSS 截断且含装饰字符
        title = (link.get(self.ls.title_attr) or "").strip()
        if not title:
            title = self._strip_decorations(link)

        if not title:
            return None

        href = (link.get("href") or "").strip()
        url = urljoin(base_url, href) if href else ""

        return RawNotice(
            title=title,
            url=url,
            site_category=self._text_of(row, self.ls.category),
            department=self._text_of(row, self.ls.department),
            publish_date=self._parse_date(self._text_of(row, self.ls.date)),
            has_attachment=row.select_one(self.ls.attachment) is not None,
        )

    @staticmethod
    def _strip_decorations(link: Tag) -> str:
        """回退方案：从元素文本里剥离博达的悬挂缩进装饰符。

        博达会在标题前插一个只含 "." 的 <span>（用于制造悬挂缩进的
        视觉效果），直接取文本会得到 ". 标题"。这里把它去掉。
        """
        clone = BeautifulSoup(str(link), "lxml")
        for span in clone.select("span"):
            if span.get_text(strip=True) in (".", "·", ""):
                span.decompose()
        text = clone.get_text(" ", strip=True)
        return re.sub(r"^[.·\s]+", "", text).strip()

    @staticmethod
    def _text_of(row: Tag, selector: str) -> str:
        node = row.select_one(selector)
        return node.get_text(strip=True) if node else ""

    @staticmethod
    def _row_signature(row: Tag) -> str:
        """给解析失败的行做个简短标记，便于诊断。"""
        text = row.get_text(" ", strip=True)
        return (text[:60] + "…") if len(text) > 60 else (text or "<空行>")

    @staticmethod
    def _build_diagnostics(
        notices: list[RawNotice], skipped: list[str], rows: list[Tag]
    ) -> str:
        parts = [f"容器内 {len(rows)} 行，成功解析 {len(notices)} 条"]
        if skipped:
            parts.append(f"跳过 {len(skipped)} 行（缺标题或链接）")
            parts.append("样例：" + "；".join(skipped[:3]))
        if notices and len(notices) != len(rows):
            parts.append("⚠️ 解析条数与行数不一致，选择器可能需要检查")
        return "；".join(parts)

    # ------------------------------------------------------------------
    @staticmethod
    def _parse_date(raw: str) -> date | None:
        """解析日期。博达常见格式：2026-09-30 / 2026/09/30 / 2026年9月30日"""
        if not raw:
            return None
        raw = raw.strip()

        m = re.search(r"(\d{4})\D{0,2}(\d{1,2})\D{0,2}(\d{1,2})", raw)
        if m:
            y, mo, d = (int(g) for g in m.groups())
            try:
                return date(y, mo, d)
            except ValueError:
                return None

        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
            try:
                return datetime.strptime(raw, fmt).date()
            except ValueError:
                continue
        return None

    @staticmethod
    def _parse_page_info(html: str, soup: BeautifulSoup) -> PageInfo:
        """解析分页信息。

        博达的分页是纯 URL 参数（?totalpage=761&PAGENUM=2&...），
        因此直接从 HTML 里正则提取总页数/总条数最稳妥。
        """
        info = PageInfo()

        m = re.search(r"totalpage=(\d+)", html)
        if m:
            info.total_pages = int(m.group(1))

        m = re.search(r"共\s*(\d+)\s*条", html)
        if m:
            info.total_items = int(m.group(1))

        # 当前页码：分页控件里没有链接的高亮项 <span class="p_no_d">2</span>
        m = re.search(r'class="p_no_d"[^>]*>\s*(\d+)\s*<', html)
        if m:
            info.current_page = int(m.group(1))

        return info

    @staticmethod
    def _html_to_text(node: Tag) -> str:
        """把正文 HTML 转成便于搜索与喂给 AI 的纯文本。

        保留段落边界（AI 理解截止时间等关键信息时，段落结构有帮助）。
        """
        clone = BeautifulSoup(str(node), "lxml")
        for tag in clone(["script", "style"]):
            tag.decompose()

        # ⚠️ 用 get_text("") 而不是 get_text(" ")。
        # 博达的正文里数字常被 <span> 包裹，用空格连接会得到
        # "2 025 年 1 1 月 2 4 日"，导致日期正则匹配失败（见 _normalize_spaces）。
        paragraphs = [
            _normalize_spaces(p.get_text("", strip=True))
            for p in clone.find_all("p")
        ]
        paragraphs = [p for p in paragraphs if p]

        if paragraphs:
            return "\n".join(paragraphs)

        return _normalize_spaces(clone.get_text("", strip=True))


# ======================================================================
# 按信息源配置构造解析器
# ======================================================================
def _build_selectors(raw: Any, cls: type, label: str):
    if not raw:
        return cls(), False
    if not isinstance(raw, dict):
        print(f"[parser] {label} 不是字典（{type(raw).__name__}），用默认选择器")
        return cls(), False
    allowed = cls.__dataclass_fields__
    filtered = {
        k: v
        for k, v in raw.items()
        if k in allowed and isinstance(v, str) and v.strip()
    }
    unknown = set(raw) - set(allowed)
    if unknown:
        print(f"[parser] {label} 忽略未知字段（{', '.join(sorted(unknown))}）")
    return cls(**filtered), bool(filtered)


def build_parser(config: dict | None = None) -> BodaCMSParser:
    """按 `source.config` 里存的选择器构造解析器。

    同时兼容可视化选择器写入的 `config["selectors"]` 与
    `config["list_selectors"]` / `config["detail_selectors"]`。
    """
    cfg = config or {}
    raw_list = cfg.get("selectors") or cfg.get("list_selectors")
    raw_detail = cfg.get("detail_selectors")

    list_selectors, has_custom_list = _build_selectors(
        raw_list, ListSelectors, "config.selectors"
    )
    detail_selectors, _ = _build_selectors(
        raw_detail, DetailSelectors, "config.detail_selectors"
    )

    return BodaCMSParser(
        list_selectors=list_selectors,
        detail_selectors=detail_selectors,
        # 用户显式配过列表选择器 → 不再要求"必须是博达的列表页特征"。
        trust_selectors=has_custom_list,
    )


parser_for_config = build_parser
