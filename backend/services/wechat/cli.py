"""调用内置的 wechat-cli（进程内，不启子进程）。

为什么不子进程
-------------
三个原因，任何一个都足以否掉子进程方案：

1. 子进程要一个"能跑的 Python"，而打包成 exe 后 `sys.executable` 是应用自己；
2. 子进程要能找到 wechat-cli 的代码和它自己的依赖目录 —— 那是**本机路径**，
   别人下载的软件里不存在；
3. 多一套环境就多一处会坏的地方。

现在 wechat-cli 已内置在 `vendor/wechat_cli/`（Apache-2.0，原样保留），
依赖写进 `requirements.txt`，用 click 的 `CliRunner` 在进程内调它的命令组。

代价：进程内没法给单次查询加硬超时。微信查询是本地文件读取，
首次要整库解密（`message_0.db` 冷启动约十几秒），之后就快了；
真卡住会表现为请求变慢，而不是进程挂死。
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import threading

from ...config import settings

_REQUIRED_MODULES = ("Crypto", "zstandard")
# click.testing.CliRunner 会全局替换 sys.stdout/sys.stderr，非线程安全；加锁避免并发互踩
_CLI_LOCK = threading.RLock()


class WechatCliError(RuntimeError):
    """微信读取不可用或调用失败。"""


def _missing_deps() -> list[str]:
    missing = []
    for name in _REQUIRED_MODULES:
        try:
            importlib.import_module(name)
        except ImportError:
            missing.append(name)
    return missing


def _has_vendored_cli() -> bool:
    """兼容源码模式与 PyInstaller 打包模式（PYZ 内模块没有物理目录）。"""
    if settings.wechat_cli_root_vendor.exists():
        return True
    try:
        return importlib.util.find_spec(f"{__package__}.vendor.wechat_cli.main") is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def is_ready() -> tuple[bool, str]:
    """能不能读微信数据；不能时给出可操作的说明。"""
    from . import state

    if not state.is_enabled():
        return False, "微信消息读取还没启用（在设置页打开「微信消息」开关）"

    if not _has_vendored_cli():
        return False, "内置的 wechat-cli 代码缺失，请重新解压安装包"

    missing = _missing_deps()
    if missing:
        return False, (
            f"缺少依赖 {', '.join(missing)}。"
            "运行 pip install -r requirements.txt（打包版请重装应用）"
        )

    if not state.cli_config_path().exists() or not settings.wechat_keys_path.exists():
        return False, (
            "微信密钥还没准备好。在设置页点「初始化」，"
            "或运行 python scripts/wechat_init.py"
        )
    return True, ""


def _cli_group():
    """延迟导入 —— 缺依赖时不要在 import 阶段就炸。"""
    from .vendor.wechat_cli.main import cli as group

    return group


def run_cli(args: list[str]) -> object:
    """跑一条 wechat-cli 命令并返回解析后的 JSON。"""
    from . import state

    ok, reason = is_ready()
    if not ok:
        raise WechatCliError(reason)

    from click.testing import CliRunner

    argv = ["--config", str(state.cli_config_path()), *args]
    with _CLI_LOCK:
        result = CliRunner().invoke(_cli_group(), argv, catch_exceptions=True)

    # click 用 SystemExit 表达正常退出，属于预期
    exc = result.exception
    if exc is not None and not isinstance(exc, SystemExit):
        raise WechatCliError(f"wechat-cli 执行出错：{type(exc).__name__}: {exc}")

    stdout = (result.output or "").strip()
    if result.exit_code != 0:
        detail = stdout[-400:] or f"exit={result.exit_code}"
        raise WechatCliError(f"wechat-cli 返回失败：{detail}")

    if not stdout:
        raise WechatCliError("wechat-cli 没有输出")

    try:
        return json.loads(stdout)
    except json.JSONDecodeError as e:
        raise WechatCliError(f"wechat-cli 输出不是 JSON：{stdout[:200]}") from e
