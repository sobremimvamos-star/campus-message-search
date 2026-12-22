"""去重指纹。

**为什么需要**：增量同步依赖"这条我见过没有"的判断。
列表页按时间倒序，一旦遇到已知记录就可以停止翻页——
日常同步因此只需 1 次请求（见 DESIGN.md 5.3）。

策略（已确认方案）：
    优先用 URL 指纹；没有链接时退化为「标题 + 发布日期」哈希。

为什么用「标题 + 日期」而不是只用标题：
    同一天可能有两份标题相同的通知（如各学院分别发的同名公示），
    加上日期仍可能碰撞，但概率已足够低，且碰撞的后果只是少存一条，
    比"每天把同一批通知重复入库"要好得多。
"""

from __future__ import annotations

import hashlib
import re
from datetime import date
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

# 常见的追踪参数，不参与指纹计算（同一篇文章带不带这些参数都是同一篇）
_TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "from", "share", "spm", "ref",
}


def normalize_url(url: str) -> str:
    """归一化 URL，让同一篇文章的不同写法得到同一个指纹。

    处理：协议统一为 https、去掉 www 前缀、去追踪参数、去末尾斜杠、
    统一小写主机名。
    """
    if not url:
        return ""

    parsed = urlparse(url.strip())

    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    # 保留有意义且稳定的查询参数，去掉追踪参数
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    query = urlencode(sorted(query_pairs))

    path = parsed.path.rstrip("/") or "/"

    return urlunparse(("https", host, path, "", query, ""))


def _sha16(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def fingerprint(url: str | None, title: str, publish_date: date | None) -> str:
    """计算去重指纹。

    返回值形如 "u:1a2b3c..."（URL 指纹）或 "t:4d5e6f..."（标题指纹）。

    前缀让指纹自带来源信息，排查问题时一眼能看出用的是哪种策略。
    """
    normalized = normalize_url(url or "")
    if normalized:
        return "u:" + _sha16(normalized)

    # 退化方案：标题 + 日期
    clean_title = re.sub(r"\s+", "", title or "")
    date_part = publish_date.isoformat() if publish_date else ""
    return "t:" + _sha16(f"{clean_title}|{date_part}")


def is_url_fingerprint(fp: str) -> bool:
    return fp.startswith("u:")
