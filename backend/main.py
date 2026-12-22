"""FastAPI 应用入口。

分层说明（见 DESIGN.md 4.1）：
    api/         路由层：参数校验、HTTP 语义
    services/    业务编排
    repository/  数据访问
    collector/   采集（获取 + 解析）
    ai/          大模型分析与规则兜底

本文件只负责组装：创建 app、挂载路由、管理生命周期。
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import APP_NAME, APP_VERSION, settings
from .db import database

# ----------------------------------------------------------------------
# 生命周期
# ----------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动与关闭。

    **启动时不做自动同步**，原因是实测结论（HANDOFF 坑 #8）：
    aTrust 会话绑定浏览器实例，应用刚启动时浏览器还没运行，
    认证必然失效，自动同步只会白白失败。

    所以启动时只做三件不需要用户参与的事：
        1. 恢复上次中断的 AI 任务
        2. 启动 AI worker（它只查库、调 API）
        3. 启动定时调度器（但它的任务会自行判断"是否该同步"）

    浏览器与登录由用户操作触发，绝不主动拉起（那会弹窗打断用户）。

    关闭时释放浏览器实例。这是唯一应该关闭它的时机：
    运行期间关闭会丢失 aTrust 会话，用户被迫重新登录。
    """
    settings.ensure_dirs()
    database.init_db()

    demo_seed = settings.bundle_dir / "demo_notices.sql"
    if settings.frozen and demo_seed.is_file():
        database.seed_packaged_demo(demo_seed)
    elif settings.frozen:
        try:
            from .repository.settings_repo import settings_repo

            n_cnt = database.get_connection().execute("SELECT COUNT(*) FROM notices").fetchone()[0]
            if n_cnt == 0 and settings_repo.get("workspace_seeded") != "1":
                seed_path = database.find_workspace_seed_db()
                if seed_path is not None:
                    res = database.merge_from_sqlite(seed_path, overwrite=False)
                    settings_repo.set("workspace_seeded", "1")
                    print(f"[db] 已自动同步工作区历史缓存：{res['notices_imported']} 条通知")
        except Exception as e:
            print(f"[db] 工作区历史数据并入跳过：{e}")

    from .scheduler.jobs import scheduler_service
    from .services.ai_service import ai_service
    from .tasks.task_queue import task_queue

    # 把上次没跑完的任务捡起来
    recovered = task_queue.recover_stale()
    pending = ai_service.enqueue_all_pending()
    ai_service.start_worker()

    if recovered or pending:
        print(f"[ai] 恢复 {recovered} 个中断任务，新排队 {pending} 条")

    # 定时调度（任务内部会判断认证状态，未登录时静默跳过）
    scheduler_service.start()

    yield

    # ---- 关闭 ----
    from .collector.fetchers.playwright_fetcher import browser_fetcher

    try:
        await scheduler_service.stop()
    except Exception:
        pass
    try:
        await ai_service.stop_worker()
    except Exception:
        pass
    try:
        await browser_fetcher.close()
    except Exception:
        pass
    database.close_connection()


# ----------------------------------------------------------------------
# 应用
# ----------------------------------------------------------------------
app = FastAPI(
    title=APP_NAME,
    description="把分散在校园官网各栏目的通知，变成统一、可控、可搜索的信息流。",
    version=APP_VERSION,
    lifespan=lifespan,
)

# 开发时前端跑在 Vite 的另一个端口上，需要放开 CORS。
# 生产打包后前端由本服务直接提供静态文件，不再需要跨域。
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8765",
        "http://127.0.0.1:8765",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ----------------------------------------------------------------------
# 路由
# ----------------------------------------------------------------------
from .api import ai as ai_api  # noqa: E402
from .api import assistant as assistant_api  # noqa: E402
from .api import auth as auth_api  # noqa: E402
from .api import calendar as calendar_api  # noqa: E402
from .api import captures as captures_api  # noqa: E402
from .api import content as content_api  # noqa: E402
from .api import eval as eval_api  # noqa: E402
from .api import notices as notices_api  # noqa: E402
from .api import scheduler as scheduler_api  # noqa: E402
from .api import settings as settings_api  # noqa: E402
from .api import sources as sources_api  # noqa: E402
from .api import sync as sync_api  # noqa: E402
from .api import wechat as wechat_api  # noqa: E402

