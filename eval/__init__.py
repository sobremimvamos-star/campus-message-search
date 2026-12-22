"""评估包。

刻意命名为 `eval`（不是 `evaluation`）：DESIGN.md 与 HANDOFF.md 里
已经引用 `eval/reports/`，保持一致。

⚠️ `eval` 是 Python 内置**函数**名，不是模块名，所以这里不会遮蔽任何东西。
   （对比：`backend/queue` 就真的遮蔽了标准库 `queue`，被迫改名 —— 见坑 #14）
"""
