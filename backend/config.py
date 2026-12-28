"""应用配置。

设计原则：
    代码里不硬编码任何路径与密钥。所有可变项集中在这里，
    便于打包成 exe 后把数据目录指向用户可写位置。

配置来源优先级（后者覆盖前者）：
    默认值 < 环境变量 < 数据库 settings 表（用户界面里改的）

为什么 LLM 配置放在数据库而不是环境变量：
    这是给普通学生用的桌面应用，用户不会去配环境变量。
    界面上填 Key 后写入 settings 表，下次启动自动生效。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "校园消息检索"
APP_SLUG = "campus-notice"
APP_VERSION = "0.3.0"
# 公开分发默认仓库（用户仍可在设置页覆盖或设环境变量 GITHUB_REPO）
DEFAULT_GITHUB_REPO = "sobremimvamos-star/campus-message-search"


# ======================================================================
# Playwright 浏览器位置
# ======================================================================
#
# 安装版优先使用应用旁的浏览器组件。开发版保留 D 盘的本地缓存。
#
# ⚠️ 必须在**第一次 import playwright 之前**设置。
#    所以放在模块顶层，而不是 Settings.__init__ 里 ——
#    config 是最早被导入的模块之一，能保证时序。
#
# 用户可以用环境变量覆盖（想换盘就改这里或设环境变量）。
if getattr(sys, "frozen", False):
    _BROWSERS_DIR = Path(sys.executable).parent / "playwright-browsers"
else:
    _BROWSERS_DIR = Path(r"D:\playwright-browsers")
if _BROWSERS_DIR.is_dir():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_BROWSERS_DIR))


def _is_fixed_windows_drive(root: Path) -> bool:
    """判断 Windows 盘符是否为本地固定磁盘（DRIVE_FIXED == 3），避开光驱/空读卡器。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return ctypes.windll.kernel32.GetDriveTypeW(str(root)) == 3
    except Exception:
        return root.is_dir()


def _fallback_local_data_dir() -> Path:
    """回退到本地用户数据目录（无可用 D 盘或 D 盘不可写时）。"""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return Path(base) / APP_SLUG
    return Path(os.path.expanduser("~")) / f".{APP_SLUG}"


def _default_data_dir() -> Path:
    """打包版默认数据目录（含数据库、截图与微信快照）。

    优先级：
        1. 环境变量 CAMPUS_DATA_DIR（显式指定或测试隔离）
        2. Windows 下存在可写的本地固定 D 盘 → D:\\campus-notice（不占用 C 盘空间）
        3. 回退到 %LOCALAPPDATA%\\campus-notice（或 ~/.campus-notice）
    """
    override = os.environ.get("CAMPUS_DATA_DIR", "").strip()
    if override:
        return Path(override)
    if sys.platform == "win32":
        d_root = Path("D:\\")
        if d_root.is_dir() and _is_fixed_windows_drive(d_root) and os.access(str(d_root), os.W_OK):
            return d_root / APP_SLUG
    return _fallback_local_data_dir()


