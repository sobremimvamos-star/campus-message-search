#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""打一个干净的交接包。

=====================================================================
为什么需要这个脚本，而不是直接压缩整个目录
=====================================================================

整个目录 143 MB，但**大部分是不该发出去的东西**：

    data/browser_profile/   40 MB  ← 含 Chromium 的 Cookies / Login Data
    .browser_profile/       36 MB  ← 同上
    frontend/node_modules/  62 MB  ← npm install 可重建

前两项是**你的 aTrust / 学校登录态**。发出去等于把账号会话交给别人。

所以这个脚本按白名单打包：只放源码、文档、测试、样本，
并且打完会**再检查一遍**压缩包里有没有敏感文件。

用法：
    python scripts/make_handoff.py                  # 输出到上级目录
    python scripts/make_handoff.py --out D:/x.zip
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = PROJECT_ROOT.parent / "校园消息检索-交接包.zip"

# ---- 明确排除（按目录名前缀 / 后缀匹配）----
EXCLUDE_DIRS = {
    "node_modules", "__pycache__", ".pytest_cache", ".git",
    ".claude",              # 编辑器/会话配置，与项目无关
    "data",                 # 运行时数据（含浏览器 profile 与数据库）
    ".browser_profile",     # ★ 含登录 Cookie
    "build", "dist_win",    # 打包产物
}

EXCLUDE_SUFFIXES = {
    ".pyc", ".pyo", ".log", ".db", ".db-wal", ".db-shm",
}

# ---- 打包后必须不存在的文件（安全检查）----
FORBIDDEN_NAMES = {
    "Cookies", "Login Data", "Local State", "campus.db",
    "campus.db-wal", "campus.db-shm",
}

# ---- 必须存在的文件（否则说明包不完整）----
REQUIRED = [
    "README.md",
    "HANDOFF.md",
    "DESIGN.md",
    "requirements.txt",
    "run_backend.py",
    "backend/main.py",
    "frontend/package.json",
    "tests/fixtures/list_page.html",
    "probe_output/parsed_20261001_135558.json",
    "eval/labels/gold_v1.jsonl",
]


def should_skip(path: Path) -> bool:
    rel = path.relative_to(PROJECT_ROOT)

    # 根目录的打包产物（exe 56MB + 中间文件）不发给别人。
    # ⚠️ 只排除**根目录**的 dist/build —— frontend/dist 是构建好的界面，
    #    必须一起发（否则对方要先装 node_modules 才能看到界面）。
    if rel.parts and rel.parts[0] in ("dist", "build"):
        return True

    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return True
    if path.is_file() and path.suffix in EXCLUDE_SUFFIXES:
        return True
    # 隐藏的临时文件
    return path.name.startswith(".DS_Store")


def collect() -> list[Path]:
    files: list[Path] = []
    for p in PROJECT_ROOT.rglob("*"):
        if not p.is_file():
            continue
        if should_skip(p):
            continue
        files.append(p)
    return sorted(files)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    out = Path(args.out)

    files = collect()
    total = sum(p.stat().st_size for p in files)

    print(f"[1/4] 收集到 {len(files)} 个文件，共 {total / 1024 / 1024:.1f} MB")

    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in files:
            zf.write(p, p.relative_to(PROJECT_ROOT).as_posix())

    print(f"[2/4] 已写入 {out}（{out.stat().st_size / 1024 / 1024:.1f} MB）")

    # ---- 安全检查：压缩包里绝不能有登录态 ----
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()

        bad = [n for n in names if Path(n).name in FORBIDDEN_NAMES]
        if bad:
            print("[x] 压缩包里发现了敏感文件：")
            for n in bad[:10]:
                print("     ", n)
            print("    请检查 EXCLUDE_DIRS 是否漏了什么。")
            return 1

        missing = [r for r in REQUIRED if r not in names]
        if missing:
            print("[x] 压缩包缺少必需文件：")
            for m in missing:
                print("     ", m)
            return 1

    print("[3/4] 安全检查通过：无登录态、无数据库、必需文件齐全")

    # ---- 统计 ----
    groups: dict[str, int] = {}
    for n in names:
        top = n.split("/")[0] if "/" in n else "（根目录）"
        groups[top] = groups.get(top, 0) + 1

    print("[4/4] 内容概览：")
    for k in sorted(groups, key=lambda x: -groups[x]):
        print(f"     {k:20s} {groups[k]:4d} 个文件")

    print()
    print(f"可以直接发给别人：{out}")
    print("对方解压后，按 README.md 的前三步就能跑起来。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
