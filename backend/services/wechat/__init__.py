"""微信桥接包 —— 让「小通」能查本地微信消息。

| 文件 | 职责 |
|---|---|
| `keyscan.py` | 从 Weixin.exe 进程内存只读提取 SQLCipher key（HMAC 验收） |
| `state.py` | 开关、目录解析（真库 / 快照）、状态汇总 |
| `snapshot.py` | 复制真库（含 -wal/-shm）成快照，避免读到写一半的页 |
| `manager.py` | 编排：后台初始化 / 建快照 / 进度与日志 |
| `cli.py` | 进程内调用内置的 wechat-cli（`vendor/`） |
| `service.py` | 把 CLI 输出规范化成助手工具能用的结构 |

数据流：`keyscan` → `data/wechat/all_keys.json`
→ 内置 wechat-cli 用它即时解密查询 → `service` 解析 → 工具层 / API 层。

**只读**：本包不写微信任何文件，也不改本项目的通知库。
"""

from .cli import WechatCliError, is_ready, run_cli
from .ingest import ingest_chat_to_captures, ingest_watched_groups
from .manager import wechat_manager
from .service import (
    chat_history,
    detect_db_dir,
    find_chats,
    list_chats,
    search_messages,
    status,
)
from .state import (
    describe,
    is_enabled,
    set_enabled,
    set_use_snapshot,
    use_snapshot,
)

__all__ = [
    "WechatCliError",
    "is_ready",
    "run_cli",
    "wechat_manager",
    "ingest_chat_to_captures",
    "ingest_watched_groups",
    "chat_history",
    "detect_db_dir",
    "find_chats",
    "list_chats",
    "search_messages",
    "status",
    "describe",
    "is_enabled",
    "set_enabled",
    "set_use_snapshot",
    "use_snapshot",
]