app.include_router(ai_api.router)
app.include_router(assistant_api.router)
app.include_router(auth_api.router)
app.include_router(calendar_api.router)
app.include_router(captures_api.router)
app.include_router(content_api.router)
app.include_router(eval_api.router)
app.include_router(notices_api.router)
app.include_router(scheduler_api.router)
app.include_router(settings_api.router)
app.include_router(sources_api.router)
app.include_router(sync_api.router)
app.include_router(wechat_api.router)


@app.get("/api/health", tags=["系统"], summary="健康检查")
def health() -> dict[str, Any]:
    """服务健康检查。

    返回数据库连通性、数据量、AI 配置状态——
    这些都是前端启动时想知道的（比如"没配 Key 就提示可降级使用"）。
    """
    # 打包后的桌面壳会把启动时的环境问题（如没装 Chromium）塞进这个变量，
    # 由界面显示成提示条 —— 因为打包后控制台是隐藏的，打印出来没人看得见
    notice = os.environ.get("GL_NOTICE", "")
    try:
        from .repository.notice_repo import notice_repo

        total = database.get_connection().execute(
            "SELECT COUNT(*) AS c FROM notices"
        ).fetchone()["c"]
        # 数据版本：前端用它判断"要不要重新拉列表"（见 data_revision 的说明）
        revision = notice_repo.data_revision()
        db_ok = True
    except Exception as e:  # pragma: no cover - 仅在数据库损坏时触发
        total = 0
        revision = ""
        db_ok = False
        return {
            "status": "degraded",
            "database": {"ok": False, "error": str(e)[:200]},
        }

    # ⚠️ AI 配置以**数据库设置**为准，不是环境变量。
    #    用户是在界面里填 Key 的（DESIGN.md：普通学生不会去配环境变量），
    #    第一版这里读的是 `settings.is_configured_for_llm`（只看环境变量），
    #    于是界面怎么填，健康检查都一直报"未配置" —— 误导性很强。
    from .repository.settings_repo import settings_repo

    llm = settings_repo.llm_summary()
    interval = int(
        settings_repo.get("sync_interval_minutes") or settings.sync_interval_minutes
    )

    return {
        "status": "ok",
        "version": APP_VERSION,
        "database": {
            "ok": db_ok,
            "path": str(settings.db_path),
            "size_bytes": database.db_size_bytes(),
            "notices": total,
            "revision": revision,
        },
        "ai": {
            "configured": llm["configured"],
            "model": llm["model"] or None,
            "prompt_version": llm["prompt_version"],
        },
        "sync": {
            "interval_minutes": interval,
            "max_pages_per_sync": settings.max_pages_per_sync,
        },
        # 桌面壳的环境提示（如"没装 Chromium"）。为空表示没有。
        "notice": notice,
    }


@app.get("/", tags=["系统"], summary="根路径")
def root() -> dict[str, str]:
    """根路径。

    前端构建产物存在时（frontend/dist），根路径直接返回界面；
    否则返回一个指向接口文档的 JSON，方便纯后端开发。
    """
    index = settings.frontend_dist / "index.html"
    if index.exists():
        return FileResponse(index)

    return {
        "app": APP_NAME,
        "docs": "/docs",
        "health": "/api/health",
        "hint": "前端尚未构建。开发时用 cd frontend && npm run dev；"
                "构建用 npm run build。",
    }


# ----------------------------------------------------------------------
# 前端静态资源
# ----------------------------------------------------------------------
#
# 只在 frontend/dist 存在时挂载，所以「只跑后端」的开发方式不受影响。
#
# 为什么不需要 SPA 的 catch-all 回退：
#     前端用 hash 路由（#/inbox），浏览器只向服务端请求 "/"，
#     其余路径都是锚点、不会发请求。所以静态目录挂载在根上就够了，
#     也避免了回退规则与 /api/** 纠缠。
if settings.frontend_dist.exists():
    app.mount(
        "/",
        StaticFiles(directory=str(settings.frontend_dist), html=True),
        name="frontend",
    )
