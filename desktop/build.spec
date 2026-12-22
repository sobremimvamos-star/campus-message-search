# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置。

用法（在项目根目录）：
    pyinstaller desktop/build.spec --noconfirm

产物：dist/校园消息检索.exe

=====================================================================
打包什么、不打包什么
=====================================================================

**打包进去**（运行必需）：
    frontend/dist    构建好的界面（FastAPI 直接托管）
    prompts          提示词（分类 v1/v2 + 助手 v1）
    sources          信息源配置目录

**不打包**（放不进去或有替代方案）：
    Chromium         Playwright 的浏览器二进制有 150MB+，
                     塞进 onefile 会让 exe 暴涨且启动变慢。
                     改为首次运行时提示用户 `playwright install chromium`。
    eval/            评估工具，运行时用不到
    tests/           测试，运行时用不到
    matplotlib/numpy 只有 eval 画图用，excludes 掉省 40MB
"""

from pathlib import Path
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# SPECPATH 是 spec 文件所在的目录（desktop/），它的上一级才是项目根目录
ROOT = Path(SPECPATH).parent

# ---- 应用数据：随程序分发的只读资源 ----
datas = [
    (str(ROOT / "frontend" / "dist"), "frontend_dist"),
    (str(ROOT / "prompts"), "prompts"),
    (str(ROOT / "sources"), "sources"),
    # ⚠️ schema.sql 是数据文件，PyInstaller **不会**自动打包。
    #    `database.py` 用 `Path(__file__).parent / "schema.sql"` 找它 ——
    #    打包后 __file__ 指向 _MEIPASS/backend/db/database.py，
    #    所以这个 SQL 必须落在 bundle 里的 backend/db/ 下。
    (str(ROOT / "backend" / "db" / "schema.sql"), "backend/db"),
    # 随包保留内置 wechat-cli 的 Apache-2.0 许可证与来源说明
    (str(ROOT / "backend" / "services" / "wechat" / "vendor" / "wechat_cli" / "LICENSE"), "backend/services/wechat/vendor/wechat_cli"),
    (str(ROOT / "backend" / "services" / "wechat" / "vendor" / "wechat_cli" / "VENDOR.md"), "backend/services/wechat/vendor/wechat_cli"),
]
datas += collect_data_files("rapidocr_onnxruntime")
if os.environ.get("CAMPUS_STUDIO_INSTALLER_BUILD") == "1":
    datas.append((str(ROOT / "desktop" / "demo_notices.sql"), "."))

# ---- 这些是动态导入的，PyInstaller 静态分析看不到 ----
hiddenimports = [
    # 保险：即使某处用了字符串形式的模块路径，也把后端整个包带上
    "backend",
    "backend.main",
    "backend.services.update_service",
    # 微信桥接：内置的 wechat-cli 是按包结构组织的，命令模块在函数里才 import，
    # 静态分析容易漏。整包收进来最省心（约 125KB）。
    "backend.services.wechat",
    "backend.services.wechat.cli",
    "backend.services.wechat.ingest",
    "backend.services.wechat.manager",
    "backend.services.wechat.service",
    "backend.services.wechat.keyscan",
    "backend.services.wechat.snapshot",
    "backend.services.wechat.state",
    "click",
    "click.testing",
    *collect_submodules("backend.services.wechat.vendor.wechat_cli"),
    # 这两个是内置 wechat-cli 的运行时依赖（解密 / zstd 解压）
    "Crypto",
    "Crypto.Cipher",
    "Crypto.Cipher.AES",
    "zstandard",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "apscheduler.schedulers.asyncio",
    "apscheduler.triggers.date",
    "apscheduler.triggers.interval",
    "apscheduler.executors.asyncio",
    "apscheduler.jobstores.memory",
    "webview",
    "webview.platforms.edgechromium",
    "pystray",
    "pystray._win32",
    "desktop.tray",
    "desktop.clipboard_watcher",
    "desktop.hotkey",
    "onnxruntime",
    "cv2",
    "pyclipper",
    "shapely",
    *collect_submodules("rapidocr_onnxruntime"),
]

# ---- 明确排除，减小体积 ----
excludes = [
    "matplotlib",
    "pytest",
    "tkinter",
    "scipy",
    "pandas",
]

a = Analysis(
    [str(ROOT / "desktop" / "app.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="校园消息检索",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,              # UPX 常被杀毒误报，不用
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,          # 桌面应用不要黑框
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
