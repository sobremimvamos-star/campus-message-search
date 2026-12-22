"""微信桥接的编排层：初始化（取密钥）、建快照、进度与状态。

为什么要有"任务"这个概念
------------------------
初始化要扫 1GB+ 的进程内存，慢的时候几十秒；建快照要复制 1GB+ 文件。
这两个操作都**不能阻塞 HTTP 请求**，但用户又必须看到"它在动"。

所以做成：POST 起一个后台线程 → 立即返回任务 id → 前端每 1.5 秒轮询进度。
进度条只在"总量已知"的阶段（复制文件）给百分比；扫内存的进度不可知，
只更新阶段文案 + 日志行，前端显示为不确定态。
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from ...config import settings
from . import keyscan, state
from .cli import WechatCliError, is_ready, run_cli
from .snapshot import build_snapshot

MAX_LOG_LINES = 200


@dataclass
class Job:
    """一次后台任务的状态快照。"""

    id: str
    kind: str                      # init / snapshot
    running: bool = True
    ok: bool | None = None
    phase: str = "准备中"
    progress: int | None = None    # None = 进度不可知
    message: str = ""
    error: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    log: deque = field(default_factory=lambda: deque(maxlen=MAX_LOG_LINES))

    def add_log(self, line: str) -> None:
        self.log.append(line)

    def set_phase(self, phase: str, *, progress: int | None = None, message: str = "") -> None:
        self.phase = phase
        self.progress = progress
        if message:
            self.message = message

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "running": self.running,
            "ok": self.ok,
            "phase": self.phase,
            "progress": self.progress,
            "message": self.message,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed": round((self.finished_at or time.time()) - self.started_at, 1),
            "log": list(self.log),
        }


class WechatManager:
    """同一时刻只允许一个后台任务 —— 两个初始化同时跑只会互相抢内存。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current: Job | None = None
        self._last: dict[str, Job] = {}

    # ------------------------------------------------------------------
    def current_job(self) -> dict[str, Any] | None:
        job = self._current
        return job.to_dict() if job else None

    def last_job(self, kind: str | None = None) -> dict[str, Any] | None:
        job = self._last.get(kind) if kind else None
        return job.to_dict() if job else None

    def _start(self, kind: str, target: Callable[[Job], None]) -> Job:
        with self._lock:
            if self._current and self._current.running:
                return self._current
            job = Job(id=uuid.uuid4().hex[:12], kind=kind)
            self._current = job
            self._last[kind] = job

        def runner() -> None:
            try:
                target(job)
                job.ok = True
            except Exception as e:  # noqa: BLE001 - 失败要变成界面上的文案
                job.ok = False
                job.error = f"{type(e).__name__}: {e}"
                job.add_log(f"[失败] {job.error}")
            finally:
                job.running = False
                job.finished_at = time.time()
                if job.ok and not job.message:
                    job.message = "完成"

        threading.Thread(target=runner, name=f"wechat-{kind}", daemon=True).start()
        return job

    # ------------------------------------------------------------------
    # 初始化
    # ------------------------------------------------------------------
    def start_init(self, db_dir: str | None = None) -> dict[str, Any]:
        return self._start("init", lambda job: self._run_init(job, db_dir)).to_dict()

    def init_now(self, db_dir: str | None = None, log: Callable[[str], None] | None = None) -> dict:
        """同步版初始化（命令行脚本用）。"""
        job = Job(id=uuid.uuid4().hex[:12], kind="init")
        if log:
            job.add_log = lambda line: (job.log.append(line), log(line))  # type: ignore[method-assign]
        try:
            self._run_init(job, db_dir)
            job.ok = True
        except Exception as e:  # noqa: BLE001
            job.ok = False
            job.error = f"{type(e).__name__}: {e}"
        finally:
            job.running = False
            job.finished_at = time.time()
        return job.to_dict()

    def _run_init(self, job: Job, db_dir: str | None) -> None:
        from .service import detect_db_dir

        state.ensure_dirs()
        job.set_phase("检测微信数据目录")
        target = (db_dir or "").strip() or detect_db_dir()
        if not target:
            raise RuntimeError(
                "没找到微信数据目录。请确认微信已登录，或在设置里手动填写 db_storage 路径"
            )
        job.add_log(f"[+] 数据目录：{target}")

        # 1) 先落"真库路径"，后面快照/查询都从它推
        settings.wechat_config_path.write_text(
            '{"db_dir": %s}\n' % _json_str(target), encoding="utf-8"
        )

        # 2) 取密钥（要微信在运行）
        job.set_phase("扫描微信进程内存取密钥")
        keys = keyscan.extract_keys(target, log=job.add_log)
        if not keys:
            raise RuntimeError("没扫到任何密钥")
        settings.wechat_keys_path.write_text(
            _json_dumps(keys), encoding="utf-8"
        )
        job.add_log(f"[+] 密钥已写入，覆盖 {len(keys)} 个库")

        # 3) 自检：先按真库查一次
        state.write_cli_config()
        state.set_enabled(True)
        job.set_phase("自检：读取最近会话")
        try:
            rows = run_cli(["sessions", "--limit", "3"])
        except WechatCliError as e:
            raise RuntimeError(f"密钥已取到但自检失败：{e}") from e
        if not isinstance(rows, list) or not rows:
            raise RuntimeError("自检没读到会话，微信可能还没登录或库是空的")
        job.add_log(f"[+] 自检通过，最近 {len(rows)} 个会话：")
        for r in rows:
            job.add_log(f"    - {r.get('chat')}（{r.get('time')}）")

        job.set_phase("完成", progress=100, message="微信消息已可用")
        job.add_log("[+] 初始化完成")

    # ------------------------------------------------------------------
    # 快照
    # ------------------------------------------------------------------
    def start_snapshot(self) -> dict[str, Any]:
        return self._start("snapshot", self._run_snapshot).to_dict()

    def snapshot_now(self, log: Callable[[str], None] | None = None) -> dict:
        job = Job(id=uuid.uuid4().hex[:12], kind="snapshot")
        if log:
            original = job.add_log
            job.add_log = lambda line: (original(line), log(line))  # type: ignore[method-assign]
        try:
            self._run_snapshot(job)
            job.ok = True
        except Exception as e:  # noqa: BLE001
            job.ok = False
            job.error = f"{type(e).__name__}: {e}"
        finally:
            job.running = False
            job.finished_at = time.time()
        return job.to_dict()

    def _run_snapshot(self, job: Job) -> None:
        source = state.live_db_dir()
        if not source:
            raise RuntimeError("还没初始化，先取一次密钥")

        job.set_phase("复制库文件到快照")
        build_snapshot(
            source,
            state.snapshot_dir(),
            log=job.add_log,
            progress=lambda pct, msg: job.set_phase("复制库文件到快照", progress=pct, message=msg),
        )

        state.set_use_snapshot(True)
        state.write_cli_config()
        job.set_phase("自检：从快照读取会话")
        try:
            rows = run_cli(["sessions", "--limit", "2"])
        except WechatCliError as e:
            raise RuntimeError(f"快照已建但自检失败：{e}") from e
        job.add_log(f"[+] 快照自检通过（{len(rows or [])} 个会话）")

        job.set_phase("完成", progress=100, message="快照已就绪")
        job.add_log("[+] 快照完成")

    # ------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        info = state.describe()
        ready, reason = is_ready()
        info["ready"] = ready
        info["reason"] = reason
        info["verified_versions"] = list(keyscan.VERIFIED_VERSIONS)
        info["detected_version"] = keyscan.detect_weixin_version()
        info["job"] = self.current_job()
        info["last_job"] = self.last_job()
        return info


wechat_manager = WechatManager()


def _json_dumps(obj) -> str:
    import json

    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def _json_str(value: str) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)
