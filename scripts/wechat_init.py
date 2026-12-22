"""初始化微信读取能力：取密钥 → 自检（可选建快照）。

用法（在项目根目录）：
    python scripts/wechat_init.py
    python scripts/wechat_init.py --snapshot
    python scripts/wechat_init.py --db-dir "<微信数据目录>\\xwechat_files\\<wxid>\\db_storage"

前提：微信已登录并在运行（密钥只在运行期存在于进程内存）。

产物都在 data/wechat/ 下（data/ 已在 .gitignore 里）：
    config.json      真库路径
    cli_config.json  当前实际查询的路径（真库 or 快照）
    all_keys.json    {相对路径: {enc_key, salt, size_mb}}  ← 整账号可解密凭证
    snapshot/        可选快照
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.services.wechat.manager import wechat_manager  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="初始化微信读取（取 KEY + 自检）")
    parser.add_argument("--db-dir", default=None, help="微信 db_storage 目录（默认自动检测）")
    parser.add_argument("--snapshot", action="store_true", help="初始化后顺带建快照并切换为快照查询")
    args = parser.parse_args()

    print("=" * 62)
    print("  微信消息初始化")
    print("=" * 62)

    job = wechat_manager.init_now(args.db_dir, log=lambda line: print(line, flush=True))
    if not job.get("ok"):
        print(f"\n[x] 初始化失败：{job.get('error')}", file=sys.stderr)
        return 1

    print(f"\n[+] {job.get('message') or '初始化完成'}")

    if args.snapshot:
        print("\n[*] 建立快照（复制库文件，可能需要几十秒）...")
        snap = wechat_manager.snapshot_now(log=lambda line: print(line, flush=True))
        if not snap.get("ok"):
            print(f"[x] 快照失败：{snap.get('error')}", file=sys.stderr)
            print("    微信读取仍然可用（查真库），只是稳定性差一点。", file=sys.stderr)
            return 2
        print(f"[+] {snap.get('message') or '快照完成'}")

    st = wechat_manager.status()
    print("\n状态：")
    print(f"    启用: {st['enabled']}    可用: {st['ready']}")
    print(f"    真库: {st['live_db_dir']}")
    print(f"    查询: {st['active_db_dir']}")
    print(f"    快照: {st['has_snapshot']}（使用中: {st['use_snapshot']}）")
    print(f"    微信版本: {st['detected_version'] or '未知'}（已验证: {'、'.join(st['verified_versions'])}）")
    if not st["ready"]:
        print(f"    原因: {st['reason']}")
    print("\n完成。助手现在可以查微信消息了。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
