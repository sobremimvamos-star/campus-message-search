"""获取层抽象接口。

获取层只负责一件事：**把 HTML 拿回来**。
它不知道页面里有什么内容——那是解析层的事（见 ADR-001）。

这样拆分的原因：
    · 深技大需要登录才能拿到 HTML，但解析逻辑本身不需要登录
    · 解析器因此可以做成纯函数，用离线样本反复测试

状态语义（很重要）：
    获取层必须区分"拿不到"的几种原因，因为它们对用户的含义完全不同：
        LOGIN_REQUIRED → 用户需要去登录
        WAF_BLOCKED    → 用户无需操作，降低频率等待
        ERROR          → 真正的故障，稍后重试
    混为一谈就是"静默失败"（见 DESIGN.md 5.4）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..types import FetchResult, PageKind


class BaseFetcher(ABC):
    """所有获取器的基类。

    ⚠️ 实现者必须提供 `auth_state` 属性。
    上层（sync_service / content_service）靠它判断"要不要继续抓"：
        auth_state == "login_required" → 立即停止，不要逐条去撞墙
    """

    #: 当前认证状态。取值见 PlaywrightFetcher.AuthState：
    #: "unknown" / "ok" / "login_required" / "waf_blocked" / "error"
    auth_state: str = "unknown"

    #: 认证状态的补充说明（给用户看的）
    auth_detail: str = ""

    @abstractmethod
    async def start(self) -> None:
        """启动获取器（如拉起浏览器实例）。幂等。"""
        ...

    @abstractmethod
    async def close(self) -> None:
        """释放资源。"""
        ...

    @abstractmethod
    async def check_auth(self) -> PageKind:
        """静默检测当前认证状态。

        返回 LIST_OK 表示可直接抓取；
        返回 LOGIN_REQUIRED 表示需要用户登录。
        """
        ...

    @abstractmethod
    async def fetch(self, url: str) -> FetchResult:
        """抓取一个页面。

        返回的 FetchResult.status 用于区分成功/需登录/被拦截/出错。
        """
        ...


class FetcherError(Exception):
    """获取层内部异常。调用方应转为 FetchResult 而非直接抛给用户。"""
