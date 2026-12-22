"""认证相关接口。

**本项目特有**：深技大公文通位于 aTrust 零信任网关之后，需要用户登录。

设计要点（见 DESIGN.md 7.3.1）：
    · 登录是**异步**的——接口立即返回，用户在浏览器窗口里操作
    · 前端通过轮询 /api/auth/login/status 获知进度
    · **接口里没有任何账号密码字段**——凭证只进入学校官方页面，
      本程序不接触、不存储、不转发
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException

from ..collector.fetchers.playwright_fetcher import AuthState, browser_fetcher

router = APIRouter(prefix="/api/auth", tags=["认证"])


# ----------------------------------------------------------------------
# 登录进度（进程内状态，供前端轮询）
# ----------------------------------------------------------------------
class LoginTracker:
    """跟踪一次登录流程的进度。

    为什么不做成 SSE：登录可能持续几分钟，中间没有频繁的状态变化，
    轮询更简单也更可靠（浏览器刷新后仍能拿到当前状态）。
    """

    def __init__(self) -> None:
        self.active: bool = False
        self.phase: str = "idle"      # idle/waiting/user_active/success/timeout/cancelled/error
        self.message: str = ""
        self.started_at: str = ""
        self.finished_at: str = ""
        self.elapsed: float = 0.0
        self._task: asyncio.Task | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "phase": self.phase,
            "message": self.message,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed": self.elapsed,
            "auth_state": browser_fetcher.auth_state,
        }

    def reset(self) -> None:
        self.active = False
        self.phase = "idle"
        self.message = ""
        self.elapsed = 0.0


login_tracker = LoginTracker()


async def _run_login(timeout: float | None) -> None:
    """后台执行登录流程。"""
    login_tracker.active = True
    login_tracker.phase = "waiting"
    login_tracker.message = "正在打开登录窗口…"
    login_tracker.started_at = datetime.now().isoformat(timespec="seconds")

    try:
        result = await browser_fetcher.request_login(timeout=timeout)
        login_tracker.elapsed = result.get("elapsed", 0.0)
        if result.get("success"):
            login_tracker.phase = "success"
            login_tracker.message = "登录成功，正在开始同步"
            # 登录成功后立即补抓一次。
            #
            # 为什么放在这里：会话不跨浏览器实例，所以用户每次启动都要
            # 登录一次。登录完成是"现在可以抓了"的第一个时刻，
            # 此刻补抓能让用户立刻看到新通知，而不是等下一个调度周期。
            await _catch_up_after_login()
        else:
            login_tracker.phase = "timeout"
            login_tracker.message = result.get("message", "登录未完成")
    except Exception as e:
        login_tracker.phase = "error"
        login_tracker.message = f"{type(e).__name__}: {str(e)[:200]}"
    finally:
        login_tracker.active = False
        login_tracker.finished_at = datetime.now().isoformat(timespec="seconds")


async def _catch_up_after_login() -> None:
    """登录成功后的自动补抓。

    只在"距上次同步超过一个间隔"时才抓 —— 用户可能只是
    重启了软件，刚同步过没多久，没必要再抓一次（浪费请求且可能触发风控）。
    """
    from ..scheduler.jobs import scheduler_service

    try:
        if not scheduler_service.should_catch_up():
            return
        result = await scheduler_service.run_now()
        if result.get("status") == "ok":
            print(f"[auth] 登录后补抓：{result.get('message')}")
    except Exception as e:
        # 补抓失败不影响登录本身已经成功这个事实
        print(f"[auth] 登录后补抓失败：{type(e).__name__}: {e}")


# ----------------------------------------------------------------------
# 接口
# ----------------------------------------------------------------------
@router.get("/status", summary="认证状态")
def auth_status() -> dict[str, Any]:
    """当前认证状态。

    auth_state 取值：
        ok              可正常抓取
        login_required  需要登录（前端应显示登录引导页）
        waf_blocked     被安全策略拦截（用户无需操作）
        unknown         尚未检测
    """
    return {
        "auth_state": browser_fetcher.auth_state,
        "detail": browser_fetcher.auth_detail,
        "browser": browser_fetcher.status(),
        "login": login_tracker.to_dict(),
    }


@router.post("/login", status_code=202, summary="打开登录窗口")
async def start_login(timeout: float | None = None) -> dict[str, Any]:
    """弹出可见浏览器窗口，让用户手动完成登录。

    立即返回 202，不阻塞。前端轮询 /api/auth/login/status 获取进度。

    ⚠️ 本接口**不接受也不处理任何账号密码**。
    用户在弹出的学校官方登录页里自行输入，
    程序只负责显示窗口并检测登录是否成功。
    """
    if login_tracker.active:
        return {
            "status": "already_running",
            "message": "登录流程已在进行中",
            "login": login_tracker.to_dict(),
        }

    login_tracker.reset()
    asyncio.create_task(_run_login(timeout))

    return {
        "status": "started",
        "message": "请在弹出的浏览器窗口中完成登录（输入账号 → 获取验证码 → 输入验证码）",
        "login": login_tracker.to_dict(),
    }


@router.get("/login/status", summary="登录进度")
def login_progress() -> dict[str, Any]:
    """轮询登录进度。phase 变为 success / timeout / error 即表示结束。"""
    return login_tracker.to_dict()


@router.post("/login/cancel", summary="取消登录等待")
def cancel_login() -> dict[str, Any]:
    """用户放弃登录时调用。已打开的浏览器窗口不会自动关闭。"""
    login_tracker.active = False
    login_tracker.phase = "cancelled"
    login_tracker.message = "已取消登录等待"
    login_tracker.finished_at = datetime.now().isoformat(timespec="seconds")
    return login_tracker.to_dict()


@router.post("/check", summary="重新检测认证状态")
async def recheck() -> dict[str, Any]:
    """主动重新检测一次认证状态（用户说"我登录好了"时调用）。"""
    try:
        kind = await browser_fetcher.check_auth()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"检测失败：{e}") from e

    return {
        "page_kind": kind.value,
        "auth_state": browser_fetcher.auth_state,
        "detail": browser_fetcher.auth_detail,
    }


@router.post("/window/restore", summary="还原浏览器窗口")
async def restore_window() -> dict[str, str]:
    """把最小化的浏览器窗口还原（需要再次登录时用）。"""
    await browser_fetcher.restore_window()
    return {"status": "ok"}


@router.get("/browser", summary="浏览器实例状态")
def browser_status() -> dict[str, Any]:
    """常驻浏览器实例的运行状态。"""
    return browser_fetcher.status()