class Settings:
    """全局配置。运行时可变（界面上改设置后热更新）。"""

    def __init__(self) -> None:
        # ---- 路径 ----------------------------------------------------
        # 开发模式下把数据放在项目目录里，方便查看和清理；
        # 打包后（sys.frozen）放到用户数据目录。
        self.project_root: Path = Path(__file__).resolve().parent.parent
        self.frozen: bool = getattr(sys, "frozen", False)

        # 随程序分发的只读资源（提示词、源配置、前端产物）的根目录。
        #
        # ⚠️ 打包后**必须**用 sys._MEIPASS，不能用 project_root。
        #    PyInstaller onefile 会把所有东西解包到一个临时目录
        #    （sys._MEIPASS），`--add-data` 指定的资源就放在那里。
        #    project_root 是 `Path(__file__).parent.parent` ——
        #    在打包环境里它**恰好**也等于 _MEIPASS，但那是巧合：
        #    一旦改了打包布局（比如 onedir、或调整 add-data 的目标路径），
        #    就会静默失效 —— 表现为"提示词加载不到，AI 全部降级到规则引擎"，
        #    很难查。所以这里显式写出来。
        #
        # 注意与 data_dir 的区别：那个是**可写**的运行时数据，
        # 打包后必须放到用户目录（程序目录可能不可写）。
        self.bundle_dir: Path = (
            Path(getattr(sys, "_MEIPASS", self.project_root))
            if self.frozen
            else self.project_root
        )

        if self.frozen:
            self.data_dir: Path = _default_data_dir()
        else:
            self.data_dir: Path = self.project_root / "data"

        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            # 若目标盘（如受限权限的 D 盘）实际不可写，自动回退到本地用户目录
            self.data_dir = _fallback_local_data_dir()
            self.data_dir.mkdir(parents=True, exist_ok=True)

        self.db_path: Path = self.data_dir / "campus.db"
        self.browser_profile_dir: Path = self.data_dir / "browser_profile"
        self.log_dir: Path = self.data_dir / "logs"
        self.captures_dir: Path = self.data_dir / "captures"

        # 提示词与源配置：随程序分发，所以从 bundle_dir 取
        self.prompts_dir: Path = self.bundle_dir / "prompts"
        self.sources_dir: Path = self.bundle_dir / "sources"

        # 前端构建产物（npm run build 生成）。
        # 存在时由 FastAPI 直接托管，实现"一个进程跑完整个应用"。
        # 打包时用 `--add-data "frontend/dist;frontend_dist"` 放进来。
        self.frontend_dist: Path = (
            self.bundle_dir / "frontend_dist"
            if self.frozen
            else self.project_root / "frontend" / "dist"
        )

        # ---- 采集 ----------------------------------------------------
        # 默认 120 分钟。实测中短时间多次请求会触发 Sangine WAF 风控，
        # 因此取值保守（见 DESIGN.md 3.5 设计红线）。
        self.sync_interval_minutes: int = int(
            os.environ.get("SYNC_INTERVAL_MINUTES", "120")
        )
        # 分页之间的间隔，避免连续请求被判定为爬虫
        self.page_interval_seconds: float = float(
            os.environ.get("PAGE_INTERVAL_SECONDS", "2.5")
        )
        # 单次同步最多翻多少页（防止首次同步把 761 页全抓）
        self.max_pages_per_sync: int = int(os.environ.get("MAX_PAGES_PER_SYNC", "3"))
        # 首次建库时回填多少页（每页 20 条）
        self.initial_backfill_pages: int = int(
            os.environ.get("INITIAL_BACKFILL_PAGES", "10")
        )
        self.page_timeout_ms: int = int(os.environ.get("PAGE_TIMEOUT_MS", "45000"))
        # 登录等待上限（秒）
        self.login_timeout_seconds: int = int(
            os.environ.get("LOGIN_TIMEOUT_SECONDS", "600")
        )

        # ---- AI ------------------------------------------------------
        # 这些只是默认值，实际以数据库 settings 表为准
        self.llm_base_url: str = os.environ.get("LLM_BASE_URL", "")
        self.llm_api_key: str = os.environ.get("LLM_API_KEY", "")
        self.llm_model: str = os.environ.get("LLM_MODEL", "")
        self.llm_timeout_seconds: int = int(os.environ.get("LLM_TIMEOUT", "60"))
        self.llm_max_retries: int = int(os.environ.get("LLM_MAX_RETRIES", "3"))
        # 喂给模型的正文长度上限（智能截断，见 DESIGN.md 8.3）
        self.llm_max_content_chars: int = int(
            os.environ.get("LLM_MAX_CONTENT_CHARS", "1500")
        )

        # ---- 微信（内置 wechat-cli 桥接） ----------------------------
        #
        # 微信本地库是 SQLCipher 4 加密的，本项目不自己解析，而是用
        # backend/services/wechat/vendor/ 里内置的 wechat-cli
        # （Apache-2.0）负责解密和查消息。代码随包分发，不依赖本机安装。
        #
        # 状态目录放在 data/ 下（data/ 已在 .gitignore 里），
        # 避免把整账号可解密凭证写到别处，也避免污染用户主目录。
        self.wechat_state_dir: Path = self.data_dir / "wechat"
        self.wechat_config_path: Path = self.wechat_state_dir / "config.json"
        self.wechat_keys_path: Path = self.wechat_state_dir / "all_keys.json"
        self.wechat_cli_root_vendor: Path = (
            Path(__file__).resolve().parent / "services" / "wechat" / "vendor" / "wechat_cli"
        )

        # ---- 服务 ----------------------------------------------------
        self.host: str = os.environ.get("HOST", "127.0.0.1")
        self.port: int = int(os.environ.get("PORT", "8000"))
        self.debug: bool = os.environ.get("DEBUG", "0") == "1"
        self.github_repo: str = os.environ.get("GITHUB_REPO", DEFAULT_GITHUB_REPO)

    # ------------------------------------------------------------------
    @property
    def is_configured_for_llm(self) -> bool:
        """是否配置了可用的 LLM。

        没配置时 AI 层降级到规则引擎，软件仍完全可用——
        这是「AI 是增强而非依赖」原则的落地。
        """
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.log_dir, self.browser_profile_dir, self.captures_dir):
            d.mkdir(parents=True, exist_ok=True)


# 全局单例。允许在测试中替换。
settings = Settings()
