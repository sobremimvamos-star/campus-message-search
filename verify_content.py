#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""正文抓取端到端验证（M1.6）

验证"抓列表 → 抓详情 → 提取正文/截止时间/附件"的完整链路，
并把真实详情页保存为离线测试样本。

=====================================================================
运行方式
=====================================================================

    cd "C:/Users/25430/Desktop/LLM/大作业"
    python verify_content.py

需要登录校园账号（和 verify_fetcher.py 一样）。
预计耗时：登录约 90 秒 + 抓 5 条正文约 20 秒。

=====================================================================
它会做什么
=====================================================================

1. 启动浏览器，检测登录态（需要时等你登录）
2. 抓第 1 页列表（20 条通知）
3. **抓其中 5 条的详情页**（每条间隔 2.5 秒，遵守速率红线）
4. 解析正文，提取：正文文本、发布时间、附件链接
5. 用规则引擎从正文里抽截止时间（这是本节的重点）
6. 保存真实详情页 HTML 作为测试样本

=====================================================================
注意
=====================================================================

· 只抓 5 条（不是全部），避免触发 WAF 风控
· 所有输出写入 probe_output/verify_content.log，可直接查看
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

from backend.ai.rule_engine import RuleEngine  # noqa: E402
from backend.collector.fetchers.playwright_fetcher import (  # noqa: E402
    AuthState,
    PlaywrightFetcher,
)
from backend.collector.parsers.boda_cms import BodaCMSParser  # noqa: E402
from backend.config import settings  # noqa: E402
from backend.db import database  # noqa: E402

LIST_URL = (
    "https://nbw.sztu.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1029"
)
PAGES = 1
DETAILS_TO_FETCH = 5

LOG_PATH = PROJECT_ROOT / "probe_output" / "verify_content.log"
FIXTURE_DIR = PROJECT_ROOT / "tests" / "fixtures"


class _Tee:
    def __init__(self, *streams):
        self._streams = [s for s in streams if s is not None]

    def write(self, data):
        for s in self._streams:
            try:
                s.write(data); s.flush()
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


def hr(title: str = "") -> None:
    if title:
        print()
        print("=" * 68)
        print(f"  {title}")
        print("=" * 68)
    else:
        print("-" * 68)


