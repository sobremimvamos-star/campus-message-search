"""Playwright 常驻浏览器获取器。

**这是全项目最关键、风险最高的模块。**

=====================================================================
为什么必须用浏览器、且必须常驻（实测结论，见 DESIGN.md 3.5）
=====================================================================

深技大公文通位于两层访问控制之后：

    第 1 层  Sangine WAF（深信服）      → 对非浏览器请求下发 JS 挑战页
    第 2 层  aTrust 零信任网关（深信服） → 账号 + 验证码，重定向到认证门户

实测数据（2026-10-01，probe2_session.py）：

    | 场景                        | 结果                    |
    |-----------------------------|-------------------------|
    | 纯 HTTP 请求                | 被 WAF 拦，只有挑战页   |
    | 同实例内连续抓 3 页          | OK，20 条/页，2.6 秒/页 |
    | 关闭后重开（有界面）         | 会话失效，要求重新登录  |
    | 关闭后重开（无头）           | 会话失效，要求重新登录  |
    | 保存的 18 个 Cookie          | 不足以恢复会话          |

结论：**aTrust 会话的生命周期 = 浏览器实例的生命周期。**

因此本模块的设计是：
    · 应用启动后拉起一个实例，**运行期间绝不关闭**
    · 关闭实例 = 用户被迫重新登录（输账号 + 验证码），体验极差

=====================================================================
设计红线（不可妥协）
=====================================================================

1. **绝不自动填写账号密码**
2. **绝不识别或绕过验证码**
   验证码的目的是证明"操作者是人"。程序只负责弹出窗口并等待用户操作。
   绕过它既不合规，也不稳定（站点改版就失效）。
3. **绝不高频请求**
   首次探测时曾因短时间多次请求触发 WAF 风控。分页间隔默认 2.5 秒。

=====================================================================
无头/有头模式的取舍
=====================================================================

Playwright 无法在运行中切换 headless 模式，而重启实例会丢失会话。
所以本模块采用**自适应启动**：

    启动 → 先用无头试（不打扰用户）
             │
             ├── 检测通过 → 保持无头，全程静默
             │
             └── 需要登录 → 关掉无头，换成有头（可见）
                           用户登录后，窗口自动最小化
                           此后**整个应用运行期间都保持这个有头实例**

这样：
    · 若环境允许（会话能持久化），用户几乎看不到窗口
    · 若不允许（实测深技大就是这种），用户每次启动登录一次，
      但登录后窗口会最小化，不影响使用
"""

from __future__ import annotations

import asyncio
import sys
import time
from datetime import datetime
from pathlib import Path

from ...config import settings
from ..pagedetect import detect
from ..types import FetchResult, PageKind
from .base import BaseFetcher, FetcherError


class AuthState:
    """认证状态常量（用字符串而非枚举，便于直接进 JSON）。"""

    UNKNOWN = "unknown"
    OK = "ok"
    LOGIN_REQUIRED = "login_required"
    WAF_BLOCKED = "waf_blocked"
    ERROR = "error"


# 页面类型 → 认证状态
_KIND_TO_AUTH = {
    PageKind.LIST_OK: AuthState.OK,
    PageKind.DETAIL_OK: AuthState.OK,
    PageKind.LOGIN_REQUIRED: AuthState.LOGIN_REQUIRED,
    PageKind.WAF_CHALLENGE: AuthState.WAF_BLOCKED,
    PageKind.UNKNOWN: AuthState.UNKNOWN,
}


