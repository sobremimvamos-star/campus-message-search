#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""后端启动器。

为什么需要这个文件而不是直接 `python -m backend.main`：

    1. 本机 Python 运行在 safe_path 模式（sys.flags.safe_path=True），
       不会自动把当前目录加入 sys.path，导致 `import backend` 失败。
    2. 项目路径含中文（"大作业"），经由 shell 传递环境变量时可能被损坏，
       因此 PYTHONPATH 也不可靠。

    这里用 __file__ 推导出项目根目录并显式插入 sys.path，
    对上述两种情况都免疫。打包成 exe 后同样适用。

用法：
    python run_backend.py              # 启动服务（自动建库）
    python run_backend.py --init-db    # 只建库后退出
    python run_backend.py --reset-db   # 删库重建（开发用）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# ---- 关键：在任何 backend 导入之前把项目根目录放进 sys.path ----
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description="校园消息检索 · 后端")
    ap.add_argument("--init-db", action="store_true", help="只初始化数据库后退出")
    ap.add_argument("--reset-db", action="store_true", help="删除并重建数据库")
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--reload", action="store_true", help="开发模式热重载")
    args = ap.parse_args()

    from backend.config import settings
    from backend.db import database

    settings.ensure_dirs()

    if args.reset_db:
        print("[db] 删除并重建数据库…")
        database.reset_db()
        database.init_db(verbose=True)
        print(f"[db] 完成: {settings.db_path}")
        return 0

    # 每次启动都确保表存在（幂等）
    database.init_db()
    print(f"[db] {settings.db_path}")

    if args.init_db:
        database.init_db(verbose=True)
        return 0

    import uvicorn

    host = args.host or settings.host
    port = args.port or settings.port

    print()
    print("=" * 60)
    print("  校园消息检索 · 后端服务")
    print("=" * 60)
    print(f"  接口文档: http://{host}:{port}/docs")
    print(f"  健康检查: http://{host}:{port}/api/health")
    print("=" * 60)
    print()

    uvicorn.run(
        "backend.main:app",
        host=host,
        port=port,
        reload=args.reload,
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
