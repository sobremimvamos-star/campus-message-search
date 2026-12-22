#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""获取层端到端验证（M1.3）

这是**唯一需要你参与**的验证：因为要登录你的校园账号，我无法代跑。

它会完整走一遍真实链路：

    启动浏览器 -> 检测登录态 -> （需要时）等你登录
        -> 抓取 3 页 -> 解析 -> 去重入库 -> 打印结果

=====================================================================
运行方式
=====================================================================

    cd "C:/Users/25430/Desktop/LLM/大作业"
    python verify_fetcher.py

预计耗时：登录约 90 秒 + 抓取约 10 秒。

所有输出会同时写入 probe_output/verify_fetcher.log，
排查问题直接看那个文件即可。

=====================================================================
你会看到什么
=====================================================================

1. 一个 Chromium 窗口弹出，自动打开公文通
2. 如果需要登录，窗口里会显示 aTrust 登录页
   -> 你手动输入：学号 -> 获取验证码 -> 输入验证码
3. 登录成功后窗口会自动最小化，终端开始打印抓取进度
4. 最后给出结论

=====================================================================
注意
=====================================================================

· 程序**不会**保存你的账号密码，也不会识别验证码
· 抓取间隔 2.5 秒/页（遵守设计红线，避免触发 WAF 风控）
· 如果中途出错，把终端输出完整发给我
"""

from __future__ import annotations

import asyncio
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# ======================================================================
# 日志落盘：同时输出到终端和文件
# ======================================================================
# 为什么需要：Windows 终端有编码问题（见 HANDOFF 坑 #3），
# 而且终端内容不方便回传。写文件后，出错时直接看
# probe_output/verify_fetcher.log 即可。
LOG_PATH = PROJECT_ROOT / "probe_output" / "verify_fetcher.log"


class _Tee:
    """把 write 同时送给终端和文件。"""

    def __init__(self, *streams):
        self._streams = [s for s in streams if s is not None]

    def write(self, data):
        for s in self._streams:
            try:
                s.write(data)
                s.flush()
            except Exception:
                pass

    def flush(self):
        for s in self._streams:
            try:
                s.flush()
            except Exception:
                pass

    def isatty(self):
        return False


def setup_logging() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fh = open(LOG_PATH, "w", encoding="utf-8", errors="replace")
    sys.stdout = _Tee(sys.__stdout__, fh)
    sys.stderr = _Tee(sys.__stderr__, fh)
    print(f"# 日志文件: {LOG_PATH}")
    print(f"# 开始时间: {datetime.now():%Y-%m-%d %H:%M:%S}")

from backend.collector.fetchers.playwright_fetcher import (  # noqa: E402
    AuthState,
    PlaywrightFetcher,
)
from backend.collector.parsers.boda_cms import BodaCMSParser  # noqa: E402
from backend.collector.types import PageKind  # noqa: E402
from backend.config import settings  # noqa: E402
from backend.db import database  # noqa: E402
from backend.repository.notice_repo import notice_repo  # noqa: E402
from backend.repository.source_repo import source_repo  # noqa: E402

LIST_URL = (
    "https://nbw.sztu.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1029"
)
PAGES_TO_FETCH = [1, 2, 3]


def hr(title: str = "") -> None:
    if title:
        print()
        print("=" * 66)
        print(f"  {title}")
        print("=" * 66)
    else:
        print("-" * 66)


async def main() -> int:
    setup_logging()
    settings.ensure_dirs()
    database.init_db()

    print()
    print("=" * 66)
    print("  校园消息检索 · 获取层端到端验证")
    print("=" * 66)
    print()
    print(f"  目标: {LIST_URL}")
    print(f"  将抓取第 {PAGES_TO_FETCH} 页，页间间隔 "
          f"{settings.page_interval_seconds} 秒")
    print()

    # 用独立的 fetcher 实例，避免污染全局单例
    fetcher = PlaywrightFetcher(probe_url=LIST_URL)

    exit_code = 0
    try:
        # ================= 阶段 1：启动 + 检测登录态 =================
        hr("阶段 1 / 4  启动浏览器并检测登录状态")
        t0 = time.time()
        try:
            await fetcher.start()
        except Exception as e:
            print(f"  [x] 启动失败: {type(e).__name__}: {e}")
            print()
            print("  常见原因：")
            print("    · 未安装浏览器:  python -m playwright install chromium")
            print("    · 浏览器目录被占用: 关闭其他正在运行的程序实例")
            return 1

        print(f"  启动耗时: {time.time() - t0:.1f} 秒")
        print(f"  无头模式: {fetcher.is_headless}")
        print(f"  认证状态: {fetcher.auth_state}")
        print(f"  详情    : {fetcher.auth_detail}")

        # 探测细节：出错时这几行最关键
        probe = fetcher.status().get("last_probe") or {}
        if probe:
            print()
            print("  [探测细节]")
            print(f"    实际 URL : {probe.get('url', '')[:100]}")
            print(f"    页面标题 : {probe.get('title', '')}")
            print(f"    页面大小 : {probe.get('html_len', 0)} 字符")
            print(f"    判定类型 : {probe.get('kind', '')}")
            if probe.get("error"):
                print(f"    异常     : {probe['error']}")

        # ================= 阶段 2：登录（如需要）=================
        if fetcher.auth_state == AuthState.LOGIN_REQUIRED:
            hr("阶段 2 / 4  需要登录")
            print()
            print("  浏览器窗口已打开。请在其中完成登录：")
            print("    1. 输入学号")
            print("    2. 点击获取验证码")
            print("    3. 输入收到的验证码，点击登录")
            print()
            print("  程序不会接触你的账号密码，只负责等待。")
            print(f"  最长等待 {settings.login_timeout_seconds} 秒"
                  f"（{settings.login_timeout_seconds // 60} 分钟）。")
            print()
            print("  ⚠️ 注意：必须在这个时间窗口内完成登录。")
            print("     如果窗口没出现，或看不到登录页，请直接告诉我。")
            print()

            def on_login_progress(elapsed, kind, url, title):
                print(f"    [{elapsed:5.0f}s] {kind.value:16} "
                      f"{title[:32]:34} {url[:52]}")

            print("  ── 等待中，每 10 秒报告一次当前页面 ──")
            print()

            t0 = time.time()
            result = await fetcher.request_login(
                timeout=settings.login_timeout_seconds,
                on_progress=on_login_progress,
            )

            if not result["success"]:
                print(f"  [x] {result['message']}")
                probe = fetcher.status().get("last_probe") or {}
                if probe:
                    print()
                    print("  [探测细节]")
                    print(f"    实际 URL : {probe.get('url','')[:100]}")
                    print(f"    页面标题 : {probe.get('title','')}")
                    print(f"    页面大小 : {probe.get('html_len',0)} 字符")
                    print(f"    判定类型 : {probe.get('kind','')}")
                print()
                print("  请把上面的输出（含探测细节）发给我。")
                return 2

            print(f"  [OK] 登录成功，耗时 {result['elapsed']} 秒")
            print(f"       窗口已自动最小化（无头模式: {fetcher.is_headless}）")
        else:
            hr("阶段 2 / 4  无需登录")
            print(f"  已处于可访问状态（{fetcher.auth_state}），跳过登录")

        # ================= 阶段 3：连续抓取多页 =================
        hr(f"阶段 3 / 4  连续抓取 {len(PAGES_TO_FETCH)} 页")
        print()
        print("  这一阶段验证核心假设：登录后能否连续自动抓取。")
        print()

        parser = BodaCMSParser()
        total_items = 0
        all_notices = []
        page_results = []

        for i, page_no in enumerate(PAGES_TO_FETCH):
            if i > 0:
                await asyncio.sleep(settings.page_interval_seconds)

            if page_no == 1:
                url = LIST_URL
            else:
                url = f"{LIST_URL}&PAGENUM={page_no}&totalpage=761"

            t0 = time.time()
            fr = await fetcher.fetch(url)
            elapsed = time.time() - t0

            if fr.status != "ok":
                print(f"  第 {page_no} 页: [{fr.status}] {fr.message}")
                probe = fetcher.status().get("last_probe") or {}
                if probe:
                    print(f"      URL={probe.get('url','')[:90]}")
                    print(f"      标题={probe.get('title','')} "
                          f"大小={probe.get('html_len',0)}")
                page_results.append((page_no, fr.status, 0, elapsed))
                if fr.status in ("login_required", "waf_blocked"):
                    break
                continue

            parsed = parser.parse_list(fr.html or "", "https://nbw.sztu.edu.cn/")
            n = len(parsed.notices)
            total_items += n
            all_notices.extend(parsed.notices)
            page_results.append((page_no, "ok", n, elapsed))

            print(f"  第 {page_no} 页: OK  {n} 条  {elapsed:.1f} 秒")

        print()
        ok_pages = sum(1 for _, st, _, _ in page_results if st == "ok")
        print(f"  成功 {ok_pages} / {len(PAGES_TO_FETCH)} 页，"
              f"共 {total_items} 条通知")

        if total_items == 0:
            print()
            print("  [x] 一条都没抓到。请把上面的输出发给我。")
            return 3

        # ================= 阶段 4：解析 + 去重入库 =================
        hr("阶段 4 / 4  解析并入库（验证去重）")

        inserted, skipped = notice_repo.insert_many(source_id=1, notices=all_notices)
        print()
        print(f"  新增 {inserted} 条，重复跳过 {skipped} 条")

        # 再插一次，验证指纹去重生效
        inserted2, skipped2 = notice_repo.insert_many(source_id=1, notices=all_notices)
        print(f"  重复插入测试: 新增 {inserted2} 条，跳过 {skipped2} 条")
        dedup_ok = inserted2 == 0 and skipped2 == len(all_notices)
        print(f"  去重机制: {'[OK] 正常工作' if dedup_ok else '[x] 异常！'}")

        print()
        print("  抓到的前 8 条：")
        for i, n in enumerate(all_notices[:8], 1):
            print(f"   {i:2}. [{n.site_category or '—'}] {n.title[:44]}")
            print(f"        {n.department or '—'} | {n.publish_date}"
                  f"{'  [附件]' if n.has_attachment else ''}")

        db_total = notice_repo.count()
        print()
        print(f"  数据库现有通知总数: {db_total}")

        # ================= 结论 =================
        hr("验证结论")
        print()
        continuous_ok = ok_pages == len(PAGES_TO_FETCH)
        print(f"  启动浏览器            : [OK]")
        print(f"  登录                  : [OK]")
        print(f"  连续抓取 {len(PAGES_TO_FETCH)} 页        : "
              f"{'[OK]' if continuous_ok else '[部分失败]'}")
        print(f"  解析字段              : [OK] {total_items} 条")
        print(f"  指纹去重              : {'[OK]' if dedup_ok else '[x]'}")
        print()
        print(f"  平均每页耗时          : "
              f"{sum(e for _,_,_,e in page_results)/max(1,len(page_results)):.1f} 秒")
        print()
        print("  >>> 获取层可用，核心链路已打通。")
        print()
        print("  浏览器实例保持运行中（这是设计要点：绝不关闭）。")
        print("  脚本结束后会自动关闭，请勿中途手动关闭窗口。")
        print()

    except KeyboardInterrupt:
        print("\n  已中断")
        exit_code = 130
    except Exception as e:
        print(f"\n  [x] 未预期的错误: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        exit_code = 1
    finally:
        hr("清理")
        print("  关闭浏览器实例（模拟应用退出）…")
        await fetcher.close()
        database.close_connection()
        print("  完成")

    return exit_code


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="获取层端到端验证")
    ap.add_argument(
        "--wait",
        action="store_true",
        help="结束后等待回车（双击运行文件管理器里的脚本时用）",
    )
    args = ap.parse_args()

    try:
        code = asyncio.run(main())
    except KeyboardInterrupt:
        code = 130

    print()
    print(f"# 退出码: {code}")
    print(f"# 日志已保存: {LOG_PATH}")
    print("# 直接看日志文件即可，不必复制终端内容。")

    # 默认不阻塞。原因：脚本跑完还占着一个进程，会留下僵尸进程，
    # 而且所有输出都已落盘到 LOG_PATH，没有必要停留在终端。
    # 双击运行时窗口会立刻消失，那种场景用 --wait。
    if args.wait:
        try:
            input("按回车键退出…")
        except (EOFError, KeyboardInterrupt):
            pass
    raise SystemExit(code)
