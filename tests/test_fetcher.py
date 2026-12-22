"""获取层测试。

**不启动真实浏览器**——真实链路由 `verify_fetcher.py` 手工验证（需登录）。

这里测的是纯逻辑部分：分页 URL 构造、认证状态映射、
以及"关闭最后一个标签页会丢会话"这个关键约束的防护逻辑。
"""

from __future__ import annotations

from backend.collector.fetchers.playwright_fetcher import (
    AuthState,
    PlaywrightFetcher,
    _auth_state_to_kind,
)
from backend.collector.types import PageKind
from backend.repository.source_repo import source_repo
from backend.services.sync_service import _page_url


# ======================================================================
# 分页 URL 构造
# ======================================================================
class TestPageUrl:
    def test_first_page_uses_original_url(self, temp_db):
        """第 1 页不带 PAGENUM —— 保持 URL 干净，也便于指纹比对。"""
        src = source_repo.get(1)
        assert _page_url(src, 1) == src.url

    def test_second_page_appends_param(self, temp_db):
        src = source_repo.get(1)
        url = _page_url(src, 2)
        assert "PAGENUM=2" in url
        assert url.startswith(src.url)

    def test_uses_ampersand_when_query_exists(self, temp_db):
        """原 URL 已带 ? 时应用 & 拼接，而不是再补一个 ?。"""
        src = source_repo.get(1)
        url = _page_url(src, 3)
        assert url.count("?") == 1
        assert "&PAGENUM=3" in url

    def test_handles_url_without_query(self, temp_db):
        source_repo.update(1, url="https://example.edu.cn/list.htm")
        src = source_repo.get(1)
        url = _page_url(src, 2)
        assert url.startswith("https://example.edu.cn/list.htm?")

    def test_includes_totalpage_when_configured(self, temp_db):
        """配置里有 total_pages 时应带上，博达的翻页需要它。"""
        source_repo.update(1, config={"total_pages": 761, "base_url": "https://x/"})
        src = source_repo.get(1)
        url = _page_url(src, 5)
        assert "totalpage=761" in url
        assert "PAGENUM=5" in url

    def test_no_totalpage_when_absent(self, temp_db):
        source_repo.update(1, config={"base_url": "https://x/"})
        src = source_repo.get(1)
        url = _page_url(src, 5)
        assert "totalpage" not in url


# ======================================================================
# 认证状态映射
# ======================================================================
class TestAuthStateMapping:
    def test_ok_maps_to_list_ok(self):
        assert _auth_state_to_kind(AuthState.OK) is PageKind.LIST_OK

    def test_login_required_maps_correctly(self):
        assert (
            _auth_state_to_kind(AuthState.LOGIN_REQUIRED)
            is PageKind.LOGIN_REQUIRED
        )

    def test_waf_blocked_maps_to_challenge(self):
        assert _auth_state_to_kind(AuthState.WAF_BLOCKED) is PageKind.WAF_CHALLENGE

    def test_unknown_state(self):
        assert _auth_state_to_kind("something-else") is PageKind.UNKNOWN


# ======================================================================
# 实例状态
# ======================================================================
class TestFetcherStatus:
    def test_initial_status(self):
        f = PlaywrightFetcher()
        s = f.status()
        assert s["running"] is False
        assert s["auth_state"] == AuthState.UNKNOWN
        assert s["fetch_count"] == 0

    def test_not_running_initially(self):
        assert PlaywrightFetcher().is_running is False

    def test_custom_probe_url(self):
        f = PlaywrightFetcher(probe_url="https://example.com/list")
        assert f._probe_url == "https://example.com/list"

    def test_default_probe_url_is_sztu(self):
        """默认探测页应是深技大公文通。"""
        f = PlaywrightFetcher()
        assert "nbw.sztu.edu.cn" in f._probe_url
        assert "wbtreeid=1029" in f._probe_url

    def test_close_is_safe_when_never_started(self):
        """未启动就关闭不能抛异常（应用启动失败时会走到这条路径）。"""
        import asyncio

        f = PlaywrightFetcher()
        asyncio.run(f.close())          # 不应抛异常
        assert f.is_running is False


# ======================================================================
# 关键约束：keeper 页
# ======================================================================
class TestKeeperConcept:
    """验证"必须保留至少一个标签页"这一约束被正确编码。

    背景：Chromium 在最后一个标签页关闭时会关掉窗口，
    而 aTrust 会话绑定浏览器进程——窗口一关，会话就没了。
    这个测试不启动浏览器，只验证代码结构里确实有这个防护。
    """

    def test_keeper_attribute_exists(self):
        f = PlaywrightFetcher()
        assert hasattr(f, "_keeper")
        assert f._keeper is None

    def test_ensure_keeper_method_exists(self):
        f = PlaywrightFetcher()
        assert callable(getattr(f, "_ensure_keeper", None))

    def test_ensure_keeper_safe_without_context(self):
        """没有 context 时调用不应崩溃。"""
        import asyncio

        f = PlaywrightFetcher()
        asyncio.run(f._ensure_keeper())     # 不应抛异常
        assert f._keeper is None
