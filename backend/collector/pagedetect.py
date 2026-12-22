"""页面类型判定。

**这是本项目特有的模块，源自实测发现。**

深技大公文通位于两层访问控制之后：

    第 1 层  Sangine WAF（深信服）      → 返回 JS 挑战页
    第 2 层  aTrust 零信任网关（深信服） → 重定向到认证门户

两者产生的"失败"对用户的含义完全不同：

    WAF 挑战   → "访问被安全策略拦截，稍后重试"（用户无需操作）
    需登录     → "登录已失效，请重新登录"（用户必须操作）

如果混为一谈，用户会看到"抓取失败"却不知道要做什么 —— 这正是
DESIGN.md 反复强调要避免的"静默失败"。

实测特征（2026-10-01）：
    WAF 挑战页   ~5.8KB，含 sfDomain 变量，无 ul.news-ul
    aTrust 门户  URL 含 lxr.sztu.edu.cn，标题为 "aTrust"
    正常列表页   ~46KB，含 ul.news-ul，20 条 li.clearfix
"""

from __future__ import annotations

import re

from .types import PageKind

# 认证链路上的域名/路径特征。
#
# 实测（2026-10-02）发现登录要经过**两层**：
#     第 1 层  aTrust 零信任门户   lxr.sztu.edu.cn/portal/
#     第 2 层  学校统一身份认证(IdP) auth.sztu.edu.cn/idp/authcenter/...
# 两者都是"未完成登录"的状态，必须都识别为 LOGIN_REQUIRED。
_AUTH_HOST_PATTERNS = (
    "lxr.sztu.edu.cn",
    "/portal/",
    "auth.sztu.edu.cn",      # 学校 IdP
    "/idp/",                 # 通用 IdP 路径（Shibboleth/CAS 系常见）
)

# 认证页的内容特征。
#
# aTrust 门户是 Vue 单页应用，正文没有"登录""密码"等文字（全由 JS 渲染），
# 只能靠 <title> 和根元素 class 判断。
#
# 为什么需要内容特征：重定向链、或调用方只拿到 HTML 而没保留最终 URL 时，
# 仅靠 URL 会漏判，进而被误报成"页面结构无法识别"——
# 那会误导用户去改选择器，而真正的问题是登录失效。
# ⚠️ 这些特征只在"页面没有内容容器"时才会被检查（见 detect 的判定顺序），
#    因此不必担心它们出现在正常页的页脚链接里。
_AUTH_CONTENT_MARKERS = (
    "<title>atrust</title>",
    "portal-section",
    "<title>系统登录</title>",      # 学校 IdP 的标题（实测）
)

# WAF 挑战页特征
_WAF_MARKERS = ("sfDomain", "locationUrl", "_simple_list_gotopage")

# 正常内容页特征
_LIST_MARKERS = ("ul.news-ul", "news-ul")
_DETAIL_MARKERS = ("v_news_content", "vsb_content")

# 挑战页通常很小；正常列表页约 46KB
_WAF_SIZE_CEILING = 12_000


def detect(url: str, html: str) -> PageKind:
    """判断当前页面属于哪种类型。

    ⚠️ **判定顺序至关重要，不要随意调整。**

    顺序：内容 > URL > 认证特征 > WAF 特征

    为什么"内容"必须排第一（实测教训，2026-10-02）：
        公文通**正常列表页的页脚里有一个登录入口链接**，其 href 含
        auth.sztu.edu.cn / idp / authcenter。若先检查认证特征，
        会把正常内容页误判为"需要登录"，导致抓到的数据被整批丢弃。
        反之，登录页/挑战页里不会出现 ul.news-ul 这类内容容器。

    结论：**看到真实内容就一定是内容页**，其他特征只作为内容缺失时的推断依据。
    """
    if not html:
        return PageKind.UNKNOWN

    lowered = html.lower()

    # 1) 内容页 —— 最强信号，优先判定
    if any(m in html for m in _LIST_MARKERS):
        return PageKind.LIST_OK
    if any(m in html for m in _DETAIL_MARKERS):
        return PageKind.DETAIL_OK

    # 2) 认证链路：URL 最可靠
    if any(p in url for p in _AUTH_HOST_PATTERNS):
        return PageKind.LOGIN_REQUIRED

    # 3) 认证页的内容特征（重定向链丢失 URL 时的兜底）
    if any(m in lowered for m in _AUTH_CONTENT_MARKERS):
        return PageKind.LOGIN_REQUIRED

    # 4) WAF 挑战页：小体积 + 挑战脚本特征
    if len(html) < _WAF_SIZE_CEILING and any(m in html for m in _WAF_MARKERS):
        return PageKind.WAF_CHALLENGE

    return PageKind.UNKNOWN


def is_login_page(url: str, html: str) -> bool:
    return detect(url, html) is PageKind.LOGIN_REQUIRED


def is_waf_challenge(url: str, html: str) -> bool:
    return detect(url, html) is PageKind.WAF_CHALLENGE


def describe(kind: PageKind) -> str:
    """给用户看的中文说明（前端直接展示，不暴露技术细节）。"""
    return {
        PageKind.LIST_OK: "页面正常",
        PageKind.DETAIL_OK: "页面正常",
        PageKind.LOGIN_REQUIRED: "登录状态已失效，需要重新登录",
        PageKind.WAF_CHALLENGE: "访问被安全策略拦截，将降低频率重试",
        PageKind.UNKNOWN: "页面结构无法识别",
    }[kind]
