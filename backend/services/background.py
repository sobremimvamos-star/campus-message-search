"""后台任务的公共工具。

=====================================================================
为什么需要这个模块
=====================================================================

本项目有若干个"起一个后台 asyncio 任务、立即返回"的地方
（同步、正文抓取），它们有一个共同的坑：

**后台任务里未捕获的异常不会弹到界面上。**

asyncio 只会记一条 "Task exception was never retrieved" ——
没有堆栈、没有上下文，排查时基本没用。
挂个 done_callback 至少能知道是哪个环节崩的。

=====================================================================
另一个相关的坑：状态标记留在"进行中"
=====================================================================

任务里有 `progress.running = True`，正常结束时设回 False，
但**抛异常的那条路径不会**。结果：

    · 顶栏永久显示"同步中 3/6"或"抓正文 12/40"
    · 前端以为任务还在跑 → 轮询一直卡在 4 秒
    · 用户以为程序卡死，却没有任何错误提示

这个用 `try/finally` 解决 —— 把"退出时一定是 False"变成
**无条件成立**的保证，而不是在每个 return 分支手动设一遍
（后者迟早会漏）。`try/finally` 本身足够清楚，不需要再包一层抽象，
所以这里没有对应的工具函数，两个服务各自写。
"""

from __future__ import annotations

import asyncio


def log_task_failure(task: asyncio.Task, label: str) -> None:
    """给后台任务挂回调，把未捕获的异常变成一条可读日志。

    Args:
        task: `asyncio.create_task(...)` 的返回值
        label: 出现在日志里的环节名，如"同步"、"正文抓取"
    """
    def _done(t: asyncio.Task) -> None:
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            print(f"[{label}] 后台任务异常：{type(exc).__name__}: {exc}")

    task.add_done_callback(_done)
