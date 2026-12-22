"""正文智能截断 —— 为喂给大模型做准备。

=====================================================================
为什么需要截断
=====================================================================

一条通知的正文可能几千字（含名单、表格、附件说明）。
全量喂给模型有三个问题：
    1. 贵：token 消耗是标题的 20~50 倍
    2. 慢：生成时间随输入长度增长
    3. 容易超上下文，或让模型"淹没"在噪音里

但简单粗暴地截前 N 字也不行 —— 通知的关键信息（截止时间、报名方式）
常常在**中后段**，前面是套话和抬头。

=====================================================================
策略：去噪 + 关键段优先 + 兜底填充
=====================================================================

    1. 去掉噪音标签（script/style/nav/footer/超长表格）
    2. 抽成段落列表，丢掉过短的（"各单位："这类抬头）
    3. **优先保留含时间/报名/截止关键词的段落**（这些是用户最需要的）
    4. 剩下的按原顺序补足到上限

这样即使正文很长，截止时间那段也不会被截掉。
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, Tag

# 命中这些词的段落优先保留 —— 它们承载了"要做什么、什么时候截止"
PRIORITY_KEYWORDS = (
    "截止", "请于", "前提交", "前报送", "前将", "报名", "申请",
    "时间", "日期", "地点", "条件", "要求", "方式", "联系",
)

# 低于这个长度的段落多半是"各单位：""特此通知"之类的套话
MIN_PARAGRAPH_LEN = 8

# 单个段落超过这个长度就截断（可能是没换行的长名单）
MAX_PARAGRAPH_LEN = 400


def html_to_paragraphs(html: str) -> list[str]:
    """把正文 HTML 转成干净的段落列表。"""
    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")

    # 去掉不可能含正文的标签
    for tag in soup(["script", "style", "nav", "footer", "noscript"]):
        tag.decompose()

    paragraphs: list[str] = []

    # 优先按 <p> 抽；博达的正文基本都是 <p> 结构
    nodes = soup.find_all("p")
    if not nodes:
        # 退化为整块文本按换行切
        text = soup.get_text("\n", strip=True)
        nodes = [Tag(name="p") for _ in range(0)]  # 占位，走下面的分支

    if nodes:
        for node in nodes:
            text = node.get_text(" ", strip=True)
            text = _clean(text)
            if text:
                paragraphs.append(text)
    else:
        for line in soup.get_text("\n", strip=True).split("\n"):
            line = _clean(line)
            if line:
                paragraphs.append(line)

    return paragraphs


def _clean(text: str) -> str:
    """归一化空白，压缩超长段落。"""
    text = re.sub(r"[　\s]+", " ", text).strip()
    if len(text) > MAX_PARAGRAPH_LEN:
        text = text[:MAX_PARAGRAPH_LEN] + "…"
    return text


def smart_truncate(
    html: str = "",
    text: str = "",
    *,
    max_chars: int = 1500,
) -> str:
    """智能截断，返回适合喂给模型的正文。

    Args:
        html: 正文 HTML（优先使用）
        text: 纯文本（html 为空时的备选）
        max_chars: 输出上限

    Returns:
        去噪并优先保留关键段落的正文
    """
    paragraphs = html_to_paragraphs(html) if html else []

    if not paragraphs and text:
        paragraphs = [_clean(p) for p in re.split(r"[\n。]", text) if _clean(p)]

    # 丢掉过短的段落（套话、抬头）
    meaningful = [p for p in paragraphs if len(p) >= MIN_PARAGRAPH_LEN]
    if not meaningful:
        # 全都太短的话，宁可要短的也不要空
        meaningful = paragraphs

    if not meaningful:
        return ""

    # 分成"优先段"和"普通段"
    priority: list[str] = []
    normal: list[str] = []
    for p in meaningful:
        if any(k in p for k in PRIORITY_KEYWORDS):
            priority.append(p)
        else:
            normal.append(p)

    # 先放优先段（最多 4 段，避免全是优先段时丢失上下文）
    chosen: list[str] = []
    used = 0
    for p in priority[:4]:
        if used + len(p) > max_chars:
            break
        chosen.append(p)
        used += len(p)

    # 再用普通段补足
    for p in normal:
        if used + len(p) > max_chars:
            break
        chosen.append(p)
        used += len(p)

    # 优先段如果还没放完，继续塞（说明正文很短或关键信息很多）
    if used < max_chars:
        for p in priority[4:]:
            if used + len(p) > max_chars:
                break
            chosen.append(p)
            used += len(p)

    result = "\n".join(chosen)

    # 保险：任何情况下都不超过上限
    return result[:max_chars]


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数。

    中文约 1 字 ≈ 1 token（各家分词器差异在 ±30% 内）。
    只用于给用户展示"省了多少"，不用于计费。
    """
    if not text:
        return 0
    return len(text)
