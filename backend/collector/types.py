"""采集层共享的数据结构。

这些是采集/解析阶段的内部类型，与数据库模型（backend/models）分开：

    HTML ──解析器──► RawNotice ──入库──► Notice(数据库模型)
                       ▲
                  本模块定义

为什么单独定义而不是复用数据库模型：
    解析器是纯函数，不应该知道数据库长什么样。
    保持解耦后，解析器可以脱离数据库单独测试。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Literal


class PageKind(str, Enum):
    """页面类型判定结果。

    用于区分"抓取失败"和"需要登录"——这两者对用户的含义完全不同，
    不能笼统报错。详见 DESIGN.md 5.4 节健康状态机。
    """

    LIST_OK = "list_ok"                # 正常的列表页
    DETAIL_OK = "detail_ok"            # 正常的详情页
    LOGIN_REQUIRED = "login_required"  # 被重定向到 aTrust 认证门户
    WAF_CHALLENGE = "waf_challenge"    # 卡在 Sangine WAF 的 JS 挑战页
    UNKNOWN = "unknown"                # 无法识别


@dataclass(slots=True)
class RawNotice:
    """列表页解析出的一条通知（尚未入库）。"""

    title: str
    url: str                      # 绝对 URL
    site_category: str = ""       # 站点自带栏目，如"科研"
    department: str = ""          # 发布单位
    publish_date: date | None = None
    has_attachment: bool = False

    def __post_init__(self) -> None:
        # 标题里可能混入全角/半角空白，统一清理
        self.title = " ".join(self.title.split())
        self.site_category = self.site_category.strip()
        self.department = self.department.strip()


@dataclass(slots=True)
class Attachment:
    """附件（只存链接与文件名，不下载本体）。

    设计取舍（见 DESIGN.md 2.2）：
        通知里的附件动辄几十 MB，全存下来数据库会迅速膨胀。
        本项目只记录"有这个附件 + 去哪下载"，用户需要时点链接去官网取。
    """

    name: str
    url: str


@dataclass(slots=True)
class DetailResult:
    """详情页解析结果。"""

    title: str = ""
    content_html: str = ""        # 正文 HTML（保留，供将来富文本渲染）
    content_text: str = ""        # 正文纯文本（供搜索与 AI 使用）
    publish_date: date | None = None
    department: str = ""
    attachments: list[Attachment] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.content_text.strip()

    @property
    def has_attachments(self) -> bool:
        return bool(self.attachments)


@dataclass(slots=True)
class PageInfo:
    """列表页的分页信息。"""

    current_page: int = 1
    total_pages: int = 0
    total_items: int = 0


@dataclass(slots=True)
class ParseResult:
    """一次列表页解析的完整产出。

    带 diagnostics 是为了让「源健康看板」能给出可诊断的信息，
    而不是只说一句"解析失败"。
    """

    notices: list[RawNotice] = field(default_factory=list)
    page_info: PageInfo = field(default_factory=PageInfo)
    kind: PageKind = PageKind.UNKNOWN
    diagnostics: str = ""

    @property
    def is_empty(self) -> bool:
        return len(self.notices) == 0


FetchStatus = Literal[
    "ok",              # 成功
    "login_required",  # 需要登录
    "waf_blocked",     # 被 WAF 拦截
    "empty",           # 拿到页面但解析为 0 条 → 页面可能改版
    "error",           # 网络/超时等异常
]


@dataclass(slots=True)
class FetchResult:
    """获取层的统一返回值。"""

    status: FetchStatus
    html: str | None = None
    message: str = ""
    url: str = ""                 # 最终 URL（可能经过重定向）

    @property
    def ok(self) -> bool:
        return self.status == "ok"