class PlaywrightFetcher(BaseFetcher):
    """常驻浏览器获取器。全应用共享一个实例。"""

    def __init__(
        self,
        *,
        profile_dir: Path | None = None,
        probe_url: str | None = None,
        prefer_headless: bool = True,
    ) -> None:
        self._profile_dir = profile_dir or settings.browser_profile_dir
        # 用于检测认证状态的入口页
        self._probe_url = probe_url or (
            "https://nbw.sztu.edu.cn/list.jsp"
            "?urltype=tree.TreeTempUrl&wbtreeid=1029"
        )
        self._prefer_headless = prefer_headless

        self._playwright = None
        self._context = None
        self._keeper = None          # 常驻占位页，防止窗口被关掉（见 _ensure_keeper）
        self._headless: bool | None = None
        self._auth_state: str = AuthState.UNKNOWN
        self._auth_detail: str = ""
        # 最近一次探测的原始信息，用于排查"到底拿到了什么页面"
        self._last_probe: dict = {}

        # 串行化：多个同步任务同时抓取会互相干扰（页面串扰、风控风险）
        self._lock: asyncio.Lock | None = None

        # 统计
        self._started_at: float | None = None
        self._fetch_count: int = 0

    # ==================================================================
    # 生命周期
    # ==================================================================
    def _get_lock(self) -> asyncio.Lock:
        """惰性创建锁。

        必须在使用时才创建：asyncio.Lock 会绑定到创建它的事件循环，
        在模块导入时创建可能绑错循环。
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    @property
    def is_running(self) -> bool:
        return self._context is not None

    @property
    def auth_state(self) -> str:
        return self._auth_state

    @property
    def auth_detail(self) -> str:
        return self._auth_detail

    @property
    def is_headless(self) -> bool | None:
        return self._headless

    def status(self) -> dict:
        """给接口用的状态快照。"""
        return {
            "running": self.is_running,
            "headless": self._headless,
            "auth_state": self._auth_state,
            "auth_detail": self._auth_detail,
            "fetch_count": self._fetch_count,
            "uptime_seconds": (
                round(time.time() - self._started_at, 1) if self._started_at else 0
            ),
            "profile_dir": str(self._profile_dir),
            "last_probe": self._last_probe,
        }

    async def start(self) -> None:
        """启动浏览器实例并检测认证状态。幂等。"""
        if self.is_running:
            return

        try:
            from playwright.async_api import async_playwright
        except ImportError as e:  # pragma: no cover
            raise FetcherError(
                "未安装 Playwright。请运行：\n"
                "    pip install playwright\n"
                "    playwright install chromium"
            ) from e

        self._profile_dir.mkdir(parents=True, exist_ok=True)

        if self._playwright is None:
            self._playwright = await async_playwright().start()

        # 自适应启动：先试无头（不打扰用户）
        await self._launch(headless=self._prefer_headless)
        self._started_at = time.time()

        kind = await self._probe()
        self._auth_state = _KIND_TO_AUTH.get(kind, AuthState.UNKNOWN)
        self._auth_detail = f"启动检测: {kind.value}"

        # 只要无头模式下拿不到内容，就换成有头再试一次。
        #
        # 为什么不只是"需要登录"才换：
        #   1. WAF 的 JS 挑战在真实浏览器里才能可靠通过（无头易被识别）
        #   2. 用户交互必须有可见窗口
        #   3. 网络类失败换有头虽无帮助，但代价小、能排除环境因素
        #
        # 换实例会丢失会话，但此刻本来就没有有效会话，所以没有损失。
        if self._auth_state != AuthState.OK and self._prefer_headless:
            await self._relaunch_headful()

            # 换完再探一次，结果才是真实的
            kind2 = await self._probe()
            self._auth_state = _KIND_TO_AUTH.get(kind2, AuthState.UNKNOWN)

            if self._auth_state == AuthState.LOGIN_REQUIRED:
                self._auth_detail = "需要登录校园统一身份认证"
            elif self._auth_state == AuthState.WAF_BLOCKED:
                self._auth_detail = "有头模式仍被安全策略拦截"
            elif self._auth_state == AuthState.OK:
                self._auth_detail = "有头模式下可正常访问"
            else:
                self._auth_detail = f"有头模式检测: {kind2.value}"

    async def close(self) -> None:
        """关闭浏览器实例。

        ⚠️ 只在应用退出时调用。运行期间关闭会丢失 aTrust 会话，
        导致用户下次同步时被迫重新登录。
        """
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None
        self._keeper = None

        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

        self._headless = None
        self._auth_state = AuthState.UNKNOWN

    # ==================================================================
    # 浏览器实例管理
    # ==================================================================
    async def _launch(self, *, headless: bool) -> None:
        """拉起一个持久化上下文。

        用 launch_persistent_context 而非普通 context：
        它会把完整的浏览器状态（含 WAF 放行 Cookie、localStorage）
        写到 profile 目录，比单独存 storage_state 更完整。
        """
        try:
            self._context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(self._profile_dir),
                headless=headless,
                viewport={"width": 1280, "height": 860},
                args=[
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
            )
            self._headless = headless
            self._keeper = None
            await self._ensure_keeper()
        except Exception as e:
            msg = str(e)

            # 浏览器本体没下载。Playwright 装好了、但 Chromium 没有，
            # 这时报的是英文的 "Executable doesn't exist at ..." ——
            # 对用户来说完全不可操作。翻译成一句能照做的中文。
            if "Executable doesn't exist" in msg or "please run" in msg.lower():
                if getattr(sys, "frozen", False):
                    raise FetcherError(
                        "同步浏览器组件缺失，请重新安装 Windows 版。"
                        "也可以先使用「手动粘贴导入」。"
                    ) from e
                raise FetcherError(
                    "浏览器还没有安装。\n"
                    "在命令行运行一次即可：\n"
                    "    python -m playwright install chromium\n\n"
                    "（约 150MB，只需一次。装之前可以用「手动粘贴导入」。）"
                ) from e

            if "ProcessSingleton" in msg or "already in use" in msg.lower():
                raise FetcherError(
                    f"浏览器配置目录被占用：{self._profile_dir}\n"
                    "可能有另一个程序实例正在运行，请先关闭它。"
                ) from e
            raise FetcherError(f"启动浏览器失败：{msg[:300]}") from e

    async def _relaunch_headful(self) -> None:
        """从无头切换到有头。

        必须关掉旧实例再开新的——Playwright 无法在运行中切换 headless。
        代价是丢失会话，但此刻本来就没有有效会话（正是因为需要登录才切换），
        所以没有损失。
        """
        await self.close_context_only()
        await asyncio.sleep(0.5)
        await self._launch(headless=False)

    async def close_context_only(self) -> None:
        """只关闭浏览器上下文，保留 playwright 实例。"""
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None
            self._headless = None
            self._keeper = None

    async def _ensure_keeper(self) -> None:
        """确保始终存在至少一个标签页。

        ⚠️ 为什么必须这么做：
        Chromium 在最后一个标签页被关闭时会关掉整个窗口，
        而 aTrust 会话绑定浏览器进程——窗口一关，会话就没了，
        用户被迫重新登录。

        因此保留一个永不关闭的"占位页"（停在 about:blank），
        所有抓取都用临时页，用完即关，窗口始终有内容。
        """
        try:
            if self._keeper is not None and not self._keeper.is_closed():
                return
            pages = self._context.pages
            self._keeper = pages[0] if pages else await self._context.new_page()
        except Exception:
            self._keeper = None

    # ==================================================================
    # 认证
    # ==================================================================
    async def _probe(self) -> PageKind:
        """静默打开探测页，判断当前认证状态。"""
        try:
            await self._ensure_keeper()
            page = await self._context.new_page()
        except Exception:
            return PageKind.UNKNOWN

        try:
            await page.goto(
                self._probe_url,
                wait_until="domcontentloaded",
                timeout=settings.page_timeout_ms,
            )
            # 等 JS 挑战或重定向完成
            await page.wait_for_timeout(2500)
            html = await page.content()
            url = page.url
            kind = detect(url, html)
            self._last_probe = {
                "url": url,
                "html_len": len(html),
                "kind": kind.value,
                "title": (await page.title())[:80],
            }
            return kind
        except Exception as e:
            self._last_probe = {
                "url": "",
                "html_len": 0,
                "kind": PageKind.UNKNOWN.value,
                "error": f"{type(e).__name__}: {str(e)[:160]}",
            }
            return PageKind.UNKNOWN
        finally:
            try:
                await page.close()
            except Exception:
                pass

    async def check_auth(self) -> PageKind:
        """公开的认证检测。会更新内部状态。"""
        if not self.is_running:
            await self.start()
            return _auth_state_to_kind(self._auth_state)

        async with self._get_lock():
            kind = await self._probe()

        self._auth_state = _KIND_TO_AUTH.get(kind, AuthState.UNKNOWN)
        self._auth_detail = f"检测结果: {kind.value}"
        return kind

    async def request_login(
        self,
        timeout: float | None = None,
        on_progress=None,
    ) -> dict:
        """弹出可见窗口，等用户完成登录。

        ⚠️ 本方法**不会**填写任何凭证，也不会识别验证码。
        它只做三件事：把窗口显示出来、等、检测是否成功。

        Args:
            timeout: 最长等待秒数
            on_progress: 可选回调 (elapsed, kind, url, title)，
                         每轮轮询调用一次，用于让调用方打印进度

        Returns:
            {"success": bool, "state": str, "elapsed": float, "message": str}
        """
        timeout = timeout or settings.login_timeout_seconds
        started = time.time()

        if not self.is_running:
            await self.start()

        # 无头模式无法让用户交互，必须先换成有头
        if self._headless:
            await self._relaunch_headful()

        async with self._get_lock():
            await self._ensure_keeper()
            page = await self._context.new_page()
            try:
                await page.goto(
                    self._probe_url,
                    wait_until="domcontentloaded",
                    timeout=settings.page_timeout_ms,
                )
                await self._bring_to_front(page)

                deadline = time.time() + timeout
                tick = 0
                while time.time() < deadline:
                    await asyncio.sleep(2)
                    tick += 1
                    try:
                        html = await page.content()
                        url = page.url
                        title = await page.title()
                    except Exception:
                        # 用户可能正在导航中（如正在跳转），下一轮再看
                        continue

                    kind = detect(url, html)
                    self._last_probe = {
                        "url": url,
                        "html_len": len(html),
                        "kind": kind.value,
                        "title": title[:80],
                    }

                    # 每 5 轮（约 10 秒）报告一次，便于排查卡在哪一步
                    if on_progress and tick % 5 == 0:
                        try:
                            on_progress(
                                time.time() - started, kind, url, title
                            )
                        except Exception:
                            pass

                    if kind is PageKind.LIST_OK:
                        self._auth_state = AuthState.OK
                        self._auth_detail = "登录成功"
                        await self._minimize(page)   # 登录完成后最小化，不打扰用户
                        return {
                            "success": True,
                            "state": AuthState.OK,
                            "elapsed": round(time.time() - started, 1),
                            "message": "登录成功",
                        }

                self._auth_state = AuthState.LOGIN_REQUIRED
                self._auth_detail = "登录超时"
                return {
                    "success": False,
                    "state": AuthState.LOGIN_REQUIRED,
                    "elapsed": round(time.time() - started, 1),
                    "message": f"等待登录超时（{int(timeout)} 秒）",
                }
            finally:
                try:
                    await page.close()
                except Exception:
                    pass

    # ==================================================================
    # 抓取
    # ==================================================================
    async def fetch(self, url: str) -> FetchResult:
        """抓取一个页面，返回 HTML 或明确的失败原因。"""
        if not self.is_running:
            try:
                await self.start()
            except FetcherError as e:
                return FetchResult(status="error", message=str(e), url=url)

        async with self._get_lock():
            return await self._fetch_locked(url)

    async def _fetch_locked(self, url: str) -> FetchResult:
        page = None
        try:
            await self._ensure_keeper()
            page = await self._context.new_page()
            await page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=settings.page_timeout_ms,
            )
            await page.wait_for_timeout(1200)

            html = await page.content()
            final_url = page.url
            self._fetch_count += 1

            kind = detect(final_url, html)

            if kind is PageKind.LOGIN_REQUIRED:
                self._auth_state = AuthState.LOGIN_REQUIRED
                self._auth_detail = "抓取时被重定向到认证门户"
                return FetchResult(
                    status="login_required",
                    message="登录状态已失效，需要重新登录",
                    url=final_url,
                )

            if kind is PageKind.WAF_CHALLENGE:
                self._auth_state = AuthState.WAF_BLOCKED
                self._auth_detail = "抓取时被 WAF 拦截"
                return FetchResult(
                    status="waf_blocked",
                    message="访问被安全策略拦截，将降低频率重试",
                    url=final_url,
                )

            if kind is PageKind.UNKNOWN:
                try:
                    title = await page.title()
                except Exception:
                    title = ""
                self._last_probe = {
                    "url": final_url,
                    "html_len": len(html),
                    "kind": kind.value,
                    "title": title[:80],
                }
                return FetchResult(
                    status="error",
                    message=(
                        f"页面结构无法识别（{len(html)} 字符，"
                        f"标题「{title[:40]}」，URL {final_url[:80]}）"
                    ),
                    html=html,
                    url=final_url,
                )

            # 恢复正常
            if self._auth_state != AuthState.OK:
                self._auth_state = AuthState.OK
                self._auth_detail = "抓取正常"
            return FetchResult(status="ok", html=html, url=final_url)

        except Exception as e:
            name = type(e).__name__
            msg = str(e)[:200]
            if "Timeout" in name:
                return FetchResult(status="error", message=f"页面加载超时：{msg}", url=url)
            return FetchResult(status="error", message=f"{name}: {msg}", url=url)
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass

    async def fetch_pages(
        self, url_template: str, pages: list[int], *, interval: float | None = None
    ) -> list[FetchResult]:
        """按页抓取，页间自动间隔。

        url_template 里用 {page} 占位，如：
            "https://x/list.jsp?wbtreeid=1029&PAGENUM={page}"

        为什么需要间隔：实测中短时间连续请求会触发 WAF 风控。
        宁可慢，也不能被标记（见设计红线）。
        """
        gap = interval if interval is not None else settings.page_interval_seconds
        results: list[FetchResult] = []

        for i, p in enumerate(pages):
            if i > 0:
                await asyncio.sleep(gap)
            r = await self.fetch(url_template.format(page=p))
            results.append(r)
            # 一旦认证失效或被拦截，继续抓只是浪费请求
            if r.status in ("login_required", "waf_blocked"):
                break

        return results

    # ==================================================================
    # 窗口控制（best effort）
    # ==================================================================
    async def _bring_to_front(self, page) -> None:
        """把窗口带到前台，让用户能看见登录页。"""
        try:
            await page.bring_to_front()
        except Exception:
            pass

    async def _minimize(self, page) -> None:
        """最小化窗口。

        通过 Chrome DevTools Protocol 操作原生窗口。
        这是 best effort —— 某些环境（如远程桌面）可能不支持，
        失败不影响功能，只是窗口会留在屏幕上。
        """
        try:
            session = await self._context.new_cdp_session(page)
            info = await session.send("Browser.getWindowForTarget")
            await session.send(
                "Browser.setWindowBounds",
                {
                    "windowId": info["windowId"],
                    "bounds": {"windowState": "minimized"},
                },
            )
            await session.detach()
        except Exception:
            pass

    async def restore_window(self) -> None:
        """还原窗口（需要用户再次登录时调用）。"""
        if not self.is_running or self._headless:
            return
        try:
            pages = self._context.pages
            if not pages:
                return
            page = pages[0]
            session = await self._context.new_cdp_session(page)
            info = await session.send("Browser.getWindowForTarget")
            await session.send(
                "Browser.setWindowBounds",
                {
                    "windowId": info["windowId"],
                    "bounds": {"windowState": "normal"},
                },
            )
            await session.detach()
            await page.bring_to_front()
        except Exception:
            pass


def _auth_state_to_kind(state: str) -> PageKind:
    return {
        AuthState.OK: PageKind.LIST_OK,
        AuthState.LOGIN_REQUIRED: PageKind.LOGIN_REQUIRED,
        AuthState.WAF_BLOCKED: PageKind.WAF_CHALLENGE,
    }.get(state, PageKind.UNKNOWN)


# ----------------------------------------------------------------------
# 全局单例
# ----------------------------------------------------------------------
# 为什么是单例：aTrust 会话绑定浏览器实例，全应用必须共用一个。
# 多开实例不仅浪费内存，还会互相干扰 profile 目录。
browser_fetcher = PlaywrightFetcher()