async def main() -> int:
    setup_logging()
    settings.ensure_dirs()
    database.init_db()

    print()
    print("=" * 68)
    print("  校园消息检索 · 正文抓取端到端验证")
    print("=" * 68)
    print()
    print(f"  目标: 抓 {DETAILS_TO_FETCH} 条通知的详情页正文")
    print(f"  每条间隔: {settings.page_interval_seconds} 秒（遵守速率红线）")
    print()

    fetcher = PlaywrightFetcher(probe_url=LIST_URL)
    parser = BodaCMSParser()
    engine = RuleEngine()

    try:
        # ================= 阶段 1：启动与登录 =================
        hr("阶段 1 / 4  启动浏览器并检测登录状态")
        t0 = time.time()
        try:
            await fetcher.start()
        except Exception as e:
            print(f"  [x] 启动失败: {type(e).__name__}: {e}")
            return 1

        print(f"  启动耗时: {time.time() - t0:.1f} 秒")
        print(f"  无头模式: {fetcher.is_headless}")
        print(f"  认证状态: {fetcher.auth_state}")

        if fetcher.auth_state == AuthState.LOGIN_REQUIRED:
            hr("阶段 2 / 4  需要登录")
            print()
            print("  浏览器窗口已打开，请完成登录：")
            print("    1. 输入学号")
            print("    2. 获取并输入验证码")
            print()
            print("  ⚠️ 必须在 10 分钟内完成。")
            print()

            def on_progress(elapsed, kind, url, title):
                print(f"    [{elapsed:5.0f}s] {kind.value:16} {title[:30]}")

            result = await fetcher.request_login(on_progress=on_progress)
            if not result["success"]:
                print(f"  [x] {result['message']}")
                return 2
            print(f"  [OK] 登录成功，耗时 {result['elapsed']} 秒")
        else:
            hr("阶段 2 / 4  无需登录")

        # ================= 阶段 3：抓列表页 =================
        hr("阶段 3 / 4  抓取列表页获取通知链接")
        t0 = time.time()
        fr = await fetcher.fetch(LIST_URL)
        if not fr.ok:
            print(f"  [x] 列表页抓取失败: [{fr.status}] {fr.message}")
            return 3

        parsed = parser.parse_list(fr.html or "", "https://nbw.sztu.edu.cn/")
        print(f"  列表页: {len(parsed.notices)} 条通知，"
              f"耗时 {time.time() - t0:.1f} 秒")
        print()

        targets = parsed.notices[:DETAILS_TO_FETCH]
        for i, n in enumerate(targets, 1):
            print(f"   {i}. {n.title[:52]}")

        # ================= 阶段 4：抓详情页 =================
        hr(f"阶段 4 / 4  抓取 {len(targets)} 条详情页正文")
        print()
        print("  每条间隔 2.5 秒 —— 这是为了避免触发 WAF 风控。")
        print()

        results = []
        saved_fixtures = 0

        for i, notice in enumerate(targets):
            if i > 0:
                await asyncio.sleep(settings.page_interval_seconds)

            t0 = time.time()
            detail_fetch = await fetcher.fetch(notice.url)
            elapsed = time.time() - t0

            if not detail_fetch.ok:
                print(f"  [{i+1}] [x] {detail_fetch.status}: {notice.title[:34]}")
                results.append((notice, None, None))
                continue

            html = detail_fetch.html or ""
            detail = parser.parse_detail(html, notice.url)

            # 用规则引擎从正文抽截止时间（本节重点）
            analysis = engine.analyze(
                title=notice.title,
                content=detail.content_text,
                department=notice.department,
            )

            print(f"  [{i+1}] {notice.title[:44]}")
            print(f"       正文: {len(detail.content_text)} 字  "
                  f"({elapsed:.1f} 秒)")
            print(f"       发布时间: {detail.publish_date or '（未提取到）'}")
            print(f"       附件: {len(detail.attachments)} 个"
                  + (f" → {detail.attachments[0].name[:30]}"
                     if detail.attachments else ""))
            print(f"       规则引擎 → 分类={analysis.category} "
                  f"截止={analysis.deadline or '（未抽到）'} "
                  f"重要度={analysis.importance}")
            print()

            results.append((notice, detail, analysis))

            # 保存前 2 个详情页作为离线测试样本
            if saved_fixtures < 2 and len(detail.content_text) > 50:
                saved_fixtures += 1
                path = FIXTURE_DIR / f"detail_page_{saved_fixtures}.html"
                path.write_text(html, encoding="utf-8")
                print(f"       [样本] 已保存 {path.name} "
                      f"（{len(html)} 字符）")
                print()

        # ================= 结论 =================
        hr("验证结论")

        ok_count = sum(1 for _, d, _ in results if d and not d.is_empty)
        with_deadline = sum(1 for _, _, a in results if a and a.deadline)
        with_attach = sum(1 for _, d, _ in results if d and d.has_attachments)
        avg_len = (
            sum(len(d.content_text) for _, d, _ in results if d) // max(ok_count, 1)
        )

        print()
        print(f"  正文抓取成功        : {ok_count} / {len(targets)}")
        print(f"  平均正文长度        : {avg_len} 字")
        print(f"  抽到截止时间        : {with_deadline} 条")
        print(f"  有附件的            : {with_attach} 条")
        print()

        if ok_count == 0:
            print("  [x] 一条正文都没抓到，请把日志发我。")
            return 4

        # 关键对比：有正文 vs 没正文，AI 输出质量差多少
        print("  ── 正文对 AI 质量的影响 ──")
        print()
        if with_deadline:
            print(f"  ✅ 有了正文，规则引擎抽到了 {with_deadline} 条截止时间")
            print("     （此前没有正文时，60 条通知中 0 条能抽到）")
            print()
            for notice, detail, a in results:
                if a and a.deadline:
                    print(f"     截止 {a.deadline}  {notice.title[:40]}")
        else:
            print("  ⚠️ 这 {n} 条都没有明确的截止时间（正常，多数通知没有）".format(
                n=len(targets)))
            print("     可以试试通知标题里带'报名''申报'的那几条")

        print()
        print(f"  日志: {LOG_PATH}")
        print(f"  测试样本: {FIXTURE_DIR}/detail_page_*.html")
        print()
        print("  >>> 请把这份日志发给我。")
        print()

    except KeyboardInterrupt:
        print("\n  已中断")
        return 130
    except Exception as e:
        print(f"\n  [x] 未预期错误: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        return 1
    finally:
        hr("清理")
        await fetcher.close()
        database.close_connection()
        print("  完成")

    return 0


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", action="store_true", help="结束后等回车")
    args = ap.parse_args()

    try:
        code = asyncio.run(main())
    except KeyboardInterrupt:
        code = 130

    print()
    print(f"# 退出码: {code}")
    print(f"# 日志: {LOG_PATH}")

    if args.wait:
        try:
            input("按回车键退出…")
        except (EOFError, KeyboardInterrupt):
            pass
    raise SystemExit(code)
