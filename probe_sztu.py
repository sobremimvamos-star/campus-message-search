#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
深技大公文通采集可行性验证脚本
================================

目的：在真实环境下验证采集方案是否可行。

它会做四件事：
  1. 用 Playwright 启动真实 Chromium（能执行 WAF 的 JS 挑战）
  2. 打开公文通列表页，让你手动完成登录（账号 + 验证码）
  3. 登录成功后，抓取列表页 HTML 并解析出通知条目
  4. 把原始 HTML 和解析结果保存到 probe_output/ 目录

【运行前先安装依赖】
    pip install playwright beautifulsoup4 lxml
    playwright install chromium

【运行】
    python probe_sztu.py

【预期结果】
  - 如果你能正常看到通知列表 → 方案可行，脚本会打印抓到的条目标题
  - 如果一直卡在验证页 → 说明 WAF 拦截过强，需要换方案
"""

import re
import sys
import json
from pathlib import Path
from datetime import datetime

TARGET_URL = "https://nbw.sztu.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1029"
OUTPUT_DIR = Path(__file__).parent / "probe_output"
# 持久化浏览器 profile：保存登录态和 WAF 放行 Cookie，下次运行可复用
PROFILE_DIR = Path(__file__).parent / ".browser_profile"


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def main():
    # ---------- 依赖检查 ----------
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("=" * 60)
        print("缺少依赖，请先运行：")
        print("    pip install playwright beautifulsoup4 lxml")
        print("    playwright install chromium")
        print("=" * 60)
        sys.exit(1)

    try:
        from bs4 import BeautifulSoup
    except ImportError:
        print("缺少 beautifulsoup4，请运行： pip install beautifulsoup4 lxml")
        sys.exit(1)

    OUTPUT_DIR.mkdir(exist_ok=True)

    log("启动浏览器...")
    with sync_playwright() as p:
        # 用持久化上下文：保存完整浏览器状态（含 WAF Cookie），比单纯存 storage_state 更稳
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,              # 必须可见，因为要手动登录
            viewport={"width": 1440, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.new_page()

        log(f"打开页面: {TARGET_URL}")
        page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)

        # ---------- 等待登录/验证完成 ----------
        print()
        print("=" * 62)
        print("  请在弹出的浏览器窗口中完成登录")
        print("  （输入账号 → 获取验证码 → 输入验证码 → 登录）")
        print()
        print("  登录成功后，脚本会自动继续。")
        print("  脚本最多等待 5 分钟。")
        print("=" * 62)
        print()

        # 轮询检测：页面上是否出现了通知列表的标志元素
        success = False
        for i in range(150):          # 150 * 2 秒 = 5 分钟
            page.wait_for_timeout(2000)
            try:
                html = page.content()
            except Exception:
                continue

            # 判断依据：出现 ul.news-ul 或 width06（列表页特征）
            has_list = ("news-ul" in html) or ("width06" in html)
            on_verify = ("sfDomain" in html) or ("verify" in html and len(html) < 10000)
            on_login = ("密码" in html or "password" in html.lower()) and not has_list

            if has_list:
                success = True
                log(f"检测到通知列表！（等待 {(i + 1) * 2} 秒）")
                break

            if i % 5 == 0 and i > 0:
                state = "验证页" if on_verify else ("登录页" if on_login else "未知页面")
                log(f"等待中... 当前: {state}  ({i * 2}s)")

        if not success:
            log("❌ 超时：5 分钟内未检测到通知列表")
            log("   已保存最后页面快照，供分析")
            (OUTPUT_DIR / "timeout_page.html").write_text(page.content(), encoding="utf-8")
            context.close()
            sys.exit(2)

        # ---------- 抓取结果 ----------
        page.wait_for_timeout(1500)      # 等列表渲染稳定
        html = page.content()

        # 保存原始 HTML（重要：作为离线测试样本）
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        raw_path = OUTPUT_DIR / f"list_page_{stamp}.html"
        raw_path.write_text(html, encoding="utf-8")
        log(f"✅ 原始 HTML 已保存: {raw_path.name}  ({len(html)} 字符)")

        # ---------- 解析验证 ----------
        log("解析通知条目...")
        soup = BeautifulSoup(html, "lxml")
        items = []

        # 主路径：ul.news-ul > li.clearfix
        rows = soup.select("ul.news-ul > li.clearfix")
        if not rows:
            rows = soup.select("li.clearfix")

        for row in rows:
            def sel_text(sel):
                el = row.select_one(sel)
                return el.get_text(strip=True) if el else ""

            title_el = row.select_one("div.width04 a")
            link_el = row.select_one("div.width03 a")   # 发布单位链接

            item = {
                # 标题必须取 title 属性：元素文本被 txt-elise CSS 截断
                "title": (title_el.get("title") or title_el.get_text(strip=True)) if title_el else "",
                "url": title_el.get("href") if title_el else "",
                "category": sel_text("div.width02 a"),
                "department": sel_text("div.width03 a"),
                "date": sel_text("div.width06"),
                "has_attachment": bool(row.select_one("div.width05 img")),
            }
            if item["title"]:
                items.append(item)

        # 保存解析结果
        result_path = OUTPUT_DIR / f"parsed_{stamp}.json"
        result_path.write_text(
            json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # ---------- 报告 ----------
        print()
        print("=" * 62)
        print(f"  解析成功：{len(items)} 条通知")
        print("=" * 62)
        for i, it in enumerate(items[:10], 1):
            print(f"  {i:2}. [{it['category'] or '—'}] {it['title'][:44]}")
            print(f"      单位: {it['department'] or '—'}   日期: {it['date'] or '—'}"
                  f"{'   附件' if it['has_attachment'] else ''}")

        if len(items) == 0:
            print()
            print("  ⚠️  页面打开了，但一条都没解析出来")
            print("     说明页面结构可能和预期不同，请把保存的 HTML 发给我分析")

        print()
        print(f"  结果文件: {result_path}")
        print(f"  原始页面: {raw_path}")
        print()
        print("  👉 请把 probe_output 目录下的 HTML 文件发给我")
        print("     我会据此确认解析规则并做出真实的前端原型")
        print("=" * 62)

        log("10 秒后自动关闭浏览器...")
        page.wait_for_timeout(10000)
        context.close()
        log("完成")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已中断")
    except Exception as e:
        print(f"\n发生错误: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        input("\n按回车键退出...")
