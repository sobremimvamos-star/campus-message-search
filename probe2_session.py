#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
会话持久化验证脚本（probe2）
============================

背景：深技大公文通在【深信服 aTrust 零信任网关】后面。首次探测（13:55）
      登录成功并抓到数据，但 2 分钟后用同一浏览器 profile 无头访问，
      却被重定向回登录页。

      这说明 aTrust 的会话可能【不跨浏览器实例保留】。

本脚本要回答三个决定架构的问题：

  Q1. 同一次会话内，能否连续自动抓取多页？（验证"登录后自动同步"可行性）
  Q2. 关闭浏览器后重新打开（有界面），登录态还在吗？（验证 profile 持久化）
  Q3. 关闭浏览器后重新打开（无界面），登录态还在吗？（验证无头后台抓取可行性）

【运行】
    python probe2_session.py

【结果】
    终端打印结论 + 保存 probe_output/session_report.json
    请把终端输出和该 json 文件发给我
"""

import re
import sys
import json
import time
from pathlib import Path
from datetime import datetime

BASE = "https://nbw.sztu.edu.cn"
LIST_URL = f"{BASE}/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1029"
OUTPUT_DIR = Path(__file__).parent / "probe_output"
PROFILE_DIR = Path(__file__).parent / ".browser_profile"

report = {"started_at": datetime.now().isoformat(), "tests": {}}


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def classify(page) -> str:
    """判断当前页面状态"""
    try:
        url = page.url
        html = page.content()
    except Exception as e:
        return f"error:{type(e).__name__}"
    if "lxr.sztu.edu.cn" in url:
        return "LOGIN_REQUIRED"          # 被 aTrust 打回登录
    if "ul.news-ul" in html or "width06" in html:
        return "LIST_OK"                 # 拿到通知列表
    if "sfDomain" in html and len(html) < 12000:
        return "WAF_CHALLENGE"           # 卡在 WAF JS 挑战
    return f"UNKNOWN(len={len(html)},title={page.title()[:30]})"


def fetch_page(page, pagenum=None) -> dict:
    """抓取一页，返回统计"""
    url = LIST_URL if pagenum in (None, 1) else (
        LIST_URL.replace("list.jsp", "list.jsp")
        + f"&PAGENUM={pagenum}&totalpage=761"
    )
    t0 = time.time()
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    state = classify(page)
    html = page.content() if state == "LIST_OK" else ""
    count = len(re.findall(r'<li class="clearfix"', html)) if html else 0
    return {"state": state, "items": count, "seconds": round(time.time() - t0, 1)}


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("请先安装: pip install playwright && playwright install chromium")
        sys.exit(1)

    OUTPUT_DIR.mkdir(exist_ok=True)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:

        # ==================== 阶段 1：登录 + 同会话自动抓取 ====================
        print()
        print("=" * 64)
        print("  阶段 1 / 3：登录，然后测试同一会话内能否连续自动抓取")
        print("=" * 64)
        print()
        print("  👉 浏览器将打开，请你完成登录：")
        print("     输入账号 → 获取验证码 → 输入验证码 → 登录")
        print("     登录后能看到通知列表即可，脚本会自动继续。")
        print()

        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR), headless=False,
            viewport={"width": 1440, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        try:
            page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            log(f"打开页面异常: {e}")

        # 等登录完成
        logged_in = False
        for i in range(150):
            page.wait_for_timeout(2000)
            st = classify(page)
            if st == "LIST_OK":
                logged_in = True
                log(f"✅ 登录成功，检测到通知列表（等待 {i*2}s）")
                break
            if i % 5 == 0 and i > 0:
                log(f"等待登录中... 当前状态: {st}  ({i*2}s)")

        report["tests"]["Q1_login"] = {"success": logged_in}

        if logged_in:
            # Q1: 同会话内连续抓 3 页
            log("Q1: 同一会话内连续抓取 3 页...")
            pages_result = []
            for pn in (1, 2, 3):
                r = fetch_page(page, pn)
                pages_result.append({"page": pn, **r})
                log(f"   第 {pn} 页: {r['state']}  {r['items']} 条  {r['seconds']}s")
                page.wait_for_timeout(2000)      # 礼貌间隔

            report["tests"]["Q1_same_session"] = {
                "all_ok": all(x["state"] == "LIST_OK" for x in pages_result),
                "pages": pages_result,
            }

        # 保存当前会话的存储状态，供对比
        try:
            state = ctx.storage_state()
            report["tests"]["storage_state_cookies"] = len(state.get("cookies", []))
            report["tests"]["storage_state_domains"] = sorted(
                {c["domain"] for c in state.get("cookies", [])}
            )
        except Exception as e:
            report["tests"]["storage_state_error"] = str(e)

        log("关闭浏览器（保存 profile）...")
        ctx.close()
        time.sleep(3)

        # ==================== 阶段 2：重开浏览器（有界面）====================
        print()
        print("=" * 64)
        print("  阶段 2 / 3：重新打开浏览器（有界面），测登录态是否保留")
        print("=" * 64)

        ctx2 = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR), headless=False,
            viewport={"width": 1440, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
        )
        pg2 = ctx2.pages[0] if ctx2.pages else ctx2.new_page()
        r2 = fetch_page(pg2, 1)
        log(f"  结果: {r2['state']}  {r2['items']} 条  {r2['seconds']}s")
        report["tests"]["Q2_reopen_headful"] = r2
        ctx2.close()
        time.sleep(2)

        # ==================== 阶段 3：重开浏览器（无界面）====================
        print()
        print("=" * 64)
        print("  阶段 3 / 3：重新打开浏览器（无界面/无头），测后台抓取可行性")
        print("=" * 64)

        ctx3 = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR), headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        pg3 = ctx3.pages[0] if ctx3.pages else ctx3.new_page()
        r3 = fetch_page(pg3, 1)
        log(f"  结果: {r3['state']}  {r3['items']} 条  {r3['seconds']}s")
        report["tests"]["Q3_reopen_headless"] = r3
        ctx3.close()

    # ==================== 结论 ====================
    report["finished_at"] = datetime.now().isoformat()
    report_path = OUTPUT_DIR / "session_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    q1 = report["tests"].get("Q1_same_session", {})
    q2 = report["tests"].get("Q2_reopen_headful", {})
    q3 = report["tests"].get("Q3_reopen_headless", {})

    print()
    print("=" * 64)
    print("  验证结论")
    print("=" * 64)
    print(f"  Q1 同会话内连续抓取 : {'✅ 可行' if q1.get('all_ok') else '❌ 不可行'}"
          f"  ({q1.get('pages', [{}])[0].get('items', 0) if q1.get('pages') else 0} 条/页)")
    print(f"  Q2 重开浏览器(有界面): "
          f"{'✅ 登录态保留' if q2.get('state') == 'LIST_OK' else '❌ 需重新登录'}"
          f"  [{q2.get('state')}]")
    print(f"  Q3 重开浏览器(无头)  : "
          f"{'✅ 登录态保留' if q3.get('state') == 'LIST_OK' else '❌ 需重新登录'}"
          f"  [{q3.get('state')}]")
    print()
    print(f"  报告已保存: {report_path}")
    print("  👉 请把上面的结论 + 该 json 文件发给我")
    print("=" * 64)
    input("\n按回车键退出...")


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